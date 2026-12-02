#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
相机标定（对应 OpenCV 官方教程 Camera Calibration 的完整流程）

做三件事：
  1. 在棋盘格照片里找角点（findChessboardCorners + cornerSubPix 亚像素细化）
  2. 用 3D 世界坐标 ↔ 2D 图像坐标 估出相机内参矩阵、畸变系数、每张的旋转/平移
  3. 打印重投影误差（越小越准），保存参数文件 camera_params.npz

用法：
  python3 calibrate.py                          # 读 images/，11x7 内角点
  python3 calibrate.py --pattern 11x7           # 显式指定
  python3 calibrate.py --show                   # 把检出的角点画出来看（会逐张弹窗）
  python3 calibrate.py --images my_pics --out my_cam.npz
"""
import argparse
import glob
import os
import sys

import numpy as np
import cv2


def parse_pattern(s):
    """把 "11x7" 解析成 (宽=列数, 高=行数)，都是内角点数量。"""
    try:
        w, h = s.lower().replace(" ", "").split("x")
        w, h = int(w), int(h)
        if w < 2 or h < 2:
            raise ValueError
        return w, h
    except ValueError:
        raise argparse.ArgumentTypeError("格式应为 列x行，例如 11x7（内角点个数）")


def parse_args():
    p = argparse.ArgumentParser(description="棋盘格相机标定")
    p.add_argument("--images", default="images", help="照片目录，默认 images/")
    p.add_argument("--pattern", type=parse_pattern, default=(11, 7),
                   help="棋盘内角点 列x行，默认 11x7（对应 12x8 个格子）")
    p.add_argument("--out", default="camera_params.npz", help="输出参数文件")
    p.add_argument("--square", type=float, default=None,
                   help="单个棋盘格边长（mm 等），不填则用 1.0 个单位；"
                        "只影响平移向量的单位，不影响内参")
    p.add_argument("--show", action="store_true", help="检测时弹窗显示角点")
    p.add_argument("--max-error", type=float, default=None,
                   help="丢弃重投影误差超过该值(像素)的图片后重算，例如 1.0")
    return p.parse_args()


def find_images(folder):
    imgs = []
    for ext in ("*.jpg", "*.jpeg", "*.png", "*.bmp"):
        imgs += glob.glob(os.path.join(folder, ext))
    return sorted(imgs)


def main():
    args = parse_args()
    pw, ph = args.pattern
    imgs = find_images(args.images)
    if not imgs:
        print(f"[ERROR] {args.images} 里没有图片")
        sys.exit(1)
    print(f"[INFO] 找到 {len(imgs)} 张图片，棋盘内角点 {pw}x{ph}")

    # ---- 终止条件（和教程一致：30 次迭代或精度 0.001）----
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

    square = 1.0 if args.square is None else args.square

    # ---- 3D 世界坐标：棋盘放在 Z=0 平面上，点顺序 (0,0,0),(1,0,0),... ----
    objp = np.zeros((ph * pw, 3), np.float32)
    objp[:, :2] = np.mgrid[0:pw, 0:ph].T.reshape(-1, 2) * square

    objpoints = []   # 3D 点（世界坐标）
    imgpoints = []   # 2D 点（像素坐标）
    used = []        # 用到的图片名
    failed = []      # 没检出的图片名

    flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE

    for f in imgs:
        name = os.path.basename(f)
        img = cv2.imread(f)
        if img is None:
            print(f"[WARN] 读不了 {name}，跳过")
            failed.append(name)
            continue
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        ok, corners = cv2.findChessboardCorners(gray, (pw, ph), flags=flags)
        if not ok:
            print(f"[MISS] {name} 没找到棋盘格")
            failed.append(name)
            continue

        # 亚像素细化，精度更高
        corners = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
        # OpenCV 4.x 返回 (N,1,2)、5.x 返回 (N,2)，统一成 (N,2) float32
        corners = np.asarray(corners, np.float32).reshape(-1, 2)
        objpoints.append(objp)
        imgpoints.append(corners)
        used.append(name)
        print(f"[ OK ] {name} 检出 {len(corners)} 个角点")

        if args.show:
            vis = img.copy()
            cv2.drawChessboardCorners(vis, (pw, ph), corners, ok)
            cv2.imshow("corners", vis)
            cv2.waitKey(300)
            cv2.destroyAllWindows()

    n = len(objpoints)
    print(f"\n[INFO] 共 {n}/{len(imgs)} 张可用于标定")
    if n < 4:
        print("[ERROR] 能用的图太少（至少 4 张，推荐 10~20 张），请重拍")
        sys.exit(1)
    if n < 10:
        print(f"[WARN] 只有 {n} 张，教程建议至少 10 张，先跑着，结果可能偏")

    gray = cv2.cvtColor(cv2.imread(imgs[0]), cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]

    # ---- 核心：标定 ----
    rms, mtx, dist, rvecs, tvecs = cv2.calibrateCamera(
        objpoints, imgpoints, (w, h), None, None)

    # ---- 重投影误差：把 3D 点再投影回图像，和检出的角点比谁近 ----
    errors = []
    for i in range(n):
        proj, _ = cv2.projectPoints(objpoints[i], rvecs[i], tvecs[i], mtx, dist)
        proj = np.asarray(proj, np.float32).reshape(-1, 2)
        ip = np.asarray(imgpoints[i], np.float32).reshape(-1, 2)
        # 每个角点的欧氏距离，取平均（教程里那个写法会除以 N 而偏小，
        # 这里用标准做法：先算每个点的距离再平均）
        e = np.mean(np.linalg.norm(ip - proj, axis=1))
        errors.append(e)
    errors = np.array(errors)
    mean_err = errors.mean()

    worst = np.argsort(errors)[::-1][:3]

    print("\n================= 标定结果 =================")
    print(f"用图数量 : {n}")
    print(f"整体 RMS : {rms:.4f} 像素")
    print(f"平均重投影误差: {mean_err:.4f} 像素  (越小越好：<0.3 很好，<0.5 优秀，<1 可用)")
    print("\n内参矩阵 camera matrix (3x3, fx/fy 焦距, cx/cy 光心):")
    print(mtx)
    print("\n畸变系数 distCoeffs (k1, k2, p1, p2, k3):")
    print(dist.ravel())
    print("\n误差最大的 3 张（可考虑删掉重拍）:")
    for i in worst:
        print(f"  {used[i]}  {errors[i]:.4f} px")

    np.savez(args.out,
             mtx=mtx, dist=dist,
             rvecs=np.array(rvecs, dtype=object),
             tvecs=np.array(tvecs, dtype=object),
             image_size=np.array([w, h]),
             pattern=np.array([pw, ph]),
             rms=float(rms),
             mean_error=float(mean_err))
    print(f"\n[OK] 参数已保存到 {args.out}")

    # 再存一份人类可读的，方便看
    txt = args.out.rsplit(".", 1)[0] + ".txt"
    with open(txt, "w", encoding="utf-8") as fh:
        fh.write("camera matrix:\n")
        fh.write(np.array2string(mtx, precision=6) + "\n\n")
        fh.write("distortion: k1=%g k2=%g p1=%g p2=%g k3=%g\n"
                 % tuple(dist.ravel()))
        fh.write("image_size=%dx%d  pattern=%dx%d  rms=%.4fpx  mean_error=%.4fpx  n=%d\n"
                 % (w, h, pw, ph, rms, mean_err, n))
    print(f"[OK] 可读版本: {txt}")

    if args.max_error is not None:
        keep = errors <= args.max_error
        if keep.sum() < n:
            print(f"\n[INFO] --max-error {args.max_error}: 丢弃 {n - int(keep.sum())} 张后重算...")
            obj2 = [o for o, k in zip(objpoints, keep) if k]
            img2 = [i for i, k in zip(imgpoints, keep) if k]
            rms2, mtx2, dist2, rv2, tv2 = cv2.calibrateCamera(
                obj2, img2, (w, h), None, None)
            errs2 = []
            for i in range(len(obj2)):
                proj, _ = cv2.projectPoints(obj2[i], rv2[i], tv2[i], mtx2, dist2)
                proj = np.asarray(proj, np.float32).reshape(-1, 2)
                ip = np.asarray(img2[i], np.float32).reshape(-1, 2)
                errs2.append(np.mean(np.linalg.norm(ip - proj, axis=1)))
            m2 = float(np.mean(errs2))
            print(f"[OK] 新结果: RMS={rms2:.4f}px  mean_error={m2:.4f}px  用图 {len(obj2)} 张")
            print("内参矩阵:")
            print(mtx2)
            np.savez(args.out, mtx=mtx2, dist=dist2,
                     rvecs=np.array(rv2, dtype=object),
                     tvecs=np.array(tv2, dtype=object),
                     image_size=np.array([w, h]),
                     pattern=np.array([pw, ph]),
                     rms=float(rms2), mean_error=m2)
            print(f"[OK] 已用筛选后的结果覆盖 {args.out}")

    if failed:
        print(f"\n[MISS] 这 {len(failed)} 张没检出（可删掉或重拍）:")
        for x in failed:
            print("  ", x)

    print("\n下一步：python3 undistort.py --image <图片> --show   看修正效果")


if __name__ == "__main__":
    main()
