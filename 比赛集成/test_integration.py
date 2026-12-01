#!/usr/bin/env python3
"""验读码节点的"比赛逻辑"，不需要 ROS 2、不需要摄像头。

跑法：
    python3 test_integration.py           # 全部
    python3 test_integration.py -v        # 打印每一项

覆盖三件事：
  1. TaskLatch  连续 N 帧一致才认账；锁存后拒绝改；未命中会清零
  2. pick_best  在几帧里挑码最大的
  3. build_payload  字段完整、能 json 序列化
最后再跑一遍真实的 9 级流水线（拿目录里的测试码图），确认端到端没坏。
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cv2                                                        # noqa: E402

from qr_ros2_node import (TaskLatch, build_payload, pick_best,    # noqa: E402
                          main as node_main)
from reader import RaceQRReader                                   # noqa: E402

VERBOSE = "-v" in sys.argv
passed, failed = 0, 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name}   {detail}")


class FakeResult:
    """假的结果对象，用来测 pick_best / build_payload。"""

    def __init__(self, text="156+123+516+231", side_px=80.0, ms=5.0, level="原图"):
        self.text = text
        self.side_px = side_px
        self.ms = ms
        self.level = level
        self.distance_mm = None
        self.polygon = None
        self.warped = None
        self.warped_bin = None
        self.task = None
        self.task_error = None


def test_latch():
    print("\n[1] TaskLatch 锁存器")

    # 1.1 连续两帧一致才确认
    lt = TaskLatch(confirm=2)
    s1 = lt.feed("156+123+516+231")
    s2 = lt.feed("156+123+516+231")
    check("第 1 帧不确认（holding）", s1 == ("holding", None), str(s1))
    check("第 2 帧确认", s2 == ("confirmed", "156+123+516+231"), str(s2))
    check("确认后已锁存", lt.locked is True)

    # 1.2 锁存后拒绝别的码
    s3 = lt.feed("234+312+145+321")
    check("锁存后拒绝改任务码", s3 == ("rejected", None), str(s3))
    check("拒绝次数记上了", lt.rejects == 1, str(lt.rejects))

    # 1.3 锁存后重读同一个值不算错
    s4 = lt.feed("156+123+516+231")
    check("锁存后重读同值 ok", s4 == ("hit", None), str(s4))

    # 1.4 中间断一帧要重新数
    lt2 = TaskLatch(confirm=2)
    lt2.feed("156+123+516+231")
    lt2.feed(None)                       # 漏一帧
    st, val = lt2.feed("156+123+516+231")
    check("漏帧后重新计数（不确认）", val is None, str((st, val)))
    st2, val2 = lt2.feed("156+123+516+231")
    check("再连续两帧才确认", val2 == "156+123+516+231", str((st2, val2)))

    # 1.5 confirm=1 时一帧就认（现场赶时间用）
    lt3 = TaskLatch(confirm=1)
    check("confirm=1 立刻确认", lt3.feed("365+251+436+152")[1] == "365+251+436+152")

    # 1.6 关掉锁存：确认后仍可被覆盖
    lt4 = TaskLatch(confirm=1, enabled=False)
    lt4.feed("156+123+516+231")
    st, val = lt4.feed("234+312+145+321")
    check("--no-latch 时允许覆盖", val == "234+312+145+321" and not lt4.locked,
          str((st, val)))


def test_pick_best():
    print("\n[2] pick_best 挑最佳帧")
    a, b, c = FakeResult(side_px=70), FakeResult(side_px=155), FakeResult(side_px=100)
    best = pick_best([a, b, c])
    check("选码最大的那帧", best is b, f"选中 {best.side_px}")
    check("空列表返回 None", pick_best([]) is None)
    check("跳过没有文字的帧",
          pick_best([FakeResult(text=None), c]) is c)


def test_payload():
    print("\n[3] build_payload 字段")
    p = build_payload(FakeResult(), 2, 2, locked=True)
    check("带 text", p["text"] == "156+123+516+231")
    check("带 locked 标记", p["locked"] is True)
    check("能 json 序列化", json.dumps(p, ensure_ascii=False) is not None)
    p2 = build_payload(None, 2, 0)
    check("没读到时有 reason", p2["ok"] is False and "reason" in p2)


def test_pipeline_real_image():
    print("\n[4] 端到端：真读一张图")
    img = os.path.join(HERE, "taskcode_156123516231.png")
    frame = cv2.imread(img)
    check("测试码图存在", frame is not None, img)
    if frame is None:
        return
    reader = RaceQRReader(budget_ms=40.0)
    res = reader.read(frame)
    check("读到任务码", res is not None and res.text == "156+123+516+231",
          getattr(res, "text", None))
    check("解析出两批", bool(res and res.task), getattr(res, "task_error", None))
    if res and res.task:
        check("第一批颜色 3 个", len(res.task["batch1"]["colors"]) == 3)


def test_node_cli():
    print("\n[5] 命令行：--image 跑一遍真流程（含锁存）")
    img = os.path.join(HERE, "taskcode_156123516231.png")
    rc = node_main(["--image", img, "--confirm", "1", "--out",
                    os.path.join(HERE, "out", "_test")])
    check("退出码 0", rc == 0, str(rc))
    latest = os.path.join(HERE, "out", "_test", "latest.json")
    check("写出 latest.json", os.path.exists(latest), latest)
    if os.path.exists(latest):
        with open(latest, encoding="utf-8") as f:
            data = json.load(f)
        check("latest.json 里的任务码正确",
              data.get("text") == "156+123+516+231", str(data.get("text")))


if __name__ == "__main__":
    print("=" * 56)
    print("读码节点逻辑自测（不需要 ROS 2）")
    print("=" * 56)
    test_latch()
    test_pick_best()
    test_payload()
    test_pipeline_real_image()
    test_node_cli()
    print("\n" + "=" * 56)
    print(f"通过 {passed} 项，失败 {failed} 项")
    print("=" * 56)
    sys.exit(0 if failed == 0 else 1)
