#!/usr/bin/env bash
# [HOME] רץ בטלפון (Termux) או במחשב, לא בשרת: נותן לבוט לצאת ל-NOW דרך
# האינטרנט של המכשיר הזה, כל עוד החלון פתוח.
#
#   bash phone.sh כתובת-השרת
#
# בפעם הראשונה שואל את סיסמת השרת. אחר כך יש מפתח שיודע רק לפתוח את הפורט
# הזה: אי אפשר להריץ איתו פקודות בשרת.
set -u
HOST=${1:-}
[[ $HOST == *@* || -z $HOST ]] || HOST=root@$HOST
SSH_PORT=${2:-22}
BOT=${ZOVEX_BOT:-/opt/zovexsub/repo/bot}
DOOR=${ZOVEX_DOOR:-18090}
KEY=${ZOVEX_KEY:-$HOME/.ssh/zovex_now}
PAGE=https://www.nowtv.com.tr/
[[ -n $HOST ]] || { echo "חסרה כתובת השרת:  bash phone.sh 1.2.3.4"; exit 2; }
command -v ssh >/dev/null || { echo "חסר ssh. להריץ קודם:  pkg install -y openssh"; exit 1; }

mkdir -p "$(dirname "$KEY")"
[[ -f $KEY ]] || ssh-keygen -q -t ed25519 -N '' -C zovex-now -f "$KEY"
base=(-p "$SSH_PORT" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)
quiet=("${base[@]}" -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes)

if ! ssh "${quiet[@]}" "$HOST" ping 2>/dev/null | grep -q zovex-ok; then
  echo "🔑 פעם ראשונה: צריך את סיסמת השרת"
  ssh "${base[@]}" "$HOST" "bash $BOT/phone-door.sh --add $DOOR '$(cat "$KEY.pub")'" || {
    echo "❌ ההתחברות לשרת נכשלה"; exit 1; }
fi

if command -v curl >/dev/null; then
  code=$(curl -s -o /dev/null -m 20 -w '%{http_code}' "$PAGE")
  [[ $code == 200 ]] && echo "✅ NOW נפתח מהאינטרנט הזה" \
    || echo "⚠️ NOW לא נפתח מהאינטרנט הזה ($code). אם יש VPN, לכבות אותו"
fi
command -v termux-wake-lock >/dev/null && termux-wake-lock
trap 'echo; echo "נסגר."; command -v termux-wake-unlock >/dev/null && termux-wake-unlock; exit 0' INT TERM
while :; do
  # חיבור קודם שנותק באמצע עדיין מחזיק את הפורט בשרת, ולכן קודם מפנים אותו
  if ssh "${quiet[@]}" "$HOST" clear 2>/dev/null | grep -q zovex-ok; then
    echo "📶 $(date +%H:%M) מחובר. להשאיר פתוח עד סוף ההורדה (Ctrl+C לסגירה)"
    ssh "${quiet[@]}" -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 \
      -o ServerAliveCountMax=3 -R "$DOOR" "$HOST" 2>/dev/null
  fi
  echo "🔁 $(date +%H:%M) החיבור נותק, מתחבר מחדש"
  sleep "${ZOVEX_PAUSE:-5}"
done
