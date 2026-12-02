#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
畸变修正（Undistortion）：用 calibrate.py 算出来的相机参数，把图片/视频/摄像头画面
里的弯曲拉直。

核心就三步（和教程一致）：
  1. newcameramtx, roi = cv2.getOptimalNewCameraMatrix(mtx, dist, (w,h), alpha, (w,h))
     - alpha=0（默认，推荐）：只保留"真实拍到"的像素，画面四周干净，
       代价是视野会内缩一点点（约 0.1% 的边）
     - alpha=1：强行保留全部像素，输出还是原始视野，但四周是从画面外
       "拉"进来的拉伸像素，会出一圈糊掉的条纹伪影
  2. 推荐 cv2.initUndistortRectifyMap + cv2.remap（一次建映射表，视频/摄像头更快）
     教程第一种更简单的写法是 cv2.undistort（每帧都重算，慢一些）
  3. 想裁掉黑边：x, y, w, h = roi; dst = dst[y:y+h, x:x+w]

输出结构（原图 / 修正图 / 对比图三套文件夹，文件名完全对应）：

  images/        原图（拍摄脚本存这里）
  undistorted/   修正后的图，文件名和原图一模一样
  compare/       左右对比图（左=原图，右=修正图），文件名也一模一样

这样按名字就能对照：images/xxx.jpg ↔ undistorted/xxx.jpg ↔ compare/xxx.jpg

用法：
  python3 undistort.py --image images/xxx.jpg --show          # 单张，弹窗对比
  python3 undistort.py --dir images                            # 整个目录批处理
  python3 undistort.py --video a.mp4 --out b.mp4               # 视频
  python3 undistort.py --camera                                 # 实时预览（q 退出, s 截图）

常用参数：
  --params camera_params.npz   标定结果（默认这个）
  --alpha 1.0                 保留像素程度 0~1，默认 1
  --crop                      按 roi 裁掉黑边
  --method remap|undistort    默认 remap（快）；undistort 是教程里的简单写法
  --out DIR                   修正图输出目录，默认 undistorted/
  --cmp-out DIR               对比图输出目录，默认 compare/
  --no-compare                不生成对比图（省时间）
"""
import argparse
import glob
import os
import sys
import time

import numpy as np
import cv2


def parse_args():
    p = argparse.ArgumentParser(description="相机畸变修正")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--image", help="单张图片路径")
    src.add_argument("--dir", help="图片目录，批量处理")
    src.add_argument("--video", help="视频文件")
    src.add_argument("--camera", nargs="?", const="0", default=None,
                     help="实时预览，可跟设备编号或路径，默认 0")
    p.add_argument("--params", default="camera_params.npz", help="标定参数文件")
    p.add_argument("--alpha", type=float, default=0.0,
                   help="0~1，默认 0（边缘干净）；1=保留全部视野但四周有拉伸伪影")
    p.add_argument("--crop", action="store_true", help="按 roi 裁剪掉黑边")
    p.add_argument("--method", choices=["remap", "undistort"], default="remap",
                   help="修正算法，默认 remap")
    p.add_argument("--out", default=None,
                   help="修正图输出（目录模式=目录，单图模式=文件路径）")
    p.add_argument("--cmp-out", default="compare",
                   help="左右对比图输出目录，默认 compare/")
    p.add_argument("--no-compare", action="store_true", help="不生成对比图")
    p.add_argument("--show", action="store_true", help="弹窗显示原图/结果对比")
    return p.parse_args()


class Undistorter:
    """把标定参数变成一个可复用的"修正器"。"""

    def __init__(self, params_path, alpha=0.0, method="remap", crop=False):
        d = np.load(params_path, allow_pickle=True)
        self.mtx = d["mtx"].astype(np.float64)
        self.dist = d["dist"].astype(np.float64)
        self.cal_size = tuple(int(x) for x in d["image_size"])   # (w, h)
        self.pattern = tuple(int(x) for x in d["pattern"]) if "pattern" in d else None
        self.alpha = alpha
        self.method = method
        self.crop = crop
        self._maps = {}          # (w, h) -> (map1, map2, roi)，换分辨率时缓存
        self.size = None
        print(f"[INFO] 参数: {params_path}  标定分辨率 {self.cal_size[0]}x{self.cal_size[1]}"
              f"  alpha={alpha}  method={method}  crop={crop}")

    def _prepare(self, w, h):
        """根据输入尺寸准备映射表。输入和标定分辨率不同时就按比例缩放内参。"""
        if (w, h) in self._maps:
            return self._maps[(w, h)]

        cw, ch = self.cal_size
        mtx = self.mtx.copy()
        if (w, h) != (cw, ch):
            # 重要：换了分辨率要按比例缩放焦距和主点，否则修正会错位
            sx, sy = w / cw, h / ch
            mtx[0, 0] *= sx
            mtx[1, 1] *= sy
            mtx[0, 2] *= sx
            mtx[1, 2] *= sy

        newcameramtx, roi = cv2.getOptimalNewCameraMatrix(
            mtx, self.dist, (w, h), self.alpha, (w, h))
        if self.method == "remap":
            map1, map2 = cv2.initUndistortRectifyMap(
                mtx, self.dist, None, newcameramtx, (w, h), cv2.CV_32FC1)
            item = (map1, map2, roi, mtx, newcameramtx)
        else:
            item = (None, None, roi, mtx, newcameramtx)
        self._maps[(w, h)] = item
        return item

    def apply(self, frame):
        h, w = frame.shape[:2]
        map1, map2, roi, mtx, newcameramtx = self._prepare(w, h)

        if self.method == "remap":
            dst = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
        else:
            dst = cv2.undistort(frame, mtx, self.dist, None, newcameramtx)

        if self.crop:
            x, y, cw2, ch2 = roi
            if cw2 > 0 and ch2 > 0:
                dst = dst[y:y + ch2, x:x + cw2]
        return dst

    def output_size(self, frame):
        """裁剪后输出尺寸（视频写入要用）。"""
        h, w = frame.shape[:2]
        if self.crop:
            _, _, roi, _, _ = self._prepare(w, h)
            x, y, cw, ch = roi
            if cw > 0 and ch > 0:
                return (cw, ch)
        return (w, h)


def _label(img, text, color=(80, 255, 80)):
    """在图片左上角写英文标签（OpenCV 不支持中文）。"""
    cv2.putText(img, text, (12, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 5)
    cv2.putText(img, text, (12, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.1, color, 2)
    return img


def make_comparison(img, dst):
    """拼左右对比图：左原图、右修正图，高度对齐。"""
    h = max(img.shape[0], dst.shape[0])

    def scale_h(m, H):
        if m.shape[0] == H:
            return m.copy()
        s = H / m.shape[0]
        return cv2.resize(m, (int(round(m.shape[1] * s)), H))

    a = _label(scale_h(img, h), "ORIGINAL")
    b = _label(scale_h(dst, h), "UNDISTORTED")
    return np.hstack([a, b])


def process_image(ud, src_path, out_path, cmp_path=None, show=False):
    img = cv2.imread(src_path)
    if img is None:
        print(f"[WARN] 读不了 {src_path}")
        return False
    dst = ud.apply(img)
    if out_path:
        cv2.imwrite(out_path, dst)
    if cmp_path:
        cv2.imwrite(cmp_path, make_comparison(img, dst))
    print(f"[OK] {src_path} -> {out_path}"
          + (f"  (对比图 {cmp_path})" if cmp_path else ""))
    if show:
        vis = make_comparison(img, dst)
        h = vis.shape[0]
        cv2.imshow("ORIGINAL | UNDISTORTED (press any key)",
                   cv2.resize(vis, (vis.shape[1] // 2, h // 2)))
        cv2.waitKey(0)
        cv2.destroyAllWindows()
    return True


def process_video(ud, src, out_path):
    cap = cv2.VideoCapture(src)
    if not cap.isOpened():
        print(f"[ERROR] 打不开视频 {src}")
        return False
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    ok, frame = cap.read()
    if not ok:
        print("[ERROR] 视频第一帧读不出来")
        return False
    size = ud.output_size(frame)
    writer = cv2.VideoWriter(out_path, cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
    n = 0
    while ok:
        writer.write(ud.apply(frame))
        n += 1
        if n % 50 == 0:
            print(f"  已处理 {n} 帧")
        ok, frame = cap.read()
    cap.release()
    writer.release()
    print(f"[OK] 视频 {src} -> {out_path}（{n} 帧，{size[0]}x{size[1]}）")
    return True


def process_camera(ud, device):
    cap = cv2.VideoCapture(int(device) if str(device).isdigit() else device)
    if not cap.isOpened():
        print(f"[ERROR] 打不开摄像头 {device}（用 --camera 编号 或 --camera /dev/videoX）")
        return False
    print("[INFO] 实时预览中：q 退出，s 保存快照，c 切换裁剪")
    crop = ud.crop
    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            print("[WARN] 读帧失败")
            time.sleep(0.05)
            continue
        dst = ud.apply(frame)
        # 左边原图 右边修正图（裁剪时只显示修正图，避免尺寸不一致）
        if not crop:
            left = frame
            vis = np.hstack([left, dst])
        else:
            vis = dst
        vis = cv2.resize(vis, None, fx=0.5, fy=0.5)
        cv2.imshow("undistort: q quit | s save | c crop", vis)
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break
        if key == ord("s"):
            fname = time.strftime("snapshot_%Y%m%d_%H%M%S.jpg")
            cv2.imwrite(fname, dst)
            print(f"[OK] 已保存 {fname}")
        if key == ord("c"):
            crop = not crop
            ud.crop = crop
            print(f"[INFO] 裁剪 = {crop}")
    cap.release()
    cv2.destroyAllWindows()
    return True


def main():
    args = parse_args()
    if not (args.image or args.dir or args.video or args.camera is not None):
        print(__doc__)
        sys.exit(1)
    if not os.path.exists(args.params):
        print(f"[ERROR] 找不到标定参数 {args.params}，先跑 python3 calibrate.py")
        sys.exit(1)

    ud = Undistorter(args.params, alpha=args.alpha, method=args.method, crop=args.crop)

    if args.image:
        name = os.path.basename(args.image)
        out_dir = args.out or "undistorted"
        if args.out and os.path.splitext(args.out)[1]:     # --out 给的是文件
            out = args.out
        else:                                              # --out 给的是目录
            os.makedirs(out_dir, exist_ok=True)
            out = os.path.join(out_dir, name)
        cmp_path = None
        if not args.no_compare:
            os.makedirs(args.cmp_out, exist_ok=True)
            cmp_path = os.path.join(args.cmp_out, name)
        process_image(ud, args.image, out, cmp_path, show=args.show)
        return

    if args.dir:
        out_dir = args.out or "undistorted"
        os.makedirs(out_dir, exist_ok=True)
        cmp_dir = None
        if not args.no_compare:
            cmp_dir = args.cmp_out
            os.makedirs(cmp_dir, exist_ok=True)
        files = []
        for ext in ("*.jpg", "*.jpeg", "*.png", "*.bmp"):
            files += sorted(glob.glob(os.path.join(args.dir, ext)))
        if not files:
            print(f"[ERROR] {args.dir} 里没有图片")
            sys.exit(1)
        ok_n = 0
        for f in files:
            name = os.path.basename(f)          # 文件名保持不变，只换文件夹
            out = os.path.join(out_dir, name)
            cmp_path = os.path.join(cmp_dir, name) if cmp_dir else None
            if process_image(ud, f, out, cmp_path):
                ok_n += 1
        print(f"[OK] 共处理 {ok_n}/{len(files)} 张")
        print(f"     修正图: {out_dir}/")
        if cmp_dir:
            print(f"     对比图: {cmp_dir}/")
        return

    if args.video:
        out = args.out or (os.path.splitext(args.video)[0] + "_undistort.mp4")
        process_video(ud, args.video, out)
        return

    if args.camera is not None:
        process_camera(ud, args.camera)


if __name__ == "__main__":
    main()
