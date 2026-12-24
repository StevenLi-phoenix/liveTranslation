#!/usr/bin/env bash
# 打包 dist/LiveTranslation.app。用固定证书签名，屏幕录制授权在重新构建后仍然有效。
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f Models/meta.json ] || { echo "缺少 Models/，先跑 scripts/fetch_models.py macos" >&2; exit 1; }
swift build -c release
VERSION="$(awk -F'[][]' '/^## \[[0-9]/{print $2; exit}' CHANGELOG.md)"
APP="${OUT_APP:-dist/LiveTranslation.app}"
[ ! -e "$APP" ] || /usr/bin/trash "$APP" 2>/dev/null || rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp .build/release/LiveTranslation "$APP/Contents/MacOS/"
cp -R Models LICENSE THIRD_PARTY.md "$APP/Contents/Resources/"
cat > "$APP/Contents/Info.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.livetranslation</string>
<key>CFBundleName</key><string>实时翻译</string>
<key>CFBundleExecutable</key><string>LiveTranslation</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$VERSION</string>
<key>LSMinimumSystemVersion</key><string>26.0</string>
<key>LSUIElement</key><true/>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
P
ID="${CODESIGN_IDENTITY:-$(security find-identity -v -p codesigning | awk '/^ *1\)/{print $2}')}"
codesign --force --options runtime ${CODESIGN_TIMESTAMP:+--timestamp} --sign "${ID:--}" "$APP"
codesign --verify --strict "$APP"
if [ -z "${SKIP_WARM:-}" ]; then
  echo "预热识别模型（本机首次约 30 秒）"
  "$APP/Contents/MacOS/LiveTranslation" --warm
fi
echo "$APP"
