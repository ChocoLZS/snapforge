#!/usr/bin/env bash
# 端到端验证截图遮罩：用 xdotool 在真实 X11 会话里模拟“拖动选区 → 回车复制”。
# 用法： tools/e2e_capture.sh [输出png] [x1 y1 x2 y2]
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-/tmp/snapforge_e2e.png}"
X1="${2:-400}"; Y1="${3:-300}"; X2="${4:-900}"; Y2="${5:-700}"
export DISPLAY="${DISPLAY:-:0}"
export PYTHONPATH="$ROOT"

pkill -f "tools/dev_capture.py" 2>/dev/null; sleep 0.4   # 清理上一轮残留实例，避免遮罩叠层
rm -f "$OUT"
python3 "$ROOT/tools/dev_capture.py" --mode region --out "$OUT" --timeout 30 --log DEBUG \
    > /tmp/snapforge_e2e.json 2>/tmp/snapforge_e2e.log &
APP_PID=$!

# 等待遮罩出现（窗口标题为 SnapForge 截图）
for _ in $(seq 1 40); do
    if xdotool search --name "SnapForge 截图" >/dev/null 2>&1; then break; fi
    sleep 0.25
done
sleep 1.2

xdotool mousemove "$X1" "$Y1"; sleep 0.35
xdotool mousedown 1;            sleep 0.35
# 分步移动，模拟真实拖动（顺便验证 hover 窗口识别路径）
steps=8
for i in $(seq 1 $steps); do
    mx=$(( X1 + (X2 - X1) * i / steps ))
    my=$(( Y1 + (Y2 - Y1) * i / steps ))
    xdotool mousemove "$mx" "$my"
    sleep 0.06
done
sleep 0.3
xdotool mouseup 1;              sleep 0.6
xdotool key Return;             sleep 0.6

wait $APP_PID
CODE=$?
echo "---- app exit: $CODE ----"
cat /tmp/snapforge_e2e.json
echo
echo "---- expected size: $((X2 - X1)) x $((Y2 - Y1)) ----"
if [ -f "$OUT" ]; then
    python3 - "$OUT" <<'PY'
import sys
from PIL import Image
im = Image.open(sys.argv[1])
print("actual file size:", im.size, im.mode)
PY
else
    echo "!! 没有生成输出文件"
fi
exit $CODE
