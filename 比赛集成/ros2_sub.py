#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ros2_sub.py —— 订阅读码结果的小工具（验证 /task_code 话题通不通）

它跟 `ros2 topic echo` 的区别：
  · 用的是 TRANSIENT_LOCAL 的"可靠+锁存"模式，**晚启动也能收到最后一次结果**
  · 只打印任务码和关键字段，不刷屏

用法：
    python ros2_sub.py                  # 一直挂着，每来一条打印一行
    python ros2_sub.py --once           # 收到第一条就退出（写脚本时好用）
    python ros2_sub.py --topic task_code_text   # 只看纯文本话题

注意：它必须在**装了 ROS 2 的环境**里跑。
树莓派（conda 版）：
    export MAMBA_ROOT_PREFIX=/home/kata/yes
    /home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python ros2_sub.py --once
"""

from __future__ import annotations

import argparse
import json
import sys

try:
    import rclpy
    from rclpy.node import Node
    from rclpy.qos import (DurabilityPolicy, HistoryPolicy, QoSProfile,
                           ReliabilityPolicy)
    from std_msgs.msg import String
except ImportError:                                    # pragma: no cover
    print("[错误] 这个环境里没有 rclpy。")
    print("      说明你没进 ROS 2 环境：")
    print("        Ubuntu 官方安装 → source /opt/ros/jazzy/setup.bash")
    print("        树莓派 conda 版 → micromamba run -p /home/kata/yes/envs/ros_jazzy python ros2_sub.py")
    sys.exit(1)


def build_qos() -> QoSProfile:
    """跟 qr_ros2_node.py 里发布端用的模式一致，否则匹配不上、收不到。"""
    return QoSProfile(
        depth=1,
        history=HistoryPolicy.KEEP_LAST,
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.TRANSIENT_LOCAL,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="订阅读码结果")
    ap.add_argument("--topic", default="task_code_text",
                    help="话题名（默认 task_code_text；也可用 task_code 看整份 JSON）")
    ap.add_argument("--once", action="store_true", help="收到一条就退出")
    ap.add_argument("--timeout", type=float, default=0.0,
                    help="等多少秒还没收到就退出（0 = 一直等）")
    args = ap.parse_args()

    rclpy.init()
    node = Node("qr_sub_tool")
    got = []

    def on_msg(msg) -> None:
        text = msg.data
        got.append(text)
        if args.topic.endswith("task_code") and text.strip().startswith("{"):
            # 整份 JSON：只挑几个关键字段，别刷屏
            try:
                d = json.loads(text)
                print(f"[收到] 任务码 {d.get('text')}   "
                      f"级别 {d.get('decode_level')}   {d.get('decode_ms')}ms   "
                      f"锁存 {d.get('locked')}", flush=True)
            except json.JSONDecodeError:
                print(f"[收到] {text[:120]}", flush=True)
        else:
            print(f"[收到] {text}", flush=True)

    node.create_subscription(String, args.topic, on_msg, build_qos())
    print(f"[等待] 订阅 /{args.topic.lstrip('/')} 中……（Ctrl+C 退出）", flush=True)

    import time
    t0 = time.time()
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.2)
            if args.once and got:
                break
            if args.timeout > 0 and time.time() - t0 > args.timeout:
                print(f"[超时] {args.timeout:.0f} 秒没收到任何消息", flush=True)
                break
    except KeyboardInterrupt:
        print("\n[中断]", flush=True)
    finally:
        node.destroy_node()
        rclpy.shutdown()

    if args.once:
        print("[结果]", "收到了" if got else "没收到", flush=True)
        return 0 if got else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
