#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自动拍摄棋盘格照片 —— 用于相机标定 / 畸变校正。

流程：
  1. 自动列出本机可用的摄像头（/dev/video0、/dev/video1 ...）
  2. 让你在终端里选一个（也可以直接在预览窗口里按 C 切换）
  3. 打开预览窗口，先看画面，确认是想要的那个摄像头
  4. 按空格/回车开始：等 3 秒 -> 每 2 秒拍一张 -> 共 30 张，存进 images/

预览窗口按键：
    SPACE / Enter   开始拍摄
    C               切换到下一个摄像头
    Q / Esc         退出

用法：
    python3 auto_capture.py                     # 默认：3s 准备，每 2s 一张，共 30 张
    python3 auto_capture.py --camera 2          # 直接指定第 2 号摄像头（跳过选择）
    python3 auto_capture.py --device /dev/video2
    python3 auto_capture.py --count 20 --interval 1.5
    python3 auto_capture.py --test              # 自检模式：合成画面，不需要摄像头
"""

import argparse
import glob
import os
import sys
import time

import cv2
import numpy as np

WINDOW = "Auto Capture (SPACE start, C switch, Q quit)"


def parse_args():
    here = os.path.dirname(os.path.abspath(__file__))
    p = argparse.ArgumentParser(description="定时自动拍摄棋盘格照片")
    p.add_argument("--camera", type=int, default=None,
                   help="摄像头序号（/dev/video 后面的数字），不填则交互选择")
    p.add_argument("--device", type=str, default=None,
                   help="直接指定设备路径，如 /dev/video1（优先于 --camera）")
    p.add_argument("--count", type=int, default=40, help="拍摄张数，默认 40")
    p.add_argument("--interval", type=float, default=2.0, help="两张之间间隔秒数，默认 2.0")
    p.add_argument("--delay", type=float, default=3.0, help="开始前等待秒数，默认 3.0")
    p.add_argument("--out", type=str, default=os.path.join(here, "images"),
                   help="照片保存目录，默认脚本旁边的 images/")
    p.add_argument("--width", type=int, default=1280, help="请求的采集宽度，默认 1280")
    p.add_argument("--height", type=int, default=720, help="请求的采集高度，默认 720")
    p.add_argument("--test", action="store_true",
                   help="自检模式：不打开摄像头，用合成画面跑一遍流程")
    return p.parse_args()


# ---------------------------------------------------------------- 摄像头

def device_name(idx):
    """从 sysfs 读摄像头名字，例如 'ASUS FHD webcam'。"""
    try:
        with open(f"/sys/class/video4linux/video{idx}/name", "r") as f:
            return f.read().strip()
    except OSError:
        return ""


def list_cameras():
    """列出 /dev/video* 里能真正出画面的设备。"""
    cams = []
    for path in glob.glob("/dev/video*"):
        try:
            idx = int(os.path.basename(path).replace("video", ""))
        except ValueError:
            continue
        cams.append({"index": idx, "path": path, "name": device_name(idx)})
    cams.sort(key=lambda c: c["index"])

    working = []
    for cam in cams:
        cap = cv2.VideoCapture(cam["path"])
        ok = cap.isOpened()
        got_frame = False
        if ok:
            for _ in range(5):
                ret, frame = cap.read()
                if ret and frame is not None:
                    got_frame = True
                    break
        cap.release()
        if got_frame:
            working.append(cam)
    return working


class FakeCamera:
    """自检模式用的假摄像头：画一个移动的棋盘格。"""

    def __init__(self, name="SYNTH"):
        self.name = name
        self.n = 0

    def isOpened(self):
        return True

    def read(self):
        self.n += 1
        img = np.full((720, 1280, 3), 35, dtype=np.uint8)
        sq = 60
        for y in range(0, 720, sq):
            for x in range(0, 1280, sq):
                if ((x // sq) + (y // sq)) % 2 == 0:
                    cv2.rectangle(img, (x, y), (x + sq, y + sq), (200, 200, 200), -1)
        img = np.roll(img, self.n * 3, axis=1)
        cv2.putText(img, f"TEST FRAME ({self.name}) {self.n}", (40, 100),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 255), 4)
        return True, img

    def release(self):
        pass

    def get(self, prop):
        if prop == cv2.CAP_PROP_FRAME_WIDTH:
            return 1280
        if prop == cv2.CAP_PROP_FRAME_HEIGHT:
            return 720
        return 0


def open_camera(cam, args):
    if cam["path"] == "test":
        return FakeCamera(cam["name"])
    cap = cv2.VideoCapture(cam["path"])
    if not cap.isOpened():
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    for _ in range(10):          # 预热：等自动曝光稳定
        cap.read()
    return cap


def choose_camera(cams, args):
    """优先用命令行指定的；否则交互式让用户挑。"""
    if args.device:
        for cam in cams:
            if cam["path"] == args.device:
                return cam
        print(f"[ERROR] {args.device} 不在可用列表里，可用设备：")
        print_camera_list(cams)
        sys.exit(1)
    if args.camera is not None:
        for cam in cams:
            if cam["index"] == args.camera:
                return cam
        print(f"[ERROR] 摄像头 {args.camera} 不可用，可用设备：")
        print_camera_list(cams)
        sys.exit(1)
    if len(cams) == 1:
        print(f"[INFO] 只检测到一个摄像头，直接使用：{cams[0]['path']}")
        return cams[0]

    print_camera_list(cams)
    while True:
        try:
            ans = input(f"选择摄像头编号 [默认 0，即 {cams[0]['path']}]: ").strip()
        except EOFError:
            return cams[0]
        if ans == "":
            return cams[0]
        try:
            pick = int(ans)
        except ValueError:
            print("  请输入数字编号")
            continue
        for cam in cams:
            if cam["index"] == pick:
                return cam
        print("  没有这个编号，重新输入")


def print_camera_list(cams):
    print("检测到以下可用摄像头：")
    for i, cam in enumerate(cams):
        print(f"  [{i}] {cam['path']:<16s} {cam['name']}")


# ---------------------------------------------------------------- 画面

def draw_overlay(frame, lines, color=(0, 255, 0)):
    """在画面上写英文状态文字（OpenCV 不支持中文）。"""
    for i, text in enumerate(lines):
        pos = (30, 45 + i * 42)
        cv2.putText(frame, text, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 5)
        cv2.putText(frame, text, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2)


def preview_loop(cap, cams, cam_idx, args):
    """开窗口实时预览，让用户看画面、切摄像头、按空格开始。"""
    last_ok = time.monotonic()
    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            if time.monotonic() - last_ok > args._read_timeout:
                print("[ERROR] 摄像头好像断开了（超过 %.0fs 读不到画面），"
                      "检查 USB 线或换个接口。" % args._read_timeout)
                return None, None
            time.sleep(0.05)
            continue
        last_ok = time.monotonic()
        cam = cams[cam_idx]
        lines = [
            f"CAM {cam_idx + 1}/{len(cams)}: {cam['path']}",
            cam["name"][:48] or "(no name)",
            "SPACE = start  |  C = switch  |  Q = quit",
        ]
        draw_overlay(frame, lines)
        fh, fw = frame.shape[:2]
        cv2.imshow(WINDOW, cv2.resize(frame, (fw // 2, fh // 2)))
        key = cv2.waitKey(30) & 0xFF

        if key in (32, 13, 10):          # 空格 / 回车
            return cap, cam
        if key in (ord("q"), 27):
            return None, None
        if key in (ord("c"), ord("C")):
            for step in range(1, len(cams)):
                j = (cam_idx + step) % len(cams)
                new_cap = open_camera(cams[j], args)
                if new_cap is not None:
                    cap.release()
                    cap = new_cap
                    cam_idx = j
                    print(f"[INFO] 已切换到 {cams[j]['path']} ({cams[j]['name']})")
                    break
            else:
                print("[WARN] 没有其他可用摄像头")


def capture_loop(cap, args):
    """等 delay 秒，然后每隔 interval 秒拍一张，共 count 张。"""
    print(f"[INFO] {args.count} 张，间隔 {args.interval}s，开始前等待 {args.delay}s，"
          f"保存到 {args.out}")
    t0 = time.monotonic()
    shot_at = [t0 + args.delay + i * args.interval for i in range(args.count)]

    saved = []
    last_ok = time.monotonic()
    while len(saved) < args.count:
        ok, frame = cap.read()
        if not ok or frame is None:
            if time.monotonic() - last_ok > args._read_timeout:
                print("[ERROR] 摄像头好像断开了（超过 %.0fs 读不到画面），"
                      "检查 USB 线或换个接口。" % args._read_timeout)
                break
            time.sleep(0.05)
            continue
        last_ok = time.monotonic()

        now = time.monotonic()
        idx = len(saved)

        if now >= shot_at[idx]:
            name = time.strftime("%Y%m%d_%H%M%S") + f"_{idx + 1:02d}.jpg"
            path = os.path.join(args.out, name)
            if cv2.imwrite(path, frame, [cv2.IMWRITE_JPEG_QUALITY, 95]):
                saved.append(path)
                print(f"[SHOT {len(saved):02d}/{args.count}] {path}")
                print("\a", end="", flush=True)     # 终端响一声
                # 卡顿迟拍时保证下一张至少间隔 interval 秒，避免连拍
                if idx + 1 < args.count:
                    shot_at[idx + 1] = max(shot_at[idx + 1],
                                           time.monotonic() + args.interval)
            else:
                print(f"[ERROR] 写入失败: {path}")
        else:
            draw_overlay(frame, [f"Shot {idx + 1}/{args.count}",
                                 f"Next shot in {shot_at[idx] - now:.1f}s"])

        if args._window:
            fh, fw = frame.shape[:2]
            cv2.imshow(WINDOW, cv2.resize(frame, (fw // 2, fh // 2)))
            key = cv2.waitKey(1) & 0xFF
            if key in (27, ord("q")):
                print("[INFO] 用户中止")
                break
        else:
            time.sleep(0.005)
    return saved


# ---------------------------------------------------------------- 主流程

def has_display():
    """真正能连上的图形环境（只看 DISPLAY 变量不够，沙箱里常是空壳）。"""
    disp = os.environ.get("DISPLAY", "")
    if disp.startswith(":"):
        num = disp.split(".")[0][1:]
        if num.isdigit() and os.path.exists(f"/tmp/.X11-unix/X{num}"):
            return True
        return False
    return bool(disp) or bool(os.environ.get("WAYLAND_DISPLAY"))


def main():
    args = parse_args()
    args._window = has_display()
    args._read_timeout = 10.0      # 连续读不到画面多少秒就判定摄像头断开
    os.makedirs(args.out, exist_ok=True)

    if args.test:
        cams = [{"index": 0, "path": "test", "name": "SYNTH CAM A"},
                {"index": 1, "path": "test", "name": "SYNTH CAM B"}]
        args._test = True
    else:
        cams = list_cameras()

    if not cams:
        print("[ERROR] 没有找到可用的摄像头。")
        print("        1) 检查摄像头是否插好；")
        print("        2) 运行 v4l2-ctl --list-devices 看设备号；")
        print("        3) 确认没有被别的程序占用（Chrome/会议软件等）。")
        sys.exit(1)

    cam = choose_camera(cams, args)
    cap = open_camera(cam, args)
    if cap is None:
        print(f"[ERROR] 打开 {cam['path']} 失败，可能被占用。")
        sys.exit(1)
    cam_idx = cams.index(cam)

    if not args._window:
        print("[WARN] 没有图形界面，跳过预览直接拍摄")
        cap, cam = cap, cam
    else:
        try:
            cv2.namedWindow(WINDOW, cv2.WINDOW_NORMAL)
            cv2.resizeWindow(WINDOW, 960, 540)
        except cv2.error:
            print("[WARN] 无法创建预览窗口，改为无界面模式")
            args._window = False

    if args._window:
        print("[INFO] 预览窗口中：SPACE 开始拍摄，C 切换摄像头，Q 退出")
        cap, cam = preview_loop(cap, cams, cam_idx, args)
        if cap is None:
            print("[INFO] 已退出")
            cap.release() if hasattr(cap, "release") else None
            cv2.destroyAllWindows()
            return

    saved = capture_loop(cap, args)
    cap.release()
    if args._window:
        cv2.destroyAllWindows()
    print(f"\n[OK] 共保存 {len(saved)} 张到 {args.out}")


if __name__ == "__main__":
    main()
