#!/usr/bin/env bash
# [EXITS] מוסיף יציאות חינמיות לרשת עבור NOW, ומשאיר רק את אלה שעבדו.
#
#   bash exits.sh [קישור לפרק]      בודק, שומר ל-.env ומפעיל את הבוט מחדש
#   bash exits.sh --off             מוריד את הכול ומחזיר למצב הקודם
#
# היציאות הן השרתים של Opera VPN דרך opera-proxy (קוד פתוח, MIT). כל אחת
# בקונטיינר נפרד בלי הרשאות, פתוחה רק ל-127.0.0.1. רק התעבורה ל-NOW עוברת בהן.
set -uo pipefail
BOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=${ZOVEX_PY:-/opt/zovexsub/venv/bin/python}
SERVICE=${ZOVEX_SERVICE:-zovexsub}
VERSION=v1.15.0
IMAGE=zovex-opera-proxy:$VERSION
ZONES=(EU AS AM)
PAGE=${1:-https://www.nowtv.com.tr/Sahtekarlar/bolum/1}

WORK="$(sed -n 's/^WORK_DIR=//p' "$BOT/.env" 2>/dev/null | head -1)"
ACTIVE="${WORK:-/tmp/zovexsub}/active.json"
busy() { [[ -s "$ACTIVE" ]] && grep -q '[0-9]' "$ACTIVE"; }
if busy; then
  echo "⏳ עבודה רצה בבוט. לעצור אותה או לחכות שתסתיים, ואז להריץ שוב."; exit 1
fi
command -v docker >/dev/null || { echo "❌ אין docker בשרת"; exit 1; }

drop() { docker rm -f "zovex-exit-$1" >/dev/null 2>&1; }
if [[ "$PAGE" == --off ]]; then
  for z in "${ZONES[@]}"; do drop "$z"; done
  sed -i '/^FETCH_PROXY_EXTRA=/d' "$BOT/.env"
  systemctl restart "$SERVICE"; echo "✅ היציאות הנוספות הוסרו"; exit 0
fi

# אין תמונה מוכנה ב-Docker Hub, ולכן בונים מהמקור. הגרסה קבועה, ו-go מאמת
# את הקוד מול sum.golang.org. נבנה פעם אחת, והתוצאה כ-10MB
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "בונה את opera-proxy $VERSION מהמקור (פעם אחת, כמה דקות)"
  BUILD="$(mktemp -d)"
  cat > "$BUILD/Dockerfile" <<EOF
FROM golang:1.24-alpine AS build
RUN CGO_ENABLED=0 GOBIN=/out go install -ldflags "-s -w" github.com/Snawoot/opera-proxy@$VERSION
FROM scratch
COPY --from=build /out/opera-proxy /opera-proxy
USER 9999:9999
EXPOSE 18080/tcp
ENTRYPOINT ["/opera-proxy", "-bind-address", "0.0.0.0:18080"]
EOF
  docker build -q -t "$IMAGE" "$BUILD" >/dev/null 2>"$BUILD/err"; built=$?
  if (( built )); then
    echo "❌ הבנייה נכשלה:"; tail -8 "$BUILD/err"; rm -rf "$BUILD"; exit 1
  fi
  rm -rf "$BUILD"
fi
# פורט שתפוס בידי תוכנה אחרת אינו שלנו. נמדד אצל המשתמש: 18081 היה תפוס
taken() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
declare -A PORT
for z in "${ZONES[@]}"; do drop "$z"; done
port=18101; list=""
for z in "${ZONES[@]}"; do
  while taken "$port"; do port=$((port+1)); done
  PORT[$z]=$port
  docker run -d --name "zovex-exit-$z" --restart unless-stopped \
    --read-only --cap-drop ALL --security-opt no-new-privileges \
    --memory 256m --log-opt max-size=1m -p "127.0.0.1:$port:18080" \
    "$IMAGE" -country "$z" >/dev/null || echo "❌ $z לא עלה"
  list+="${list:+,}http://127.0.0.1:$port"; port=$((port+1))
done
for _ in $(seq 1 15); do
  up=0
  for p in "${PORT[@]}"; do
    curl -s -o /dev/null -m 4 --proxy "http://127.0.0.1:$p" https://www.cloudflare.com/cdn-cgi/trace && up=$((up+1))
  done
  (( up == 3 )) && break; sleep 2
done
echo "יציאות שעלו: $up מתוך 3"
cd "$BOT" || exit 1
OUT="$("$PY" exits.py "$PAGE" --try "$list" --save 2>&1)"; code=$?
echo "$OUT" | grep -v '^KEEP'
KEEP="$(echo "$OUT" | sed -n 's/^KEEP//p')"
kept=0
for z in "${ZONES[@]}"; do
  if [[ " $KEEP " == *":${PORT[$z]} "* ]]; then kept=$((kept+1)); else
    echo "--- $z לא נשמרה:"; docker logs --tail 2 "zovex-exit-$z" 2>&1 | cut -c1-160; drop "$z"
  fi
done
(( code == 0 )) || sed -i '/^FETCH_PROXY_EXTRA=/d' "$BOT/.env"
if busy; then
  echo "✅ נשמרו $kept יציאות. עבודה התחילה בינתיים, ולכן כשתסתיים: systemctl restart $SERVICE"
else
  systemctl restart "$SERVICE" && echo "✅ נשמרו $kept יציאות חדשות, והבוט הופעל מחדש"
fi
