"""离线自测：不需要摄像头、不弹窗，把"数个数、认颜色、标顺序"三件事验一遍。

    python test_offline.py

每一项打印 ✓ / ✗，最后给通过数。改完 block_detect.py 先跑这个，别急着开窗口。
"""

import json
import os
import sys

import cv2

import block_detect as bd
import make_samples as ms

ROOT = os.path.dirname(os.path.abspath(__file__))
SAMPLES = os.path.join(ROOT, "samples")
OUT = os.path.join(ROOT, "out")

# 每张场景图的真值（颜色名，顺序无关）
TRUTH = {
    "scene_01.png": ["黄", "绿", "黑"],
    "scene_02.png": ["黑", "黄", "蓝"],
    "scene_03.png": ["黄", "黑", "蓝"],
    "scene_04.png": ["浅蓝", "绿", "黄"],
    "scene_05.png": ["红", "黄", "黑"],
    "scene_06.png": ["黑", "蓝", "红"],
    "scene_colorcast_warm.png": ["蓝", "黄", "绿"],
    "scene_colorcast_cool.png": ["蓝", "黄", "绿"],
}

results = []


def check(name, ok, detail=""):
    """记一条检查结果。"""
    results.append((name, bool(ok), detail))
    print(f"{'✓' if ok else '✗'} {name}" + (f"  —— {detail}" if detail else ""))
    return ok


def detect_file(name, detector):
    """读一张图并识别。"""
    img = cv2.imread(os.path.join(SAMPLES, name))
    if img is None:
        return None, None
    return detector.detect(img)


def main():
    os.makedirs(OUT, exist_ok=True)
    detector = bd.BlockDetector()

    # ── 1. 八张场景图：个数与颜色全对 ──
    print("\n[1] 场景图：数个数 + 认颜色")
    for name, truth in TRUTH.items():
        blocks, _ = detect_file(name, detector)
        got = sorted(b.color for b in blocks)
        check(f"{name} 应为 {'/'.join(sorted(truth))}", got == sorted(truth),
              f"实际 {'/'.join(got)}（{len(blocks)} 个）")

    # ── 2. 单块参考图：六个纯色都得认出来 ──
    print("\n[2] 单个参考图：每块颜色都要认对")
    for color in ["红", "黄", "蓝", "绿", "黑", "浅蓝"]:
        blocks, _ = detect_file(f"ref_{color}.png", detector)
        got = [b.color for b in blocks]
        check(f"ref_{color}.png -> {color}", got == [color], f"实际 {'/'.join(got) or '没认出来'}")

    # ── 3. 任务码解析 + 抓取顺序标注 ──
    print("\n[3] 任务码 -> 抓取顺序")
    task = bd.parse_taskcode("462+123+612+231")          # 第一批：绿 浅蓝 黄
    check("任务码四组拆对", task["batch1"] == ["绿", "浅蓝", "黄"] and task["batch2"] == ["浅蓝", "红", "黄"],
          f"第一批 {task['batch1']} 第二批 {task['batch2']}")
    blocks, _ = detect_file("scene_04.png", detector)
    bd.annotate_order(blocks, task)
    order = {b.color: b.order for b in blocks}
    check("scene_04 的抓取顺序 = 绿1 浅蓝2 黄3", order == {"绿": 1, "浅蓝": 2, "黄": 3}, f"实际 {order}")

    # ── 4. 非法任务码要被挡住（不能瞎猜） ──
    print("\n[4] 非法任务码必须报错")
    for bad, why in [("156+123+516", "只有三组"),
                     ("156+123+516+789", "出现 7/8/9"),
                     ("155+123+516+231", "第一批颜色重复")]:
        try:
            bd.parse_taskcode(bad)
            check(f"拒绝 {bad}（{why}）", False, "居然没报错")
        except ValueError as e:
            check(f"拒绝 {bad}（{why}）", True, str(e)[:40])

    # ── 5. 没有转盘的画面：不许乱报物料 ──
    print("\n[5] 没有转盘 -> 0 个物料")
    room = os.path.join(SAMPLES, "cam_room.png")
    if os.path.exists(room):
        blocks, info = detect_file("cam_room.png", detector)
        check("真实房间画面不报物料", len(blocks) == 0, f"实际 {len(blocks)} 个，转盘 R={info.get('radius')}")
    else:
        blocks, info = detector.detect(ms._background(640, 480))
        check("纯桌面背景不报物料", len(blocks) == 0, f"实际 {len(blocks)} 个")

    # ── 6. 合成演示画面：转 4 个角度都得数出 3 个 ──
    print("\n[6] 合成画面（转盘转动）")
    for orbit in (0, 90, 180, 270):
        frame, infos = ms.make_scene(["红", "黄", "浅蓝"], orbit_deg=orbit, seed=20 + orbit)
        blocks, _ = detector.detect(frame)
        got = sorted(b.color for b in blocks)
        check(f"orbit={orbit}° 应为 红/浅蓝/黄", got == sorted(["红", "浅蓝", "黄"]), f"实际 {'/'.join(got)}")

    # ── 7. 结果能落成 JSON（给主控程序读） ──
    print("\n[7] 结果落盘")
    blocks, _ = detect_file("scene_02.png", detector)
    bd.annotate_order(blocks, bd.parse_taskcode("521+123+215+231"))
    path = os.path.join(OUT, "test_blocks.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"count": len(blocks), "blocks": [b.as_dict() for b in blocks]}, f,
                  ensure_ascii=False, indent=2)
    with open(path, encoding="utf-8") as f:
        back = json.load(f)
    check("JSON 写得进也读得出", back["count"] == 3 and len(back["blocks"]) == 3, path)

    # ── 汇总 ──
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{'=' * 56}\n通过 {passed}/{len(results)} 项")
    if passed != len(results):
        print("失败项：")
        for name, ok, detail in results:
            if not ok:
                print(f"  ✗ {name}  {detail}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
