#!/usr/bin/env bash
# 用 Developer ID 签名并公证，输出 out/LiveTranslation-macos-arm64.zip。需要钥匙串里有 Developer ID 证书和 notarytool 配置。
# 用法：NOTARY_PROFILE=notary scripts/release_macos.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ID="$(security find-identity -v -p codesigning | awk '/Developer ID Application/{print $2; exit}')"
[ -n "$ID" ] || { echo "没有 Developer ID 证书" >&2; exit 1; }
WORK="$(mktemp -d /tmp/lt-release.XXXXXX)" OUT="$PWD/out/LiveTranslation-macos-arm64.zip"
mkdir -p out
OUT_APP="$WORK/LiveTranslation.app" CODESIGN_IDENTITY="$ID" CODESIGN_TIMESTAMP=1 SKIP_WARM=1 scripts/build_app.sh
ditto -c -k --keepParent "$WORK/LiveTranslation.app" "$WORK/submit.zip"
xcrun notarytool submit "$WORK/submit.zip" --keychain-profile "${NOTARY_PROFILE:-notary}" --wait --timeout 60m | tee "$WORK/notary.log"
grep -q 'status: Accepted' "$WORK/notary.log" || { echo "公证未通过" >&2; exit 1; }
xcrun stapler staple "$WORK/LiveTranslation.app"
spctl --assess --type execute -v "$WORK/LiveTranslation.app"
ditto -c -k --keepParent "$WORK/LiveTranslation.app" "$OUT"
shasum -a 256 "$OUT"
