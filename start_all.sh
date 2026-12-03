#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════════
#  一键启动：把比赛要用的所有程序都拉起来，并且自动缩放/摆放窗口，
#            让它们能同时塞进树莓派那块 800x480 的小屏幕。
#
#  用法（在树莓派上，SSH 里直接敲就行）：
#      ./start_all.sh              启动全部
#      ./start_all.sh qr           只启动读码
#      ./start_all.sh vision       只启动识物
#      ./start_all.sh --list       看有哪些程序、会自动摆成什么样
#      ./start_all.sh --stop       全停
#      ./start_all.sh --no-window  全部无窗口跑（自测/无人值守）
#      ./start_all.sh --scale 0.5  强制指定缩放
#      ./start_all.sh --layout stack   两个窗口完全不重叠（各自小一点）
#      ./start_all.sh --layout big     每个窗口占 3/4 屏，斜着错开（默认）
#      ./start_all.sh --dry-run    只打印要执行的命令，不真跑
#
#  ⭐ 以后新写的程序，只在下面 PROGRAMS 表里加一行就行，别的都不用改。
#     格式：  名字|目录|脚本|额外参数
#     新程序要是窗口大小不是 1070x480，同时改一下 WIN_W / WIN_H。
# ══════════════════════════════════════════════════════════════════════════

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOGDIR="$HERE/logs"
PIDFILE="$LOGDIR/pids.txt"

# ── 选 Python：优先用 conda 的 OpenCV_Linux（cv2 5.0.0），没有就退回系统 python3 ──
PY="${PY:-$HOME/yes/envs/OpenCV_Linux/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"

# ── 两个程序的窗口画布都是 1070x480（左侧 640x480 画面 + 右侧 430 面板）──
WIN_W=1070
WIN_H=480
TITLE_H=30          # 窗口标题栏高度（X11/Xwayland 实测约 30px，留点余量）
GAP=4               # 窗口之间的缝隙

# ══════════════════════════ 程序清单（新程序加这里）══════════════════════════
PROGRAMS=(
  "qr|比赛读码|run_camera.py|--undistort"
  "vision|比赛识物|run_camera.py|--undistort --task-live"   # --task-live：实时接收读码结果
)

# ── 颜色 ──
if [ -t 1 ]; then
  G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; D=$'\033[2m'; NC=$'\033[0m'
else
  G=''; Y=''; R=''; D=''; NC=''
fi

say()  { printf '%s\n' "$*"; }
ok()   { printf '%s✓%s %s\n' "$G" "$NC" "$*"; }
warn() { printf '%s!%s %s\n' "$Y" "$NC" "$*"; }
die()  { printf '%s✗%s %s\n' "$R" "$NC" "$*" >&2; exit 1; }

# ────────────────────────── 屏幕尺寸 ──────────────────────────
screen_size() {
  local out
  out="$(DISPLAY="${DISPLAY:-:0}" xrandr --current 2>/dev/null || true)"
  local wh
  wh="$(printf '%s\n' "$out" | awk '/ connected/ {for(i=1;i<=NF;i++) if ($i ~ /^[0-9]+x[0-9]+\+/) {print $i; exit}}')"
  if [ -z "${wh:-}" ]; then
    wh="$(printf '%s\n' "$out" | grep -oE '[0-9]{3,4}x[0-9]{3,4}' | head -1)"
  fi
  printf '%s' "${wh%%+*}"
}

# ────────────────────────── 停止 ──────────────────────────
stop_all() {
  local killed=0 pid
  if [ -f "$PIDFILE" ]; then
    while read -r pid _; do
      [ -n "${pid:-}" ] || continue
      if kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null && killed=$((killed + 1))
        for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
        kill -9 "$pid" 2>/dev/null
      fi
    done < "$PIDFILE"
    rm -f "$PIDFILE"
  fi
  # 兜底：上次异常退出没记 PID 的情况。注意 [r]un 这个写法，否则会匹配到 SSH 自己那条命令行
  pkill -f "python[0-9.]* .*run_camera\.py" 2>/dev/null && killed=$((killed + 1))
  if [ "$killed" -gt 0 ]; then ok "已停掉 $killed 个程序"; else say "${D}（没有在跑的程序）${NC}"; fi
}

# ────────────────────────── 布局计算 ──────────────────────────
# 按窗口数量挑网格：1 个=1x1，2 个=竖着两格，3~4 个=2x2，再多=2 列
layout_cols() {
  local n=$1
  if [ "$n" -le 2 ]; then echo 1; else echo 2; fi
}

# 给第 i 个窗口（0 起）算出 "X,Y,SCALE"
layout_cell() {
  local idx=$1 n=$2 scr_w=$3 scr_h=$4 force_scale=$5
  local cols rows cell_w cell_h scale w h x y col row

  # ── big：每个窗口占屏幕 3/4 宽、3/4 高，两个就斜着错开摆 ──
  # 好处是每块都够大、字看得清；代价是两个窗口互相挡一部分（点一下就能提到前面）。
  if [ "$LAYOUT" = "big" ]; then
    if [ "$n" -le 1 ]; then          # 只开一个：直接用满屏
      cell_w=$(( scr_w - 2 * GAP ))
      cell_h=$(( scr_h - 2 * GAP - TITLE_H ))
    else                             # 开多个：各占 3/4 屏、斜着错开
      cell_w=$(( scr_w * 3 / 4 ))
      cell_h=$(( scr_h * 3 / 4 - TITLE_H ))
    fi
    scale="$(awk -v cw="$cell_w" -v ch="$cell_h" -v ww="$WIN_W" -v wh="$WIN_H" 'BEGIN{
        s = cw / ww; t = ch / wh; if (t < s) s = t; if (s > 1.0) s = 1.0; if (s < 0.1) s = 0.1;
        printf "%.3f", s }')"
    [ "$force_scale" != "0" ] && scale="$force_scale"
    w="$(awk -v w="$WIN_W" -v s="$scale" 'BEGIN{printf "%d", w*s}')"
    h="$(awk -v h="$WIN_H" -v s="$scale" 'BEGIN{printf "%d", h*s}')"
    if [ "$n" -le 1 ]; then
      x=$(( (scr_w - w) / 2 )); y=$(( (scr_h - h - TITLE_H) / 2 ))
    else
      x=$(( (scr_w - w) * idx / (n - 1) ))
      y=$(( (scr_h - h - TITLE_H) * idx / (n - 1) ))
    fi
    [ "$x" -lt 0 ] && x=0
    [ "$y" -lt 0 ] && y=0
    echo "$x,$y,$scale"
    return
  fi

  # ── stack：竖着/网格排，保证谁也不挡谁（窗口会小一些）──
  cols="$(layout_cols "$n")"
  rows=$(( (n + cols - 1) / cols ))
  cell_w=$(( (scr_w - (cols + 1) * GAP) / cols ))
  cell_h=$(( (scr_h - (rows + 1) * GAP) / rows - TITLE_H ))
  # 按比例塞进格子；1.0 封顶（不放大）
  scale="$(awk -v cw="$cell_w" -v ch="$cell_h" -v ww="$WIN_W" -v wh="$WIN_H" 'BEGIN{
      s = cw / ww; t = ch / wh; if (t < s) s = t; if (s > 1.0) s = 1.0; if (s < 0.1) s = 0.1;
      printf "%.3f", s }')"
  [ "$force_scale" != "0" ] && scale="$force_scale"

  w="$(awk -v w="$WIN_W" -v s="$scale" 'BEGIN{printf "%d", w*s}')"
  h="$(awk -v h="$WIN_H" -v s="$scale" 'BEGIN{printf "%d", h*s}')"
  col=$(( idx % cols ))
  row=$(( idx / cols ))
  # 每个格子内部居中
  x=$(( GAP + col * (cell_w + GAP) + (cell_w - w) / 2 ))
  y=$(( GAP + row * (cell_h + TITLE_H + GAP) ))
  [ "$x" -lt 0 ] && x=0
  [ "$y" -lt 0 ] && y=0
  echo "$x,$y,$scale"
}

# ────────────────────────── 主流程 ──────────────────────────
MODE_ALL=0
LAYOUT="big"          # big=每个窗口 3/4 屏、斜着错开；stack=谁也不挡谁
PICKED=()
NO_WINDOW=0
FORCE_SCALE=0
DRY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --stop)      stop_all; exit 0 ;;
    --list)      LIST=1; MODE_ALL=1 ;;
    --no-window) NO_WINDOW=1 ;;
    --dry-run)   DRY=1 ;;
    --scale)     FORCE_SCALE="${2:-0}"; shift ;;
    --layout)    LAYOUT="${2:-big}"; shift ;;
    --trackbar)  TRACKBAR=1 ;;
    -h|--help)   sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*)          die "不认识的参数：$1（--help 看用法）" ;;
    *)           PICKED+=("$1") ;;
  esac
  shift
done

# 没点名具体程序 = 全部启动（--stop/--list 也算"没点名"）
[ "${#PICKED[@]}" -eq 0 ] && MODE_ALL=1

# 目录/日志准备好
mkdir -p "$LOGDIR"

# 屏幕尺寸（无窗口模式不需要）
SCR_W=800; SCR_H=480
if [ "${NO_WINDOW:-0}" -eq 0 ]; then
  SCREEN="$(screen_size)"
  if [ -n "$SCREEN" ] && printf '%s' "$SCREEN" | grep -q 'x'; then
    SCR_W="${SCREEN%x*}"; SCR_H="${SCREEN#*x}"
  else
    warn "探测不到屏幕尺寸，按 800x480 算（树莓派小屏的默认值）"
  fi
else
  :
fi

# 选出要启动的程序
SEL_NAME=(); SEL_DIR=(); SEL_SCRIPT=(); SEL_ARGS=()
for row in "${PROGRAMS[@]}"; do
  IFS='|' read -r name dir script extra <<< "$row"
  keep=0
  if [ "$MODE_ALL" -eq 1 ] || [ "${#PICKED[@]}" -gt 0 ]; then
    if [ "$MODE_ALL" -eq 1 ]; then
      keep=1
    else
      for want in "${PICKED[@]}"; do [ "$want" = "$name" ] && keep=1; done
    fi
  fi
  [ "$keep" -eq 1 ] || continue
  SEL_NAME+=("$name"); SEL_DIR+=("$dir"); SEL_SCRIPT+=("$script"); SEL_ARGS+=("$extra")
done

N=${#SEL_NAME[@]}

# --list
if [ "${LIST:-0}" -eq 1 ]; then
  say ""
  say "  可用程序（在 ${D}$HERE${NC} 下）"
  for row in "${PROGRAMS[@]}"; do
    IFS='|' read -r name dir script extra <<< "$row"
    printf "    %-8s %s/%s %s\n" "$name" "$dir" "$script" "$extra"
  done
  say ""
  say "  屏幕 ${SCR_W}x${SCR_H}，每个窗口画布 ${WIN_W}x${WIN_H}"
  for i in $(seq 0 $((N - 1))); do
    i2=$i
    IFS=',' read -r x y s <<< "$(layout_cell "$i2" "$N" "$SCR_W" "$SCR_H" "$FORCE_SCALE")"
    w=$(awk -v w="$WIN_W" -v s="$s" 'BEGIN{printf "%d", w*s}')
    h=$(awk -v h="$WIN_H" -v s="$s" 'BEGIN{printf "%d", h*s}')
    printf "    %-8s 位置 (%s,%s)  缩放 %s  →  窗口 %sx%s\n" "${SEL_NAME[$i]}" "$x" "$y" "$s" "$w" "$h"
  done
  say ""
  exit 0
fi

[ "$N" -eq 0 ] && die "没选到任何程序（--list 看名字）"

# 先清场（--dry-run 只看不动手）
if [ "$DRY" -eq 0 ]; then
  if [ -s "$PIDFILE" ] || pgrep -f "python[0-9.]* .*run_camera\.py" >/dev/null 2>&1; then
    warn "发现已经在跑的程序，先停掉再启动"
    stop_all
  fi
fi

# 拉起
if [ "$DRY" -eq 0 ]; then : > "$PIDFILE"; fi
say ""
ok "启动 $N 个程序（屏幕 ${SCR_W}x${SCR_H}）  日志在 ${D}$LOGDIR${NC}"
for i in $(seq 0 $((N - 1))); do
  name="${SEL_NAME[$i]}"; dir="${SEL_DIR[$i]}"; script="${SEL_SCRIPT[$i]}"; extra="${SEL_ARGS[$i]}"
  IFS=',' read -r wx wy scale <<< "$(layout_cell "$i" "$N" "$SCR_W" "$SCR_H" "$FORCE_SCALE")"

  cmd=("$PY" -u "$script")   # -u：不缓冲，日志才看得见实时输出
  if [ "$NO_WINDOW" -eq 1 ]; then
    cmd+=(--no-window)
  else
    cmd+=(--scale "$scale" --window-pos "$wx,$wy")
    # 摄像头切换滑块会吃掉窗口约 20px 高，还会让画面被 OpenCV 二次拉伸 ——
    # 小屏上这就是"字发糊"的来源之一。一键启动时摄像头由分工表自动选，用不上滑块。
    # 只有程序自己认识 --no-trackbar 时才加（识物版没有滑块，加了会报参数错误）。
    if [ "${TRACKBAR:-0}" -eq 0 ] && grep -q -- "--no-trackbar" "$HERE/$dir/$script" 2>/dev/null; then
      cmd+=(--no-trackbar)
    fi
  fi
  # 额外参数（如 --undistort）拆开
  for a in $extra; do cmd+=("$a"); done

  log="$LOGDIR/${name}_$(date +%H%M%S).log"
  if [ "$DRY" -eq 1 ]; then
    say "  ${D}[dry-run]${NC} cd $dir && DISPLAY=$DISPLAY ${cmd[*]}"
    continue
  fi
  (
    cd "$HERE/$dir" || exit 1
    DISPLAY="${DISPLAY:-:0}" XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}" \
      OPENCV_LOG_LEVEL=SILENT nohup "${cmd[@]}" > "$log" 2>&1 &
    echo "$! $name"
  ) >> "$PIDFILE"
  sleep 0.5
done

[ "$DRY" -eq 1 ] && { say ""; exit 0; }

sleep 2
say ""
alive=0
while read -r pid name; do
  [ -n "${pid:-}" ] || continue
  if kill -0 "$pid" 2>/dev/null; then
    ok "$name 在跑（PID $pid，日志 logs/$(ls -t "$LOGDIR" | grep "^${name}_" | head -1)）"
    alive=$((alive + 1))
  else
    printf '%s✗%s %s 起不来，看日志：%s\n' "$R" "$NC" "$name" "$LOGDIR/$(ls -t "$LOGDIR" | grep "^${name}_" | head -1)"
  fi
done < "$PIDFILE"

say ""
say "  ${D}停止：${NC}./start_all.sh --stop      ${D}单看日志：${NC}tail -f logs/qr_*.log"
say ""
[ "$alive" -eq 0 ] && exit 1
exit 0
