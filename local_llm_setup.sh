#!/usr/bin/env bash
# מתקין את מודל התרגום המקומי (DictaLM 3.0, 12B, Q4_K_M ~7.5GB) כגיבוי
# לג'ימיני. השירות לא רץ כל הזמן — הבוט מפעיל אותו רק כשחלונות נכשלו,
# ומכבה בסוף, כדי לא לתפוס 8GB זיכרון לחינם.
#
#   bash local_llm_setup.sh          התקנה + מדידת מהירות
#   bash local_llm_setup.sh --bench  מדידת מהירות בלבד
#   bash local_llm_setup.sh --remove מסיר הכל (שירות, מודל, venv, הגדרות)
set -euo pipefail

ROOT=/opt/zovexsub
BOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$BOT/.env"
LVENV="$ROOT/llmvenv"
MODELS="$ROOT/models"
MODEL="$MODELS/DictaLM-3.0-Nemotron-12B-Instruct-Q4_K_M.gguf"
REPO_ID=dicta-il/DictaLM-3.0-Nemotron-12B-Instruct-GGUF
SVC=zovexsub-llm
PORT=8090
URL="http://127.0.0.1:$PORT"
THREADS=$(( $(nproc) > 4 ? $(nproc) - 2 : $(nproc) ))

set_env() {  # set_env NAME VALUE — מחליף שורה קיימת או מוסיף
  touch "$ENV_FILE"
  if grep -q "^$1=" "$ENV_FILE"; then
    sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"
  else
    echo "$1=$2" >> "$ENV_FILE"
  fi
}

bench() {
  echo "== מדידת מהירות (25 שורות) =="
  systemctl start "$SVC"
  for i in $(seq 1 60); do curl -sf "$URL/v1/models" >/dev/null && break; sleep 5; done
  cd "$BOT"
  LOCAL_LLM_URL="$URL" "$ROOT/venv/bin/python" - <<'PY'
import asyncio, time
from zovexsub import localllm
lines = ["I told you I was fine.", "You say that every time it starts working.",
 "It's not even a full dose.", "It's what I could get.", "What did you do?",
 "Have you seen this person?", "Stop right there.", "Raven, what did you do?",
 "I got a deal.", "You know...", "...gave away a few secrets.",
 "You're not gonna tell on me, are you?", "I'm serious.",
 "It's not worth the risk.", "This is meant for somebody else.",
 "Somebody who's struggling just as much as we are.",
 "I think we're struggling just fine...", "...if you ask me.", "Okay.",
 "When I get better,", "round two?", "What's going on?", "Strap in.",
 "Chloe, take it.", "I said take it."]
t = time.time()
out = asyncio.run(localllm.translate(lines, "אנגלית",
                  "מגדר הדמויות: Raven — נקבה, Chloe — נקבה"))
dt = time.time() - t
for a, b in zip(lines, out):
    print(f"{a}\n   → {b}")
ok = sum(bool(x) for x in out)
print(f"\n{ok}/{len(lines)} שורות ב-{dt:.0f} שניות "
      f"(≈{dt / len(lines) * 1500 / 60:.0f} דקות לסרט של 1500 שורות, אם כולו נופל)")
PY
  systemctl stop "$SVC"
}

if [ "${1:-}" = "--remove" ]; then
  systemctl stop "$SVC" 2>/dev/null || true
  rm -f "/etc/systemd/system/$SVC.service" /etc/sudoers.d/zovexsub-llm
  systemctl daemon-reload
  sed -i '/^LOCAL_LLM_URL=/d;/^LOCAL_LLM_SERVICE=/d' "$ENV_FILE"
  echo "כדי למחוק גם את הקבצים (כ-8GB):"
  echo "  rm -rf $LVENV $MODEL"
  exit 0
fi

if [ "${1:-}" = "--bench" ]; then bench; exit 0; fi

echo "== 1/5 כלי בנייה =="
# needrestart (אובונטו) נתקע אחרי התקנה על "Restarting services..." —
# ומפעיל מחדש שירותים, כולל הבוט. לכן: מדלגים אם הכלים כבר קיימים,
# ואם לא — מתקינים בלי שהוא ישאל או יפעיל מחדש דבר
if command -v gcc >/dev/null && command -v g++ >/dev/null \
   && command -v cmake >/dev/null && python3 -m venv --help >/dev/null 2>&1; then
  echo "כבר מותקנים — מדלג"
else
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 NEEDRESTART_MODE=l \
    apt-get install -y -q build-essential cmake python3-venv curl >/dev/null
fi

echo "== 2/5 llama.cpp (בנייה ~10 דקות) =="
[ -x "$LVENV/bin/python" ] || python3 -m venv "$LVENV"
"$LVENV/bin/pip" install -q --upgrade pip
CMAKE_ARGS="-DGGML_NATIVE=ON" "$LVENV/bin/pip" install -q 'llama-cpp-python[server]'

echo "== 3/5 המודל (~7.5GB) =="
mkdir -p "$MODELS"
if [ ! -s "$MODEL" ] || [ "$(stat -c %s "$MODEL")" -lt 7000000000 ]; then
  curl -fL -C - --retry 5 -o "$MODEL" \
    "https://huggingface.co/$REPO_ID/resolve/main/$(basename "$MODEL")"
fi
ls -lh "$MODEL"

echo "== 4/5 שירות systemd (לא עולה באתחול — הבוט מפעיל לפי צורך) =="
cat > "/etc/systemd/system/$SVC.service" <<UNIT
[Unit]
Description=Zovex local translation model (DictaLM 3.0)

[Service]
Type=simple
ExecStart=$LVENV/bin/python -m llama_cpp.server --model $MODEL --n_ctx 4096 --n_threads $THREADS --use_mmap false --host 127.0.0.1 --port $PORT
# אם הזיכרון נגמר — המודל נהרג, לא הבוט
MemoryMax=10G
Nice=5
StandardOutput=append:/var/log/zovexsub-llm.log
StandardError=append:/var/log/zovexsub-llm.log
UNIT
systemctl daemon-reload

BOT_USER=$(systemctl show -p User --value zovexsub 2>/dev/null || true)
if [ -n "$BOT_USER" ] && [ "$BOT_USER" != "root" ]; then
  echo "$BOT_USER ALL=(root) NOPASSWD: /usr/bin/systemctl start $SVC, /usr/bin/systemctl stop $SVC, /bin/systemctl start $SVC, /bin/systemctl stop $SVC" \
    > /etc/sudoers.d/zovexsub-llm
  chmod 440 /etc/sudoers.d/zovexsub-llm
  echo "הבוט רץ כ-$BOT_USER — נוספה הרשאה להפעיל/לכבות את $SVC"
fi

echo "== 5/5 הגדרות הבוט =="
set_env LOCAL_LLM_URL "$URL"
set_env LOCAL_LLM_SERVICE "$SVC"

bench
echo
echo "✅ הותקן. הפעל מחדש את הבוט כדי שיקרא את ההגדרות:"
echo "   bash $BOT/update.sh --restart"
