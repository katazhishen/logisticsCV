"""物料识别：数个数、认颜色、再按任务码标出抓取顺序。

识别的四步（和读二维码那套一样：先找、再校正、再看、最后翻译）：
  1. 找转盘 —— 画面里最亮的那块圆形区域就是转盘（Otsu + 最大轮廓）
  2. 白平衡 —— 拿转盘当"白纸"，把整场色偏（灯光偏黄/偏蓝）掰回来
  3. 压平光照 —— 糊一大团像素，得到"如果没有物料这里该多亮"的背景图
  4. 认颜色 —— 每个像素按"色相 + 饱和度"投票给六种标准色，同色的连成一块；
               一块就是一个物料，再按位置排序、按任务码标出抓取顺序

为什么"逐像素投票给六种颜色"比"先抠前景再分块"稳：
抠前景时物料会和自己的投影连成一大块，还得靠分水岭去拆，一拆就错；
而红黄蓝绿在两块物料上几乎不会撞色，同色的两块也不会紧贴着摆，
所以"按颜色分块"天然就把每块物料分开了；投影不够白也不够黑，不会被算成物料。

为什么用 HSV 而不是 RGB：RGB 里"亮一点"和"颜色变一点"是纠缠在一起的。
HSV 的色相（H）几乎不受亮度影响，正好用来判"这是什么颜色"；
亮度（V）最不可靠，只用来判"黑不黑"。
"""

import json
import math
import os
import re

import cv2
import numpy as np

from viz import COLOR_RGB

ROOT = os.path.dirname(os.path.abspath(__file__))

# 六种物料：名字 -> 标准色（RGB）
PALETTE_RGB = dict(COLOR_RGB)

# 颜色编号（命题规定：红1 黄2 蓝3 绿4 黑5 浅蓝6）
COLOR_CODE = {"红": 1, "黄": 2, "蓝": 3, "绿": 4, "黑": 5, "浅蓝": 6}
CODE_COLOR = {v: k for k, v in COLOR_CODE.items()}

# 每种物料的材料（命题：浅蓝是 PLA，其余 ABS）
MATERIAL = {"浅蓝": "PLA", "红": "ABS", "黄": "ABS", "蓝": "ABS", "绿": "ABS", "黑": "ABS"}


def _hsv_of(rgb):
    """标准色 -> (色相 0~360°, 饱和度 0~1, 明度 0~1)。"""
    px = np.uint8([[[rgb[2], rgb[1], rgb[0]]]])
    h, s, v = cv2.cvtColor(px, cv2.COLOR_BGR2HSV)[0, 0]
    return float(h) * 2.0, float(s) / 255.0, float(v) / 255.0


PALETTE_HSV = {name: _hsv_of(rgb) for name, rgb in PALETTE_RGB.items()}

# 有颜色的五种（"黑"单独判：它靠亮度，不靠色相）
CHROMATIC = ["红", "黄", "蓝", "绿", "浅蓝"]

# 转盘"标准亮度"：白平衡后转盘的亮度参考值，用来把现场亮度归一化
REF_PLATE_L = 205.0


class Block:
    """一块物料。"""

    def __init__(self, color, conf, center, box, size_px, angle, hsv, rect=None):
        self.color = color            # 颜色名（"红"…），认不出时是 "未知"
        self.conf = conf              # 置信度 0~1（第一名比第二名领先多少）
        self.center = center          # (x, y)
        self.box = box                # (x, y, w, h) 轴对齐包围盒
        self.size_px = size_px        # 边长像素（minAreaRect 两边的均值）
        self.angle = angle            # 主轴角度（度，-90~90）
        self.rect = rect              # cv2.minAreaRect 的原始结果 ((cx,cy),(w,h),angle)
        self.hsv = hsv                # 识别用的中位颜色 (H°, S, V)
        self.order = None             # 抓取顺序（1/2/3），由任务码决定
        self.batch = None             # 1=第一批 2=第二批 None=任务里没有

    def as_dict(self):
        return {
            "color": self.color, "code": COLOR_CODE.get(self.color),
            "material": MATERIAL.get(self.color),
            "conf": round(float(self.conf), 3),
            "center": [int(self.center[0]), int(self.center[1])],
            "box": [int(v) for v in self.box],
            "size_px": int(self.size_px), "angle": round(float(self.angle), 1),
            "rect": [[round(float(v), 1) for v in self.rect[0]],
                     [round(float(v), 1) for v in self.rect[1]],
                     round(float(self.rect[2]), 1)] if self.rect else None,
            "hsv": [round(float(v), 1) for v in self.hsv],
            "order": self.order, "batch": self.batch,
        }


class BlockDetector:
    """数个数 + 认颜色。

    默认参数在"物料颜色接近标准色、转盘浅灰/白色"的情况下直接可用：
      hue_tol   : 色相相差多少度以内算同一种颜色
      sat_tol   : 饱和度相差多少算同一种颜色（浅蓝和蓝主要靠它分开）
      min_area  : 小于多少像素的色块当噪点扔掉
      dark_vn   : 归一化亮度低于多少算"黑"（投影通常比这亮，不会被误认成黑物料）
      use_calib : 用 samples/plate_ref.png（空转盘图）限定转盘位置，固定工位更稳
    """

    def __init__(self, hue_tol=26.0, sat_tol=0.45, min_area=1500,
                 max_blocks=8, dark_vn=0.34, use_calib=False):
        self.hue_tol = hue_tol
        self.sat_tol = sat_tol
        self.min_area = min_area
        self.max_blocks = max_blocks
        self.dark_vn = dark_vn
        self.calib_mask = None
        if use_calib:
            self._load_calib()

    def _load_calib(self):
        """读一张"空转盘"图，只借它的位置（哪块是转盘），不借它的颜色。"""
        path = os.path.join(ROOT, "samples", "plate_ref.png")
        if not os.path.exists(path):
            return
        img = cv2.imread(path)
        if img is None:
            return
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        _, thr = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        cnts, _ = cv2.findContours(thr, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if cnts:
            c = max(cnts, key=cv2.contourArea)
            self.calib_mask = np.zeros(gray.shape, np.uint8)
            cv2.drawContours(self.calib_mask, [c], -1, 255, -1)

    # ── 第 1 步：找转盘 ──
    def find_plate(self, gray):
        """返回 (转盘遮罩, 圆心, 半径)。"""
        g = cv2.GaussianBlur(gray, (5, 5), 0)
        _, thr = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        mask = (thr > 127).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            return None, (0, 0), 0
        c = max(cnts, key=cv2.contourArea)
        plate = np.zeros_like(mask)
        cv2.drawContours(plate, [c], -1, 1, -1)
        if plate.sum() < 8000:                        # 太小说明画面里没有转盘
            return None, (0, 0), 0
        # 光有"亮的一大片"不够：天花板、白墙、A4 纸都是亮的。
        # 转盘是圆的，所以再卡两道 —— 够圆（圆度=面积/外接圆面积）且半径够大。
        # 实测：真实房间画面里最亮的墙块圆度只有 0.6 左右，会被挡掉。
        area = cv2.contourArea(c)
        (cx, cy), r = cv2.minEnclosingCircle(c)
        roundness = area / (math.pi * r * r + 1e-6)
        if roundness < 0.72 or r < 90:
            return None, (0, 0), 0
        if self.calib_mask is not None:
            plate = cv2.bitwise_and(plate, (self.calib_mask > 0).astype(np.uint8))
        return plate, (int(cx), int(cy)), int(r)

    # ── 第 2 步：白平衡 ──
    def white_balance(self, frame, plate):
        """把转盘校正成中性灰，返回 (校正后的图, 转盘实测 BGR)。

        三个通道各乘一个系数，让转盘的三通道均值相等 —— 最简单的"灰世界"白平衡。
        灯光偏黄时蓝通道被抬起来，偏蓝时红通道被抬起来。
        """
        pix = frame[plate > 0]
        if len(pix) < 500:
            return frame, np.array([205.0, 205.0, 205.0], np.float32)
        med = np.clip(np.median(pix, axis=0).astype(np.float32), 25.0, None)
        gains = np.clip(float(np.mean(med)) / med, 0.5, 2.0)
        out = np.clip(frame.astype(np.float32) * gains[None, None, :], 0, 255)
        return out.astype(np.uint8), med

    # ── 第 3 步：压平光照 ──
    def flatten(self, gray, plate):
        """估计"如果这里没有物料，该有多亮"（光照背景图）。

        两个要点：
        1. 直接模糊会把物料自己糊进背景 —— 物料越大背景被拉得越低，黑物料的
           "归一化亮度"就被算高，于是黑块反而认不出来（实测 ref_黑.png 翻车过）。
           所以用两遍"归一化卷积"：先粗估背景找到物料，再只用背景像素重新插值。
        2. 背景本身很平滑，把它缩到 1/4 尺寸再估、最后放大回去，结果几乎不变，
           但耗时从 29ms 掉到 5ms 左右（高斯模糊的代价跟像素数成正比）。
        """
        h, w = gray.shape
        base = float(np.median(gray[plate > 0]))
        flat = np.where(plate > 0, gray, base).astype(np.float32)

        scale = 4                                       # 缩小 4 倍估背景
        sw, sh = max(w // scale, 8), max(h // scale, 8)
        small = cv2.resize(flat, (sw, sh), interpolation=cv2.INTER_AREA)
        plate_s = cv2.resize(plate, (sw, sh), interpolation=cv2.INTER_NEAREST) > 0

        bg = cv2.GaussianBlur(small, (0, 0), 24 / scale)             # 第一遍：粗估
        cand = (np.abs(small - bg) > 10) & plate_s                   # 疑似物料（亮暗都算）
        cand = cv2.dilate(cand.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
        keep = (plate_s & (~cand)).astype(np.float32)                # 只留"确定是背景"的像素
        num = cv2.GaussianBlur(small * keep, (0, 0), 40 / scale)     # 第二遍：只用背景色插值
        den = cv2.GaussianBlur(keep, (0, 0), 40 / scale)
        bg2 = num / np.maximum(den, 1e-3)
        bg2 = np.where(den > 0.02, bg2, bg)                          # 背景太少处退回粗估
        return cv2.resize(bg2, (w, h), interpolation=cv2.INTER_LINEAR)

    # ── 第 4 步：逐像素投票，再按颜色连通块 ──
    def color_masks(self, hsv, gray, bg, plate):
        """给每个像素投一票：它最像哪种颜色？返回 {颜色名: 掩码}。

        "投票"是逐像素取最近的那个标准色（不是"落在范围内就算"）——
        这样每个像素只属于一种颜色，蓝和浅蓝就不会同时抢到同一块物料。
        """
        H = hsv[:, :, 0].astype(np.float32) * 2.0      # 0~360°
        S = hsv[:, :, 1].astype(np.float32) / 255.0
        V = hsv[:, :, 2].astype(np.float32) / 255.0
        vn = V * REF_PLATE_L / np.maximum(bg, 1.0)     # 归一化亮度（抵消灯偏暗/暗角）

        dL = np.abs(gray - bg)
        not_plate = (dL > 8) | (S > 0.24)              # 不像转盘底色

        # 五种有颜色的：距离 = 色相差(度) 与 饱和度差(×120) 的合成
        dists = []
        for name in CHROMATIC:
            ph, ps, _ = PALETTE_HSV[name]
            dh = np.abs(H - ph)
            dh = np.minimum(dh, 360.0 - dh)            # 色相是圆的：350° 和 10° 只差 20°
            dists.append(np.sqrt(dh ** 2 + ((S - ps) * 120.0) ** 2))
        stack = np.stack(dists)                        # (5, H, W)
        label = np.argmin(stack, axis=0).astype(np.int16)
        mind = np.min(stack, axis=0)
        label[mind > 55] = -1                          # 离谁都远：不投给任何颜色
        # 关键一刀：饱和度太低的像素谈不上"是什么颜色"（灰色的色相是随机噪声）。
        # 实测转盘灰面 S≈0.03、色相恰好落在 204°，会被误投给浅蓝 → 必须挡掉。
        s_min = np.array([max(0.14, 0.50 * PALETTE_HSV[n][1]) for n in CHROMATIC], np.float32)
        idx = np.clip(label, 0, len(CHROMATIC) - 1)
        label[(label >= 0) & (label < len(CHROMATIC)) & (S < s_min[idx])] = -1
        # 黑：靠"暗"（投影也暗，但比黑物料亮，dark_vn 卡在两者中间）
        label[(vn < self.dark_vn) & (S < 0.32) & (dL > 8)] = len(CHROMATIC)
        label[(plate == 0) | (~not_plate)] = -1

        names = CHROMATIC + ["黑"]
        masks = {}
        for k, name in enumerate(names):
            m = ((label == k).astype(np.uint8)) * 255
            # 只做开运算去零星噪点。**不要用大核闭运算**——它会把散落噪点"桥接"成
            # 一大片假块（实测转盘被吞成 3.8 万像素的"浅蓝"）。被棱线切开的同一块
            # 物料交给 _merge_close() 按"框挨得近"合并，比形态学可控得多。
            m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
            masks[name] = m
        return masks

    @staticmethod
    def _merge_close(items, gap=14):
        """把"框挨得很近"的同一颜色的碎块合并成一块。

        黑物料顶面那条高光棱线会把它切成上下两半，两半各自不够面积被丢掉；
        按包围盒间距合并，比用大核闭运算可靠（闭运算会顺手把噪点也粘进来）。
        """
        if len(items) <= 1:
            return items
        parent = list(range(len(items)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                ax, ay, aw, ah = items[i]["box"]
                bx, by, bw, bh = items[j]["box"]
                dx = max(bx - (ax + aw), ax - (bx + bw), 0)
                dy = max(by - (ay + ah), ay - (by + bh), 0)
                if dx <= gap and dy <= gap:
                    parent[find(i)] = find(j)
        groups = {}
        for i in range(len(items)):
            groups.setdefault(find(i), []).append(items[i])
        merged = []
        for parts in groups.values():
            xs = [p["box"][0] for p in parts]
            ys = [p["box"][1] for p in parts]
            xe = [p["box"][0] + p["box"][2] for p in parts]
            ye = [p["box"][1] + p["box"][3] for p in parts]
            merged.append({"area": sum(p["area"] for p in parts),
                           "box": (min(xs), min(ys), max(xe) - min(xs), max(ye) - min(ys)),
                           "labels": [p["labels"] for p in parts],
                           "label_img_id": parts[0]["label_img_id"]})
        return merged

    def _conf(self, h, s, name):
        """置信度：这块和"第二像的颜色"差多远（差得越多越确信）。"""
        ds = []
        for other, (oh, os_, _) in PALETTE_HSV.items():
            dh = abs(h - oh)
            dh = min(dh, 360.0 - dh)
            ds.append((math.sqrt(dh ** 2 + ((s - os_) * 120.0) ** 2), other))
        ds.sort()
        return float(np.clip(1.0 - ds[0][0] / max(ds[1][0], 1e-6), 0.0, 1.0))

    def detect(self, frame):
        """一帧 BGR 图 -> (物料列表, 调试信息)。"""
        info = {"plate": None, "radius": 0, "plate_bgr": None, "blocks": 0}
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        plate, center, radius = self.find_plate(gray)
        if plate is None:
            return [], info

        wb, med_bgr = self.white_balance(frame, plate)
        wb_gray = cv2.cvtColor(wb, cv2.COLOR_BGR2GRAY).astype(np.float32)
        hsv = cv2.cvtColor(wb, cv2.COLOR_BGR2HSV)
        bg = self.flatten(wb_gray, plate)
        plate_in = cv2.erode(plate, np.ones((5, 5), np.uint8))
        masks = self.color_masks(hsv, wb_gray, bg, plate_in)
        info.update(plate=center, radius=radius, plate_bgr=med_bgr)

        blocks = []
        for name, m in masks.items():
            n, labels, stats, _ = cv2.connectedComponentsWithStats(m, 8)
            parts = []
            for i in range(1, n):
                x, y, w, h, area = stats[i]
                if area < 400:                        # 先只丢掉明显的零星噪点
                    continue
                comp = (labels == i).astype(np.uint8) * 255
                parts.append({"area": int(area), "box": (int(x), int(y), int(w), int(h)),
                              "labels": comp, "label_img_id": (labels, i, m)})
            for part in self._merge_close(parts):
                x, y, w, h = part["box"]
                if part["area"] < self.min_area:
                    continue
                if max(w, h) / max(1, min(w, h)) > 2.2:        # 太细长：不是方块
                    continue
                # 合并后的块：把各部分的掩码并起来，再从"内部"取颜色中位数
                comp = np.zeros_like(m)
                for p in part["labels"] if isinstance(part["labels"], list) else [part["labels"]]:
                    comp = cv2.bitwise_or(comp, p)
                inner = cv2.erode(comp, np.ones((11, 11), np.uint8))
                if inner.sum() < 100:
                    inner = cv2.erode(comp, np.ones((3, 3), np.uint8))
                px = hsv[inner > 0]
                if len(px) < 40:
                    continue
                hh = float(np.median(px[:, 0])) * 2.0
                ss = float(np.median(px[:, 1])) / 255.0
                vv = float(np.median(px[:, 2])) / 255.0
                cnts, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                c = max(cnts, key=cv2.contourArea)
                (_, _), (ma, mb), ang = cv2.minAreaRect(c)
                if name == "黑":
                    conf = self._conf(240.0, ss, "黑")
                else:
                    conf = self._conf(hh, ss, name)
                blocks.append(Block(name, conf, (x + w / 2, y + h / 2), (x, y, w, h),
                                    (ma + mb) / 2.0, ang, (hh, ss, vv),
                                    rect=(tuple(np.mean(c.reshape(-1, 2), axis=0)),
                                          (ma, mb), ang)))

        # 一块物料可能被判成"相邻的两半、两半颜色还不一样"（色偏重时受光面/
        # 背光面会被投给两种颜色）。这里只把"明显是碎块"的并进大块：
        # 碎块 = 面积不到大块的 60% 且框离得 ≤14px。两块真物料面积相近，不会被误并。
        blocks.sort(key=lambda b: b.box[2] * b.box[3], reverse=True)
        kept = []
        for b in blocks:
            host = None
            for k in kept:
                bx, by, bw, bh = k.box0
                dx = max(bx - (b.box[0] + b.box[2]), b.box[0] - (bx + bw), 0)
                dy = max(by - (b.box[1] + b.box[3]), b.box[1] - (by + bh), 0)
                inside = (bx - 6 <= b.center[0] <= bx + bw + 6
                          and by - 6 <= b.center[1] <= by + bh + 6)
                if dx <= 14 and dy <= 14 and b.box[2] * b.box[3] < 0.85 * bw * bh and inside:
                    host = k
                    break
            if host is None:
                b.box0 = b.box
                kept.append(b)
            else:                                   # 把碎块并进已经认下的那块
                x0 = min(host.box[0], b.box[0])
                y0 = min(host.box[1], b.box[1])
                x1 = max(host.box[0] + host.box[2], b.box[0] + b.box[2])
                y1 = max(host.box[1] + host.box[3], b.box[1] + b.box[3])
                host.box = (x0, y0, x1 - x0, y1 - y0)
                host.center = (x0 + (x1 - x0) / 2, y0 + (y1 - y0) / 2)
                host.size_px = max(host.size_px, b.size_px)
        kept.sort(key=lambda b: (b.center[1], b.center[0]))        # 从上到下、从左到右
        info["blocks"] = len(kept)
        return kept[:self.max_blocks], info


# ────────────────────── 任务码：决定标注的顺序 ──────────────────────
def parse_taskcode(raw):
    """把 "156+123+516+231" 拆成两批颜色（列表顺序就是抓取顺序）。"""
    text = re.sub(r"\s+", "", str(raw)).replace("＋", "+")
    if not re.fullmatch(r"[1-6]{3}(?:\+[1-6]{3}){3}", text):
        raise ValueError(f"任务码格式不对：{text}")
    g = [list(map(int, text[i:i + 3])) for i in range(0, len(text), 4)]
    # 同组里颜色不能重复：一批只有红黄蓝绿黑浅蓝各一个，重复说明码读错了
    for name, group in (("第 1 组", g[0]), ("第 3 组", g[2])):
        if len(set(group)) != 3:
            dup = [CODE_COLOR[d] for d in group if group.count(d) > 1]
            raise ValueError(f"{name}里有重复颜色 {'、'.join(sorted(set(dup)))}，任务码不可能这样")
    return {"raw": text,
            "batch1": [CODE_COLOR[d] for d in g[0]],
            "batch2": [CODE_COLOR[d] for d in g[2]]}


def load_task(path=None, raw=None):
    """读任务码：既吃 "156+123+516+231" 字符串，也吃读码程序写的 latest.json。"""
    if raw:
        return parse_taskcode(raw)
    if path is None:
        return None
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict) and data.get("task"):
        t = data["task"]
        return {"raw": t["raw"],
                "batch1": list(t["batch1"]["colors"]),
                "batch2": list(t["batch2"]["colors"])}
    if isinstance(data, dict) and "text" in data:
        return parse_taskcode(data["text"])
    raise ValueError(f"看不懂这个任务码文件：{path}")


def annotate_order(blocks, task):
    """按任务码给每块物料标上"第几个抓"。"""
    if not task:
        return blocks
    for b in blocks:
        if b.color in task["batch1"]:
            b.batch, b.order = 1, task["batch1"].index(b.color) + 1
        elif b.color in task["batch2"]:
            b.batch, b.order = 2, task["batch2"].index(b.color) + 1
        else:
            b.batch, b.order = None, None
    return blocks
