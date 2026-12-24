#!/usr/bin/env bash
# 生成 Models/：QTS 权重 → 可换词的 Core ML 图 + 字形表。只需跑一次，约 3 分钟，工作区约 1.5 GB（可删）。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${1:-/tmp/lt-qts}"
mkdir -p "$WORK" "$ROOT/Models"
[ -d "$WORK/qts" ] || git clone -q --depth 1 https://github.com/StevenLi-phoenix/qts-query-text-spotting "$WORK/qts"
[ -f "$WORK/rt/VERSION.json" ] || "$WORK/qts/deploy/mac/install.sh" --prefix "$WORK/rt"
export QTS_FONT_ROOT="$WORK/rt/fonts"
PY="$WORK/rt/venv/bin/python"
"$PY" "$ROOT/tools/export_qts.py" --ckpt "$WORK/rt/weights/final.pt" --out "$WORK/models"
"$PY" "$ROOT/tools/make_glyphs.py" --out "$ROOT/Models/glyphs.bin"
for m in Spotter QueryEncoder; do xcrun coremlcompiler compile "$WORK/models/$m.mlpackage" "$ROOT/Models/"; done
cp "$WORK/models/meta.json" "$ROOT/Models/"
echo "完成：$ROOT/Models"
