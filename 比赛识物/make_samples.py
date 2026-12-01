"""生成物料参考图与"转盘上三块物料"的测试图。

跑一次就能得到：
  samples/ref_<颜色>.png          单个物料的参考图（俯视，转盘中央）
  samples/palette_sheet.png       六色对照表（一张图看全）
  samples/scene_01..06.png        三个随机颜色的物料摆在转盘上
  samples/scene_colorcast_*.png   整场色偏（故意偏黄/偏蓝，考识别鲁棒性）
  samples/plate_ref.png           空转盘（给 camera 模式做标定用）

为什么要自己造图：手上没有实物、没有转盘，也要能先把"数个数 / 认颜色"这条路跑通。
造图时故意加了这些"现实的坏东西"：
  · 色差（每块的 HSV 抖动 ±8°、亮度 ±8%）——命题明说现场有色差
  · 3D 打印的层纹、侧面高光、投影
  · 传感器噪声、轻微模糊、画面暗角
"""

import os
import random
from colorsys import hsv_to_rgb, rgb_to_hsv

import cv2
import numpy as np

from viz import COLOR_RGB, ROOT, font

SAMPLES = os.path.join(ROOT, "samples")
FONT = font(20)

W, H = 640, 480                      # 场景尺寸
PLATE_C = (320, 250)                 # 转盘圆心
PLATE_R = 205                        # 转盘半径


# ────────────────────────── 单个物料 ──────────────────────────
def _jitter(rgb, rng, hue_deg=8.0, val=0.08):
    """模拟现场色差：色相抖动 ±hue_deg 度、明度抖动 ±val。"""
    r, g, b = [v / 255.0 for v in rgb]
    h, s, v = rgb_to_hsv(r, g, b)
    h = (h + rng.uniform(-hue_deg, hue_deg) / 360.0) % 1.0
    v = max(0.05, min(1.0, v * (1 + rng.uniform(-val, val))))
    s = max(0.0, min(1.0, s * (1 + rng.uniform(-val, val))))
    return tuple(int(round(c * 255)) for c in hsv_to_rgb(h, s, v))


def draw_block(canvas, cx, cy, size, angle, rgb, rng):
    """在 canvas 上画一个"3D 打印方块"（顶面 + 前侧面 + 投影）。

    俯视看是正方形，但相机总归有点高度，所以看得到一点点侧面 ——
    加上侧面暗一截，立体感就出来了。每个面再叠"左上亮、右下暗"的渐变，
    这就和真实打光的物料很像了。
    """
    hz = max(4, int(size * 0.26))                     # 侧面高度（假装相机高一点）
    m = size // 2 + hz + 26                           # 留出投影和旋转的空间
    H2 = m * 2
    bgr = np.array(rgb[::-1], np.float32)             # rgb -> bgr

    # ① 两个面各自的遮罩（face id：1=顶面，2=前侧面）
    face = np.zeros((H2, H2), np.uint8)
    top = np.zeros((H2, H2), np.uint8)
    r = max(3, int(size * 0.16))                      # 顶面圆角半径
    x0, x1 = m - size // 2, m + size // 2
    y0, y1 = m - size // 2 - hz // 2, m + size // 2 - hz // 2
    cv2.rectangle(top, (x0 + r, y0), (x1 - r, y1), 255, -1)
    cv2.rectangle(top, (x0, y0 + r), (x1, y1 - r), 255, -1)
    for cxr, cyr in ((x0 + r, y0 + r), (x1 - r, y0 + r), (x0 + r, y1 - r), (x1 - r, y1 - r)):
        cv2.circle(top, (cxr, cyr), r, 255, -1)
    front = np.zeros((H2, H2), np.uint8)
    cv2.rectangle(front, (x0, y1 - hz // 2), (x1, y1 + hz), 255, -1)
    face[top > 0] = 1
    face[(front > 0) & (top == 0)] = 2
    solid = (face > 0)

    # ② 上色：顶面亮、前侧面暗；再叠左上亮右下暗的渐变
    yy, xx = np.mgrid[0:H2, 0:H2]
    grad = 1.0 + 0.16 * (1 - xx / (H2 - 1)) + 0.10 * (1 - yy / (H2 - 1)) - 0.13
    base = np.zeros((H2, H2, 3), np.float32)
    for i in range(3):
        base[:, :, i] = bgr[i] * grad * np.where(face == 1, 1.0, 0.62)
    base[:, ::3, :] *= 0.95                           # ③ 3D 打印层纹
    base[::11, :, :] *= 0.98
    base += np.random.normal(0, 3.0, base.shape)      # ④ 表面细颗粒
    # ⑤ 顶面和侧面的棱线highlight（真实物料的边总是最亮）
    edge = np.zeros((H2, H2), np.uint8)
    cv2.line(edge, (x0, y1 - hz // 2), (x1, y1 - hz // 2), 255, 2)
    base[edge > 0] = np.clip(bgr * 1.30 + 18, 0, 255)
    base[~solid] = 0

    # ⑥ 旋转（物料在转盘上随便摆）
    rot = cv2.getRotationMatrix2D((m, m), angle, 1.0)
    base = cv2.warpAffine(base, rot, (H2, H2), flags=cv2.INTER_LINEAR)
    mask = cv2.warpAffine(solid.astype(np.uint8) * 255, rot, (H2, H2),
                          flags=cv2.INTER_LINEAR)

    # ⑦ 投影：遮罩往右下挪、糊一下、压暗
    shadow = cv2.warpAffine(mask, np.float32([[1, 0, 8], [0, 1, 10]]), (H2, H2))
    shadow = cv2.GaussianBlur(shadow, (17, 17), 0).astype(np.float32) / 255.0

    # ⑧ 合成：投影压暗背景，再按遮罩贴物料
    px0, py0 = cx - m, cy - m
    px1, py1 = px0 + H2, py0 + H2
    sx0, sy0 = max(0, -px0), max(0, -py0)
    px0, py0 = max(0, px0), max(0, py0)
    px1, py1 = min(canvas.shape[1], px1), min(canvas.shape[0], py1)
    if px1 <= px0 or py1 <= py0:
        return (cx, cy), int(size * 0.92)
    sub = canvas[py0:py1, px0:px1].astype(np.float32)
    sh = shadow[sy0:sy0 + (py1 - py0), sx0:sx0 + (px1 - px0)][:, :, None]
    a = mask[sy0:sy0 + (py1 - py0), sx0:sx0 + (px1 - px0)][:, :, None] / 255.0
    patch = base[sy0:sy0 + (py1 - py0), sx0:sx0 + (px1 - px0)]
    canvas[py0:py1, px0:px1] = np.clip(sub * (1 - 0.45 * sh) * (1 - a) + patch * a, 0, 255).astype(np.uint8)
    return (cx, cy), int(size * 0.92)


# ────────────────────────── 转盘 ──────────────────────────
def draw_plate(canvas, center, radius):
    """画一个转盘：浅灰圆面 + 同心刻痕 + 边缘刻度 + 外圈暗边。"""
    cx, cy = center
    yy, xx = np.mgrid[0:canvas.shape[0], 0:canvas.shape[1]]
    dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    inside = dist <= radius

    # 圆面：中心亮、边缘暗一点点（真实的转盘就这样）
    face = 205 - 22 * np.clip(dist / radius, 0, 1) ** 2
    mask3 = inside[:, :, None]
    canvas[:] = np.where(mask3, face[:, :, None].astype(np.uint8), canvas)

    # 同心刻痕（每 24 像素一圈）
    for rr in range(24, radius, 24):
        ring = np.abs(dist - rr) < 0.8
        canvas[ring & inside] = (canvas[ring & inside] * 0.93).astype(np.uint8)

    # 边缘一圈刻度和外圈暗边
    cv2.circle(canvas, center, radius, (150, 150, 150), 2)
    for deg in range(0, 360, 30):
        rad = np.deg2rad(deg)
        p0 = (int(cx + (radius - 12) * np.cos(rad)), int(cy + (radius - 12) * np.sin(rad)))
        p1 = (int(cx + radius * np.cos(rad)), int(cy + radius * np.sin(rad)))
        cv2.line(canvas, p0, p1, (140, 140, 140), 2)
    return canvas


def _background(w, h):
    """深灰渐变的桌面背景（转盘以外的地方）。"""
    yy = np.linspace(0, 1, h)[:, None]
    bg = (44 + 34 * yy) * np.ones((3,), np.float32)
    canvas = np.repeat(bg[:, None, :], w, axis=1).astype(np.float32)
    return np.clip(canvas, 0, 255).astype(np.uint8)


def make_scene(colors, angles=None, orbit_deg=0.0, seed=0, colorcast=None, plate_only=False):
    """造一张"转盘 + 若干物料"的俯视图。

    colors     : 颜色名列表（如 ["红", "浅蓝", "黑"]）
    orbit_deg  : 整体绕转盘中心转多少度（做"转盘在转"的演示视频用）
    colorcast  : (r, g, b) 乘性色偏，模拟现场灯光偏色
    plate_only : 只画空转盘（标定用）
    """
    rng = random.Random(seed)
    np.random.seed(seed)
    canvas = _background(W, H)
    draw_plate(canvas, PLATE_C, PLATE_R)

    infos = []
    if not plate_only:
        n = max(1, len(colors))
        base_step = 360.0 / n
        for i, name in enumerate(colors):
            # 物料沿转盘分布（转盘一转，它们在画面里就绕圈走）
            ang = np.deg2rad(orbit_deg + i * base_step + rng.uniform(-18, 18))
            rad = rng.uniform(58, 96) if n > 1 else 0
            cx = int(PLATE_C[0] + rad * np.cos(ang))
            cy = int(PLATE_C[1] + rad * np.sin(ang))
            size = rng.randint(64, 84)                # 80mm 物料 -> 画面里 64~84 像素
            jittered = _jitter(COLOR_RGB[name], rng)
            center, drawn_size = draw_block(canvas, cx, cy, size, rng.uniform(0, 90), jittered, rng)
            infos.append({"color": name, "center": center, "size": drawn_size})

    # 暗角 + 传感器噪声 + 轻微模糊：让画面别像"电脑画的"
    yy, xx = np.mgrid[0:H, 0:W]
    vig = 1.0 - 0.30 * (((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
    canvas = np.clip(canvas * vig[:, :, None], 0, 255)
    if colorcast is not None:
        canvas = np.clip(canvas * np.array(colorcast, np.float32), 0, 255)
    canvas += np.random.normal(0, 2.6, canvas.shape)
    canvas = cv2.GaussianBlur(np.clip(canvas, 0, 255).astype(np.uint8), (3, 3), 0)
    return canvas, infos


# ────────────────────────── 落盘 ──────────────────────────
def save_single(name, path):
    """单块参考图：480×480，物料摆在正中央。"""
    rng = random.Random(hash(name) % 1000)
    np.random.seed(hash(name) % 1000)
    canvas = _background(480, 480)
    draw_plate(canvas, (240, 240), 190)
    draw_block(canvas, 240, 240, 96, rng.uniform(0, 90), _jitter(COLOR_RGB[name], rng), rng)
    canvas = np.clip(canvas + np.random.normal(0, 2.0, canvas.shape), 0, 255).astype(np.uint8)
    cv2.imwrite(path, canvas)


def save_sheet(path):
    """六色对照表：2 行 3 列，每格单块 + 颜色名 + 材料。"""
    cell, pad = 260, 10
    cols, rows = 3, 2
    canvas = np.full((rows * cell + pad, cols * cell + pad, 3), 30, np.uint8)
    materials = {"浅蓝": "PLA", "红": "ABS", "黄": "ABS", "蓝": "ABS", "绿": "ABS", "黑": "ABS"}
    for i, (name, rgb) in enumerate(COLOR_RGB.items()):
        r, c = divmod(i, cols)
        x0, y0 = pad + c * cell, pad + r * cell
        tile = _background(cell - 8, cell - 8)
        draw_plate(tile, ((cell - 8) // 2, (cell - 8) // 2), (cell - 8) // 2 - 6)
        draw_block(tile, (cell - 8) // 2, (cell - 8) // 2, 96, 20, rgb, random.Random(i))
        canvas[y0:y0 + cell - 8, x0:x0 + cell - 8] = tile
        from viz import put_text
        put_text(canvas, f"{name}（{materials[name]}）", (x0 + 8, y0 + 6), size=20,
                 color=tuple(int(v) for v in rgb[::-1]))
    cv2.imwrite(path, canvas)


def main():
    os.makedirs(SAMPLES, exist_ok=True)

    for name in COLOR_RGB:
        save_single(name, os.path.join(SAMPLES, f"ref_{name}.png"))
    save_sheet(os.path.join(SAMPLES, "palette_sheet.png"))

    # 空转盘（标定用：告诉程序"没有物料时是什么样"）
    empty, _ = make_scene([], seed=4, plate_only=True)
    cv2.imwrite(os.path.join(SAMPLES, "plate_ref.png"), empty)

    # 六个"三块随机物料"的场景（颜色随机不重复、位置角度随机、带色差）
    names = list(COLOR_RGB)
    for i in range(6):
        rng = random.Random(100 + i)
        picked = rng.sample(names, 3)
        scene, infos = make_scene(picked, seed=i, orbit_deg=i * 11)
        path = os.path.join(SAMPLES, f"scene_{i + 1:02d}.png")
        cv2.imwrite(path, scene)
        print(f"{os.path.basename(path)}  真值： {', '.join(f'{n}' for n in picked)}")

    # 两个"整场色偏"的极端场景：灯光偏黄 / 偏蓝（真实赛场常见）
    for tag, cast in (("warm", (0.86, 0.95, 1.28)), ("cool", (1.24, 1.02, 0.80))):
        rng = random.Random(7)
        picked = rng.sample(names, 3)
        scene, _ = make_scene(picked, seed=31, colorcast=cast)
        path = os.path.join(SAMPLES, f"scene_colorcast_{tag}.png")
        cv2.imwrite(path, scene)
        print(f"{os.path.basename(path)}  真值： {', '.join(picked)}（整场色偏 {tag}）")

    print(f"\n全部图片已生成：{SAMPLES}")


if __name__ == "__main__":
    main()
