"""实时标注主程序：摄像头画面 + 物料框 + 颜色 + 抓取顺序。

画面分两半：
  左边 640×480 —— 摄像头原图，每个物料画旋转框 + 颜色 + 序号徽标
  右边 430×480 —— 任务单（读码程序读到的任务码），和这一帧数到的物料清单

按键：q / ESC 退出，空格 定帧/解除，s 存一张带标注的快照，r 重新确认
没有摄像头也能玩：--demo 会用 make_samples 合成"转盘在转"的画面。

用法：
  python run_camera.py --demo                  # 合成画面演示（推荐第一次跑这个）
  python run_camera.py --cam 0                 # 真摄像头
  python run_camera.py --cam 0 --task ../比赛读码/out/latest.json
  python run_camera.py --image samples/scene_04.png --task-code "156+123+516+231"
"""

import argparse
import fcntl
import glob
import json
import os
import socket
import struct
import sys
import time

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
from PIL import Image, ImageDraw

import block_detect as bd
import make_samples as ms
import viz

ROOT = os.path.dirname(os.path.abspath(__file__))

# 读码程序把任务码推送到本机这个 UDP 端口（见 比赛读码/reader.py 的 publish_task）
TASK_UDP_DEFAULT = "127.0.0.1:5005"
# 没开 UDP 时的兜底文件：读码程序确认任务码时也会写一份
TASK_FILE_DEFAULT = os.path.join(os.path.dirname(ROOT), "比赛读码", "out", "latest.json")


class TaskReceiver:
    """实时接收读码程序发来的任务码。

    两条路同时开着，谁先到用谁：
      1. UDP 127.0.0.1:5005 —— 读到就立刻推过来（毫秒级）
      2. 轮询 latest.json 的修改时间 —— 防"识物启动晚了，错过了那条 UDP"
    都收不到也不影响运行，就是继续显示"等待任务码"。
    """

    def __init__(self, udp=TASK_UDP_DEFAULT, path=TASK_FILE_DEFAULT, log=print):
        self.log = log
        self.sock = None
        self.port = 0
        if udp:
            try:
                host, port = udp.rsplit(":", 1)
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                # 故意不设 SO_REUSEADDR：实测在 Linux 上两个 UDP socket 都开它时，
                # 双方 bind 都会"成功"，但只有后绑定的那个收得到包 —— 先启动的那个
                # 会静默收不到任何任务码（最难查的那种 bug）。不开的话第二个会直接
                # 报 EADDRINUSE，于是它老老实实退回 latest.json 兜底，两个都能用。
                self.sock.bind((host if host not in ("", "*") else "0.0.0.0", int(port)))
                self.sock.setblocking(False)          # 不能卡住主循环
                self.port = int(port)
            except OSError as e:
                self.log(f"[任务码] UDP {udp} 监听失败（{e}），只能用文件兜底")
                self.sock = None
        self.path = path
        self.mtime = self._mtime()
        self.last_raw = None
        self.last_source = ""
        self.last_time = 0.0

    def _mtime(self):
        try:
            return os.path.getmtime(self.path)
        except OSError:
            return 0.0

    def _from_file(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return (json.load(f) or {}).get("text")
        except (OSError, ValueError):
            return None

    def poll(self):
        """返回一个新的任务码字符串；没有新东西就返回 None（每次调用都很便宜）。"""
        raw = None
        # ① UDP
        if self.sock is not None:
            try:
                while True:                            # 一次把积压的都读掉，只留最后一条
                    data = self.sock.recv(65535)
                    try:
                        raw = (json.loads(data.decode("utf-8")) or {}).get("text") or raw
                        self.last_source = f"UDP {self.port}"
                    except ValueError:
                        pass
            except BlockingIOError:
                pass
            except OSError:
                pass
        # ② 文件（mtime 变了才读，别每帧都开文件）
        mtime = self._mtime()
        if mtime != self.mtime:
            self.mtime = mtime
            file_raw = self._from_file()
            if file_raw and not raw:
                raw = file_raw
                self.last_source = "latest.json"
        if raw and raw != self.last_raw:
            self.last_raw = raw
            self.last_time = time.time()
            return raw
        return None

    def read_file_once(self):
        """启动时先看一眼文件：读码可能在我们起来之前就已经读到码了。"""
        raw = self._from_file()
        if raw:
            self.last_raw = raw
            self.last_source = "latest.json"
            self.last_time = time.time()
        return raw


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
ROLE = "vision"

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



def build_undistorter(spec, role=ROLE, width=None, height=None):
    """spec=None -> 关闭；spec="" -> 用分工表里这颗摄像头、当前分辨率对应的参数；路径 -> 用指定文件。"""
    if spec is None:
        return None
    width = width or VIDEO_W          # VIDEO_W 在本文件后面才定义，所以不能写在默认参数里
    height = height or VIDEO_H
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

VIDEO_W, VIDEO_H = 640, 480
PANEL_W = 430
# 窗口名用纯 ASCII（Qt 后端对中文窗口名支持不全），中文标题在下面单独设
WIN_W, WIN_H = VIDEO_W + PANEL_W, VIDEO_H
WIN = "BlockDetect"
WIN_TITLE = "比赛识物  (q=quit  space=freeze  s=snapshot  r=reset)"

# 面板里用的字体颜色（RGB）
C_TITLE = (245, 245, 250)
C_DIM = (150, 150, 165)
C_GOOD = (120, 220, 140)
C_WARN = (250, 200, 90)
C_TASK = (110, 230, 250)


class DemoSource:
    """合成一个"转盘在转"的视频：每帧把物料绕中心多转一点。"""

    def __init__(self, colors, n_frames=60, colorcast=None):
        self.frames = []
        for i in range(n_frames):
            orbit = 360.0 * i / n_frames          # 一圈正好转完，循环时无缝
            frame, infos = ms.make_scene(list(colors), orbit_deg=orbit,
                                         seed=7 + i, colorcast=colorcast)
            self.frames.append((frame, infos))
        self.i = 0
        self.truth = [info["color"] for info in self.frames[0][1]]

    def read(self):
        """取下一帧（和 cv2.VideoCapture.read() 一样的接口：返回 (ok, frame)）。"""
        frame, _ = self.frames[self.i % len(self.frames)]
        self.i += 1
        return True, frame.copy()

    def release(self):
        pass


def make_msg_frame(text, sub=""):
    """没有摄像头时的占位画面：深色底 + 居中中文提示（窗口照常显示）。"""
    img = np.full((VIDEO_H, VIDEO_W, 3), (32, 32, 38), np.uint8)
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    dr = ImageDraw.Draw(pil)
    f = viz.font(30)
    box = dr.textbbox((0, 0), text, font=f)
    dr.text(((VIDEO_W - (box[2] - box[0])) // 2, VIDEO_H // 2 - 30), text,
            font=f, fill=(255, 120, 120))
    if sub:
        f2 = viz.font(17)
        b2 = dr.textbbox((0, 0), sub, font=f2)
        dr.text(((VIDEO_W - (b2[2] - b2[0])) // 2, VIDEO_H // 2 + 16), sub,
                font=f2, fill=(160, 160, 170))
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def mark_default_camera(frame, reason=""):
    """画面底部拉一条红幅：当前用的是默认摄像头，不是分工表指定的那颗。"""
    h, w = frame.shape[:2]
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, h - 36), (w, h), (0, 0, 190), -1)
    cv2.addWeighted(overlay, 0.72, frame, 0.28, 0, frame)
    pil = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    dr = ImageDraw.Draw(pil)
    txt = "启用默认摄像头（未找到指定摄像头）" + (f" · {reason}" if reason else "")
    dr.text((12, h - 31), txt, font=viz.font(17), fill=(255, 255, 255))
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


class CameraSource:
    """普通摄像头（本机 0 和 3 是 640×480，1 和 2 是 360×360）。"""

    def __init__(self, index=0, width=VIDEO_W, height=VIDEO_H):
        # 允许传 "/dev/video0" 也可以传数字编号（数字 → /dev/videoN，但要注意
        # OpenCV 的编号和 /dev/videoN 并不总是一一对应，能写路径就写路径）
        if isinstance(index, str):
            src = index if not index.isdigit() else f"/dev/video{int(index)}"
        else:
            src = int(index)
        # 显式用 V4L2：不指定时 OpenCV 会挑 GStreamer，
        # 而 GStreamer 会按摄像头默认分辨率（1280x720）出图并忽略下面的 set()
        # 打开本身也要重试：另一颗摄像头刚被释放、或本程序刚枚举过一遍时，
        # UVC 驱动会有几百毫秒"忙"，一次 isOpened() 失败就抛异常会让一键启动偶发少一个窗口。
        self.cap = None
        for _ in range(4):
            cap = cv2.VideoCapture(src, cv2.CAP_V4L2)
            if not cap.isOpened():
                cap.release()
                cap = cv2.VideoCapture(src)      # 兜底：某些平台没有 V4L2
            if cap.isOpened():
                self.cap = cap
                break
            cap.release()
            time.sleep(0.2)
        if self.cap is None:
            raise RuntimeError(f"打不开摄像头 {src}（是不是被另一个程序占着？两颗摄像头别用同一颗）")
        # 先要 MJPG：两颗 USB 摄像头同时开时，未压缩的 YUYV 会把 USB2 带宽撑爆
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.cap.set(cv2.CAP_PROP_FPS, 30)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)   # 只留最新一帧，避免画面延迟越攒越多
        # UVC 摄像头刚打开时头几帧常失败（另一颗摄像头刚释放时更明显）——
        # 只读一次就判死会让"一键启动"偶发少一个窗口，这里重试。
        for _ in range(6):
            okprobe, _ = self.cap.read()
            if okprobe:
                return
            time.sleep(0.1)

    def read(self):
        return self.cap.read()

    def release(self):
        self.cap.release()


# ────────────────────────── 画图 ──────────────────────────
def draw_video(frame, blocks, plate_info, fps, ms_used):
    """在画面那一半上画框、颜色、序号，左上角写状态条。"""
    vis = frame.copy()
    center, radius = plate_info.get("plate") or (0, 0), plate_info.get("radius", 0)
    if radius:
        cv2.circle(vis, center, radius, (90, 90, 90), 1, cv2.LINE_AA)
        cv2.drawMarker(vis, center, (255, 200, 0), cv2.MARKER_CROSS, 14, 1)

    texts = []
    pc = np.array(center, np.float32)
    for b in blocks:
        color = viz.LABEL_BGR.get(b.color, (255, 255, 255))
        # 旋转框比轴对齐框贴合物料（物料在转盘上是斜着摆的）
        rect = b.rect if b.rect else ((b.center[0], b.center[1]), (b.size_px, b.size_px), b.angle)
        box = cv2.boxPoints(rect).astype(np.int32)
        cv2.polylines(vis, [box], True, color, 2, cv2.LINE_AA)

        # 标注往"转盘外侧"放：物料是绕中心散开的，往外让开就不会互相压字
        d = np.array(b.center, np.float32) - pc
        d = d / (np.linalg.norm(d) + 1e-6)
        out_pt = np.array(b.center, np.float32) + d * (b.size_px / 2.0 + 16.0)
        # 序号徽标：任务码里第几个抓；没在任务里就显示颜色编号
        tag = b.order if b.order else bd.COLOR_CODE.get(b.color, 0)
        viz.badge(vis, out_pt, tag, color, radius=14)
        # 颜色名写在徽标外侧
        anchor = "lm" if d[0] >= 0 else "rm"
        texts.append((b.color, (float(out_pt[0] + (20 if d[0] >= 0 else -20)), float(out_pt[1])),
                      22, tuple(int(v) for v in color[::-1]), anchor))

    # 状态条：ASCII 用 cv2 写（快），中文统一走一次 PIL
    cv2.rectangle(vis, (0, 0), (VIDEO_W, 30), (18, 18, 24), -1)
    cv2.putText(vis, f"FPS {fps:5.1f}   detect {ms_used:5.1f} ms   blocks {len(blocks)}",
                (8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (210, 230, 210), 1, cv2.LINE_AA)
    viz.put_texts(vis, texts)
    return vis


def draw_panel(task, blocks, fps, ms_used, plate_r, note=None):
    """右侧面板：任务单 + 这一帧的物料清单。"""
    lines = [("比赛识物 · 物料识别", 22, C_TITLE)]
    if task:
        lines.append((f"任务码 {task['raw']}", 26, C_TASK))
        lines.append(("第一批 " + " → ".join(task["batch1"]), 18, C_GOOD))
        lines.append(("第二批 " + " → ".join(task["batch2"]), 18, C_GOOD))
    else:
        lines.append(("还没读到任务码", 18, C_WARN))
        lines.append(("读码程序读到后自动更新", 16, C_DIM))
        lines.append(("（这一轮不看上一次留下的）", 14, C_DIM))

    lines.append(("─" * 16, 14, C_DIM))
    lines.append((f"画面物料 {len(blocks)} 个", 20, C_TITLE))
    if blocks:
        for b in blocks:
            order = f"第{b.order}个" if b.order else "未在任务中"
            batch = f"批{b.batch}" if b.batch else ""
            lines.append((f"{b.color}({bd.COLOR_CODE.get(b.color, 0)}) "
                          f"{bd.MATERIAL.get(b.color, '?')} {batch}{order}", 17, C_TITLE))
            lines.append((f"   中心({int(b.center[0])},{int(b.center[1])}) "
                          f"边长{b.size_px:.0f}px 置信{b.conf:.2f}", 14, C_DIM))
    else:
        lines.append(("把物料放到转盘上…", 17, C_DIM))

    if note:
        lines.append((note, 16, C_WARN))
    lines.append(("─" * 16, 14, C_DIM))
    lines.append((f"帧率 {fps:.1f}  识别 {ms_used:.1f} ms  转盘 R={plate_r}", 14, C_DIM))
    lines.append(("空格定帧  s存图  r重来  q退出", 14, C_DIM))
    return viz.text_panel(lines, PANEL_W, VIDEO_H)


def screen_size():
    """探测显示器分辨率（Wayland 下通过 Xwayland 的 xrandr 问）；探测不到返回 None。"""
    import re
    import subprocess
    for cmd in (["xrandr", "--current"], ["xdpyinfo"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
        except Exception:
            continue
        for line in (out or "").splitlines():
            line = line.strip()
            if "*" in line or "dimensions:" in line:
                m = re.search(r"(\d{3,4})x(\d{3,4})", line)
                if m:
                    return int(m.group(1)), int(m.group(2))
    return None


def compose(left, right):
    """把画面和面板拼成一张窗口图。"""
    return np.hstack([left, right])


# ────────────────────────── 主循环 ──────────────────────────
VIDIOC_QUERYCAP = 0x80685600
_CAP_VIDEO_CAPTURE = 0x00000001
_CAP_META = 0x00100000 | 0x00200000


def _cam_name_and_caps(path):
    """问内核这个节点叫什么、能干什么；打不开就 (None, 0)。"""
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    except OSError:
        return None, 0
    try:
        buf = bytearray(104)
        fcntl.ioctl(fd, VIDIOC_QUERYCAP, buf)
        blob = bytes(buf)
        card = blob[16:48].split(b"\0")[0].decode(errors="replace")
        # v4l2_capability 结构：card[16:48] / bus_info[48:80] / version[80:84]
        #                        capabilities[84:88] / **device_caps[88:92]**
        # 必须读 device_caps —— capabilities 是整个设备的能力，元数据节点
        # (/dev/video1、video3) 也会报 VIDEO_CAPTURE，光看它会把它们当摄像头。
        caps = struct.unpack("<I", blob[88:92])[0]
        if caps == 0:            # 老驱动不填 device_caps，退回设备级 capabilities
            caps = struct.unpack("<I", blob[84:88])[0]
        return card, caps
    except OSError:
        return None, 0
    finally:
        os.close(fd)


def _short_name(card):
    """把 "驱动名: 设备名" 压成短名字（两段不同才用第二段）。"""
    parts = [x.strip() for x in str(card).split(":", 1)]
    if len(parts) == 2 and parts[1] and parts[1][:10] != parts[0][:10]:
        return parts[1]
    return parts[0]


def list_cameras(width=None, height=None):
    """返回 {设备路径: "设备名 @宽x高"}，只包含真能出图的节点。"""
    width = width or VIDEO_W
    height = height or VIDEO_H
    out = {}
    for path in sorted(glob.glob("/dev/video*"), key=lambda x: int(x[10:] or 0)):
        if not os.path.basename(path)[5:].isdigit():
            continue
        card, caps = _cam_name_and_caps(path)
        if card is None or not (caps & _CAP_VIDEO_CAPTURE):
            continue                     # 元数据节点没有 VIDEO_CAPTURE，直接跳过
        cap = cv2.VideoCapture(path, cv2.CAP_V4L2)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            cap.release()
            # 打不开多半是"另一个程序正在用"。设备照样要列出来，否则按名字分工
            # （cameras.json）会找不到它，报错会误导成"没有这个摄像头"。
            out[path] = f"{_short_name(card)} @占用中"
            continue
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        cap.release()
        out[path] = f"{_short_name(card)} @{w}x{h}"
    return out


def build_source(args):
    """按命令行决定画面从哪来。"""
    if args.image:
        img = cv2.imread(args.image)
        if img is None:
            raise SystemExit(f"读不到图片：{args.image}")
        return [img], f"图片 {os.path.basename(args.image)}", False, ""
    if args.demo:
        colors = args.demo_colors
        src = DemoSource(colors, colorcast=(1.06, 1.0, 0.92) if args.colorcast else None)
        return src, f"合成画面 {len(src.frames)} 帧（物料 { '/'.join(src.truth) }）", False, ""
    cam = args.cam
    using_default = False
    default_reason = ""
    if not cam:                                   # 没写 --cam：按分工表按名字找
        roles = _load_roles()
        picked = roles.pick_camera(args.camera_role, list_cameras()) if roles else None
        if picked:
            print(f"[分工] {roles.role_alias(args.camera_role)} → {picked}")
            cam = picked
        else:
            want = (roles.role_config(args.camera_role).get("camera") if roles else "") or "?"
            cam = "0"
            using_default = True
            default_reason = f"未找到『{want}』"
            print(f"[分工] 没找到名字含 『{want}』 的摄像头 —— 启用默认摄像头 /dev/video0")
            print("       （画面底部会标『启用默认摄像头』）")
    return CameraSource(cam or "0", args.width, args.height), f"摄像头 {cam or 0}", using_default, default_reason


def main():
    ap = argparse.ArgumentParser(description="比赛识物：实时标注物料颜色与抓取顺序")
    ap.add_argument("--cam", type=str, default=None,
                    help="摄像头：不写=按分工表自动选（cam2 C100 识物）；也可给编号或路径")
    ap.add_argument("--camera-role", type=str, default=ROLE, choices=["scan", "vision"],
                    help="用途：vision=识物（默认，用 cam2 C100）；scan=寻路+扫码（用 cam1）")
    ap.add_argument("--width", type=int, default=VIDEO_W)
    ap.add_argument("--height", type=int, default=VIDEO_H)
    ap.add_argument("--demo", action="store_true", help="用合成画面演示（不需要摄像头）")
    ap.add_argument("--demo-colors", type=str, default="红,黄,浅蓝",
                    help="演示画面的三种物料颜色")
    ap.add_argument("--colorcast", action="store_true", help="演示画面加灯光偏黄")
    ap.add_argument("--image", type=str, help="只处理一张图片")
    ap.add_argument("--task", type=str, help="任务码 JSON（读码程序的 latest.json）")
    ap.add_argument("--task-live", action="store_true",
                    help="实时接收读码程序发来的任务码（UDP 5005 + latest.json 双路）；"
                         "一键启动脚本默认打开，读到码这边自动就变")
    ap.add_argument("--task-resume", action="store_true",
                    help="启动时把上一次留下的 latest.json 当成有效任务码（默认关："
                         "每轮开赛都从『还没读到码』开始，避免屏幕挂着上一轮的码）")
    ap.add_argument("--task-udp", type=str, default=TASK_UDP_DEFAULT,
                    help=f"监听哪个 UDP 地址（默认 {TASK_UDP_DEFAULT}；给空串关闭）")
    ap.add_argument("--task-file", type=str, default=TASK_FILE_DEFAULT,
                    help="兜底用的 latest.json 路径")
    ap.add_argument("--task-code", type=str, help="直接给任务码，如 156+123+516+231")
    ap.add_argument("--json", type=str, help="把这一帧的识别结果写成 JSON")
    ap.add_argument("--frames", type=int, default=0, help="跑够多少帧就退出（0=一直跑）")
    ap.add_argument("--no-window", action="store_true", help="不弹窗（远程/无人值守）")
    ap.add_argument("--scale", type=float, default=0,
                    help="窗口显示缩放（0=按屏幕自动；一键启动脚本会显式给 0.4~0.5）")
    ap.add_argument("--window-pos", type=str, default="",
                    help="窗口左上角坐标，如 \"0,240\"（一键启动脚本用它把窗口摆到屏幕不同位置）")
    ap.add_argument("--snapshot", type=str, help="退出前把最后一帧存成图片")
    ap.add_argument("--undistort", nargs="?", const="", default=None, metavar="参数文件",
                    help="用 camera_calib 的标定参数修正镜头畸变（不带值=用 ../camera_calib/camera_params.npz）")
    args = ap.parse_args()
    args.demo_colors = [c.strip() for c in args.demo_colors.split(",") if c.strip()]

    # ── 任务码：优先级 task-code > task 文件 > 没有 ──
    task, task_err = None, None
    if args.task_code:
        try:
            task = bd.parse_taskcode(args.task_code)
        except ValueError as e:
            task_err = str(e)
    elif args.task:
        try:
            task = bd.load_task(args.task)
        except (OSError, ValueError, KeyError) as e:
            task_err = f"任务码读不出来：{e}"

    # ── 实时接收读码程序发来的任务码（--task-live）──
    # 启动时先补读一次 latest.json：读码程序可能在我们起来之前就已经读到码了。
    receiver = None
    if args.task_live:
        receiver = TaskReceiver(args.task_udp, args.task_file)
        # 默认**不**把上一次运行留下的 latest.json 当成有效任务码：
        # 每轮开赛都应该是"还没读到码"，否则屏幕上会挂着上一轮比赛的任务单，
        # 一眼看不出这是新的还是旧的（比赛里这是要出事的）。
        # 需要续用旧码时显式加 --task-resume。
        raw0 = receiver.read_file_once() if args.task_resume else None
        if raw0 and task is None:
            try:
                task = bd.parse_taskcode(raw0)          # 补读到的也当正式任务码
                task_err = None
                print(f"[任务码] 启动时补读到：{raw0}")
            except ValueError as e:
                task_err = str(e)
        where = args.task_udp if receiver.sock is not None else "未监听"
        print(f"[任务码] 实时接收已开：UDP {where} + {os.path.basename(args.task_file)} 兜底")
        print("        读码程序一确认任务码，这边自动更新，不用重启")

    detector = bd.BlockDetector()
    undistorter = build_undistorter(args.undistort, args.camera_role, args.width, args.height)
    try:
        source, src_name, using_default, default_reason = build_source(args)
    except RuntimeError as e:
        # 指定的那颗打不开：按名字试其它能用的，都不行就显示占位画面
        print(f"[摄像头] {e} —— 试试其它摄像头…")
        source = None
        using_default, default_reason = True, "指定摄像头打不开"
        for fb in list_cameras():
            try:
                source = CameraSource(fb, args.width, args.height)
                src_name = f"摄像头 {fb}（兜底）"
                print(f"[摄像头] 改用 {fb}（画面底部会标『启用默认摄像头』）")
                break
            except RuntimeError:
                continue
        if source is None:
            src_name = "没有可用摄像头"
            print("[摄像头] 没有能打开的摄像头 —— 窗口继续显示『识别不到摄像头』")
    is_list = isinstance(source, list)
    no_camera = source is None
    msg_frame = make_msg_frame("识别不到摄像头", "插上摄像头后按 r 重扫") if no_camera else None
    print(f"[画面来源] {src_name}")
    print(f"[任务码] {task['raw'] if task else (task_err or '未提供')}")

    # 没有 DISPLAY（纯 SSH、没插屏幕）时别让 Qt 直接 abort —— 自动降级成无窗口模式
    if not args.no_window and not os.environ.get("DISPLAY"):
        print("[提示] 没有可用的图形显示，自动切换到无窗口模式（--no-window）")
        args.no_window = True
    # 画布 1070x480，而树莓派屏幕只有 800x480 —— 不缩放会被切掉。
    # 一键启动脚本会显式传 --scale 和 --window-pos，把多个窗口拼满一块屏。
    disp_scale = args.scale
    if disp_scale <= 0:
        scr = screen_size() if not args.no_window else None
        disp_scale = min(1.0, scr[0] / WIN_W, scr[1] / WIN_H) if scr else 1.0
    if not args.no_window:
                # 用 WINDOW_GUI_NORMAL：默认的 GUI_EXPANDED 会给窗口加一条工具栏 + 状态栏
        # （那一排放大镜/箭头图标 + 底部坐标），在 800x480 上白白吃掉约 55px 高。
        cv2.namedWindow(WIN, cv2.WINDOW_NORMAL | cv2.WINDOW_GUI_NORMAL)     # AUTOSIZE 不允许缩，必须 NORMAL
        try:
            cv2.setWindowTitle(WIN, WIN_TITLE)
            cv2.resizeWindow(WIN, max(1, int(WIN_W * disp_scale)), max(1, int(WIN_H * disp_scale)))
            if args.window_pos:                     # 形如 "0,0" / "10,240"
                wx, wy = (int(v) for v in args.window_pos.split(",")[:2])
                cv2.moveWindow(WIN, wx, wy)
        except cv2.error:
            pass
        if disp_scale < 0.999:
            print(f"[提示] 画面按 {disp_scale:.2f} 倍显示（窗口 {WIN_W}x{WIN_H} → "
                  f"{int(WIN_W*disp_scale)}x{int(WIN_H*disp_scale)}）")

    frozen, frame_i, snap_i = False, 0, 0
    warned_resize = [False]              # 分辨率不匹配只提示一次，别每帧刷屏
    fps, ms_used, last_t = 0.0, 0.0, time.perf_counter()
    last_vis, last_blocks, last_task = None, [], task
    try:
        while True:
            if no_camera:
                frame = msg_frame.copy()           # 没摄像头：窗口照常显示提示
            elif is_list:                          # --image：只跑一遍
                if frame_i >= len(source):
                    break
                frame = source[frame_i]
            else:
                ok, frame = source.read()
                if not ok:
                    print("[警告] 这一帧没读到，跳过（按 r 重扫）")
                    continue

            # 兜底到 IR 摄像头时它只给 360x360；画布右侧面板是 430x480，
            # 不缩放直接 np.hstack 会 ValueError（size 360 vs 480）。统一缩放。
            skip_undistort = False
            if frame is not None and (frame.shape[1] != VIDEO_W or frame.shape[0] != VIDEO_H):
                if not warned_resize[0]:
                    print(f"[画面] 摄像头给出 {frame.shape[1]}x{frame.shape[0]}，"
                          f"统一缩放到 {VIDEO_W}x{VIDEO_H}（标定参数不匹配，暂不修正畸变）")
                    warned_resize[0] = True
                frame = cv2.resize(frame, (VIDEO_W, VIDEO_H))
                skip_undistort = True

            if receiver is not None:             # 每帧看一眼有没有新任务码（很便宜）
                raw = receiver.poll()
                if raw:
                    try:
                        task = bd.parse_taskcode(raw)
                        task_err = None
                        when = time.strftime("%H:%M:%S", time.localtime(receiver.last_time))
                        print(f"[任务码] 实时收到 {raw}  ← {receiver.last_source} {when}")
                    except ValueError as e:          # 读串了/校验不过：保留旧任务码
                        task_err = str(e)
                        print(f"[任务码] 收到但解析不过：{raw} —— {e}")

            if undistorter is not None and not skip_undistort:   # 先把镜头畸变拉直，转盘才是正圆
                frame = undistorter.apply(frame)

            t0 = time.perf_counter()
            if no_camera:
                blocks, info, ms_used = [], {}, 0.0
            else:
                blocks, info = detector.detect(frame)
                blocks = bd.annotate_order(blocks, task)
                ms_used = (time.perf_counter() - t0) * 1000
            now = time.perf_counter()
            fps = 0.9 * fps + 0.1 / max(now - last_t, 1e-6)      # 指数平滑，数字不跳
            last_t = now

            left = draw_video(frame, blocks, info, fps, ms_used)
            if no_camera:
                cv2.putText(left, "NO CAMERA - press r to rescan", (8, 52),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (80, 120, 255), 1, cv2.LINE_AA)
            elif using_default:
                left = mark_default_camera(left, default_reason)
            if frozen and last_vis is not None:
                vis = last_vis                            # 定帧：画面不再刷新
            else:
                note = None
                if frozen:
                    note = "已定帧（空格解除）"
                elif receiver is not None and receiver.last_raw:
                    when = time.strftime("%H:%M:%S", time.localtime(receiver.last_time))
                    note = f"任务码来源：{receiver.last_source} {when}"   # 一眼看出是不是实时来的
                panel = draw_panel(task, blocks, fps, ms_used, info.get("radius", 0),
                                   note=note)
                vis = compose(left, panel)
                last_vis, last_blocks, last_task = vis, blocks, task

            if not args.no_window:
                # 必须在喂给 imshow 之前自己用 INTER_AREA 缩小：
                # 直接 imshow 全尺寸再让 Qt 缩到窗口大小，是"先丢采样再插值"，字会糊。
                if disp_scale < 0.999:
                    vis = cv2.resize(vis, None, fx=disp_scale, fy=disp_scale,
                                     interpolation=cv2.INTER_AREA)
                cv2.imshow(WIN, vis)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                if key == ord(" "):
                    frozen = not frozen
                    print("[定帧]" if frozen else "[解除定帧]")
                elif key == ord("s"):
                    os.makedirs(OUT_DIR, exist_ok=True)
                    path = os.path.join(OUT_DIR, f"label_{time.strftime('%H%M%S')}_{snap_i}.png")
                    cv2.imwrite(path, vis)
                    snap_i += 1
                    print(f"[存图] {path}")
                elif key == ord("r"):
                    frozen = False
                    if no_camera:
                        for fb in list_cameras():
                            try:
                                source = CameraSource(fb, args.width, args.height)
                                no_camera = False
                                using_default = True
                                default_reason = "重扫后启用"
                                src_name = f"摄像头 {fb}（重扫）"
                                print(f"[摄像头] 重扫成功，恢复画面：{fb}")
                                break
                            except RuntimeError:
                                continue
                        if no_camera:
                            print("[摄像头] 重扫没找到能用的摄像头，继续显示提示")
                    else:
                        print("[重来] 已解除定帧")

            frame_i += 1
            if args.frames and frame_i >= args.frames:
                break
    except KeyboardInterrupt:
        print("\n[中断] 收到 Ctrl+C")
    finally:
        if not is_list and source is not None:
            source.release()
        if not args.no_window:
            cv2.destroyAllWindows()

    # ── 收尾：落盘 + 打印这一轮的成果 ──
    print(f"\n[统计] 处理 {frame_i} 帧，最后一帧识别到 {len(last_blocks)} 个物料，"
          f"耗时 {ms_used:.1f} ms")
    if last_blocks:
        for b in last_blocks:
            print(f"  {b.color:3s} 编号{bd.COLOR_CODE.get(b.color, 0)} "
                  f"{bd.MATERIAL.get(b.color, '?')} 中心({int(b.center[0])},{int(b.center[1])}) "
                  f"边长{b.size_px:.0f}px 置信{b.conf:.2f} "
                  f"{'第' + str(b.order) + '个抓' if b.order else '（不在任务里）'}")
    if last_task:
        print(f"[任务单] {last_task['raw']}  第一批 {'-'.join(last_task['batch1'])}  "
              f"第二批 {'-'.join(last_task['batch2'])}")
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)) or ".", exist_ok=True)
        data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "task": last_task,
                "count": len(last_blocks),
                "blocks": [b.as_dict() for b in last_blocks]}
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"[JSON] {args.json}")
    if args.snapshot and last_vis is not None:
        cv2.imwrite(args.snapshot, last_vis)
        print(f"[快照] {args.snapshot}")


if __name__ == "__main__":
    main()
