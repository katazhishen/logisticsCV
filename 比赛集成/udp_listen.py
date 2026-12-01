#!/usr/bin/env python3
"""收读码节点用 UDP 发出来的结果（没装 ROS 2 时用这个验证）。

一个终端跑：
    python3 qr_ros2_node.py --cam /dev/video0 --budget 40 --udp 127.0.0.1:9999
另一个终端跑：
    python3 udp_listen.py --port 9999

注意：UDP 不保证送达，只适合"本机/同网段调试"。真上车时建议：
  - 要么用 ROS 2 话题（可靠传输）；
  - 要么就靠 `latest.json` 落盘 + 主控直接读文件（最简单、最不会出错）。
"""

import argparse
import json
import socket


def main():
    ap = argparse.ArgumentParser(description="收读码结果的 UDP 小工具")
    ap.add_argument("--port", type=int, default=9999)
    ap.add_argument("--host", type=str, default="0.0.0.0")
    ap.add_argument("--once", action="store_true", help="收到一条就退出")
    ap.add_argument("--timeout", type=float, default=0, help="多少秒没数据就退出（0=一直等）")
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.host, args.port))
    if args.timeout:
        sock.settimeout(args.timeout)
    print(f"[监听] {args.host}:{args.port}   等读码节点的结果…（Ctrl+C 退出）")

    n = 0
    try:
        while True:
            data, addr = sock.recvfrom(65535)
            n += 1
            try:
                j = json.loads(data.decode("utf-8"))
            except json.JSONDecodeError:
                print(f"[#{n}] 收到非 JSON 数据（{len(data)} 字节）")
                continue
            if j.get("ok"):
                print(f"[#{n}] 任务码 {j.get('text')}   级别 {j.get('decode_level')}   "
                      f"{j.get('decode_ms')}ms   距离 {j.get('distance_mm')}mm   "
                      f"锁存={j.get('locked')}")
                task = j.get("task")
                if task:
                    print(f"      {task.get('summary')}")
                elif j.get("task_error"):
                    print(f"      [任务码不合法] {j.get('task_error')}")
            else:
                print(f"[#{n}] 这一帧没读到码")
            if args.once:
                break
    except socket.timeout:
        print(f"[超时] {args.timeout} 秒内没有新数据，共收到 {n} 条")
    except KeyboardInterrupt:
        print("\n[退出]")
    finally:
        sock.close()


if __name__ == "__main__":
    main()
