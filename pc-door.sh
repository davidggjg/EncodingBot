#!/usr/bin/env bash
# [PC] הצד של השרת ל-pc.sh.
#   --add PORT "מפתח"   מאשר מפתח שיודע רק להגיע לפורט הצריבה
#   בלי פרמטרים         רץ מתוך המפתח עצמו: מוסר את הסיסמה ואת התוכנית
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ ${1:-} == --add ]]; then
  door=$2; key=$3
  [[ $door =~ ^[0-9]+$ && $key =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+\ zovex-pc$ ]] \
    || { echo "מפתח לא תקין"; exit 2; }
  file=${ZOVEX_KEYS:-$HOME/.ssh/authorized_keys}
  mkdir -p "$(dirname "$file")"; touch "$file"; chmod 600 "$file"
  grep -qF "$key" "$file" && exit 0
  [[ -s $file && -n $(tail -c1 "$file") ]] && echo >> "$file"
  echo "restrict,port-forwarding,permitopen=\"127.0.0.1:$door\",permitlisten=\"127.0.0.1:1\",command=\"bash $here/pc-door.sh\" $key" >> "$file"
  echo "✅ המפתח אושר"; exit 0
fi
case "${SSH_ORIGINAL_COMMAND:-}" in
  token)  cat "$here/.pc-token" ;;
  worker) cat "$here/pc_worker.py" ;;
  *)      echo zovex-ok ;;
esac
