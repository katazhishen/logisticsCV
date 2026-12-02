# 在树莓派上装 ROS 2 Jazzy —— 全过程记录（2026-11-29 实测）

这篇是我在你这台树莓派上实际做过的每一步，包括走过的弯路。
照着敲能复现；出问题直接跳到文末「常见问题」。

---

## 0. 一句话结论

> **Debian 13（trixie）上用 apt 装不了 ROS 2 的官方二进制包。**
> 用 **conda（RoboStack）** 装 ROS 2 Jazzy。

### 当前树莓派上的实际状态（2026-12-01 重装系统后，已实测）

| 项目 | 位置 / 值 |
|---|---|
| Miniconda | `/home/kata/yes`（conda 26.9.4，从**清华镜像**装的 aarch64 版） |
| 视觉环境 | `/home/kata/yes/envs/OpenCV_Linux/bin/python` → Python 3.11.18、cv2 5.0.0、numpy 2.4.6、Pillow 12.3.0、pyzbar、qrcode、matplotlib 3.11.2 |
| ROS 2 环境 | `/home/kata/yes/envs/ros_jazzy` → Python 3.14.10、**199 个 ROS 包**、rclpy 正常 |
| ROS 环境里也装了 | cv2 5.0.0、numpy 2.5.5、Pillow 13.0.0、pyzbar、qrcode（让读码节点能直接发话题） |

**两条命令就能用**（不必每次 activate）：

```bash
# 视觉 / 读码 / 识物
/home/kata/yes/envs/OpenCV_Linux/bin/python 你的脚本.py

# ROS 2（必须经 micromamba run；直接跑 ~/yes/envs/ros_jazzy/bin/ros2 会报 AMENT_PREFIX_PATH 未设置）
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy ros2 pkg list | wc -l     # → 199
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy bash -c 'cd 目录 && python3 qr_ros2_node.py --image xxx.png --confirm 1 --linger 3'
```

**已端到端验证**：`qr_ros2_node.py` 发布 `/task_code_text` → `ros2_sub.py` 收到 `156+123+516+231` ✓

<details>
<summary>重装时用的完整命令（照抄可复现）</summary>

```bash
# 1) Miniconda（清华镜像，实测 3.5 MB/s）
curl -fsSL -o /tmp/miniconda.sh https://mirrors.tuna.tsinghua.edu.cn/anaconda/miniconda/Miniconda3-latest-Linux-aarch64.sh
bash /tmp/miniconda.sh -b -p ~/yes

# 2) 源配置（关键：default_channels 置空，否则 conda 26 会去拉 repo.anaconda.com 的 terms.json 并卡死）
cat > ~/.condarc <<'YAML'
channels:
  - conda-forge
default_channels: []
channel_alias: https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud
custom_channels:
  robostack-jazzy: https://conda.anaconda.org
show_channel_urls: true
always_yes: true
YAML

# 3) 视觉环境 OpenCV_Linux
~/yes/bin/conda create -n OpenCV_Linux --override-channels -c conda-forge python=3.11 zbar
~/yes/envs/OpenCV_Linux/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  opencv-python==5.0.0.93 opencv-contrib-python==5.0.0.93 numpy==2.4.6 Pillow==12.3.0 pyzbar==0.1.9 qrcode==8.2 matplotlib

# 4) ROS 2 环境：conda 拉 robostack 的 repodata 会 SSL 断流，用 micromamba 才稳
curl -fsSL -o /tmp/mm.tar.bz2 https://micro.mamba.pm/api/micromamba/linux-aarch64/latest
mkdir -p /tmp/mm && tar -xjf /tmp/mm.tar.bz2 -C /tmp/mm && cp /tmp/mm/bin/micromamba ~/yes/bin/
~/yes/bin/micromamba create -y -r ~/yes -p ~/yes/envs/ros_jazzy ros-jazzy-ros-base
# 若中途 SSL 报错留下残缺环境（bin 里 0 个文件）：rm -rf ~/yes/envs/ros_jazzy 再跑一遍即可

# 5) ROS 环境补视觉依赖，好让读码节点直接发话题
~/yes/envs/ros_jazzy/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  opencv-python==5.0.0.93 pyzbar qrcode Pillow numpy
```
</details>

<details>
<summary>历史记录：第一版装在 /home/kata/micromamba-root（2.2 GB）；2026-12 重装系统后改到 ~/yes，环境名 ros → ros_jazzy</summary>

重装系统后改成了 conda + `~/yes`，与环境路径 `/home/kata/yes/envs/OpenCV_Linux` 保持一致。
下面第 1~9 节是最初那版的完整记录，**原理和坑仍然有效**，只是路径不同。
</details>

---

## 1. 为什么 apt 装不了（证据）

ROS 2 官方的 apt 源只对 **Ubuntu** 发二进制包。看它的仓库索引就知道：

```bash
# 这个 URL 是存在的（说明它确实认识 trixie）
curl -sI http://packages.ros.org/ros2/ubuntu/dists/trixie/Release | head -3
# → HTTP/1.1 200 OK  ...  ROS trixie Debian Repository

# 但里面到底有什么包？
curl -s http://packages.ros.org/ros2/ubuntu/dists/trixie/main/binary-arm64/Packages.gz \
  | gunzip | grep '^Package:' | wc -l
# → 78
```

这 78 个包里全是**构建工具**：

```
python3-colcon-common-extensions   python3-rosdep      ros-dev-tools
ros2-apt-source                    rti-connext-dds-*   ...
```

**一个 `ros-jazzy-*` 运行库都没有**。所以 `sudo apt install ros-jazzy-ros-base`
在这台机器上只会报"找不到软件包"。

ROS 官网对 Debian 只给了两条路：**Docker 镜像** 或 **源码编译**。
前者要装 Docker + 拉镜像（GitHub/Docker Hub 在这网络下基本不通），
后者要编译好几小时、还得处理 Python 3.13 的兼容问题。

**第三条路（我采用的）：RoboStack —— conda 打包的 ROS 2。**
好处是纯下载、不编译、能整包删除；坏处是"非官方路径"，网上搜到的答案大多是 Ubuntu 的。

---

## 2. 装完之后的实际情况

| 项目 | 值 |
|---|---|
| 机器 | Raspberry Pi 5 Model B Rev 1.1 |
| 系统 | Debian GNU/Linux 13 (trixie)，内核 6.18.50+rpt-rpi-2712 |
| ROS 2 版本 | Jazzy（RoboStack 打包） |
| 环境位置 | `/home/kata/yes/envs/ros_jazzy` |
| 环境大小 | **2.2 GB**（整个 micromamba 目录 3.8 GB，含下载缓存） |
| 包数量 | **199 个** ROS 2 包 |
| 环境里的 Python | 3.14.10 |
| 带的核心组件 | `rclpy`、`tf2_ros`、`ros2topic/node/bag/launch/param/run...`、`rosbag2` |
| **没有的** | `nav2_*`（导航）、`slam_toolbox`、`cartographer`、`rviz2` |

> ⚠ 注意最后一行：`ros-jazzy-ros-base` 只是**基础通信层**。
> 导航/建图/可视化要另外装（见第 6 节）。

---

## 3. 一次性安装步骤（我已经做完了，这里留档）

### 3.1 装 micromamba（conda 的轻量版，不需要 Anaconda）

```bash
cd /home/kata
curl -sL -o /tmp/mm.tar.bz2 \
  "https://micro.mamba.pm/api/micromamba/linux-aarch64/latest"
mkdir -p /tmp/mmx && tar -xjf /tmp/mm.tar.bz2 -C /tmp/mmx
cp /tmp/mmx/bin/micromamba /home/kata/yes/bin/micromamba && chmod +x /home/kata/micromamba
/home/kata/yes/bin/micromamba --version      # → 2.10.0
```

### 3.2 配置镜像（**关键一步**，不配会卡死）

`.mambarc` 的内容（已写在 `/home/kata/.mambarc`）：

```yaml
channels:
  - robostack-jazzy
  - conda-forge
channel_alias: https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud
custom_channels:
  robostack-jazzy: https://conda.anaconda.org
show_channel_urls: true
```

为什么这么配：

| 频道 | 来源 | 实测速度 |
|---|---|---|
| `conda-forge` | 清华镜像 | **1.8 MB/s** ✅ |
| `robostack-jazzy` | 官方 anaconda.org（清华没有这个频道，404） | 0.4 MB/s，包少，能忍 |

不配镜像直接用官方 conda-forge，会卡在
`Fetching and Parsing Packages' Shards`——它在逐个下载上千个索引碎片，
在这网络下只有 **40 KB/s**，等于卡死。

### 3.3 装 ROS 2

```bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba create -y -p /home/kata/yes/envs/ros_jazzy ros-jazzy-ros-base
# 417 个包 / 320 MB 下载 / 约 12 分钟
```

### 3.4 装视觉依赖（让读码节点能在 ROS 环境里跑）

```bash
/home/kata/yes/bin/micromamba install -y -p /home/kata/yes/envs/ros_jazzy \
  -c conda-forge py-opencv pyzbar zbar qrcode
```

装完验证：

```bash
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python -c \
  "import cv2,numpy,pyzbar,qrcode;print(cv2.__version__, numpy.__version__)"
# → 5.1.0 2.5.5
```

---

## 4. 日常怎么用（三种方式，任选）

### 方式 A：单条命令直接跑（最简单，不用记 activate）

```bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy ros2 topic list
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python qr_ros2_node.py --cam /dev/video0
```

### 方式 B：进环境后随便敲（推荐给调试）

```bash
/home/kata/yes/bin/micromamba shell init -s bash -r /home/kata/yes   # 只需一次
source ~/.bashrc                                                          # 只需一次
micromamba activate ros
ros2 topic list          # 现在 ros2 命令都在 PATH 里了
python qr_ros2_node.py --cam /dev/video0
```

### 方式 C：写进 shell 脚本 / 开机自启

```bash
#!/bin/bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
export PATH=/home/kata/yes/envs/ros_jazzy/bin:$PATH
cd /home/kata/qr_task
exec python qr_ros2_node.py --cam /dev/video0 --budget 60
```

> 原理和 Ubuntu 上的 `source /opt/ros/jazzy/setup.bash` 一模一样：
> **都是往 PATH 和 PYTHONPATH 里加路径**，只是 conda 帮你把这些做好了。

---

## 5. 验证清单（我全部跑过，这是当时的真实输出）

```bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
export PATH=$MAMBA_ROOT_PREFIX/envs/ros/bin:$PATH
export ROS_DOMAIN_ID=7          # 这一行很重要，见第 8 节
```

| # | 命令 | 期望输出 |
|---|---|---|
| 1 | `ros2 pkg list \| wc -l` | `199` |
| 2 | `ros2 pkg list \| grep -E "^(rclpy\|tf2_ros)$"` | `rclpy` + `tf2_ros` |
| 3 | `ros2 topic list` | `/parameter_events` `/rosout` |
| 4 | `ros2 node list` | （空，正常） |
| 5 | 读码节点发话题 | `[ROS2] 已启动，发布话题：/task_code /task_code_text /qr_ok` |
| 6 | 订阅者收到 | `收到 task_code_text: 156+123+516+231` ✅ |

第 5、6 步的完整实测命令（`ros2_sub.py` 是本目录自带的订阅小工具）：

```bash
cd /home/kata/qr_task
# 一个窗口：先起订阅者
python ros2_sub.py --once --timeout 20
# 另一个窗口：跑读码节点（用测试图，1 帧就出结果）
python qr_ros2_node.py --image taskcode_156123516231.png --confirm 1 --frames 5
```

节点输出：

```
[ROS2] 已启动，发布话题：/task_code  /task_code_text  /qr_ok
[画面来源] taskcode_156123516231.png   连续 1 帧一致才认账   锁存=开
────────────────────────────────────────────────────────
[任务码] 156+123+516+231   （原图，20.16ms）
  第一批：颜色顺序 红-黑-浅蓝，位置 1-2-3
  第二批：颜色顺序 黑-红-浅蓝，位置 2-3-1
  已落盘 /home/kata/qr_task/out/latest.json  [已锁存]
[补发] 退出前把结果重发了 6 次（2.5 秒），防止订阅者还没发现有这个话题
[锁存任务码] 156+123+516+231
```

真实摄像头（ROS 环境里也能开）：

```bash
python qr_ros2_node.py --cam /dev/video0 --frames 30 --confirm 2 --no-window
# → 处理 30 帧 | 命中 0（0.0%）（镜头前没有码，正常）
```

---

## 6. 还缺什么？（要导航的话）

现在装的是 `ros-base`，**只有通信层**。要做建图导航，还要：

```bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba install -y -p /home/kata/yes/envs/ros_jazzy \
  ros-jazzy-navigation2 ros-jazzy-nav2-bringup \
  ros-jazzy-slam-toolbox ros-jazzy-tf2-tools \
  ros-jazzy-teleop-twist-keyboard
# 体积会涨到 ~5 GB 以上，请确认磁盘够（现在剩 107 GB，够）
```

**但先别急着装。** 有个硬件前提：**你必须先有激光雷达**，
否则 nav2 没有 `/scan` 输入，装了也用不起来。
参考仓库用的是 RPLIDAR A1（`ros-jazzy-rplidar` 之类要另装）。

---

## 7. 树莓派 ↔ STM32 怎么连（比 ROS 更关键的问题）

我查了硬件：

| 检查项 | 结果 |
|---|---|
| Pi 5 有没有 CAN | **没有内置 CAN 控制器** |
| 内核 CAN 驱动 | 有 `slcan`（串口 CAN）、`spi`（MCP2515/2518）、`usb`（USB-CAN）三种可选 |
| 串口 | `/dev/ttyAMA10` → 别名 `/dev/serial0` 可用 |

参考仓库走的是 **CAN FD**（`can3`、500k/2M）。你要对齐它有两条路：

1. **买一个 USB-CAN-FD 适配器**（如 CANable / candleLight，100~200 元）
   → 插上就出 `can0`，`ip link set can0 up type can bitrate 500000 dbitrate 2000000 fd on`
   → 能完整复用仓库的 CAN 协议和固件
2. **用串口自己定协议**（`/dev/serial0` + 简单帧格式）
   → 不用买硬件，STM32 端代码要自己写；带宽够用（115200~1Mbps）

> 这一条得你拍板：**买 CAN 适配器** 还是 **走串口**。
> 读码节点跟这个无关（它只出 JSON），但整车上必须有结论。

---

## 8. 我们踩过的 5 个坑（都解决了，记下来省时间）

### 坑 1：`conda-forge` 的 shard 索引把安装卡死
现象：停在 `Fetching and Parsing Packages' Shards`，网络只有 40 KB/s。
解决：配清华镜像（第 3.2 节）。清华没有 shard 文件（404），
micromamba 会自动回落到单个 `repodata.json`，反而更快。

### 坑 2：`pkill -f "micromamba create"` 会把自己杀掉
现象：脚本一点输出都没有。
原因：`-f` 是匹配完整命令行，**SSH 会话自己的 bash 命令行里就含这串字**。
解决：用 `pkill -x micromamba`（精确匹配进程名）。

### 坑 3：节点发出去了，订阅者收不到 ⭐
现象：`ros2 topic list` 能看到话题，但订阅者一条都没收到。
原因：**DDS 的节点发现是异步的**。用 `--image` 处理单张图时，
整个进程只活 50 毫秒——订阅者还没发现"有个新发布者"，进程就没了。
解决：给节点加了 `--linger`，**退出前把结果再补发 6 次**。
实测数据：`--linger 0.9` 时 3 次里只成功 1 次；`--linger 3.0` 时次次成功；
最后把默认值定成 **2.5 秒**，重测 **3 次全成功**。

> 顺带量到了树莓派上 DDS 的"发现延迟"：节点起来后要 **1~3 秒**，
> 别的进程才能发现它。这是 RoboStack + Wi-Fi + 小机器的正常水平，
> 不是配置错误。所以"发一次就退出"的程序必须留这个窗口。

### 坑 4：`ros2 --version` 不存在
Jazzy 的 CLI 没有这个参数。要看版本用 `ros2 pkg list | wc -l` 或
`apt-cache policy ros-jazzy-ros-core`（Ubuntu 上）。这是我记错了。

### 坑 5：USB 摄像头首帧全黑
现象：`cap.read()` 返回 True，但图是纯黑（亮度 <5）。
原因：自动曝光还没稳定。
解决：**先读 10~15 帧丢掉**再开始用。我们的 `run_camera.py` 里已这么做。

---

## 9. 常见问题

**Q：启动节点报 `ModuleNotFoundError: No module named 'rclpy'`？**
A：说明没用 ROS 环境的 python。用 `micromamba run -p /home/kata/yes/envs/ros_jazzy python ...`，
或者先 `micromamba activate ros`。系统自带的 `python3` 里没有 rclpy。

**Q：报 `Could not determine the type for the passed topic`？**
A：多半是发布者已经退出了（还是坑 3）。加 `--linger`，或者让节点常驻。

**Q：两个终端互相看不到话题？**
A：两个终端的 `ROS_DOMAIN_ID` 必须一样（默认都是 0，我测试时用的 7）。
不一样就是两个互不相干的"平行世界"。

**Q：能把这套整个删掉吗？**
A：能，但**只删 ROS 那个环境**，别把整个 conda 端掉（里面还有 `OpenCV_Linux`、`yolo_Linux`）：
```bash
# 只删 ROS 2 环境（腾出约 1.3G）；系统 apt 装的东西不受影响
rm -rf /home/kata/yes/envs/ros_jazzy
~/yes/bin/conda clean -a -y          # 顺手清掉没人用的包缓存

# 只有当你连 conda 一起不要了，才用这条（会连 OpenCV_Linux / yolo_Linux / main_Linux 一起删）
# rm -rf /home/kata/yes ~/.condarc ~/.mambarc
```

**Q：要不要干脆给树莓派刷 Ubuntu 24.04？**
A：三条路对比——

| 方案 | 优点 | 缺点 |
|---|---|---|
| **现在这样（conda）** | 不改系统、随时能删、已经跑通 | 非官方路径，搜不到同款答案 |
| 刷 Ubuntu 24.04 | `apt install ros-jazzy-desktop` 一行搞定，生态最全 | 要重装系统，你原来的配置要备份 |
| 刷 Ubuntu 22.04 | 跟你参考的仓库**完全一致**（Humble） | 同上，且 22.04 已停止常规支持 |

> 我的建议：**先用现在这套**。等你确定要上雷达导航、并且发现 conda 版
> 满足不了时，再考虑刷机——那是个半小时的事，不急。

---

## 10. 一句话记住

```bash
export MAMBA_ROOT_PREFIX=/home/kata/yes
/home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy <任何 ros2 命令或 python 脚本>
```

记住这一行，就等于记住了"怎么用树莓派上的 ROS 2"。
