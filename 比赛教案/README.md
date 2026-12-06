# 比赛技术教案（给大一小白看的那种）

这份文档只干一件事：**把这比赛里要用的技术，用大白话讲一遍，告诉你「哪个函数、在哪、怎么用」**。

不背概念，只看"我什么时候用得上它"。看完你能回答三个问题就行：
1. 现在做好的东西，数据是怎么流动的？
2. 每个技术对应代码里哪个函数？
3. 还没做的部分，从哪开始？

> 术语先翻译一下：
> - **函数** = 别人写好的工具，你给它东西，它还你结果。比如 `cv2.imread("a.png")` 就是"把图片读进来"。
> - **模块** = 一个 `.py` 文件，里面装了一堆函数。`import cv2` 就是把 OpenCV 这个工具箱搬过来。
> - **对象/类** = 一个"带记忆的工具"。`reader = RaceQRReader()` 造一个读码器，它自己记着读了多少帧。

---

# 第一部分：已经做好的（能直接跑）

## 0. 先看全局：一比赛，数据往哪走

```
摄像头拍照
   │
   ├─→ 读码程序 ──读到"156+123+516+231"──┐
   │      （比赛读码/）                    │  UDP 推送（187 字节）
   │                                      ↓
   └─→ 识物程序 ←──拿到抓取顺序────（比赛识物/）
          （画面上标"红第1个抓"）
```

一句话：**读码的负责"知道顺序"，识物的负责"知道哪个是哪个"，中间传一条字符串就行。**

一条命令全启动：`./start_all.sh`（在仓库根目录，`ssh pi` 后也能这么敲）。

---

## 1. 让摄像头出画面

**大白话**：跟相机说"开机，给我下一张照片"，它每调用一次就吐一张。

**代码位置**：`比赛读码/run_camera.py`、`比赛识物/run_camera.py` 里的 `CameraSource`

```python
import cv2
cap = cv2.VideoCapture("/dev/video0", cv2.CAP_V4L2)  # 打开摄像头；数字 0 也行
ok, frame = cap.read()      # 取一帧。frame 就是一张图（numpy 数组）
cap.release()               # 用完关掉，不然别的程序抢不到
```

**踩过的坑（记住这三条就够）**：
- 树莓派上 `/dev/videoN` 的编号 ≠ 程序里的数字编号 → 我们改成**按名字找**（`roles.pick_camera()`），你不用管编号。
- USB 摄像头**第一帧是全黑的** → 先读 15 帧丢掉再用。
- 两颗摄像头同时开，未压缩画面会撑爆 USB2.0 → 代码里设了 `CAP_PROP_FOURCC = MJPG`。

**常用函数速查**：
| 函数 | 干什么 | 什么时候用 |
|---|---|---|
| `VideoCapture(源, cv2.CAP_V4L2)` | 打开摄像头 | 程序一开始 |
| `cap.read()` | 取一帧图 | 主循环里每转一圈 |
| `cap.set(cv2.CAP_PROP_FOURCC, ...)` | 设压缩格式 | 两颗摄像头同开 |
| `cap.release()` | 关闭 | 程序退出 |

---

## 2. 从图里读出二维码

**大白话**：给程序一张图，它回你"码里写的是啥 + 码在图的哪个角落"。

**代码位置**：`比赛读码/reader.py` 的 `RaceQRReader.read()`

```python
from reader import RaceQRReader
rd = RaceQRReader(budget_ms=40)     # 造一个读码器，单帧最多花 40 毫秒
result = rd.read(frame)             # 有码 → ReadResult；没码 → None
if result:
    print(result.text)              # 156+123+516+231
```

读出来的 `result` 里最常用的几个东西：

| 字段 | 是啥 | 拿来干嘛 |
|---|---|---|
| `result.text` | 码的内容 | 拿去解析成抓取顺序 |
| `result.polygon` | 码的四个角坐标 | 画框、摆正、反推距离 |
| `result.side_px` | 码的边长（像素） | 算车离码多远 |
| `result.level` | 哪一级处理读出来的 | 调试用，看图有多难读 |

**两个救命设计**：
- **连续 2 帧一样才认账**（`confirm=2`）：防止某一帧读串了就当真。
- **时间预算 `budget_ms=40`**：没码的帧不无限找，超时就放弃——不然机器人一边走一边算，会撞墙。

**图像预处理**（图难读时的"药方"）：全在 `reader.py` 的 `_lv_xxx` 函数里，按成本从便宜到贵排队：

| 函数 | 治什么病 |
|---|---|
| `_lv_raw` | 图很干净，原图直接读 |
| `_lv_median` → `cv2.medianBlur` | 有雪花点噪声 |
| `_lv_otsu` → `cv2.threshold(...OTSU)` | 光线暗、对比度低 |
| `_lv_clahe` → `cv2.createCLAHE().apply` | 一半亮一半暗 |
| `_lv_up2` / `_lv_up4` → `cv2.resize(..., INTER_NEAREST)` | 码太小（每格不到 3 像素） |

**一张表记住**：干净图 2ms 就读出；没码的模糊图能跑到 80~500ms。所以**预算必开**。

---

## 2.5 读到码之后自动切换去巡线（锁定）

这是刚刚加上的一环，串起"读码 → 巡线定位"：

1. **连续 2 帧读到同一个任务码** → 认账（默认行为，不用加参数）。控制台打印 `[确认]` 和任务单，紧接着 `[锁定] 已确认，停止读码 —— 画面继续显示，CPU 留给巡线/定位`。
2. 认账后屏幕立刻变样：HUD 顶部青色 `*** LOCKED - QR DONE, LINE FOLLOW ONLY ***`，右侧面板从"三联对齐图"换成"车道偏差 ±mm、车道宽、是否十字路口"。
3. 画面上三种线：**绿线**=灰色车道、**黄线**=车道中心、**紫线**=车头朝向（画面中心）。看黄线和紫线差多少，就是车偏了多少。
4. 后台不再跑 zbar：实测 45 帧 demo 只有 2 帧真解码，其余 43 帧零解码（平均 20.1ms 只发生在那 2 帧）。
5. 偏差每 10 帧写一次 `比赛读码/out/lane.json`，字段 `offset_mm / lane_px / cross / task`。底盘程序读它就能纠偏（这是"感知"，真正的轮子控制留给 STM32）。
6. 想重来按 **`r`**；想一直读码不锁定，启动加 `--keep-reading`。

巡线代码 `比赛读码/lane_detect.py` 很简单：只看画面下半部分，找灰色（低饱和度、亮度 90~230）最长连续段，取中点跟画面中心比，按"车道宽 400mm"比例换算成毫米。真实场地光线不同就调文件顶部的三个阈值。


## 3. 把"156+123+516+231"翻译成人话

**大白话**：码里就是一串数字，四组三个数，用 `+` 隔开。第一组是第一批物料的抓取颜色和顺序。

**代码位置**：`比赛读码/reader.py` 的 `parse_taskcode()`

```python
from reader import parse_taskcode
task = parse_taskcode("156+123+516+231")
print(task["batch1"])   # ['红', '黑', '浅蓝']   第一批：先红、再黑、最后浅蓝
print(task["batch2"])   # ['黑', '红', '浅蓝']   第二批
```

颜色对照（命题规定，死记即可）：`1红 2黄 3蓝 4绿 5黑 6浅蓝`。

这个函数还会**帮你挑错**：分组数不对、有非法字符（比如 0、9）、同组颜色重复，都会报中文原因。读码读串了它替你挡一道。

---

## 4. 读完怎么"告诉"识物程序（就是上次问的"广播"）

**大白话**：读码程序把自己读到的任务码，塞一张小纸条（187 字节的 JSON）给同机上的识物程序。不是网络广播，是**本机 UDP 单播**——不出这台机器，换热点/断网都不影响。

**代码位置**：
- 发：`比赛读码/reader.py` 的 `publish_task()`
- 收：`比赛识物/run_camera.py` 的 `TaskReceiver.poll()`

```python
# 读码这边（save_read 里自动调了，你不用手写）
reader.publish_task(rec)          # 往 127.0.0.1:5005 发一条

# 识物这边（--task-live 时自动开）
recv = TaskReceiver()
raw = recv.poll()                 # 每帧问一次；有新码就返回字符串，没有返回 None
```

传的内容就三样：`text`（码原文）、`task`（解析好的颜色顺序）、`time`（什么时候读到的）。

**双保险**：万一识物程序启动晚了没收到纸条，它会去看 `比赛读码/out/latest.json` 这个文件补上。但**上一轮**的文件不算——每次启动读码程序会把旧文件改名成 `latest_prev_时间.json` 归档，所以每次开赛屏幕上都是"还没读到码"。

---

## 5. 认识转盘上的物料

**大白话**：摄像头看见一个圆盘，盘上摆着几个彩色方块。程序要数出有几个、分别什么颜色。

**代码位置**：`比赛识物/block_detect.py` 的 `BlockDetector.detect()`

```python
import block_detect as bd
det = bd.BlockDetector()                 # 造一个识别器（造一次，循环里复用）
blocks, info = det.detect(frame)         # blocks = 找到的方块列表
bd.annotate_order(blocks, task)          # 按任务码给每块标"第几个抓"
for b in blocks:
    print(b.color, b.order, b.center)    # 红 1 (320,250)
```

它内部就四步（知道思路就行，不用记）：
1. 找圆盘 → `find_plate()`
2. 把光照抹平（不然一边亮一边暗颜色会认错）→ `flatten()`
3. 每个像素按颜色投票（最接近哪种标准色就算哪种）→ `color_masks()`
4. 把连成一片的方块框出来 → 连通域分析

**颜色表**（程序里存的"标准答案"）：`PALETTE_HSV`，用 HSV 而不是 RGB，因为 HSV 里"颜色"和"明暗"是分开的，灯光变化不容易认错。

**浅蓝最难认**（因为它灰灰的），程序专门加了饱和度门槛；黑色也容易被自己的高光切成两半，用 `CLOSE 15` 粘回来。

---

## 6. 把镜头"掰直"（畸变修正）

**大白话**：便宜摄像头边缘会把直线拍弯，码在画面角上就读不出。标定一次存下参数，之后每帧先用参数把画面拉直。

**代码位置**：`camera_calib/undistort.py` 的 `Undistorter.apply()`

```python
from undistort import Undistorter
un = Undistorter("camera_params_c100_640x480.npz")   # 造一次
frame = un.apply(frame)                              # 每帧先过一遍，再去做识别/读码
```

**两颗摄像头分工**（`camera_calib/cameras.json` + `roles.py`）：
- `HD Camera` → `scan` 角色 → **寻路 + 扫码**
- `HJ USB 2.0 Camera`（C100）→ `vision` 角色 → **识物 + 定位 + 放置**

程序按**名字**找摄像头，不按编号，所以拔插换口都不用改代码。

启动脚本里 `--undistort` 不加参数就会自动按角色+分辨率选对应参数文件。树莓派上每帧只多花 1.25ms，很划算。

---

## 7. 让窗口显示在屏幕上

**大白话**：把处理完的图用 `cv2.imshow` 弹出来，人能看到画框和结果。

**代码位置**：两个 `run_camera.py` 的 `draw_video()` / `draw_panel()` / `compose()`

```python
cv2.imshow("RaceQR", 图)
cv2.waitKey(1)          # 等 1 毫秒，顺便接收按键（q 退出、空格定帧）
cv2.moveWindow("RaceQR", x, y)   # 摆窗口位置
```

**中文写不进去**：`cv2.putText` 画不了汉字（会变成问号）→ 我们用一个小工具 `viz.put_text()`，内部是拿 PIL 画好再贴回来。

**SSH 里跑也能弹窗**：`_auto_display()` 会自动设 `DISPLAY=:0`，所以你在笔记本敲命令、窗口出现在树莓派屏幕上。

**窗口发糊的三个坑**（都修好了）：OpenCV 自带的工具栏吃掉 55px、识物版没自己缩图、摄像头滑块占 20px → 现在用 `WINDOW_GUI_NORMAL` + 手动 `INTER_AREA` 缩放 + 默认 `--no-trackbar`。

---

## 8. 一键启动 & 自检

```bash
./start_all.sh                  # 全启动（默认大窗口斜着错开）
./start_all.sh --layout stack   # 上下排，互不遮挡
./start_all.sh qr               # 只开读码（满屏）
./start_all.sh --list           # 看布局预览，不真的开
./start_all.sh --stop           # 全停
tail -f logs/qr_*.log           # 看日志
```

**加新程序**：只改脚本顶部那张 `PROGRAMS` 表加一行，别处不用动。

**三条自检命令**（改完代码先跑）：

```bash
cd 比赛读码 && ../yes/envs/OpenCV_Linux/bin/python test_offline.py    # 19 项
cd 比赛识物 && ../yes/envs/OpenCV_Linux/bin/python test_offline.py    # 25 项
cd 比赛集成 && ../yes/envs/OpenCV_Linux/bin/python test_integration.py # 24 项
```

---

## 第一部分·函数速查总表

| 我想干的事 | 用哪个函数 | 在哪个文件 |
|---|---|---|
| 打开摄像头 | `cv2.VideoCapture(..., cv2.CAP_V4L2)` | 两个 `run_camera.py` |
| 取一帧 | `cap.read()` | 同上 |
| 转灰度 | `cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)` | `reader.py` |
| 去噪 | `cv2.medianBlur(g, 3)` | `reader.py` |
| 二值化 | `cv2.threshold(..., OTSU)` | `reader.py` |
| 放大 | `cv2.resize(..., INTER_NEAREST)` | `reader.py` |
| 摆正码 | `cv2.getPerspectiveTransform` + `warpPerspective` | `reader.py._align()` |
| 读二维码 | `decode(gray)`（pyzbar） | `reader.py` |
| 解析任务码 | `parse_taskcode(text)` | `reader.py` / `block_detect.py` |
| 推送任务码 | `publish_task(rec)` | `reader.py` |
| 接收任务码 | `TaskReceiver.poll()` | 识物 `run_camera.py` |
| 找转盘+认物料 | `BlockDetector.detect(frame)` | `block_detect.py` |
| 标抓取顺序 | `annotate_order(blocks, task)` | `block_detect.py` |
| 修正畸变 | `Undistorter.apply(frame)` | `undistort.py` |
| 按角色选摄像头 | `roles.pick_camera(role, cameras)` | `roles.py` |
| 写中文到画面 | `viz.put_text(bgr, text, xy, size, color)` | `viz.py` |
| 存档结果 | `save_read(out_dir, result, frame)` | `reader.py` |
| 画窗口 | `cv2.imshow` / `cv2.waitKey` | 两个 `run_camera.py` |
| 标定拍照片 | `auto_capture.py` | `camera_calib/` |
| 生成标定参数 | `calibrate.py` | `camera_calib/` |
| 一键启动 | `./start_all.sh` | 仓库根目录 |

---

# 第二部分：还没做的（以后按这个顺序上）

> 已经做好的只是"**看懂赛场**"——知道码写的啥、盘上有啥。
> 还没做的是"**让车动起来、把东西抓起来**"。这部分不用现在学，知道有这回事就行。

## A. 让车能动（底盘 +  STM32）

参考仓库用的方案：ROS 2 发 `/cmd_vel` → 桥接程序 → CAN FD → STM32 控制轮子。

我们树莓派上没有内置 CAN 控制器，两条路：
- 买 USB-CAN-FD 适配器 → 能复用参考仓库的 CAN 协议（`比赛集成/` 里已有接口思路）
- 走串口 `/dev/ttyAMA10` → 自己定简单协议（**建议小白先走这条**，好调试）

> 已经帮我把串口控制台关掉了（`console=serial0` 已移除），串口现在是空的，可以直接接 STM32。

**要学的新东西**：`serial` 库收发、简单帧格式（比如 `M,左轮速度,右轮速度\n`）。

## B. 让车不撞墙（定位 + 避障）

- 用 RPLIDAR 出 `/scan` 数据，前方有障碍就停下；
- 用码的像素宽度反推距离：`距离 = 焦距 × 80mm ÷ 码宽像素`（`reader.py` 里已有 `FOCAL_PX` 和 `distance_mm`，直接用）。

**注意**：树莓派无码帧要跑 82ms（带噪更多），走 0.3m/s 就是往前 16cm——**会撞**。所以要么开预算、要么没码时降低扫描频率。

## C. 把东西抓起来（机械臂 + 圆环评分）

- 识物程序已经输出每块物料的**中心点、旋转角度、抓取顺序**（`b.center`、`b.rect`、`b.order`）；
- 下一步是把这些坐标换成机械臂的位姿；
- 命题按"落在第几环"给分（1 环 15 分、2 环 10 分…），所以还要量出环间距，直接报"这块放 2 环，10 分"。

## D. 识别再稳一点（不难，值得做）

- **多帧投票**：同一块物料连续几帧颜色一致才认（读码那边已经有 `confirm` 思路，照搬）；
- **材料当第二判据**：浅蓝是 PLA、其它是 ABS，反光不一样，可以辅助区分。

## E. 显示装置（命题硬性要求）

任务码要在车身醒目位置亮光显示，字高 **≥12mm**。我们已生成 `assets/21_display_panel.png` 样式，打印时按 150DPI 算，字要 ≥71 像素高。这条是**扣分/违规项**，别漏。

## F. 把几个程序"一把 launch"（可选）

- ROS 2 的 `ros2 launch` 要求所有节点在**同一个环境**里；
- 现在 `OpenCV_Linux`（视觉）和 `ros_jazzy`（ROS 2）是分开的，中间用 UDP / `latest.json` 通信，其实已经能一起跑；
- 真要一把 launch，就得把视觉依赖也装进 `ros_jazzy`，或者写成 `start_race.sh` 依次启动（**推荐后者，简单**）。

---

## 给你的学习顺序建议（别一口气全学）

```
第 1 周：跑通 ./start_all.sh，看懂两个窗口各显示什么
第 2 周：改改参数（budget、confirm、颜色表），看结果怎么变
第 3 周：拿手机拍码、放彩色纸片当物料，实测能不能读出
第 4 周：再碰 STM32 串口，让轮子转起来
后面：避障 → 抓取 → 圆环评分 → 整套联调
```

**最重要的心态**：这些代码不是让你背的，是让你**改着玩**的。改一个数字、跑一次测试、看看错在哪——比看十遍文档有用。

---

**最后更新**：2026-12-06 ｜ 当前仓库版本 `683c95e` ｜ 三项自检全绿（19/19、25/25、24/24）
