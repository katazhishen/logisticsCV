#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两颗摄像头的分工表（按「摄像头名字」匹配，不按编号）。

为什么按名字不按编号：
    同一个摄像头插不同的 USB 口、或者两台机器上，/dev/videoN 的编号会变；
    但 `/dev/videoN` 背后的名字（比如 "HJ USB 2.0 Camera"）是硬件报的，不会变。
    所以分工表里写名字，程序启动时自己去列表里找。

两个角色（cameras.json 里的 key）：
    scan   = 摄像头 1：寻路 + 扫码    （比赛读码程序默认用这个）
    vision = 摄像头 2：识物 + 定位 + 放置（比赛识物程序默认用这个）

标定参数按分辨率区分：同一个摄像头在 640x480 和 1920x1080 下的内参不一样，
cameras.json 里 params 字典的 key 就是 "宽x高"，程序按当前分辨率挑最合适的那份；
没有完全匹配的就退到任意一份（Undistorter 会自己按比例折算，工程上够用）。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "cameras.json")


def load():
    """读分工表；文件坏了/不存在就返回空字典（绝不因为配置问题让程序起不来）。"""
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def role_config(role):
    """取某个角色的配置，取不到就返回空字典。"""
    return load().get(role) or {}


def role_alias(role):
    """角色的人话说明，比如 'cam1（寻路 + 扫码）'。"""
    return role_config(role).get("alias") or role


def pick_camera(role, cameras):
    """在 {设备路径: '名字 @宽x高'} 里按名字找这颗摄像头，找不到返回 None。"""
    want = (role_config(role).get("camera") or "").strip().lower()
    if not want:
        return None
    for path, name in cameras.items():
        if want in str(name).lower():
            return path
    return None


def pick_params(role, width, height):
    """挑和当前分辨率最匹配的标定文件，返回 (路径, '宽x高')；一个都没有返回 (None, None)。"""
    cfg = role_config(role).get("params") or {}
    exact = f"{width}x{height}"
    # 先找完全匹配的，再按字典顺序退而求其次
    for key in [exact] + [k for k in cfg if k != exact]:
        path = os.path.join(HERE, cfg[key])
        if os.path.isfile(path):
            return path, key
    return None, None


def describe_all(cameras=None):
    """打印分工总览（--list-cameras 和文档里都用它）。"""
    table = load()
    lines = []
    for role in ("scan", "vision"):
        cfg = table.get(role) or {}
        if not cfg:
            continue
        name = cfg.get("camera") or "?"
        params = cfg.get("params") or {}
        found = ""
        if cameras is not None:
            path = pick_camera(role, cameras)
            found = f"  → 现在插着 {path}" if path else "  → 现在没插"
        lines.append(f"  {role:7s} {cfg.get('alias', '')}")
        lines.append(f"          名字匹配：{name}{found}")
        for size, fname in params.items():
            mark = "✓" if os.path.isfile(os.path.join(HERE, fname)) else "缺"
            lines.append(f"          {size:9s} {fname} [{mark}]")
    return lines


if __name__ == "__main__":
    print("两颗摄像头的分工（camera_calib/cameras.json）：")
    for line in describe_all():
        print(line)
