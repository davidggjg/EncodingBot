#!/usr/bin/env bash
# [PC] רץ במחשב בבית (לינוקס או Ubuntu בתוך Windows), לא בשרת: המחשב צורב
# חלק מהקטעים של כל סרט, במקביל לשרת, כל עוד החלון פתוח.
#
#   bash pc.sh כתובת-השרת
#
# בפעם הראשונה שואל את סיסמת השרת. אחר כך יש מפתח שיודע רק להגיע לפורט
# הצריבה: אי אפשר להריץ איתו פקודות בשרת. המחשב מתחבר לשרת, ואף אחד לא
# יכול להתחבר למחשב.
set -u
HOST=${1:-}
[[ $HOST == *@* || -z $HOST ]] || HOST=root@$HOST
SSH_PORT=${2:-22}
BOT=${ZOVEX_BOT:-/opt/zovexsub/repo/bot}
DOOR=${ZOVEX_DOOR:-18091}
MINE=${ZOVEX_PC_PORT:-$DOOR}
KEY=${ZOVEX_KEY:-$HOME/.ssh/zovex_pc}
export ZOVEX_PC_HOME=${ZOVEX_PC_HOME:-$HOME/.zovex-pc} ZOVEX_PC_PORT=$MINE
[[ -n $HOST ]] || { echo "חסרה כתובת השרת:  bash pc.sh 1.2.3.4"; exit 2; }
for need in ssh python3; do
  command -v $need >/dev/null || {
    echo "חסר $need. להריץ קודם:  sudo apt install -y openssh-client python3"; exit 1; }
done
[[ $(uname -m) == x86_64 ]] || { echo "❌ צריך מעבד אינטל או AMD"; exit 1; }

mkdir -p "$(dirname "$KEY")" "$ZOVEX_PC_HOME"; chmod 700 "$ZOVEX_PC_HOME"
[[ -f $KEY ]] || ssh-keygen -q -t ed25519 -N '' -C zovex-pc -f "$KEY"
base=(-p "$SSH_PORT" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)
quiet=("${base[@]}" -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes)

if ! ssh "${quiet[@]}" "$HOST" ping 2>/dev/null | grep -q zovex-ok; then
  echo "🔑 פעם ראשונה: צריך את סיסמת השרת"
  ssh "${base[@]}" "$HOST" "bash $BOT/pc-door.sh --add $DOOR '$(cat "$KEY.pub")'" || {
    echo "❌ ההתחברות לשרת נכשלה"; exit 1; }
fi

tunnel() {
  # מחבר מחדש עד שהסקריפט נסגר
  local link=
  trap '[[ -n $link ]] && kill $link 2>/dev/null; exit 0' TERM INT
  while :; do
    ssh "${quiet[@]}" -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=10 \
      -o ServerAliveCountMax=3 -L "127.0.0.1:$MINE:127.0.0.1:$DOOR" "$HOST" 2>/dev/null &
    link=$!; wait $link
    echo "🔁 $(date +%H:%M) החיבור לשרת נותק, מתחבר מחדש"
    sleep "${ZOVEX_PAUSE:-5}" & wait $!
  done
}
tunnel & TUNNEL=$!; WORKER=
trap '[[ -n $WORKER ]] && kill $WORKER 2>/dev/null; kill $TUNNEL 2>/dev/null; wait; echo "נסגר."; exit 0' INT TERM
while :; do
  code=$ZOVEX_PC_HOME/worker.py
  ZOVEX_PC_TOKEN=$(ssh "${quiet[@]}" "$HOST" token 2>/dev/null)
  if [[ ! $ZOVEX_PC_TOKEN =~ ^[0-9a-f]{32,}$ ]] \
     || ! ssh "${quiet[@]}" "$HOST" worker > "$code.part" 2>/dev/null \
     || ! python3 -c 'import ast,sys; assert "def main" in ast.unparse(ast.parse(open(sys.argv[1],encoding="utf-8").read()))' "$code.part" 2>/dev/null; then
    echo "⏳ $(date +%H:%M) השרת לא זמין או שהבוט עוד לא עודכן, מנסה שוב"
    sleep "${ZOVEX_PAUSE:-15}" & wait $!; continue
  fi
  mv "$code.part" "$code"; export ZOVEX_PC_TOKEN
  python3 "$code" & WORKER=$!
  wait $WORKER; said=$?; WORKER=
  [[ $said == 0 ]] && { kill $TUNNEL 2>/dev/null; wait; exit 0; }
  sleep "${ZOVEX_PAUSE:-5}" & wait $!
done
