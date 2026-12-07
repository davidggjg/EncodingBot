"""ניהול מפתחות מתוך הבוט, למנהל בלבד: רשימה, הוספה, מחיקה ובדיקה.

עד עכשיו הוספת מפתח דרשה SSH לשרת והרצת addkey.sh, ואחריה הפעלה מחדש.
כאן הכול מטלגרם, ובלי הפעלה מחדש: הרשימות ב-config מתעדכנות במקום,
ומאגרי המפתחות של ג'ימיני מקבלים את המפתח החדש מיד — גם באמצע עבודה.
ה-.env נכתב באותו רגע, כך שהמפתח שורד גם הפעלה מחדש.

זיהוי הספק לפי צורת המפתח: AQ.… או AIza… הוא ג'ימיני, gsk_… הוא Groq.
מאמצע 2026 AI Studio מנפיק רק מפתחות AQ. ("Auth keys") — הם עובדים
בכותרת x-goog-api-key בדיוק כמו הישנים.

אבטחה: ההודעה שבה הודבק המפתח נמחקת מהצ'אט מיד אחרי הקריאה, ובכל
תצוגה המפתח מוסתר (6 תווים ראשונים ו-4 אחרונים).
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

ENV_FILE = Path(config.__file__).resolve().parent.parent / ".env"

PROVIDERS = {
    "gemini": ("GEMINI_API_KEYS", "ג'ימיני"),
    "groq": ("GROQ_API_KEYS", "Groq"),
    "openrouter": ("OPENROUTER_API_KEYS", "OpenRouter"),
}

HELP = (
    "<b>🔑 ניהול מפתחות</b>\n"
    "<code>/keys</code> — כל המפתחות, מוסתרים, עם השימוש בדקה האחרונה\n"
    "<code>/addkey מפתח</code> — הוספה (ג'ימיני, Groq או OpenRouter, מזוהה לבד). "
    "אפשר כמה מפתחות בהודעה אחת, מופרדים ברווח או בשורות\n"
    "<code>/delkey gemini 3</code> — מחיקה לפי המספר ברשימה\n"
    "<code>/testkeys</code> — בדיקה אמיתית של כל מפתח: עובד, נגמרה "
    "המכסה, או פסול\n\n"
    "⚠️ גוגל סופרת מכסה <b>לפי פרויקט</b>. איסוף מפתחות מכמה חשבונות "
    "כדי לעקוף את המכסה החינמית מפר את תנאי השימוש ועלול להביא להשעיה "
    "(קרה ב-12/2026). הדרך הבטוחה למכסה גדולה יותר: פרויקט אחד עם חיוב.\n"
    "אותו כלל ב-Groq וב-OpenRouter: <b>מפתח אחד, מחשבון אחד</b>. "
    "ב-OpenRouter צור מפתח עם Credit limit 0 — רק מודלים חינמיים."
)


def mask(key: str) -> str:
    return f"{key[:6]}…{key[-4:]}" if len(key) > 12 else "…"


def detect(key: str) -> str:
    # AQ. — הפורמט החדש של AI Studio (מאמצע 2026). AIza — הישן
    if (key.startswith("AQ.") and len(key) >= 20) or \
            (key.startswith("AIza") and len(key) >= 30):
        return "gemini"
    if key.startswith("gsk_") and len(key) >= 30:
        return "groq"
    if key.startswith("sk-or-") and len(key) >= 40:
        return "openrouter"
    return ""


def keys_of(provider: str) -> list[str]:
    return getattr(config, PROVIDERS[provider][0])


def split_keys(text: str) -> list[str]:
    """מוציא מהטקסט את כל מה שנראה כמו מפתח, בלי כפילויות."""
    seen: list[str] = []
    for token in text.replace(",", " ").split():
        token = token.strip().strip("\"'<>")
        if detect(token) and token not in seen:
            seen.append(token)
    return seen


def _write_env(provider: str) -> None:
    """כותב את הרשימה העדכנית לשורה אחת ב-.env. אטומי: קובץ זמני והחלפה."""
    name = PROVIDERS[provider][0]
    row = f"{name}=" + ",".join(keys_of(provider))
    try:
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    # שורה קיימת (גם אם המפתחות פרוסים על כמה שורות בתוך מרכאות — אז
    # נמחקות גם שורות ההמשך עד המרכאה הסוגרת)
    out: list[str] = []
    placed = False
    skipping = False
    for line in lines:
        if skipping:
            if line.rstrip().endswith('"'):
                skipping = False
            continue
        if line.startswith(f"{name}="):
            if not placed:
                out.append(row)
                placed = True
            value = line.split("=", 1)[1].strip()
            if value.startswith('"') and not (len(value) > 1 and value.endswith('"')):
                skipping = True
            continue
        out.append(line)
    if not placed:
        out.append(row)
    tmp = ENV_FILE.with_suffix(".env.tmp")
    tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(ENV_FILE)
    os.environ[name] = ",".join(keys_of(provider))


def _sync_pools(provider: str) -> None:
    """מאגרי המפתחות שכבר נוצרו מקבלים את הרשימה החדשה מיד."""
    from . import keypool
    keypool.sync(provider, keys_of(provider))


def add(keys: list[str]) -> tuple[list[str], list[str]]:
    """(נוספו, היו כבר). כותב ל-.env ומעדכן את הבוט החי."""
    added, dup = [], []
    touched = set()
    for key in keys:
        provider = detect(key)
        if not provider:
            continue
        current = keys_of(provider)
        if key in current:
            dup.append(key)
            continue
        current.append(key)          # במקום — כל הקוד קורא את אותה רשימה
        added.append(key)
        touched.add(provider)
    for provider in touched:
        _write_env(provider)
        _sync_pools(provider)
        log.info("מפתחות %s: נוספו, עכשיו %d", provider, len(keys_of(provider)))
    return added, dup


def remove(provider: str, number: int) -> str:
    """מוחק את המפתח במספר הזה (מ-1). מחזיר את המפתח המוסתר, או ריק."""
    current = keys_of(provider)
    if not 1 <= number <= len(current):
        return ""
    if len(current) == 1:
        raise ValueError("זה המפתח האחרון — בלעדיו הספק הזה לא יעבוד")
    gone = current.pop(number - 1)
    _write_env(provider)
    _sync_pools(provider)
    log.info("מפתחות %s: נמחק %s, נשארו %d", provider, mask(gone), len(current))
    return mask(gone)


async def probe(provider: str, key: str) -> tuple[str, str]:
    """('ok' | 'quota' | 'bad' | 'net', הסבר). בדיקה אמיתית ולא רק "המפתח קיים".

    בג'ימיני: בקשה זעירה למודל הקל ביותר (טוקן אחד) — רק כך רואים
    שהמכסה נגמרה. רשימת המודלים עונה 200 גם כשאין שום מכסה"""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=30) as http:
            if provider == "gemini":
                reply = await http.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{config.GEMINI_LAST_RESORT_MODEL}:generateContent",
                    headers={"x-goog-api-key": key},
                    json={"contents": [{"parts": [{"text": "hi"}]}],
                          "generationConfig": {"maxOutputTokens": 1}})
            elif provider == "openrouter":
                reply = await http.get(
                    "https://openrouter.ai/api/v1/key",
                    headers={"Authorization": f"Bearer {key}"})
            else:
                reply = await http.get(
                    "https://api.groq.com/openai/v1/models",
                    headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        return "net", f"אין חיבור ({type(exc).__name__})"
    code = reply.status_code
    if code == 200:
        return "ok", "עובד"
    if code == 429:
        return "quota", "המכסה נגמרה כרגע (429)"
    if code in (400, 401, 403):
        return "bad", f"פסול או חסום ({code})"
    return "net", f"תשובה לא צפויה ({code})"


ICONS = {"ok": "✅", "quota": "⏳", "bad": "❌", "net": "⚠️"}


def listing() -> str:
    from . import keypool
    rows = []
    for provider, (_, label) in PROVIDERS.items():
        current = keys_of(provider)
        used = keypool.usage(provider)
        rows.append(f"<b>{label}</b> · {len(current)} מפתחות")
        for number, key in enumerate(current, 1):
            extra = used.get(key, "")
            rows.append(f"  {number}. <code>{mask(key)}</code>"
                        + (f" · {extra}" if extra else ""))
        rows.append("")
    return "\n".join(rows).strip()


async def handle(name: str, text: str, chat, message_id: int, say, delete) -> bool:
    """פקודות המפתחות. say(chat, text), delete(chat, message_id)."""
    rest = text.split(None, 1)[1] if len(text.split()) > 1 else ""
    if name == "/keys":
        await say(chat, listing() + "\n\n" + HELP)
        return True
    if name == "/addkey":
        found = split_keys(rest)
        # ההודעה עם המפתח לא נשארת בצ'אט, גם אם ההוספה תיכשל
        if rest:
            await delete(chat, message_id)
        if not found:
            await say(chat, "לא מצאתי מפתח. ג'ימיני מתחיל ב-<code>AQ.</code> (או "
                            "<code>AIza</code> בישנים), "
                            "Groq ב-<code>gsk_</code>, OpenRouter ב-<code>sk-or-</code>.\nשימוש: "
                            "<code>/addkey המפתח</code>")
            return True
        report, good = [], []
        for key in found:
            provider = detect(key)
            state, note = await probe(provider, key)
            report.append(f"{ICONS[state]} {PROVIDERS[provider][1]} "
                          f"<code>{mask(key)}</code> — {note}")
            # מכסה שנגמרה היא עדיין מפתח תקין: היא מתחדשת מחר
            if state in ("ok", "quota"):
                good.append(key)
        added, dup = add(good)
        tail = []
        if added:
            tail.append(f"➕ נוספו {len(added)} — בשימוש כבר עכשיו, בלי הפעלה מחדש")
        if dup:
            tail.append(f"↩️ {len(dup)} היו ברשימה כבר")
        if any(detect(k) in ("groq", "openrouter") and len(keys_of(detect(k))) > 1
               for k in added):
            tail.append("⚠️ יש עכשיו יותר ממפתח אחד באותו ספק. אם הם מחשבונות "
                        "שונים — זה מפר את תנאי השימוש ועלול להביא לחסימה. "
                        "השאר מפתח אחד (<code>/delkey</code>).")
        if len(good) < len(found):
            tail.append("❌ מפתח פסול לא נוסף")
        await say(chat, "\n".join(report + [""] + tail))
        return True
    if name == "/delkey":
        parts = rest.split()
        provider = parts[0].lower() if parts else ""
        if provider not in PROVIDERS or len(parts) < 2 or not parts[1].isdigit():
            await say(chat, "שימוש: <code>/delkey gemini 3</code> או "
                            "<code>/delkey groq 1</code> — המספר מ-<code>/keys</code>")
            return True
        try:
            gone = remove(provider, int(parts[1]))
        except ValueError as exc:
            await say(chat, f"✋ {exc}")
            return True
        await say(chat, f"🗑️ נמחק <code>{gone}</code>" if gone
                  else "אין מפתח במספר הזה. ראה <code>/keys</code>")
        return True
    if name == "/testkeys":
        await say(chat, "🔎 בודק את כל המפתחות…")
        rows = []
        for provider, (_, label) in PROVIDERS.items():
            rows.append(f"<b>{label}</b>")
            counts: dict[str, int] = {}
            for number, key in enumerate(keys_of(provider), 1):
                state, note = await probe(provider, key)
                counts[state] = counts.get(state, 0) + 1
                rows.append(f"  {number}. {ICONS[state]} <code>{mask(key)}</code> — {note}")
            rows.append("  " + " · ".join(f"{ICONS[s]} {n}" for s, n in counts.items()))
            rows.append("")
        await say(chat, "\n".join(rows).strip())
        return True
    return False
