#!/bin/sh
# v2.3.21: ブラウザ解題 (CAPTCHA) 用の Chrome for Testing を
# tools/chrome/ に導入するセットアップスクリプト。
#
# Bot のブラウザ解題は、Bot が動くマシン上の Chrome を使う。
# このスクリプトは Chrome for Testing 158 (linux64) を
# tools/chrome/chrome-linux64/chrome に配置する (約 170MB)。
# 既にあれば何もしない。CHROME_PATH 環境変数で別の Chrome を
# 指定している場合は不要。
#
# 追加で必要なもの:
# - Xvfb (headed Chrome 用)。無くても headless で試みるが、
#   実証済みの構成は Xvfb + headed。Debian/Ubuntu なら
#   `sudo apt install xvfb` で入る。
# - unzip (展開用)。
set -e
cd "$(dirname "$0")"

VERSION="158.0.8127.88"
DEST="tools/chrome"
BIN="$DEST/chrome-linux64/chrome"

if [ -x "$BIN" ]; then
    echo "Chrome は導入済み: $BIN"
    "$BIN" --version || true
    exit 0
fi

if ! command -v unzip >/dev/null 2>&1; then
    echo "unzip が必要です (sudo apt install unzip)" >&2
    exit 1
fi

mkdir -p "$DEST"
TMPZIP="$(mktemp -d)/chrome-linux64.zip"
URL="https://storage.googleapis.com/chrome-for-testing-public/$VERSION/linux64/chrome-linux64.zip"
echo "Chrome for Testing $VERSION をダウンロードします: $URL"
if command -v curl >/dev/null 2>&1; then
    curl -fL -o "$TMPZIP" "$URL"
else
    wget -O "$TMPZIP" "$URL"
fi
unzip -q -o "$TMPZIP" -d "$DEST"
chmod +x "$BIN"
echo "導入完了: $BIN"
"$BIN" --version || true

if command -v Xvfb >/dev/null 2>&1; then
    echo "Xvfb: あり (headed 構成で動きます)"
else
    echo "Xvfb: なし (headless で試みます。入れるなら sudo apt install xvfb)"
fi
