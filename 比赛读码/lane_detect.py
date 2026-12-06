#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""巡线定位（感知部分）：从摄像头画面里找出灰色车道，算出车偏了多少。

命题里的场地：灰色十字行车道，宽 400mm。
本模块只做一件事——回答"车在车道的左边还是右边、偏了多少"。
它不控制轮子（那是底盘/STM32 的事），只把偏差算出来、画出来。

给小白的话：
  想象你蒙着眼开车，睁开眼第一件事就是看"我压在车道中间没有"。
  这个程序就是那只眼睛：找出灰色车道的两条边 → 取中点 → 跟画面中心比 → 报偏差。
"""
import cv2
import numpy as np

# ── 可调参数（真实场地光照不同时，就调这几个数）──────────────────────────
SAT_MAX = 70          # 灰色的饱和度上限：灰色 R≈G≈B，饱和度很低
GRAY_MIN = 90         # 太暗（黑色障碍物）不算车道
GRAY_MAX = 230        # 太亮（白色/光斑）不算车道
ROI_TOP = 0.55        # 只看画面下半部分（车前方的地面），比例
LANE_WIDTH_MM = 400.0 # 命题：车道宽 400mm，用来把像素偏差换算成毫米

# 建议采样行：画面下半部分均匀取 7 行，避免某一行噪声影响判断
SAMPLE_ROWS = 7


def gray_lane_mask(frame):
    """把"可能是灰色车道"的像素挑出来，返回 0/255 的掩膜。"""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    mask = ((hsv[:, :, 1] < SAT_MAX) & (gray > GRAY_MIN) & (gray < GRAY_MAX))
    mask[:int(frame.shape[0] * ROI_TOP), :] = False   # 上半部分不看
    mask = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_OPEN,
                            np.ones((5, 5), np.uint8))  # 去掉小噪点
    return mask * 255


def widest_run(line):
    """一行里最长的连续 True 段 → (起点, 终点, 长度)。没有就返回 None。"""
    idx = np.flatnonzero(line)
    if idx.size < 5:
        return None
    breaks = np.where(np.diff(idx) > 1)[0]
    starts = np.r_[0, breaks + 1]
    ends = np.r_[breaks, idx.size - 1]
    lengths = idx[ends] - idx[starts] + 1
    k = int(np.argmax(lengths))
    return int(idx[starts[k]]), int(idx[ends[k]]), int(lengths[k])


def detect(frame):
    """返回 dict：车道中心、横向偏差(px/mm)、是否像十字路口、可视化图。"""
    h, w = frame.shape[:2]
    mask = gray_lane_mask(frame)
    vis = frame.copy()

    runs = []
    for i in range(SAMPLE_ROWS):
        y = int(h * ROI_TOP + (h - 1 - int(h * ROI_TOP)) * (i + 0.5) / SAMPLE_ROWS)
        r = widest_run(mask[y] > 0)
        if r:
            runs.append((y, r[0], r[1], r[2]))
            cv2.line(vis, (r[0], y), (r[1], y), (0, 255, 0), 2)

    if not runs:
        return {"found": False, "offset_px": 0.0, "offset_mm": 0.0,
                "lane_px": 0, "cross": False, "vis": vis}

    # 用最宽那一行代表车道宽度，所有行的中点取平均当车道中心
    ref_w = max(r[3] for r in runs)
    center_x = float(np.mean([(r[1] + r[2]) / 2.0 for r in runs]))
    offset_px = center_x - w / 2.0
    offset_mm = offset_px / ref_w * LANE_WIDTH_MM     # 比例换算，不依赖焦距

    # 车道特别宽（远超 400mm 应有的像素占比）→ 可能到了十字路口
    cross = ref_w > w * 0.75

    cv2.line(vis, (int(center_x), int(h * ROI_TOP)), (int(center_x), h - 1),
             (0, 200, 255), 2)                        # 黄线：车道中心
    cv2.line(vis, (w // 2, int(h * ROI_TOP)), (w // 2, h - 1),
             (255, 0, 255), 1)                        # 紫线：画面中心（车头朝向）
    cv2.putText(vis, f"offset {offset_mm:+.0f}mm", (10, h - 14),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 255), 2, cv2.LINE_AA)
    if cross:
        cv2.putText(vis, "CROSSROAD", (w // 2 - 70, int(h * ROI_TOP) + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2, cv2.LINE_AA)

    return {"found": True, "offset_px": offset_px, "offset_mm": offset_mm,
            "lane_px": ref_w, "cross": cross, "vis": vis, "center_x": center_x}


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/cal/lane_test.png"
    img = cv2.imread(path)
    if img is None:
        print("读不到图：", path)
        sys.exit(1)
    out = detect(img)
    print("找到车道:", out["found"], "| 偏差:", round(out["offset_mm"]), "mm",
          "| 十字路口:", out["cross"])
    cv2.imwrite("/tmp/cal/lane_result.png", out["vis"])
