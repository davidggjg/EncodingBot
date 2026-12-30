#!/usr/bin/env bash
# [HOME] הצד של השרת ל-phone.sh.
#   --add PORT "מפתח"   מאשר מפתח שיודע רק לפתוח את הפורט הזה
#   בלי פרמטרים         רץ מתוך המפתח עצמו: מפנה פורט שנשאר מחיבור שנותק
set -u
if [[ ${1:-} == --add ]]; then
  door=$2; key=$3
  [[ $door =~ ^[0-9]+$ && $key =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+\ zovex-now$ ]] \
    || { echo "מפתח לא תקין"; exit 2; }
  file=${ZOVEX_KEYS:-$HOME/.ssh/authorized_keys}
  mkdir -p "$(dirname "$file")"; touch "$file"; chmod 600 "$file"
  grep -qF "$key" "$file" && exit 0
  [[ -s $file && -n $(tail -c1 "$file") ]] && echo >> "$file"
  me="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/phone-door.sh"
  echo "restrict,port-forwarding,permitlisten=\"$door\",permitopen=\"127.0.0.1:1\",command=\"DOOR=$door bash $me\" $key" >> "$file"
  echo "✅ המפתח אושר"; exit 0
fi
if [[ ${SSH_ORIGINAL_COMMAND:-} == clear && ${DOOR:-} =~ ^[0-9]+$ ]]; then
  # רק sshd: אם תוכנה אחרת מחזיקה את הפורט, לא נוגעים בה
  for pid in $(ss -ltnpH "sport = :$DOOR" 2>/dev/null \
               | grep -oE '"sshd[^"]*",pid=[0-9]+' | grep -oE '[0-9]+$' | sort -u); do
    kill "$pid" 2>/dev/null
  done
  sleep 0.5
fi
echo zovex-ok
