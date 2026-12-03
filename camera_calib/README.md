# 相机标定 · 拍摄 + 校准 + 畸变修正

> **比赛要用？直接看 [`比赛使用指南.md`](比赛使用指南.md)** —— 那份讲「赛前怎么标定、比赛时加什么参数、实测能救回多少」。
> 本文讲的是「怎么拍、怎么标、怎么修正」的完整用法。

一套完整流程（对应 OpenCV 教程 Camera Calibration）：

```
auto_capture.py  拍摄：自动拍棋盘格照片      → images/
calibrate.py     标定：找角点、算内参和畸变   → camera_params.npz
undistort.py     修正：把图片/视频/摄像头画面拉直
```

```
camera_calib/
├── auto_capture.py     # 自动拍摄脚本
├── calibrate.py        # 标定（内参 + 畸变系数 + 重投影误差）
├── undistort.py        # 畸变修正（单图/批处理/视频/实时摄像头）
├── camera_params.npz   # 标定结果（calibrate.py 生成）
├── camera_params.txt   # 标定结果的可读版本
├── camera_params_640x480.npz  # cam1（HD Camera）@640x480，RMS 0.307px
├── camera_params_c100_640x480.npz   # cam2（C100）@640x480，RMS 0.340px
├── camera_params_c100_1920x1080.npz # cam2 的 1080p 版（备用）
├── cameras.json        # 两颗摄像头的分工（scan=寻路+扫码 / vision=识物）
├── roles.py            # 按名字选摄像头、按分辨率挑参数的函数
├── images/             # 原图（拍摄脚本存这里）
├── undistorted/        # 修正后的图，文件名和 images/ 一模一样
├── compare/            # 左右对比图（左原图右修正），文件名也一模一样
└── README.md
```

三套文件夹的文件名完全对应，看名字就能横向比较：

```
images/20261202_194930_01.jpg     原图
undistorted/20261202_194930_01.jpg  修正图
compare/20261202_194930_01.jpg      左原图 | 右修正 的对比图
```

## 1. 拍照片

```bash
cd ~/Desktop/OpenCV/camera_calib
python3 auto_capture.py
```

终端菜单选摄像头 → 预览窗按 **空格** → 等 3 秒，之后每 2 秒拍一张、共 30 张，存到 `images/`。
预览窗按键：`SPACE` 开始、`C` 切摄像头、`Q`/`Esc` 退出。

参数：`--camera 2` 直接指定、`--count 20` 改张数、`--interval 1.5` 改间隔、`--test` 自检。

## 2. 标定

```bash
python3 calibrate.py
```

读 `images/` 里所有图，默认棋盘**内角点 11 列 x 7 行**（即 12x8 个格子），输出：

```
================= 标定结果 =================
用图数量 : 24
整体 RMS : 0.5365 像素
平均重投影误差: 0.55 像素  (越小越好：<0.3 很好，<0.5 优秀，<1 可用)

内参矩阵 camera matrix (3x3, fx/fy 焦距, cx/cy 光心):
[[654.44   0.   640.96]
 [  0.   649.43 360.35]
 [  0.     0.     1.  ]]

畸变系数 distCoeffs (k1, k2, p1, p2, k3):
[-0.1672 0.0383 0.0030 0.0005 -0.0200]
```

- 结果存 `camera_params.npz`（给 `undistort.py` 用）和 `camera_params.txt`（给人看）
- **重投影误差**是判断标定好不好的核心指标：把算出的参数再投影回原图，和检出的角点比距离，越小越准
- 如果有些图没检出（提示 `[MISS]`），删掉或重拍即可；能被用上的图 ≥10 张就够
- 想剔除个别误差大的图再算：`python3 calibrate.py --max-error 0.8`

常用参数：

```bash
python3 calibrate.py --pattern 9x6      # 换别的棋盘（内角点 列x行）
python3 calibrate.py --images my_pics   # 换图片目录
python3 calibrate.py --show             # 逐张弹窗看检出的角点
python3 calibrate.py --square 25        # 已知格子边长 25mm（只影响平移量单位，不影响内参）
```

## 3. 畸变修正

```bash
python3 undistort.py --dir images              # 批量：images/ → undistorted/ + compare/
python3 undistort.py --image images/xxx.jpg --show   # 单张，弹窗看对比
python3 undistort.py --image images/xxx.jpg    # 单张：undistorted/xxx.jpg + compare/xxx.jpg
python3 undistort.py --video a.mp4 --out b.mp4 # 视频
python3 undistort.py --camera                  # 实时预览（q 退出, s 截图, c 切裁剪）
```

每次跑完，结果都按**同样的文件名**分三处保存，方便对照：

| 位置 | 内容 |
|---|---|
| `images/` | 原图（不动） |
| `undistorted/` | 修正后的图，文件名 = 原文件名 |
| `compare/` | 左原图 / 右修正的对比图，文件名 = 原文件名 |

参数：

| 参数 | 说明 |
|---|---|
| `--alpha 0`（默认） | 只保留真拍到的像素，**画面四周干净**（视野内缩一点点） |
| `--alpha 1` | 强行保留原始视野，但四周会从画面外"拉"像素，出现一圈拉伸条纹伪影 |
| `--crop` | 按 roi 再裁一点，默认不开 |
| `--method remap`（默认）/`undistort` | remap 更快（视频、摄像头用）；`undistort` 是教程里最简单的写法 |
| `--out` / `--cmp-out` / `--no-compare` | 改输出目录 / 不生成对比图 |

> **为什么四周会怪？** `alpha=1` 时为了把原始视野全部塞进画面，画面最外圈必须从原图之外"想象"像素，
> 于是边缘被极度拉伸成条纹、角落还可能发黑。想要边缘正常就用默认 `alpha=0`；
> 如果还想尽量保留视野又不想太难看，可以试 `--alpha 0.2` 这类中间值。

修正原理（对应教程）：

1. `newcameramtx, roi = cv2.getOptimalNewCameraMatrix(mtx, dist, (w,h), alpha, (w,h))`
2. `cv2.initUndistortRectifyMap(...)` + `cv2.remap(...)`（或直接 `cv2.undistort`）
3. 需要时 `x,y,w,h = roi; dst = dst[y:y+h, x:x+w]` 裁黑边

## 拍棋盘格的要点（直接影响标定质量）

1. **棋盘格要平铺、不能弯折**。屏幕显示棋盘格可以，但屏幕会反光，容易干扰角点检测。
2. **每张换不同姿态**：倾斜、旋转、远近，画面上下左右四个角都要覆盖到（很重要，决定畸变系数准不准）。
3. **每张都必须完整出现在画面内**；贴着边缘或出画会让这张图直接废掉。
4. **对焦清晰、不要糊**：2 秒间隔里拿稳。
5. **光照均匀**，避免强反光。
6. 多拍不亏：30 张里能用的有 20 张就够。

## 看到设备号变了 / 打不开摄像头

```bash
v4l2-ctl --list-devices        # 列出设备号和名字
ls -l /dev/v4l/by-id/          # 稳定的设备路径（编号会变，这个不变）
```

热插拔后 `/dev/videoN` 编号可能变化，按名字选或直接用 `/dev/v4l/by-id/...` 路径最稳。
注意摄像头可能被浏览器/会议软件占用，先关掉它们。
