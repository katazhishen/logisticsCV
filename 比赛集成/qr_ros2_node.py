#!/usr/bin/env python3
"""把"读二维码"接成 ROS 2 节点（智能搬运赛项用）。

为什么单独写脚本、而不是做成 ament 包：
  赛场上你只需要"开机 → 一条命令 → 话题里有数据"，用不到 colcon build 那一套。
  装了 ROS 2 的机器上 `python3 qr_ros2_node.py` 就能跑；
  没装 ROS 2 的机器上自动进"试跑模式"，只打印不发话题，照样能验证读码对不对。

它做的事：
    摄像头 → 九级流水线找码 → 连续 N 帧一致才认账 → 解析任务码 → 发话题 + 落盘

三个为"比赛"加的机制（都能关掉，默认开着）：
  1. --latch            读到第一个合法任务码就**锁死**，后面的误读不再覆盖（比赛只按一次启动键）
  2. --idle-after-lock  锁死之后不再解码，只按 --republish 间隔重发；CPU 从满负荷掉到 ~0
  3. --scan-every K     没看到码时每 K 帧才做一次完整解码，中间帧直接跳过（省 CPU）
  另外 --best-of 会在确认前攒的几帧里挑"码最大最清楚"的那一帧存盘，快照更好看。

没装 ROS 2 也能用：--udp 127.0.0.1:9999 会把同一份 JSON 用 UDP 广播出去
（树莓派上没 ROS 2 时，主控程序用 socket 收一下就行，不用为了发个话题去装 ROS）。

【省 CPU 的两个参数（树莓派上实测很有用）】
  树莓派 5 上"完全没有码"时九级全跑要 500ms+/帧，会拖死主循环；
  加 --budget 40 之后就稳定在 ~50ms/帧（20 fps），配合 --scan-every 3 还能再省。

发布的话题：
    /task_code        std_msgs/String   一整个 JSON（任务码 + 两批颜色/位置 + 解码级别 + 距离）
    /task_code_text   std_msgs/String   只要那一串 "156+123+516+231"，给别的节点省事
    /qr_ok            std_msgs/Bool     这一帧读到没有（做限频看门狗用）

用法：
    # 装了 ROS 2（树莓派上）
    source /opt/ros/humble/setup.bash     # 或 jazzy
    python3 qr_ros2_node.py --cam /dev/video0

    # 没装 ROS 2（笔记本上先验证）
    python3 qr_ros2_node.py --image taskcode_156123516231.png

    # 检查
    ros2 topic echo /task_code_text --once
"""

import argparse
import json
import os
import sys
import time

import cv2

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from reader import RaceQRReader, save_read                      # noqa: E402

# ── ROS 2 是可选的：没装就当"试跑模式" ─────────────────────────
try:
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile,
                           ReliabilityPolicy)
    from std_msgs.msg import Bool, String
    HAS_ROS = True
except Exception:                                                # noqa: BLE001
    HAS_ROS = False


# ══════════════════════════════════════════════════════════════
# 三个纯逻辑的小零件（不依赖 ROS、不依赖摄像头，好测）
# ══════════════════════════════════════════════════════════════
class TaskLatch:
    """任务码锁存器：连续 confirm 帧一致 → 锁定，之后不再接受新值。

    为什么要锁：比赛"一键启动"只有一次机会，车跑起来之后画面里可能又出现别的码
    （或者同一张码被读花了），这时候最怕的就是任务码被悄悄改掉。
    """

    def __init__(self, confirm=2, enabled=True):
        self.confirm = max(1, int(confirm))
        self.enabled = enabled
        self.locked_text = None       # 锁住的值；None = 还没锁
        self._candidate = None        # 当前正在确认的候选值
        self._count = 0               # 连续命中次数
        self.rejects = 0              # 锁住之后被丢弃的"想改任务码"的次数

    @property
    def locked(self):
        return self.locked_text is not None

    def confirm_count(self):
        return self._count

    def feed(self, text):
        """喂一帧的结果，返回 (状态, 确认后的值或 None)。

        状态："hit" / "holding" / "confirmed" / "rejected" / "miss"。
        """
        if self.locked:
            if text and text != self.locked_text:
                self.rejects += 1
                return "rejected", None                # 已锁定，拒绝改
            return "hit", None                         # 重复读到同一个

        if not text:
            self._candidate, self._count = None, 0
            return "miss", None

        if text == self._candidate:
            self._count += 1
        else:
            self._candidate, self._count = text, 1

        if self._count >= self.confirm:
            if self.enabled:
                self.locked_text = text                # 锁定
            return "confirmed", text
        return "holding", None


def pick_best(results):
    """在几帧候选里挑"最好的一帧"：优先码大的（近、清楚），同大小再看耗时。"""
    cands = [r for r in results if getattr(r, "text", None)]
    if not cands:
        return None
    return max(cands, key=lambda r: (round(r.side_px or 0, 1), -(r.ms or 999)))


def build_payload(res, confirm_need, streak_now, locked=False):
    """把一次识别结果整理成"给车用"的字典。字段名写清楚，方便别人读日志。"""
    ok = res is not None and getattr(res, "text", None)
    payload = {
        "ok": bool(ok),                 # 这一帧读到没有
        "stamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "confirm_need": confirm_need,   # 需要连续几帧一致
        "confirm_have": streak_now,
        "locked": locked,               # 是否已经锁死（车可以放心走了）
    }
    if not ok:
        payload["reason"] = "没有读到二维码"
        return payload
    payload.update({
        "text": res.text,               # 原始字符串，如 156+123+516+231
        "decode_level": res.level,      # 用第几级预处理读出来的（原图/中值/放大4x…）
        "decode_ms": round(res.ms, 2),
        "side_px": round(res.side_px or 0, 1),
        "distance_mm": (round(res.distance_mm) if res.distance_mm else None),
    })
    if res.task:
        payload["task"] = res.task      # 两批颜色 / 位置 / 中文摘要
    else:
        payload["task_error"] = res.task_error
    return payload


def build_argparser():
    ap = argparse.ArgumentParser(description="读码 ROS 2 节点 / 试跑模式")
    ap.add_argument("--cam", type=str, default="0", help="摄像头编号或 /dev/videoN 路径")
    ap.add_argument("--image", type=str, help="只读一张图就退出（不用摄像头）")
    ap.add_argument("--confirm", type=int, default=2, help="连续几帧一致才认账（默认 2）")
    ap.add_argument("--budget", type=float, default=40.0, help="单帧解码时间预算（毫秒）")
    ap.add_argument("--frames", type=int, default=0, help="跑够多少帧就退出（0=一直跑）")
    ap.add_argument("--out", type=str, default=os.path.join(HERE, "out"), help="结果落盘目录")
    ap.add_argument("--no-latch", action="store_true", help="不锁存（读到新的会覆盖旧的）")
    ap.add_argument("--no-idle", action="store_true", help="锁存后仍然继续解码")
    ap.add_argument("--republish", type=float, default=1.0, help="锁存后重发间隔（秒）")
    ap.add_argument("--linger", type=float, default=2.5,
                    help="退出前补发结果的时长（秒）；实测树莓派上 DDS 发现要 1~3 秒，"
                         "给少了订阅者收不到；单张图模式下标成 0 关闭")
    ap.add_argument("--scan-every", type=int, default=1,
                    help="没读到码时每 K 帧才解码一次（1=每帧都解，3=省 2/3 CPU）")
    ap.add_argument("--best-of", type=int, default=5, help="从最近几帧里挑最佳帧快照")
    ap.add_argument("--udp", type=str, default="",
                    help="把结果用 UDP 发到这个地址，例如 127.0.0.1:9999（没装 ROS 2 时用）")
    ap.add_argument("--no-window", action="store_true", help="不弹窗（本节点默认就不弹）")
    return ap


_UDP = None                             # 全局 UDP socket（--udp 时才建）


def _udp_send(payload):
    """把同一份 JSON 用 UDP 发出去。主控只要 bind 一个端口收就行。"""
    if _UDP is None:
        return
    try:
        _UDP.sendto(json.dumps(payload, ensure_ascii=False).encode("utf-8"), _UDP_DST)
    except OSError as e:                          # 网络不通不该让读码停
        print(f"[UDP 发送失败] {e}")


def _publish(pub_text, pub_json, pub_ok, res, confirm_need, streak, locked):
    """往三个话题 + UDP 上各发一次。没有 ROS 2 时只发 UDP（或什么都不发）。"""
    text = getattr(res, "text", None) if res is not None else None
    payload = build_payload(res, confirm_need, streak, locked)
    if _UDP is not None:
        _udp_send(payload)
    if pub_ok is None:                    # 没装 ROS 2
        return
    pub_ok.publish(Bool(data=bool(text)))
    if not text:
        return
    pub_text.publish(String(data=text))
    pub_json.publish(String(data=json.dumps(payload, ensure_ascii=False)))


def main(argv=None):
    args = build_argparser().parse_args(argv)

    os.makedirs(args.out, exist_ok=True)

    global _UDP, _UDP_DST
    if args.udp:
        import socket
        host, _, port = args.udp.rpartition(":")
        _UDP_DST = (host or "127.0.0.1", int(port or 9999))
        _UDP = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        print(f"[UDP] 结果会发到 {_UDP_DST[0]}:{_UDP_DST[1]}")

    reader = RaceQRReader(budget_ms=args.budget)
    latch = TaskLatch(confirm=args.confirm, enabled=not args.no_latch)
    best_buf = []                      # 最近几帧的结果，用来挑最佳快照

    # ── 帧来源：一张图 或 摄像头 ──
    cap = None
    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            print(f"[错误] 读不到图片：{args.image}")
            return 2
        frames = [frame]
        source_name = os.path.basename(args.image)
    else:
        src = args.cam if not str(args.cam).isdigit() else f"/dev/video{int(args.cam)}"
        cap = cv2.VideoCapture(src)
        if not cap.isOpened():
            print(f"[错误] 打不开摄像头 {src}")
            print('       树莓派上先跑：for d in /sys/class/video4linux/video*; '
                  'do echo -n "$d: "; cat $d/name; done')
            return 2
        frames = None
        source_name = src

    # ── ROS 2 侧：能装就装，装不上就纯打印 ──
    # 锁存值用 TRANSIENT_LOCAL：后来才启动的节点也能立刻拿到最后一次结果
    node = pub_json = pub_text = pub_ok = None
    if HAS_ROS:
        rclpy.init()
        node = Node("qr_task_node")
        latched_qos = QoSProfile(
            depth=1,
            history=HistoryPolicy.KEEP_LAST,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
        )
        pub_json = node.create_publisher(String, "task_code", latched_qos)
        pub_text = node.create_publisher(String, "task_code_text", latched_qos)
        pub_ok = node.create_publisher(Bool, "qr_ok", 10)
        print("[ROS2] 已启动，发布话题：/task_code  /task_code_text  /qr_ok")
    else:
        print("[试跑模式] 没装 ROS 2（或没 source），只打印结果，不发话题")

    print(f"[画面来源] {source_name}   连续 {args.confirm} 帧一致才认账"
          f"   锁存={'关' if args.no_latch else '开'}\n")

    index = 0
    locked_res = None                 # 锁存那一帧的结果（供重发）
    last_pub = 0.0
    decode_skipped = 0                # --scan-every 跳过的帧
    idle_skipped = 0                  # 锁存后空闲跳过的帧

    try:
        while True:
            if frames is not None:
                if index >= len(frames):
                    break
                frame = frames[index]
            else:
                ok, frame = cap.read()
                if not ok:
                    print("[警告] 摄像头没给帧，退出")
                    break
            index += 1
            if node is not None:
                rclpy.spin_once(node, timeout_sec=0)

            # ── 锁存之后：不再解码，只按间隔重发 ──
            if latch.locked and not args.no_idle:
                idle_skipped += 1
                if time.time() - last_pub >= args.republish:
                    _publish(pub_text, pub_json, pub_ok, locked_res,
                             args.confirm, latch.confirm_count(), True)
                    last_pub = time.time()
                if args.frames and index >= args.frames:
                    break
                if frames is None:
                    time.sleep(0.01)          # 别空转烧 CPU
                continue

            # ── 分频扫描：没锁存时不每帧都做完整解码 ──
            if args.scan_every > 1 and index % args.scan_every != 0:
                decode_skipped += 1
                if args.frames and index >= args.frames:
                    break
                continue

            res = reader.read(frame)          # 返回 ReadResult 或 None
            text = res.text if res is not None else None
            state, confirmed = latch.feed(text)

            if res is not None and text:
                best_buf.append(res)
                if len(best_buf) > max(1, args.best_of):
                    best_buf.pop(0)

            if state == "holding":
                print(f"[确认中] {text}  {latch.confirm_count()}/{args.confirm}")
            elif state == "rejected":
                print(f"[忽略] 已锁定 {latch.locked_text}，丢弃新的 {text}"
                      f"（累计 {latch.rejects} 次）")

            if confirmed:
                locked_res = pick_best(best_buf) or res   # 用最好看的那一帧存盘
                payload = build_payload(locked_res, args.confirm,
                                        latch.confirm_count(), latch.locked)
                print("─" * 56)
                print(f"[任务码] {payload['text']}   （{payload['decode_level']}，"
                      f"{payload['decode_ms']}ms）")
                if payload.get("task"):
                    print(f"  {payload['task']['summary']}")
                else:
                    print(f"  [警告] {payload.get('task_error')}")
                save_read(args.out, locked_res, frame)
                print(f"  已落盘 {os.path.join(args.out, 'latest.json')}"
                      f"{'  [已锁存]' if latch.locked else ''}")
                _publish(pub_text, pub_json, pub_ok, locked_res,
                         args.confirm, latch.confirm_count(), latch.locked)
                last_pub = time.time()
            else:
                _publish(pub_text, pub_json, pub_ok, res,
                         args.confirm, latch.confirm_count(), latch.locked)

            if args.frames and index >= args.frames:
                break
    except KeyboardInterrupt:
        print("\n[中断] Ctrl+C")

    if cap is not None:
        cap.release()

    # ── 退出前"挽留"一下 ──
    # 用 --image 处理单张图时，整个进程可能只活 50 毫秒；而 DDS 的节点发现是
    # 异步的，晚一步发现的订阅者会错过这唯一一条消息（实测就是"发出去没人收"）。
    # 所以退出前把最后结果再补发几遍，给订阅者留出发现窗口。
    if node is not None and locked_res is not None and args.linger > 0:
        times = 6
        for _ in range(times):
            _publish(pub_text, pub_json, pub_ok, locked_res,
                     args.confirm, latch.confirm_count(), True)
            rclpy.spin_once(node, timeout_sec=0)
            time.sleep(args.linger / times)
        print(f"[补发] 退出前把结果重发了 {times} 次（{args.linger:.1f} 秒），"
              f"防止订阅者还没发现有这个话题")

    print("\n" + reader.report())
    extra = []
    if decode_skipped:
        extra.append(f"分频跳过解码 {decode_skipped} 帧")
    if idle_skipped:
        extra.append(f"锁存后空闲跳过 {idle_skipped} 帧")
    if latch.rejects:
        extra.append(f"锁存后拒绝误读 {latch.rejects} 次")
    if extra:
        print("[省下来的] " + " | ".join(extra))
    if latch.locked:
        print(f"[锁存任务码] {latch.locked_text}")
    if node is not None:
        node.destroy_node()
        rclpy.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
