#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""比赛读码主程序：实时摄像头窗口 + 画框 + 定帧 + 透视变换图 + 数据输出。

用法：
    /home/kata/yes/envs/OpenCV_Linux/bin/python run_camera.py            # 默认摄像头 0
    /home/kata/yes/envs/OpenCV_Linux/bin/python run_camera.py --cam 3    # 指定摄像头
    /home/kata/yes/envs/OpenCV_Linux/bin/python run_camera.py --frames 40  # 自动退出（自测用）
    /home/kata/yes/envs/OpenCV_Linux/bin/python run_camera.py --image codes/taskcode_156123516231.png

确认后：连续 2 帧读到同一个码 → 认定成功、写文件并推送 → 立刻停止读码，
        窗口显示"已确认，停止读码"，此后只保留画面（留给巡线/定位用），不再占用 CPU。
        按 r 可以重新开始一轮确认。

按键：
    q / ESC  退出
    空格     手动定帧 / 解除定帧（读到码会自动定帧 5 秒）
    s        把当前帧和识别数据存盘到 out/
    r        清空确认状态，重新开始连续确认
    c / []   切换可用摄像头

窗口布局：
    左边 = 摄像头实时画面（绿框 = zbar rect，青色四边形 = 数据区真角，白十字 = 中心）
    右上 = 定帧那一刻的码（原图 → 透视对齐正视图 → 二值图，三联画）
    右下 = 识别出的任务码数据（第一批/第二批的颜色顺序与位置、距离、每格像素）
"""
import argparse
import fcntl
import json
import os
import struct
import subprocess
import sys
import time
import glob
from collections import deque

import os as _os

# 探测摄像头时 OpenCV 会往 stderr 刷 ioctl 警告（驱动打的，无害），先把它压掉
os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
_os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")  # 探测摄像头时别刷屏

# ── 自动补上显示环境（必须在 import cv2 之前执行）──
# 从 SSH / VS Code 终端进来时没有 DISPLAY，cv2 的 Qt 后端连不上 X 会直接 abort()
# —— 那是个 C++ 层终止，Python 的 try/except 抓不住。所以只能提前把环境补好。
def _auto_display():
    """本机有 X 显示（Xwayland 的 :0）就自动设置 DISPLAY/XAUTHORITY。"""
    if os.environ.get("DISPLAY"):
        return
    import glob as _glob
    if not _glob.glob("/tmp/.X11-unix/X*"):
        return                              # 真的没有图形界面，保持原样
    os.environ["DISPLAY"] = ":0"
    _xauth = os.path.expanduser("~/.Xauthority")
    if os.path.exists(_xauth):
        os.environ.setdefault("XAUTHORITY", _xauth)
    print("[提示] 没有 DISPLAY，自动补上 DISPLAY=:0（SSH 里也能弹窗）")


_auto_display()

import cv2
import numpy as np

try:
    cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_SILENT)
except Exception:
    pass
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reader import RaceQRReader, save_read, WARP_SIZE, FOCAL_PX, CODE_W_MM  # noqa: E402
try:
    import lane_detect                       # 巡线定位：确认任务码之后才用
except ImportError:
    lane_detect = None                       # 缺文件也不影响读码本体

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(ROOT, "out")


# ── 相机畸变修正（可选，来自 ../camera_calib）──────────────────────────────
# 镜头是广角/廉价的时候，画面四周会被拉弯：码/转盘越靠边越不准。
# 用 camera_calib 标定出来的参数把画面"拉直"，识别精度更稳。
# 不加 --undistort 就完全是原来的行为（零影响）。
UNDISTORT_DEFAULT = os.path.join(os.path.dirname(ROOT), "camera_calib", "camera_params.npz")

# ── 两颗摄像头的分工表（camera_calib/cameras.json）────────────────────────
# 按摄像头「名字」匹配，不按 /dev/videoN 编号 —— 插拔换口后编号会变，名字不变。
#   scan   = cam1：寻路 + 扫码（本程序默认）
#   vision = cam2：C100，识物 + 定位 + 放置
ROLE = "scan"

def _load_roles():
    """把 camera_calib/roles.py 导进来（找不到就当没配，退化成原来的行为）。"""
    try:
        d = os.path.join(os.path.dirname(ROOT), "camera_calib")
        if d not in sys.path:
            sys.path.insert(0, d)
        import roles
        return roles
    except Exception:
        return None



def build_undistorter(spec, role=ROLE, width=640, height=480):
    """spec=None -> 关闭；spec="" -> 用分工表里这颗摄像头、当前分辨率对应的参数；路径 -> 用指定文件。"""
    if spec is None:
        return None
    path = spec
    if not path:                                 # 不带值：按角色 + 分辨率自动挑
        roles = _load_roles()
        picked, size = (roles.pick_params(role, width, height) if roles else (None, None))
        path = picked or UNDISTORT_DEFAULT
        if picked:
            print(f"[畸变修正] 按分工表自动选参数：{role} @ {size}")
    if not path:
        path = UNDISTORT_DEFAULT
    if not os.path.isfile(path):
        print(f"[提示] 找不到标定参数 {path}，畸变修正自动关闭（先跑 camera_calib/calibrate.py）")
        return None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(path)))
        from undistort import Undistorter
        u = Undistorter(path)
        print(f"[畸变修正] 已启用，参数文件 {path}")
        return u
    except Exception as e:                       # 参数坏了也别让整场比赛停摆
        print(f"[提示] 畸变修正启用失败（{e}），继续用原始画面")
        return None
# 中文字体：笔记本（Ubuntu）和树莓派（Debian）装的字体不一样，所以按候选列表找第一个存在的。
# 都找不到就问 fontconfig；再找不到退回 PIL 自带字体（中文会变方框，但程序不崩）。
_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",       # Ubuntu 笔记本
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",       # 装了 fonts-noto-cjk 的 Debian
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttf",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",    # 树莓派默认自带，中文全覆盖
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",               # 文泉驿微米黑
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
]


def _find_cjk_font():
    """返回一个能显示中文的字体路径；实在没有就返回 None。"""
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    try:                                       # 候选都不在，问系统要
        out = subprocess.run(["fc-match", "-f", "%{file}", ":lang=zh"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        if out and os.path.exists(out):
            return out
    except Exception:
        pass
    return None


FONT_PATH = _find_cjk_font()

# ── 界面尺寸 ──
CAM_W, CAM_H = 640, 480        # 左侧画面
RIGHT_W = 430                  # 右侧信息列
PANEL_H = 480                  # 右侧总高
WIN_W, WIN_H = CAM_W + RIGHT_W, max(CAM_H, PANEL_H)


def _font(size):
    """取字号为 size 的字体；没找到中文字体就退回 PIL 默认字体（程序不崩）。"""
    if FONT_PATH:
        return ImageFont.truetype(FONT_PATH, size)
    return ImageFont.load_default()


VIDIOC_QUERYCAP = 0x80685600
_CAP_VIDEO_CAPTURE = 0x00000001
_CAP_META = 0x00100000 | 0x00200000        # META_CAPTURE / META_OUTPUT


def read_capabilities(path):
    """问内核这个节点能干什么，返回 (名字, device_caps)；打不开就 (None, 0)。

    为什么非问不可：UVC 摄像头在 Linux 上会额外注册一个"元数据节点"
    （同一台设备占两个 /dev/videoN，比如 video4 是图像、video5 是元数据），
    元数据节点**不能出图**，谁去打开都失败 —— 这就是"有一个摄像头打不开"的真正原因。
    """
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    except OSError:
        return None, 0
    try:
        buf = bytearray(104)
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, buf)
        blob = bytes(buf)
        card = blob[16:48].split(b"\0")[0].decode(errors="replace")
        # 读 device_caps（88）而不是 capabilities（84）：后者是整个设备的能力，
        # 元数据节点 /dev/video1、video3 也会报 VIDEO_CAPTURE，光看它会把它们当摄像头。
        caps = struct.unpack("<I", blob[88:92])[0]
        if caps == 0:            # 老驱动不填 device_caps，退回设备级 capabilities
            caps = struct.unpack("<I", blob[84:88])[0]
        return card, caps
    except OSError:
        return None, 0
    finally:
        os.close(fd)


def short_name(card):
    """把 "ASUS FHD webcam: ASUS IR camera" 压成 "ASUS IR camera"。

    驱动名是 "卡片名: 设备名"，两段不同才说明是不同设备；只差一个截断字符就用前一段。
    """
    parts = [x.strip() for x in str(card).split(":", 1)]
    if len(parts) == 2 and parts[1] and parts[1][:10] != parts[0][:10]:
        return parts[1]
    return parts[0]


def enumerate_cameras(width=640, height=480):
    """探测能出图的摄像头，返回 {设备路径: "设备名 @宽x高"}。

    三条实测出来的规矩：
      1. **按路径打开，不要用 OpenCV 的数字编号**。数字编号是"第几个能出图的设备"，
         有元数据节点时跟 /dev/videoN 完全对不上：本机 VideoCapture(1) 实际打开的是
         /dev/video6，VideoCapture(4) 会绕回去再打开 /dev/video4。
      2. 只探 /dev/video* 里真实存在的节点，别去试 0..9（OpenCV 会刷一屏报错）。
      3. 先用 ioctl 问 capability，只有带 VIDEO_CAPTURE 的才是摄像头，元数据节点直接跳过
         —— 不用去打开它，也就不会出现"打开失败"的假故障。
    """
    devices = {}
    for path in sorted(glob.glob("/dev/video*"), key=lambda x: int(x[10:] or 0)):
        if not os.path.basename(path)[5:].isdigit():
            continue
        card, caps = read_capabilities(path)
        if card is None or not (caps & _CAP_VIDEO_CAPTURE) or (caps & _CAP_META and not caps & 1):
            continue
        cap = open_camera(path, width, height)
        if cap is None:
            # 打不开多半是"另一个程序正在用这颗摄像头"。设备依然要列出来 ——
            # 否则按名字分工（cameras.json）会找不到它，失败原因也会被误导成"没有这个摄像头"。
            devices[path] = f"{short_name(card)} @占用中"
            continue
        real_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        real_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        cap.release()
        devices[path] = f"{short_name(card)} @{real_w}x{real_h}"
    return devices


def open_camera(source, width=640, height=480):
    """打开摄像头。source 可以是 "/dev/video4"，也可以是数字 4（= /dev/video4）。"""
    if isinstance(source, int) or (isinstance(source, str) and source.isdigit()):
        source = f"/dev/video{int(source)}"
    # 必须显式指定 V4L2 后端。不指定时 OpenCV 会挑 GStreamer，
    # 而 GStreamer 会按摄像头默认分辨率（这里 1280x720）出图，并且无视下面的 set() ——
    # 实测同一台摄像头：GStreamer 给 1280x720，V4L2 才给我们要的 640x480。
    cap = cv2.VideoCapture(str(source), cv2.CAP_V4L2)
    # 先要 MJPG：两颗 USB 摄像头同时开时，未压缩 YUYV 会把 USB2 带宽撑爆
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, 30)
    if not cap.isOpened():
        cap.release()
        return None
    # 摄像头刚打开时第一帧常失败（UVC 要预热，尤其两个 USB 摄像头连着的时候）。
    # 只读一次就判"打不开"，会让列表偶尔少一个摄像头 —— 这里重试几次。
    for attempt in range(6):
        ok, _ = cap.read()
        if ok:
            return cap
        time.sleep(0.08)
    cap.release()
    return None


def screen_size():
    """探测显示器的可用分辨率（Wayland 下通过 Xwayland 的 xrandr 问）。
    探测不到就返回 None，调用方按 1.0 倍处理。"""
    import subprocess
    for cmd in (["xrandr", "--current"], ["xdpyinfo"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
        except Exception:
            continue
        if not out:
            continue
        # xrandr: "   800x480      60.00*+"  /  xdpyinfo: "  dimensions:    800x480 pixels"
        for line in out.splitlines():
            line = line.strip()
            if "*" in line or "dimensions:" in line:
                import re
                m = re.search(r"(\d{3,4})x(\d{3,4})", line)
                if m:
                    return int(m.group(1)), int(m.group(2))
    return None


def _wrap(text, font, max_w):
    """按像素宽度折行（中文没有空格可断，只能一个字一个字量）。"""
    out, cur = [], ""
    for ch in text:
        if font.getlength(cur + ch) <= max_w:
            cur += ch
        else:
            out.append(cur)
            cur = ch
    if cur:
        out.append(cur)
    return out


def draw_text_panel(lines, w=RIGHT_W, h=PANEL_H):
    """中文信息面板（cv2.putText 不支持中文，用 PIL 画；自动折行，不会超出边界）。"""
    img = Image.new("RGB", (w, h), (18, 18, 24))
    dr = ImageDraw.Draw(img)
    y = 12
    max_w = w - 28                                    # 左右各留 14px 边距
    for text, size, color in lines:
        f = _font(size)
        for ln in text.split("\n"):
            for piece in _wrap(ln, f, max_w):
                dr.text((14, y), piece, font=f, fill=color)
                y += size + 8
        y += 6
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


# cv2.putText 只能画 ASCII，级别名转成英文
LEVEL_ASCII = {
    "原图": "raw", "中值": "median", "OTSU": "otsu", "CLAHE": "clahe",
    "反色": "invert", "中心2x": "center2x", "放大2x": "up2",
    "放大4x": "up4", "三次4x": "cubic4x", "OpenCV兜底": "cv-fallback",
}


def draw_hud(frame, fps, ms, level, streak, confirm, frozen, budget, locked=False,
             camera_info=""):
    """左上角 HUD：深色底 + 三行 ASCII 信息（中文走右侧面板）。"""
    lv = LEVEL_ASCII.get(level, level or "-")
    lines = [
        (f"FPS {fps:5.1f}   decode {ms:5.1f} ms   budget {budget:.0f} ms", (235, 235, 235)),
        (f"level {lv:<11s} streak {streak}/{confirm}", (235, 235, 235)),
        (camera_info, (170, 220, 255)),
        ("*** LOCKED - QR DONE, LINE FOLLOW ONLY ***" if locked else
         ("FROZEN  space=resume" if frozen else "LIVE  auto-freeze on read"),
         (0, 220, 255) if locked else ((60, 200, 255) if frozen else (120, 220, 120))),
    ]
    h = 18 * len(lines) + 14
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, 0), (440, h), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)   # 半透明底，不挡画面
    y = 22
    for text, color in lines:
        cv2.putText(frame, text, (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.52,
                    color, 1, cv2.LINE_AA)
        y += 18
    return frame


def make_msg_frame(text, sub=""):
    """没有摄像头时的占位画面：深色底 + 居中中文提示（窗口照常显示）。"""
    img = np.full((CAM_H, CAM_W, 3), (32, 32, 38), np.uint8)
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    dr = ImageDraw.Draw(pil)
    f = _font(30)
    box = dr.textbbox((0, 0), text, font=f)
    dr.text(((CAM_W - (box[2] - box[0])) // 2, CAM_H // 2 - 30), text,
            font=f, fill=(255, 120, 120))
    if sub:
        f2 = _font(17)
        b2 = dr.textbbox((0, 0), sub, font=f2)
        dr.text(((CAM_W - (b2[2] - b2[0])) // 2, CAM_H // 2 + 16), sub,
                font=f2, fill=(160, 160, 170))
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def mark_default_camera(frame, reason=""):
    """在画面区域底部拉一条红幅：当前用的是默认摄像头，不是分工表指定的那颗。"""
    # 红幅放在顶部 HUD（4 行约 86px）之下、底部摄像头清单之上，互不遮挡
    y1 = 92
    h, w = frame.shape[:2]
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, y1 - 34), (w, y1), (0, 0, 190), -1)
    cv2.addWeighted(overlay, 0.72, frame, 0.28, 0, frame)
    pil = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    dr = ImageDraw.Draw(pil)
    txt = "启用默认摄像头（未找到指定摄像头）" + (f" · {reason}" if reason else "")
    dr.text((12, y1 - 28), txt, font=_font(17), fill=(255, 255, 255))
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def draw_cam_list(frame, cameras, current):
    """画面左下角列出所有摄像头，当前那个用绿色标出。

    为什么画在画面上而不是黑边里：这个窗口画布只有 640×480 + 430×480，
    底下那 90 多像素是 Qt 给滑块留的，不是画布的一部分 —— 所以只能叠在画面上。
    半透明底 + 左下角，既不挡中间要看的码板，又能一眼看到"现在用的是哪一个"。
    """
    if not cameras:
        return frame
    lines = [("CAMERAS", (150, 220, 255),
              "c/[ ] switch  1-9 direct  f rescan")]
    for position, (path, name) in enumerate(cameras.items()):
        is_cur = (path == current)
        lines.append((f"{'>' if is_cur else ' '}[{position}] {os.path.basename(path)} {name}"[:46],
                      (120, 255, 160) if is_cur else (185, 185, 195), ""))
    row_h = 19
    h = row_h * len(lines) + 10
    w = 404
    x0, y0 = 8, frame.shape[0] - h - 8
    overlay = frame.copy()
    cv2.rectangle(overlay, (x0, y0), (x0 + w, y0 + h), (0, 0, 0), -1)
    cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)
    y = y0 + 20
    for text, color, hint in lines:
        cv2.putText(frame, text, (x0 + 8, y), cv2.FONT_HERSHEY_SIMPLEX, 0.44,
                    color, 1, cv2.LINE_AA)
        if hint:
            cv2.putText(frame, hint, (x0 + 118, y), cv2.FONT_HERSHEY_SIMPLEX, 0.40,
                        (150, 150, 160), 1, cv2.LINE_AA)
        y += row_h
    return frame


def draw_boxes(frame, result):
    """画框：zbar rect 没直接给，直接用四角画外接框 + 真角多边形。"""
    if result is None:
        return frame
    poly = result.polygon.astype(int)
    cv2.polylines(frame, [poly], True, (255, 255, 0), 2)          # 青：数据区真角
    x, y, w, h = cv2.boundingRect(poly)
    cv2.rectangle(frame, (x, y), (x + w, y + h), (80, 220, 80), 2)  # 绿：包围盒
    cx, cy = int(result.center[0]), int(result.center[1])
    cv2.drawMarker(frame, (cx, cy), (255, 255, 255), cv2.MARKER_CROSS, 18, 2)
    return frame


def compose_lane_panel(lane, res):
    """确认之后的右侧面板：任务码留作备忘，下面全是巡线定位数据。"""
    lines = [
        ("★ 任务码已确认，正在巡线定位 ★", 22, (0, 220, 255)),
        ("（不再读码，CPU 全留给巡线）", 15, (0, 190, 220)),
    ]
    if res is not None and res.task:
        lines.append((f"任务码 {res.task['raw']}", 20, (80, 255, 120)))
        lines.append((res.task["summary"], 15, (200, 200, 200)))
    lines.append(("─" * 16, 14, (90, 90, 100)))
    if lane is None:
        lines.append(("巡线模块没装上（lane_detect.py）", 18, (0, 160, 255)))
    elif not lane["found"]:
        lines.append(("没看见灰色车道", 22, (0, 160, 255)))
        lines.append(("检查：车道是不是在画面下半部分", 15, (180, 180, 180)))
    else:
        off = lane["offset_mm"]
        side = "正中" if abs(off) < 30 else ("偏右" if off < 0 else "偏左")
        lines.append((f"车道偏差 {off:+.0f} mm  → {side}", 24, (120, 255, 120)))
        lines.append((f"车道宽 {lane['lane_px']:.0f}px  中心 x={lane['center_x']:.0f}",
                      16, (150, 170, 200)))
        lines.append(("前方是十字路口" if lane["cross"] else "前方是直车道",
                      18, (255, 200, 80) if lane["cross"] else (150, 200, 255)))
    lines.append(("─" * 16, 14, (90, 90, 100)))
    lines.append(("绿色横线 = 车道  黄线 = 车道中心", 14, (140, 140, 150)))
    lines.append(("紫线 = 车头朝向（画面中心）", 14, (140, 140, 150)))
    lines.append(("偏差写入 out/lane.json 给主控", 14, (120, 120, 120)))
    lines.append(("按 r 重新开始读码  q 退出", 15, (120, 200, 255)))
    return draw_text_panel(lines)


def compose_right(right, frozen_pack, locked=False):
    """右侧列：三联对齐图 + 中文数据面板。"""
    if frozen_pack is None:
        return draw_text_panel([
            ("等待读到任务码…", 22, (200, 200, 200)),
            ("把码板举到摄像头前", 18, (150, 150, 150)),
            ("读到后会自动定帧并显示", 18, (150, 150, 150)),
            ("透视对齐图和数据", 18, (150, 150, 150)),
            ("", 10, (0, 0, 0)),
            ("按键：", 18, (120, 200, 255)),
            ("空格  定帧/继续", 16, (180, 180, 180)),
            ("s     存盘快照", 16, (180, 180, 180)),
            ("r     清空确认重新来", 16, (180, 180, 180)),
            ("c / [ ]  切换摄像头", 16, (180, 180, 180)),
            ("f     重新扫描摄像头", 16, (180, 180, 180)),
            ("q     退出", 16, (180, 180, 180)),
        ])
    res = frozen_pack["result"]
    # 三联画：定帧原图裁剪 → 对齐正视图 → 二值图
    x, y, w, h = cv2.boundingRect(res.polygon.astype(int))
    pad = max(6, int(w * 0.08))
    H, W = frozen_pack["frame"].shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(W, x + w + pad), min(H, y + h + pad)
    crop = frozen_pack["frame"][y0:y1, x0:x1]
    crop = cv2.resize(crop, (RIGHT_W // 3 - 8, RIGHT_W // 3 - 8))
    warp = cv2.cvtColor(res.warped, cv2.COLOR_GRAY2BGR)
    warp = cv2.resize(warp, (RIGHT_W // 3 - 8, RIGHT_W // 3 - 8))
    binimg = cv2.cvtColor(res.warped_bin, cv2.COLOR_GRAY2BGR)
    binimg = cv2.resize(binimg, (RIGHT_W // 3 - 8, RIGHT_W // 3 - 8))
    row = np.hstack([crop, warp, binimg])
    cell = RIGHT_W // 3 - 8
    for i, label in enumerate(["FROZEN", "ALIGNED", "BINARY"]):
        x0 = i * cell
        cv2.rectangle(row, (x0, row.shape[0] - 18), (x0 + cell - 1, row.shape[0] - 1),
                      (20, 20, 20), -1)
        cv2.putText(row, label, (x0 + 6, row.shape[0] - 5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 0), 1, cv2.LINE_AA)
    right[0:row.shape[0], 0:row.shape[1]] = row

    if res.task:
        t = res.task
        lines = [
            ("★ 已确认，停止读码 ★", 22, (0, 220, 255)),
            ("下面只做巡线 / 定位，按 r 重来", 15, (0, 190, 220)) if locked else ("", 10, (0, 0, 0)),
            (f"任务码  {t['raw']}", 26, (80, 255, 120)),
            (t["summary"], 20, (230, 230, 230)),
            (f"解码器 {res.type}  预处理『{res.level}』  {res.ms:.1f} ms", 16, (150, 170, 200)),
            (f"码边长 {res.side_px:.0f}px   每格 {res.per_module_px:.2f}px", 16, (150, 170, 200)),
            (f"估算距离 {res.distance_mm:.0f} mm（f={FOCAL_PX:.0f}px, W={CODE_W_MM:.0f}mm）",
             16, (150, 170, 200)),
            ("已写入 out/latest.json 与 read_log.csv", 14, (120, 120, 120)),
        ]
    else:
        lines = [
            (f"读到码但不是合法任务码：", 20, (0, 160, 255)),
            (res.text, 20, (230, 230, 230)),
            (f"原因：{res.task_error}", 16, (200, 120, 120)),
        ]
    panel = draw_text_panel(lines, w=RIGHT_W, h=PANEL_H - row.shape[0])
    right[row.shape[0]:PANEL_H, 0:RIGHT_W] = panel[0:PANEL_H - row.shape[0]]
    return right


def make_demo_frames(code_png: str, n: int, W=CAM_W, H=CAM_H):
    """合成『摄像头画面』：把码贴在灰底上，随机位置/大小/倾角 + 轻微噪声。

    没有实车/打印码时用它验证整条链路（窗口、画框、定帧、对齐、数据输出）。
    """
    code = cv2.imread(code_png, cv2.IMREAD_GRAYSCALE)
    if code is None:
        raise SystemExit(f"读不到 {code_png}，先跑 gen_codes.py")
    rng = np.random.default_rng(2027)
    for i in range(n):
        side = int(rng.integers(150, 260))                 # 由远到近地变化
        img = cv2.resize(code, (side, side), interpolation=cv2.INTER_AREA)
        ang = float(rng.uniform(-12, 12))                  # 轻微倾斜
        M = cv2.getRotationMatrix2D((side / 2, side / 2), ang, 1.0)
        img = cv2.warpAffine(img, M, (side, side), borderValue=255)
        page = np.full((H, W), int(rng.integers(170, 215)), dtype=np.uint8)
        x = int(rng.integers(20, W - side - 20))
        y = int(rng.integers(20, H - side - 20))
        page[y:y + side, x:x + side] = img
        noise = rng.normal(0, 4, page.shape)
        page = np.clip(page.astype(np.float32) + noise, 0, 255).astype(np.uint8)
        yield cv2.cvtColor(page, cv2.COLOR_GRAY2BGR)


def main():
    ap = argparse.ArgumentParser(description="比赛读码：实时窗口 + 定帧 + 透视对齐 + 数据输出")
    ap.add_argument("--cam", type=str, default=None,
                    help="摄像头：不写=按分工表自动选（cam1 寻路+扫码）；也可给编号 --cam 4 或路径 --cam /dev/video4")
    ap.add_argument("--camera-role", type=str, default=ROLE, choices=["scan", "vision"],
                    help="用途：scan=寻路+扫码（默认，用 cam1）；vision=识物（用 cam2 C100）")
    ap.add_argument("--list-cameras", action="store_true", help="列出可用摄像头后退出")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--budget", type=float, default=40.0, help="单帧解码时间预算 ms")
    ap.add_argument("--confirm", type=int, default=2, help="连续 N 帧一致才算数")
    ap.add_argument("--keep-reading", action="store_true",
                    help="确认后仍继续读码（默认关：确认一次就永久停止，把 CPU 留给巡线）")
    ap.add_argument("--freeze-sec", type=float, default=5.0, help="自动定帧时长（秒）")
    ap.add_argument("--frames", type=int, default=0, help="处理 N 帧后自动退出（0=不限，自测用）")
    ap.add_argument("--image", type=str, default="", help="读一张图片而不是摄像头（自测用）")
    ap.add_argument("--demo", type=int, default=-1,
                    help="不用摄像头，合成画面演示：0/1/2 选哪张任务码")
    ap.add_argument("--no-window", action="store_true", help="不弹窗（无显示器自测用）")
    ap.add_argument("--scale", type=float, default=0,
                    help="窗口显示缩放（0=按屏幕自动，1=原始大小）")
    ap.add_argument("--window-pos", type=str, default="",
                    help="窗口左上角坐标，如 \"0,0\"（一键启动脚本用它摆窗口）")
    ap.add_argument("--no-trackbar", action="store_true",
                    help="不建摄像头切换滑块（滑块会占掉窗口 20px 并让画面被二次拉伸，"
                         "小屏上一键启动默认关掉；切换摄像头用键盘 c/[ ]/数字）")
    ap.add_argument("--undistort", nargs="?", const="", default=None, metavar="参数文件",
                    help="用 camera_calib 的标定参数修正镜头畸变（不带值=用 ../camera_calib/camera_params.npz）")
    args = ap.parse_args()

    if args.list_cameras:
        cameras = enumerate_cameras(args.width, args.height)
        if not cameras:
            print("没有找到可用摄像头")
            return 2
        roles = _load_roles()
        if roles:
            print("分工表（camera_calib/cameras.json）：")
            for line in roles.describe_all(cameras):
                print(line)
            print()
        print(f"能出图的摄像头 {len(cameras)} 个（同名但编号相邻的另一个节点是元数据节点，出不了图）：")
        for position, (path, name) in enumerate(cameras.items()):
            print(f"  [{position}] {path}  {name}")
        print("用法：--cam 0 / --cam /dev/video4 都可以；窗口里按 c、[、] 轮换，数字键选第几个")
        return 0

    # ── 每一轮开赛都从"还没读到码"开始 ──
    # 把上一次运行留下的 latest.json 归档掉（不是删，留着排查用）。
    # 这样：① 屏幕上不会挂着上一轮的码；② 识物程序的兜底文件不会读到旧内容；
    #       ③ 赛后想翻上一轮读到什么，还在 out/ 里。
    stale = os.path.join(OUT_DIR, "latest.json")
    if os.path.isfile(stale):
        archived = os.path.join(OUT_DIR, f"latest_prev_{time.strftime('%H%M%S')}.json")
        try:
            os.replace(stale, archived)          # 改名而不是删除，历史还在
            print(f"[清理] 上一次的 latest.json 已归档为 {os.path.basename(archived)}")
            print("        本轮从『还没读到码』开始")
        except OSError as e:
            print(f"[清理] 旧 latest.json 归档失败（{e}），继续运行")

    reader = RaceQRReader(budget_ms=args.budget)
    undistorter = build_undistorter(args.undistort, args.camera_role, args.width, args.height)
    streak = deque(maxlen=8)
    confirmed_text = None
    read_locked = False          # True = 任务码已确认，停止读码（把 CPU 让给巡线）
    frozen_pack = None          # {"frame": 定帧那刻的画面, "result": ReadResult}
    frozen_until = 0.0
    last_result = None

    # ── 图片模式：读一张就走 ──
    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            print(f"读不到图片：{args.image}")
            return 2
        if undistorter is not None:              # 图片模式也修正，方便先拿照片验证效果
            frame = undistorter.apply(frame)
        res = reader.read(frame)
        print(reader.report())
        if res:
            print(f"内容 {res.text} | 级别 {res.level} | {res.ms:.1f}ms")
            print(res.task["summary"] if res.task else f"非法任务码：{res.task_error}")
            rec = save_read(OUT_DIR, res, frame)
            print(f"已存盘 → {os.path.join(OUT_DIR, 'latest.json')}")
            _ = rec
        return 0

    # ── 帧来源：真实摄像头 或 合成演示画面 ──
    cap = None
    demo_iter = None
    camera_list = []
    using_default = False      # True = 分工表指定的摄像头没找到，用了默认那颗（画面上要标出来）
    no_camera = False          # True = 一颗都打不开，只弹窗显示『识别不到摄像头』
    default_reason = ""
    msg_frame = None           # 没摄像头时的占位图，只生成一次
    role = args.camera_role                    # scan / vision
    if str(args.cam or "").isdigit():
        current_camera = f"/dev/video{int(args.cam)}"
    else:
        current_camera = str(args.cam or "")
    if args.demo >= 0:
        tags = ["156123516231", "234312145321", "365251436152"]
        tag = tags[args.demo % len(tags)]
        p = os.path.join(ROOT, "codes", f"taskcode_{tag}.png")
        need = args.frames or 120
        demo_iter = make_demo_frames(p, need)
        print(f"[演示模式] 合成摄像头画面，任务码 {tag}，共 {need} 帧（不用打印码也能看效果）")
    else:
        camera_list = enumerate_cameras(args.width, args.height)
        # 没写 --cam 就按分工表按名字找这颗摄像头（编号会变，名字不会）
        if not args.cam:
            roles = _load_roles()
            picked = roles.pick_camera(role, camera_list) if roles else None
            if picked:
                args.cam = picked
                current_camera = picked
                print(f"[分工] {roles.role_alias(role)} → {picked} {camera_list.get(picked, '')}")
            else:
                args.cam = "0"
                current_camera = "/dev/video0"
                want = (roles.role_config(role).get("camera") if roles else "") or "?"
                using_default = True
                default_reason = f"未找到『{want}』"
                print(f"[分工] 没找到名字含 『{want}』 的摄像头（{role}）—— 启用默认摄像头 /dev/video0")
                print("       （画面底部会标『启用默认摄像头』；插上后按 f 重扫）")
        if camera_list:
            print(f"可用摄像头 {len(camera_list)} 个（窗口里随时按 c 或 [ ] 切换，数字键直选）：")
            for position, (path, name) in enumerate(camera_list.items()):
                marker = "  <- 当前" if path == current_camera else ""
                print(f"  [{position}] {os.path.basename(path)} {name}{marker}")
        cap = open_camera(args.cam, args.width, args.height)
        if cap is None:
            print(f"打不开摄像头 {current_camera} —— 试试其它摄像头…")
            for fb in camera_list:
                cap = open_camera(fb, args.width, args.height)
                if cap is not None:
                    current_camera = fb
                    using_default = True
                    default_reason = "指定摄像头打不开"
                    print(f"[摄像头] 改用 {fb}（画面底部会标『启用默认摄像头』）")
                    break
        if cap is None:
            no_camera = True
            msg_frame = make_msg_frame("识别不到摄像头", "插上摄像头后按 f 重扫")
            print("[摄像头] 没有能打开的摄像头 —— 窗口继续显示『识别不到摄像头』，按 f 重扫")
        else:
            ok, _ = cap.read()
            print(f"摄像头 {current_camera} 出图 {ok}（{camera_list.get(current_camera, '')}）")
            if not ok:
                cap.release()
                cap = None
                no_camera = True
                msg_frame = make_msg_frame("识别不到摄像头", "摄像头断流，按 f 重扫")
                print("[摄像头] 能开但读不出帧 —— 显示『识别不到摄像头』")

    # 窗口名必须用纯 ASCII：Qt 后端对中文窗口名支持不全，接着 createTrackbar
    # 会报 NULL window handler 直接崩（实测踩到）。中文标题用 setWindowTitle 单独设。
    win_name = "RaceQR"
    win_title = "比赛读码 (q=exit space=freeze s=save)"
    # 没有 DISPLAY（纯 SSH、没插屏幕）时别让 Qt 直接 abort —— 自动降级成无窗口模式
    if not args.no_window and not os.environ.get("DISPLAY"):
        print("[提示] 没有可用的图形显示，自动切换到无窗口模式（--no-window）")
        args.no_window = True
    show_window = not args.no_window
    # 画布 1070x480，但树莓派的小屏只有 800x480 —— 超出屏幕的部分会被切掉。
    # 所以这里探测屏幕尺寸，必要时整体缩放（WINDOW_NORMAL 才允许缩放）。
    disp_scale = args.scale
    if disp_scale <= 0:
        scr = screen_size() if show_window else None
        if scr:
            disp_scale = min(1.0, scr[0] / WIN_W, scr[1] / WIN_H)
        else:
            disp_scale = 1.0
    if show_window:
                # 用 WINDOW_GUI_NORMAL：默认的 GUI_EXPANDED 会给窗口加一条工具栏 + 状态栏
        # （那一排放大镜/箭头图标 + 底部坐标），在 800x480 上白白吃掉约 55px 高。
        cv2.namedWindow(win_name, cv2.WINDOW_NORMAL | cv2.WINDOW_GUI_NORMAL)
        try:
            cv2.setWindowTitle(win_name, win_title)
            cv2.resizeWindow(win_name, max(1, int(WIN_W * disp_scale)), max(1, int(WIN_H * disp_scale)))
            if args.window_pos:                     # 形如 "0,0" / "0,240"
                wx, wy = (int(v) for v in args.window_pos.split(",")[:2])
                cv2.moveWindow(win_name, wx, wy)
        except cv2.error:
            pass
        if disp_scale < 0.999:
            print(f"[提示] 屏幕比窗口小，画面按 {disp_scale:.2f} 倍缩放显示"
                  f"（窗口 {WIN_W}x{WIN_H} → {int(WIN_W*disp_scale)}x{int(WIN_H*disp_scale)}）")

    available_indices = list(camera_list)

    def switch_camera(position):
        nonlocal cap, current_camera, using_default, no_camera, msg_frame
        if position < 0 or position >= len(available_indices):
            return
        target = available_indices[position]
        if target == current_camera and not no_camera:
            return
        new_cap = open_camera(target, args.width, args.height)
        if new_cap is None:
            print(f"[摄像头] 切换到 {target} 失败")
            return
        if cap is not None:
            cap.release()
        cap = new_cap
        current_camera = target
        no_camera = False                 # 手动切走 → 恢复画面
        msg_frame = None
        using_default = False             # 用户明确选了这颗，撤掉"默认"红幅
        print(f"[摄像头] 已切换到 {target}: {camera_list[target]}")

    # 滑块有个坑：cv2.createTrackbar 一建好，Qt 就会用位置 0 回调一次 —— 那不是用户操作，
    # 却会真的把摄像头切到 cameras[0]。实测过：一键启动时读码版把 C100 抢走，
    # 识物版就打不开了。所以建好后的 0.6 秒内的回调一律忽略。
    tb_ready_at = [float("inf")]

    def on_trackbar(position):
        if time.perf_counter() < tb_ready_at[0]:
            return
        switch_camera(position)

    trackbar_ok = False
    if show_window and available_indices and not args.no_trackbar:
        try:
            start_pos = available_indices.index(current_camera)
        except ValueError:
            start_pos = 0
        try:
            cv2.createTrackbar("Camera", win_name, start_pos, len(available_indices) - 1,
                               on_trackbar)
            cv2.setTrackbarPos("Camera", win_name, start_pos)
            tb_ready_at[0] = time.perf_counter() + 0.6
            trackbar_ok = True
        except cv2.error as e:       # 没有 trackbar 也能用：--cam 指定编号一样切换
            print(f"[提示] 摄像头切换滑块没建起来（{e}）；用 --cam N 指定编号即可")

    t_prev = time.perf_counter()
    fps_hist = deque(maxlen=30)
    ms_hist = deque(maxlen=120)
    n_done = 0
    try:
        while True:
            if no_camera:
                frame = msg_frame.copy()             # 没摄像头：窗口照常显示提示
            elif demo_iter is not None:
                try:
                    frame = next(demo_iter)
                except StopIteration:
                    print("演示画面放完了，退出")
                    break
            else:
                ok, frame = cap.read()
                if not ok:
                    print("摄像头断流，切换到占位画面（按 f 可重扫）")
                    cap.release()
                    cap = None
                    no_camera = True
                    msg_frame = make_msg_frame("识别不到摄像头", "摄像头断流，按 f 重扫")
                    frame = msg_frame.copy()
            frame = cv2.resize(frame, (CAM_W, CAM_H))
            if undistorter is not None:          # 先把镜头畸变拉直，后面所有环节都在"直"的画面上做
                frame = undistorter.apply(frame)

            t0 = time.perf_counter()
            if no_camera:
                res, ms = None, 0.0                  # 没画面就不解码
            elif read_locked:
                res = last_result                    # 保留最后一次结果用于画框
                ms = 0.0
            else:
                res = reader.read(frame)
                ms = (time.perf_counter() - t0) * 1000.0
                ms_hist.append(ms)

            now = time.perf_counter()
            fps_hist.append(1.0 / max(now - t_prev, 1e-6))
            t_prev = now
            fps = float(np.mean(fps_hist))

            # ── 连续确认：防单帧误读 ──
            if res is not None:
                streak.append(res.text)
                last_result = res
            else:
                streak.clear()
            if len(streak) >= args.confirm and len(set(streak)) == 1:
                if confirmed_text != streak[0]:
                    confirmed_text = streak[0]
                    print("=" * 56)
                    print(f"[确认] 任务码 {confirmed_text}（级别 {res.level}，{res.ms:.1f}ms）")
                    if res.task:
                        print(res.task["summary"])
                    else:
                        print(f"[警告] 不是合法任务码：{res.task_error}")
                    print("=" * 56)
                    rec = save_read(OUT_DIR, res, frame)
                    _ = rec
                    if not args.keep_reading:
                        read_locked = True           # 只认这一轮，之后不再解码
                        print("[锁定] 已确认，停止读码 —— 画面继续显示，CPU 留给巡线/定位")
                        print("        按 r 重新开始一轮确认")
                if frozen_pack is None or now >= frozen_until:
                    frozen_pack = {"frame": frame.copy(), "result": res}
                    frozen_until = now + args.freeze_sec

            # ── 定帧到期自动恢复 ──
            if frozen_pack is not None and now >= frozen_until and not read_locked:
                frozen_pack = None
                confirmed_text = None
                streak.clear()

            # ── 画 ──
            lane = None
            if read_locked:
                # 任务码已确认：这一帧不再解码，改做巡线定位（就是"只跑巡线"的意思）
                if lane_detect is not None:
                    lane = lane_detect.detect(frame)
                    display = lane["vis"]
                    if n_done % 10 == 0:               # 每 10 帧写一次，别疯狂刷盘
                        with open(os.path.join(OUT_DIR, "lane.json"), "w",
                                  encoding="utf-8") as lf:
                            json.dump({"found": lane["found"],
                                       "offset_mm": round(lane["offset_mm"], 1),
                                       "lane_px": round(lane["lane_px"], 1),
                                       "cross": lane["cross"],
                                       "task": confirmed_text}, lf, ensure_ascii=False)
                else:
                    display = frame.copy()
                cur = last_result                       # 任务码仍留在面板上备忘
            else:
                display = frozen_pack["frame"].copy() if frozen_pack else frame
                cur = frozen_pack["result"] if frozen_pack else res
                draw_boxes(display, cur)
            if using_default and not no_camera:
                display = mark_default_camera(display, default_reason)
            draw_cam_list(display, camera_list, current_camera)
            cam_info = ("cam NONE - no camera (press f to rescan)" if no_camera else
                        (f"cam {os.path.basename(current_camera)} "
                         f"{camera_list.get(current_camera, '')}".strip()
                         if camera_list else "cam demo"))
            draw_hud(display, fps, ms, (cur.level if cur else "line"),
                     len(streak), args.confirm,
                     frozen_pack is not None, args.budget, read_locked, cam_info)
            if read_locked:
                right = compose_lane_panel(lane, cur)
            else:
                right = compose_right(np.zeros((PANEL_H, RIGHT_W, 3), dtype=np.uint8),
                                      frozen_pack, locked=False)
            canvas = np.zeros((WIN_H, WIN_W, 3), dtype=np.uint8)
            canvas[0:CAM_H, 0:CAM_W] = display
            canvas[0:PANEL_H, CAM_W:WIN_W] = right
            if show_window:
                if disp_scale < 0.999:
                    shown = cv2.resize(canvas, None, fx=disp_scale, fy=disp_scale,
                                       interpolation=cv2.INTER_AREA)
                else:
                    shown = canvas
                cv2.imshow(win_name, shown)

            n_done += 1
            if args.frames and n_done >= args.frames:
                break

            if show_window:
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                if key == ord("c") and available_indices:
                    try:
                        position = available_indices.index(current_camera)
                    except ValueError:
                        position = -1
                    position = (position + 1) % len(available_indices)
                    switch_camera(position)
                    cv2.setTrackbarPos("Camera", win_name, position)
                elif key in (ord("["), ord("]")) and available_indices:
                    try:
                        position = available_indices.index(current_camera)
                    except ValueError:
                        position = 0
                    delta = 1 if key == ord("]") else -1
                    position = (position + delta) % len(available_indices)
                    switch_camera(position)
                    cv2.setTrackbarPos("Camera", win_name, position)
                elif ord("0") <= key <= ord("9") and available_indices:
                    digit = key - ord("0")
                    if digit < len(available_indices):
                        switch_camera(digit)
                        cv2.setTrackbarPos("Camera", win_name, digit)
                    else:
                        print(f"[摄像头] 序号 {digit} 超出范围（0~{len(available_indices)-1}）")
                elif key == ord("f"):
                    # 重新扫描：USB 摄像头常常是"先插再开机"或中途才插上，
                    # 启动时那份清单就过期了。扫完顺手把滑块量程也调一下。
                    fresh = enumerate_cameras(args.width, args.height)
                    if no_camera and fresh:
                        # 之前一颗都没有：扫到了就立刻恢复，回到正常读码
                        for fb in fresh:
                            recovered = open_camera(fb, args.width, args.height)
                            if recovered is not None:
                                cap = recovered
                                current_camera = fb
                                no_camera = False
                                msg_frame = None
                                using_default = True
                                default_reason = "重扫后启用"
                                print(f"[摄像头] 重扫成功，恢复画面：{fb}")
                                break
                    if fresh:
                        camera_list.clear()
                        camera_list.update(fresh)
                        available_indices = list(camera_list)
                        print("[摄像头] 重新扫描：")
                        for position, (path, name) in enumerate(camera_list.items()):
                            print(f"  [{position}] {os.path.basename(path)} {name}")
                        try:
                            cv2.setTrackbarMax("Camera", win_name, len(available_indices) - 1)
                            cv2.setTrackbarPos("Camera", win_name,
                                               available_indices.index(current_camera)
                                               if current_camera in available_indices else 0)
                        except cv2.error:
                            pass
                    else:
                        print("[摄像头] 没扫到能用的摄像头")
                elif key == ord(" "):
                    if read_locked:
                        print("[提示] 已锁定，按 r 才会重新开始读码")
                    elif frozen_pack is not None:
                        frozen_pack = None
                        confirmed_text = None
                        streak.clear()
                    elif last_result is not None:
                        frozen_pack = {"frame": frame.copy(), "result": last_result}
                        frozen_until = now + args.freeze_sec
                elif key == ord("s"):
                    tgt = frozen_pack["result"] if frozen_pack else res
                    if tgt is not None:
                        rec = save_read(OUT_DIR, tgt, frame)
                        print(f"[存盘] {rec['text']} → out/")
                    else:
                        print("[存盘] 当前没有识别结果，不存")
                elif key == ord("r"):
                    read_locked = False
                    confirmed_text = None
                    streak.clear()
                    frozen_pack = None
                    frozen_until = 0.0
                    print("[重置] 重新开始读码（连续 2 帧一致才锁定）")
    finally:
        if cap is not None:
            cap.release()
        if show_window:
            cv2.destroyAllWindows()
        print(reader.report())
        if ms_hist:
            arr = np.array(ms_hist)
            print(f"单帧解码耗时：平均 {arr.mean():.1f}ms  中位 {np.median(arr):.1f}ms  "
                  f"最坏 {arr.max():.1f}ms（预算 {args.budget:.0f}ms）")


if __name__ == "__main__":
    sys.exit(main())
