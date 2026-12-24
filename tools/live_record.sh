#!/usr/bin/env bash
# 实机录屏：播放测试片段，只锁定播放窗口，连续录 N 秒。用法：live_record.sh clip.mp4 out.mov [秒]
set -euo pipefail
CLIP="$1" OUT="$2" SEC="${3:-10}"
APP="$(cd "$(dirname "$0")/.." && pwd)/dist/LiveTranslation.app"
for p in $(pgrep -f 'LiveTranslation.app/Contents/MacOS' || true); do kill "$p"; done
ffplay -v error -loop 0 -left 120 -top 120 -x 1280 -y 720 -noborder "$CLIP" >/dev/null 2>&1 & FP=$!
trap 'kill $FP $(pgrep -f "LiveTranslation.app/Contents/MacOS.*--start-pid $FP") 2>/dev/null || true' EXIT
front() { osascript -e "tell application \"System Events\" to set frontmost of (first process whose unix id is $FP) to true" >/dev/null; }
sleep 2; front; sleep 0.5
open -n -g "$APP" --args --start-pid "$FP"
START=$(date +%s)
until /usr/bin/log show --last 60s --info --predicate 'subsystem == "local.livetranslation"' --style compact | grep -q '预热：'; do
  [ $(($(date +%s) - START)) -lt 55 ] || { echo "预热超时" >&2; exit 1; }; sleep 1
done
front; sleep 7   # 等精修译文换完，录到的只剩位置变化
rm -f "$OUT"
screencapture -x -v -V "$SEC" -R120,120,1280,720 "$OUT"
[ "$(osascript -e 'tell application "System Events" to get unix id of first process whose frontmost is true')" = "$FP" ] || echo "警告：录制期间窗口被切走" >&2
echo "已录制 $OUT"
