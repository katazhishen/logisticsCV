"""画图小工具：中文字体、文字面板、方框标注。

cv2.putText 画不了中文（会变成 ???），所以凡是中文都走 PIL。
"""

import os

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.abspath(__file__))
FONT_PATH = None  # 具体路径在下面 find_cjk_font() 里探测

# ── 中文字体自动探测：不同机器装的字体不一样，按候选列表找第一个存在的 ──
_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",       # Ubuntu 笔记本
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",       # 装了 fonts-noto-cjk 的 Debian
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttf",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",    # 树莓派默认自带，中文全覆盖
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
]


def find_cjk_font():
    """返回一个能显示中文的字体路径；实在没有就问 fontconfig，再没有返回 None。"""
    for _p in _FONT_CANDIDATES:
        if os.path.exists(_p):
            return _p
    try:
        import subprocess
        _out = subprocess.run(["fc-match", "-f", "%{file}", ":lang=zh"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
        if _out and os.path.exists(_out):
            return _out
    except Exception:
        pass
    return None


FONT_PATH = find_cjk_font()

# 六种物料的颜色（RGB）。值是"标准色"，实际比赛现场会有色差，识别靠的是它们之间的相对关系。
COLOR_RGB = {
    "红": (196, 48, 48),
    "黄": (228, 196, 52),
    "蓝": (46, 82, 178),
    "绿": (52, 152, 72),
    "黑": (40, 40, 44),
    "浅蓝": (146, 200, 228),
}

# 画面上标注用的高亮色（BGR），比物料本色更亮，保证在深色背景上也看得清
LABEL_BGR = {
    "红": (70, 70, 255),
    "黄": (60, 220, 255),
    "蓝": (255, 140, 60),
    "绿": (80, 230, 90),
    "黑": (200, 200, 200),
    "浅蓝": (255, 220, 150),
}


def font(size):
    """取一个中文字体（同一个字体会被反复用到，加个小缓存）。"""
    if FONT_PATH:
        return _FONT_CACHE.setdefault(size, ImageFont.truetype(FONT_PATH, size))
    return ImageFont.load_default()


_FONT_CACHE = {}


def text_size(text, size):
    """量一段文字的像素宽高。"""
    f = font(size)
    box = f.getbbox(text)
    return box[2] - box[0], box[3] - box[1]


def put_text(bgr, text, xy, size=20, color=(255, 255, 255), anchor="lt"):
    """在 BGR 图上写一行中文（原地修改并返回）。

    anchor: PIL 的标准锚点 —— lt=左上、lb=左下、mt=上中、mb=下中、mm=正中
            （注意没有 ct/cb，横向只有 l/m/r 三种）
    """
    img = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(img)
    draw.text(xy, text, font=font(size), fill=color, anchor=anchor)
    bgr[:] = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    return bgr


def wrap(text, f, max_w):
    """按像素宽度折行（中文没有空格可断，只能一个字一个字量）。"""
    out, cur = [], ""
    for ch in text:
        if f.getlength(cur + ch) <= max_w:
            cur += ch
        else:
            out.append(cur)
            cur = ch
    if cur:
        out.append(cur)
    return out


def text_panel(lines, w, h, bg=(18, 18, 24)):
    """生成一块深色中文面板。

    lines 里每一项是 (文字, 字号, (r, g, b))；文字里可以用 \n 手动换行，
    太长会自动按像素宽度折行，不会超出面板。
    """
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    y, max_w = 12, w - 28
    for text, size, color in lines:
        f = font(size)
        for ln in text.split("\n"):
            for piece in wrap(ln, f, max_w):
                draw.text((14, y), piece, font=f, fill=color)
                y += size + 8
        y += 6
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def label_box(bgr, label, xy, color, size=22, pad=4):
    """在 xy 处画一个"圆角底色 + 文字"的小标签（原地修改并返回）。"""
    tw, th = text_size(label, size)
    x, y = int(xy[0]), int(xy[1])
    x0, y0 = x, max(0, y - th - pad * 2 - 2)
    x1, y1 = min(bgr.shape[1] - 1, x + tw + pad * 2), y
    cv2.rectangle(bgr, (x0, y0), (x1, y1), color, -1)
    put_text(bgr, label, (x0 + pad, y0 + pad - 1), size=size, color=(15, 15, 20))
    return bgr


def put_texts(bgr, items):
    """一次写多行中文（原地修改并返回）。

    items: [(文字, (x, y), 字号, (r, g, b), anchor), ...]
    只做一次 PIL 往返，比一帧里反复调 put_text 快好几倍（每帧要标十几个字）。
    """
    if not items:
        return bgr
    img = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(img)
    for text, xy, size, color, anchor in items:
        draw.text(xy, text, font=font(size), fill=color, anchor=anchor)
    bgr[:] = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    return bgr


def badge(bgr, xy, number, color, radius=15):
    """在 xy 处画一个带序号的圆徽标（抓取顺序用）。"""
    x, y = int(xy[0]), int(xy[1])
    cv2.circle(bgr, (x, y), radius, color, -1, cv2.LINE_AA)
    cv2.circle(bgr, (x, y), radius, (15, 15, 20), 2, cv2.LINE_AA)
    put_text(bgr, str(number), (x, y), size=int(radius * 1.5), color=(15, 15, 20), anchor="mm")
    return bgr
