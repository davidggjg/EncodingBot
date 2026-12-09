#!/usr/bin/env bash
# מתקין ffmpeg חדש (בנייה סטטית) לצד זה של המערכת, ב-/opt/zovexsub/ffmpeg.
# ה-ffmpeg של המערכת לא משתנה בכלל — הבוט משתמש בחדש רק במקומות שבהם
# הישן לא יודע: קרדיט בהחלפת שמע לסרטון H.265 (noise=drop), והמרת
# שמע xHE-AAC.
#
#   bash ffmpeg_setup.sh            התקנה / עדכון
#   bash ffmpeg_setup.sh --check    רק בדיקה
set -euo pipefail
DIR=${FFMPEG_DIR:-/opt/zovexsub/ffmpeg}
URL=https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz

check() {
    if [ ! -x "$DIR/ffmpeg" ]; then
        echo "❌ אין ffmpeg חדש ב-$DIR"; return 1
    fi
    "$DIR/ffmpeg" -hide_banner -version | head -1
    if "$DIR/ffmpeg" -hide_banner -h bsf=noise 2>&1 | grep -Eq '^\s+-?drop\s'; then
        echo "✅ noise=drop קיים — קרדיט ב-H.265 יעבוד"
    else
        echo "❌ noise=drop חסר"; return 1
    fi
}

if [ "${1:-}" = "--check" ]; then check; exit $?; fi

if [ "$(uname -m)" != "x86_64" ]; then
    echo "❌ הבנייה הזאת ל-x86_64 בלבד (כאן: $(uname -m))"; exit 1
fi
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
echo "⬇️ מוריד ffmpeg סטטי…"
curl -fL --retry 3 -o "$TMP/ff.tar.xz" "$URL"
tar -xJf "$TMP/ff.tar.xz" -C "$TMP"
SRC=$(find "$TMP" -maxdepth 2 -type f -name ffmpeg -printf '%h\n' | head -1)
mkdir -p "$DIR"
install -m 755 "$SRC/ffmpeg" "$DIR/ffmpeg"
install -m 755 "$SRC/ffprobe" "$DIR/ffprobe"
check
echo "אין צורך להפעיל מחדש — הבוט בודק את זה בכל עבודה."
