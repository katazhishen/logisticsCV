#!/usr/bin/env bash
# ============================================================================
# sync_to_pi.sh —— 把本目录的代码推到树莓派（笔记本上改代码 → 树莓派上跑）
#
# 用法：
#   ./sync_to_pi.sh                 # 推到默认位置（mDNS 名字，热点下一般能用）
#   ./sync_to_pi.sh --run           # 推完顺便在树莓派上跑一次离线自测
#   PI=rpi5-ip ./sync_to_pi.sh     # mDNS 不好使时改用 IP 别名（备胎）
#   PI=kata@192.168.43.15 ./sync_to_pi.sh    # 或者手动写 IP
#   DEST=/home/kata/qr_task ./sync_to_pi.sh  # 想换目标目录
#
# 前置：~/.ssh/config 里已配好 pi 别名（见下），并且 ssh pi 不用输密码：
#   Host pi
#       HostName kataraspberrypi.local
#       User kata
#       IdentityFile ~/.ssh/id_ed25519
# ============================================================================
set -euo pipefail

PI="${PI:-pi}"          # 别名，定义在 ~/.ssh/config 里（mDNS 名字 + 免密密钥）
DEST="${DEST:-/home/kata/qr_task}"
SRC="$(cd "$(dirname "$0")" && pwd)"
MAMBA_ROOT="${MAMBA_ROOT:-/home/kata/yes}"   # 现在的 micromamba 装在 ~/yes/bin，ROOT_PREFIX 就是 ~/yes

# ── 可选：把 git 提交也推过去（树莓派连不上 GitHub 时用这条）──
# 用法：./sync_to_pi.sh --git
if [ "${1:-}" = "--git" ]; then
  echo "==> 推送 git 提交到 $PI（走 SSH，不经过 GitHub）"
  git -C "$SRC" remote get-url pi >/dev/null 2>&1 || \
    git -C "$SRC" remote add pi "$PI:$DEST"
  git -C "$SRC" push -q pi "HEAD:refs/heads/sync-from-laptop"
  ssh "$PI" "cd $DEST && git merge --ff-only sync-from-laptop && git branch -d sync-from-laptop && git log --oneline -1"
  echo "==> git 已同步，下面继续推文件"
fi

echo "==> 从 $SRC 同步到 $PI:$DEST"

# 只推"该上车的文件"：脚本、文档、测试码图。
# 不推 out/（那是运行产物）、不推 __pycache__、不推本地的大样张。
rsync -av --human-readable \
      --include='*/' \
      --include='*.py' \
      --include='*.md' \
      --include='taskcode_*.png' \
      --exclude='*' \
      "$SRC"/ "$PI:$DEST"/

echo
echo "==> 树莓派上现在的文件："
ssh -o BatchMode=yes "$PI" "ls -1 $DEST"

if [[ "${1:-}" == "--run" ]]; then
  echo
  echo "==> 在树莓派上跑离线自测（不需要摄像头/ROS 2）"
  ssh -o BatchMode=yes "$PI" \
    "cd $DEST && export MAMBA_ROOT_PREFIX=$MAMBA_ROOT && \
     /home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python test_integration.py 2>&1 | tail -5"
fi

echo
echo "完成。要去树莓派上跑实时窗口："
echo "  ssh $PI"
echo "  export MAMBA_ROOT_PREFIX=$MAMBA_ROOT"
echo "  /home/kata/yes/bin/micromamba run -p /home/kata/yes/envs/ros_jazzy python qr_ros2_node.py --cam /dev/video0 --budget 40"
