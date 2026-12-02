# 比赛集成：把"读码"接进 ROS 2

这个文件夹只做一件事：**摄像头看到任务码 → 解析成四组数字 → 用 ROS 2 话题发出去**。
它不碰电机、不碰底盘，读码归读码，走车归走车 —— 这条边界很重要，出问题好定位。

## 1. 里面有什么

| 文件 | 作用 |
|---|---|
| `qr_ros2_node.py` | 主程序。装了 ROS 2 就发话题；没装就自动进"试跑模式"，只打印结果 |
| `reader.py` | 读码内核（九级流水线 + 透视对齐 + 任务码解析 + 落盘） |
| `taskcode_156123516231.png` | 一张测试码（内容 `156+123+516+231`，命题原文的例子） |
| `udp_listen.py` | 收结果的 UDP 小工具（没装 ROS 2 时用它验证） |
| `test_integration.py` | 自测 24 项（锁存/挑最佳帧/字段/端到端），不需要 ROS 2、不需要摄像头 |
| `ros2_setup.md` | **树莓派上装 ROS 2 的全过程**（为什么 apt 装不了、conda 怎么装、踩过的 5 个坑） |
| `out/` | 运行后自动生成：`latest.json`（给主控程序读）、快照、对齐图 |

发布的话题：

| 话题 | 类型 | 内容 |
|---|---|---|
| `/task_code_text` | `std_msgs/String` | 只要那一串，例如 `156+123+516+231` |
| `/task_code` | `std_msgs/String` | 一整个 JSON（任务码 + 两批颜色/位置 + 解码级别 + 距离） |
| `/qr_ok` | `std_msgs/Bool` | 这一帧读到没有（做看门狗用） |

## 1.5 以后怎么改代码（笔记本写、树莓派跑）

**不用在树莓派上写代码。** 分工是这样：

| 在哪 | 干什么 | 为什么 |
|---|---|---|
| **笔记本**（Ubuntu） | 写代码、开窗口调试算法、跑自测 | 屏幕大、有补全、性能快 10 倍 |
| **树莓派** | 只负责"跑"——接摄像头、接 STM32、比赛时上车 | 它是执行端，不是开发端 |
| **运行环境** | 两边各有一套 Python，但**代码是同一份** | `reader.py` 在笔记本系统 python 能跑，在树莓派 conda 环境也能跑 |

### 三种同步方式，选一种就行

**方式 1（推荐）：改完一条命令推过去**

```bash
cd ~/Desktop/logisticsCV/比赛集成
./sync_to_pi.sh            # 推代码到树莓派 ~/qr_task
./sync_to_pi.sh --run      # 推完顺便跑一次离线自测
```

（已经帮你配好免密登录，不用输密码。IP 变了就 `PI=kata@192.168.43.15 ./sync_to_pi.sh`）

推过去之后在树莓派上跑：

```bash
ssh kata@kataraspberrypi.local
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python qr_ros2_node.py --cam /dev/video0 --budget 40
```

**方式 2：VS Code 远程编辑（想"像在树莓派上写"就用这个）**

VS Code 装 `Remote - SSH` 插件 → `Ctrl+Shift+P` → `Remote-SSH: Connect to Host`
→ 输入 `kata@kataraspberrypi.local`。之后左边文件树就是树莓派的磁盘，
双击就能改，保存即生效，终端也在树莓派上。

**方式 3：直接在树莓派上 vim / nano 改** —— 能行，但屏幕小、没补全，不推荐。

### SSH 配置（已写好，在 `~/.ssh/config`）

```sshconfig
Host pi
    HostName kataraspberrypi.local        # mDNS 名字：热点换了 IP 也不用改
    User kata
    IdentityFile ~/.ssh/id_ed25519        # 免密密钥（已装到树莓派）
    IdentitiesOnly yes
    SendEnv -LC_ALL -LANG
    SetEnv LC_ALL=C.UTF-8                 # 树莓派没有 en_US.UTF-8，不发会刷警告
    ServerAliveInterval 30                # 热点容易掉线，自动保活
    TCPKeepAlive yes

Host rpi5-ip
    HostName 192.168.43.15                # mDNS 不好使时用这个
    …（其余同上）
```

于是以后只需要敲 `ssh pi`，不用输密码、不用记 IP。
`./sync_to_pi.sh` 默认也用这个别名。

### VS Code 怎么连（你已经装了 Remote-SSH）

1. `Ctrl+Shift+P` → 输入 `Remote-SSH: Connect to Host` → 选 **`pi`**（列表里只有它和备胎 `rpi5-ip`）
2. 第一次连会在树莓派上下载 VS Code Server（约 150 MB，热点下 1~2 分钟）
3. 连上后左下角显示 `SSH: pi`，此时：
   - 左边文件树 = 树莓派的磁盘（打开 `/home/kata/qr_task`）
   - 终端 = 树莓派的终端（`micromamba run -p /home/kata/yes/envs/ros_jazzy python …` 直接能用）
   - 装插件要点"**在 SSH: pi 上安装**"（Python、Pylance）

> 建议：**算法在笔记本本地窗口调试**（快 10 倍），**只有要接硬件时才 Remote-SSH 到 Pi**。

### 一句话记住

> **笔记本是写字台，树莓派是工作现场。**
> 在写字台上把东西写好、试好，再搬到工作现场用。

---

## 2. 第一步：先在笔记本上验证（不用树莓派）

```bash
cd ~/Desktop/logisticsCV/比赛集成
python3 qr_ros2_node.py --image taskcode_156123516231.png --confirm 1
```

如果机器上**还没有 ROS 2**（比如现在的树莓派），可以顺手让它用 UDP 把结果发出来，
主控程序用 socket 收一下就行 —— 不用为了发个话题去装整套 ROS：

```bash
python3 qr_ros2_node.py --image taskcode_156123516231.png --confirm 1 --udp 127.0.0.1:9999
```

看到下面这些就说明读码逻辑是好的（不发话题，因为笔记本没装 ROS 2）：

```
[试跑模式] 没装 ROS 2（或没 source），只打印结果，不发话题
────────────────────────────────────────
[任务码] 156+123+516+231   （原图，15.07ms）
  第一批：颜色顺序 红-黑-浅蓝，位置 1-2-3
  第二批：颜色顺序 黑-红-浅蓝，位置 2-3-1
```

## 3. 第二步：装依赖（树莓派 5 / Debian 13 实测）

先看清系统（**这一步决定后面装什么**）：

```bash
lsb_release -a && python3 --version && uname -m
```

本机实测：`Debian GNU/Linux 13 (trixie)` / `Python 3.13.5` / `aarch64` / 内存 8G。
装依赖（已在这台机器上跑通）：

```bash
sudo apt update
sudo apt install -y python3-opencv          # OpenCV 4.10.0（apt 版，arm64 直接装）
sudo apt install -y libzbar0t64             # ⚠ Debian 13 叫这个名字，没有 libzbar0
pip3 install --break-system-packages pyzbar qrcode
```

三个必须知道的坑：

| 坑 | 说明 |
|---|---|
| `libzbar0` 装不上 | Debian 13 改名叫 **`libzbar0t64`**（64 位 time_t 迁移）。本机已装 0.23.93-8 |
| PEP 668 报错 | Debian 13 的 pip 默认禁止装到系统目录，必须加 `--break-system-packages` |
| OpenCV 用 apt 版 | 不要 `pip install opencv-python`（arm64 上要编很久且容易和系统库打架） |

### ROS 2 怎么办（重点 —— 已经装好了）

**Debian 13 没有官方 ROS 2 apt 源**（我查过：`packages.ros.org` 的 trixie 源里只有 78 个
构建工具包，一个 `ros-jazzy-*` 运行库都没有）。所以装的是 **conda 版（RoboStack）**：

| 方案 | 状态 | 说明 |
|---|---|---|
| **conda / RoboStack（已在树莓派装好）** | ✅ 已装完 | 环境名 `ros`，2.2 GB，199 个包，实测能发话题 |
| `--udp` 不用 ROS 2 | ✅ 随时可用 | 话题变成 UDP 包，主控怎么接都行 |
| Docker 官方镜像 | ⏸ 备选 | 网络下 GitHub/Docker Hub 基本不通，暂不考虑 |
| 重刷 Ubuntu 24.04 + 官方 apt | ⏸ 备选 | 最正统，但要重装系统 |

完整安装过程、验证命令、踩过的 5 个坑都写在 **`ros2_setup.md`**，出问题先看那篇。

在树莓派上用 ROS 2 就记这一行：

```bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy <任意 ros2 命令或 python 脚本>
```

所以下面第 4 节给了**两条路**：A 路（UDP，不依赖 ROS 2）和 B 路（ROS 2 话题）。

## 4. 第三步：把读码节点跑起来

```bash
# 1) 拷代码（U 盘 / scp / git 都行；我这次是直接 scp 到 ~/qr_task）
mkdir -p ~/qr_task && cd ~/qr_task
# 需要这三个文件：qr_ros2_node.py  reader.py  taskcode_156123516231.png

# 2) 先离线验证（不需要摄像头、不需要 ROS 2）
python3 qr_ros2_node.py --image taskcode_156123516231.png --confirm 1

# 3) 看摄像头有哪些（树莓派上编号不固定）
for d in /sys/class/video4linux/video*; do echo -n "$d: "; cat $d/name; done

# 4) A 路：开摄像头 + UDP 发结果（没有 ROS 2 也用这个）
python3 qr_ros2_node.py --cam /dev/video0 --budget 40 --udp 127.0.0.1:9999

# 5) B 路：走 ROS 2 话题（conda 环境里）
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python qr_ros2_node.py --cam /dev/video0 --budget 40
```

**摄像头（已实测）**：树莓派上插的 USB 摄像头是 `/dev/video0` = `HD Camera`
（另有一个 `video1` 是它的元数据节点，OpenCV 打不开是正常的）。
注意 **首帧往往是全黑的**（自动曝光还没稳定），先读 10~15 帧丢掉再用。

## 5. 第四步：检查（三个终端）

```bash
# 终端 A：看有哪些话题
ros2 topic list

# 终端 B：看数据真的来了（把码举到镜头前）
ros2 topic echo /task_code_text

# 终端 C：看频率与是否掉线
ros2 topic hz /qr_ok
```

**没有 ROS 2 时**（A 路）就用 UDP 检查：

```bash
# 终端 1：读码节点（把结果发到本机 9999 端口）
python3 qr_ros2_node.py --cam /dev/video0 --budget 40 --udp 127.0.0.1:9999

# 终端 2：收结果（这个工具就在本目录）
python3 udp_listen.py --port 9999
```

本机实测收到长这样：

```
[#1] 任务码 156+123+516+231   级别 原图   6.42ms   距离 562mm   锁存=True
     第一批：颜色顺序 红-黑-浅蓝，位置 1-2-3
```

判断标准：

- `/task_code_text` 打印出 `156+123+516+231` → **读码通了**；
- `ros2 topic hz /qr_ok` 有稳定频率（读码循环在跑）→ 节点没卡死；
- 一直没数据 → 先看终端里有没有 `[确认中] … 1/2`（说明读到了但没连续两帧，把码拿稳一点）。

## 6. 第五步：和车接起来（职责边界）

按仓库 `docs/ros_bridge.zh-CN.md` 的架构：

```
[本节点] /task_code_text  ──►  [你的主控节点]  ──►  /cmd_vel_nav
                                     │
                                     └─ 读 latest.json 里的两批颜色/位置
```

- 读码节点**只发布，不控车**；
- 没有 ROS 2 时，主控直接读 `out/latest.json`（最稳），或收 UDP（最省事）；
- 主控节点拿到任务码后决定走法，最后仍走仓库约定链路：`/cmd_vel_nav → navigation_safety_gate → /cmd_vel → bridge → CAN FD → STM32`；
- 这样即使读码节点崩了，车也只是"没任务"，不会乱跑。

## 6.5 树莓派 5 实测数据（重要：性能比笔记本差 10 倍）

同一份代码，两个平台各量一遍（640×480，单位 ms）：

| 级别 | 笔记本 | 树莓派 5 |
|---|---:|---:|
| 原图 | 2.0 | 14.7 |
| 中值 | 1.9 | 7.5 |
| 中心2x | 1.5 | 10.7 |
| 反色 | 2.0 | 16.9 |
| OTSU | 2.4 | **66.5** |
| CLAHE | 2.2 | **58.4** |
| 放大2x | 9.2 | 42.8 |
| 放大4x | 26.3 | **134.5** |
| 三次4x | 26.0 | 136.8 |
| 九级全跑 | 82 | **489** |

三条结论（都已改进到代码里）：

1. **`--budget` 是必须的**。不设预算时，画面里没有码 → 九级全跑 → 560ms/帧（不到 2 fps），
   主循环直接卡死。设 `--budget 40` → **50ms/帧（20 fps）**，`--budget 25` → 33ms（30 fps）。
2. **流水线顺序已按"实测耗时"重排**（原图 → 中值 → 中心2x → 反色 → OTSU → CLAHE → 放大2x → 放大4x → 三次4x）。
   因为树莓派上 OTSU/CLAHE 意外地贵（二值化后的图让 zbar 追假边），放到后面能先跑完便宜的四级。
3. **有码时很快**：290×290 的码 4.4ms，640×480 里 100px 的小码 8.2ms —— 所以"耗不耗时"取决于
   "有没有码"，不是"图多大"。

## 7. 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `打不开摄像头 /dev/video0` | 编号不对（树莓派上不一定是 0） | `for d in /sys/class/video4linux/video*; do echo -n "$d: "; cat $d/name; done` 看名字再选 |
| `ImportError: libzbar.so.0` | 缺 C 库 | `sudo apt install libzbar0` |
| `ModuleNotFoundError: rclpy` | 没 `source` | `source /opt/ros/humble/setup.bash` |
| 话题列表里没有 `/task_code_text` | 还在"试跑模式"（rclpy 没装上） | 看启动那行打印的是 `[ROS2] 已启动` 还是 `[试跑模式]` |
| 读到了但不确认 | 手抖，两帧内容不一致 | 码放稳；或 `--confirm 1`（会更容易误读） |
| 树莓派很烫/卡 | 读码循环占满 CPU | 加预算：`--budget 30`，或 `--frames` 限定帧数调试 |

## 8. 和仓库的关系（借了哪些思路）

| 仓库里的做法 | 本文件夹的对应实现 |
|---|---|
| 协议分层（Linux 只算、STM32 管安全） | 读码只发布结果，不直接发速度 |
| 遥测/命令各自有 ID、有新鲜度检查 | `/qr_ok` 给主控做看门狗；结果带时间戳 |
| `protocol_v1.md` 的"版本/长度/字段严格校验" | `parse_taskcode()` 对四组三位数做正则 + 语义双重校验 |
| `straight_obstacle_stop_demo` 的"演示节点单独跑" | 本节点也能单独跑（`--image` 离线验证） |

## 9. 下一步（不急，按顺序来）

1. 树莓派上把 `/task_code_text` 打通（本文档第 5 步）；
2. 把码打印成 A4（`比赛读码/gen_codes.py` 生成的 `codes/a4_*.png`，100% 缩放打印，量一下红线是不是 90mm）；
3. 加"读到一次就锁存"：比赛只按一次启动键，读到之后不该被后续误读覆盖；
4. 再接 `/cmd_vel_nav`。
