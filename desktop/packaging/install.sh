#!/usr/bin/env bash
# 装到 ~/.local，并加进应用菜单。卸载：install.sh --remove
set -euo pipefail
APP="$HOME/.local/opt/LiveTranslation" ENTRY="$HOME/.local/share/applications/livetranslation.desktop"
if [ "${1:-}" = "--remove" ]; then rm -rf "$HOME/.local/opt/LiveTranslation" "$HOME/.local/share/applications/livetranslation.desktop"; echo "已卸载"; exit; fi
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$(dirname "$APP")" "$(dirname "$ENTRY")"
rm -rf "$HOME/.local/opt/LiveTranslation"
cp -r "$HERE/LiveTranslation" "$APP"
cat > "$ENTRY" <<D
[Desktop Entry]
Type=Application
Name=Live Translation
Name[zh_CN]=实时翻译
Comment=Translate on-screen text in place
Comment[zh_CN]=把屏幕上的外文实时换成译文
Exec="$APP/LiveTranslation"
Icon=$APP/_internal/icon.png
Categories=Utility;
D
echo "已安装，在应用菜单里打开“实时翻译”"
