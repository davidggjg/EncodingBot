"""בדיקה אחרונה לפני כל קובץ: שורות שהעברית בהן נשברה — מתקן Groq.

למה Groq ולא ג'ימיני: האותיות הזרות ששרדו לקבצים הגיעו בדיוק כשהמכסה
של ג'ימיני נגמרה בסוף העבודה — שלב התיקון לא מצא מפתח פנוי ונכשל תוך
שנייה (נמדד אצל המשתמש). Groq הוא שירות נפרד עם מכסה משלו, ולכן הוא
מתקן גם כשג'ימיני תקוע.

הבדיקה עצמה אינה מודל: cleanup.clean מזהה כל שורה עם אותיות ערביות,
סיניות, יפניות, קיריליות וכו' — ורק השורות האלה נשלחות. תיקון מתקבל רק
אם הוא עברית נקייה; אחרת השורה נשארת כמו שהייתה.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import cleanup, config

log = logging.getLogger(__name__)

URL = "https://api.groq.com/openai/v1/chat/completions"

SYSTEM = """אתה מגיה כתוביות בעברית. בכל שורה שאתה מקבל השתרבבו מילים או
אותיות משפה אחרת — ערבית, סינית, יפנית, רוסית או אנגלית. לכל שורה מצורף
גם המשפט המקורי שממנו היא תורגמה.

החזר את השורה בעברית תקנית וטבעית בלבד, באותה משמעות ובאותו אורך בערך.
אל תוסיף הסברים. שמות של אנשים ומקומות כתוב באותיות עבריות.
החזר JSON בלבד: {"lines": [{"i": <מספר>, "he": "<השורה המתוקנת>"}]}"""


def available() -> bool:
    return bool(config.GROQ_API_KEYS) and config.GROQ_FIX


def _accept(text: str) -> bool:
    """תיקון מתקבל רק כשהוא עברית נקייה."""
    text = (text or "").strip()
    return (bool(text) and bool(cleanup.HEBREW.search(text))
            and not cleanup.has_foreign(text))


async def fix(items: list[tuple[int, str, str]]) -> dict[int, str]:
    """items: (אינדקס, מקור, שורה שבורה). מחזיר אינדקס ← שורה מתוקנת."""
    if not items or not available():
        return {}
    listing = "\n".join(f"[{i}] מקור: {src}\n[{i}] שבורה: {bad}"
                        for i, src, bad in items)
    rows = await _any(0, SYSTEM, listing, time.monotonic() + FIX_PATIENCE)
    if rows is None:
        log.warning("תיקון Groq נכשל בכל המפתחות והמודלים")
        return {}
    known = {i for i, _, _ in items}
    fixed = {index: text for index, text in _rows(rows)
             if index in known and _accept(text)}
    log.info("Groq תיקן %d מתוך %d שורות שבורות", len(fixed), len(items))
    return fixed


PROOF_SYSTEM = """אתה מגיה כתוביות בעברית. תקבל שורות ממוספרות, כל אחת עם
המשפט המקורי שממנו תורגמה. מצא רק שורות עם שגיאה ברורה:
- מילה שבורה או שגיאת כתיב ("מטאטן" במקום "מטאטא", "שתגעת" במקום "השתגעת")
- אותיות או מילים משפה אחרת בתוך השורה (ערבית, סינית, רוסית וכו')
- מילה חסרת משמעות או משובשת

אל תשנה ניסוח שהוא תקין, גם אם היית מתרגם אחרת. אל תשנה סגנון, סלנג או
שמות. שורה תקינה — אל תחזיר אותה בכלל.
החזר JSON בלבד: {"lines": [{"i": <מספר>, "he": "<השורה המתוקנת>"}]}
אם אין שגיאות: {"lines": []}"""


def _close(old: str, new: str) -> bool:
    """תיקון נקודתי ולא ניסוח מחדש: רוב השורה נשארת כמו שהייתה."""
    import difflib
    if not new.strip():
        return False
    ratio = difflib.SequenceMatcher(None, old, new).ratio()
    return ratio >= config.GROQ_PROOF_MIN_SIMILARITY or cleanup.has_foreign(old)


class Busy(RuntimeError):
    """מכסה או עומס. after = מתי Groq אמרה שאפשר לחזור."""

    def __init__(self, message: str, after: float) -> None:
        super().__init__(message)
        self.after = after


# (מודל, מפתח) ← מתי הוא פנוי שוב. לכל מודל ב-Groq מכסה משלו
_rest: dict[tuple[str, str], float] = {}
FIX_PATIENCE = 90.0


def _after(answer) -> float:
    """כמה להמתין אחרי 429, לפי הכותרת retry-after של Groq."""
    try:
        return max(1.0, float((getattr(answer, "headers", None) or {})
                              .get("retry-after") or 20.0))
    except (TypeError, ValueError):
        return 20.0


def _rows(rows) -> list[tuple[int, str]]:
    out = []
    for row in rows or []:
        if isinstance(row, dict) and str(row.get("i", "")).strip().isdigit():
            out.append((int(str(row["i"]).strip()), str(row.get("he", "")).strip()))
    return out


async def _ask(model: str, key: str, system: str, listing: str) -> list[dict]:
    import httpx
    async with httpx.AsyncClient(timeout=90) as client:
        answer = await client.post(
            URL, headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "temperature": 0.1,
                  "response_format": {"type": "json_object"},
                  "messages": [{"role": "system", "content": system},
                               {"role": "user", "content": listing}]})
    if answer.status_code in (429, 503):
        raise Busy(f"{model}: {answer.status_code}", _after(answer))
    answer.raise_for_status()
    body = answer.json()["choices"][0]["message"]["content"]
    parsed = json.loads(body)
    return parsed.get("lines", []) if isinstance(parsed, dict) else []


async def _any(number: int, system: str, listing: str,
               until: float) -> list[dict] | None:
    """שואל את מי שפנוי, וממתין לתורו כשכולם במכסה. None = לא נענה בזמן.

    [GROQ_TWO_QUOTAS] מנה אי-זוגית מתחילה במודל השני, ולכן שתי המכסות
    עובדות יחד במקום שאחת תישרף והשנייה תחכה. קודם המתנו שתי שניות
    קבועות אחרי 429, והמנה ויתרה בשקט אחרי סבב אחד על המפתחות
    """
    pairs = [(model, key) for key in config.GROQ_API_KEYS
             for model in config.GROQ_FIX_MODELS]
    if not pairs:
        return None
    turn = number % len(pairs)
    pairs = pairs[turn:] + pairs[:turn]
    failures = 0
    while failures < 2 * len(pairs):
        now = time.monotonic()
        free = [pair for pair in pairs if _rest.get(pair, 0.0) <= now]
        if not free:
            wait = min(_rest[pair] for pair in pairs) - now
            if now + wait >= until:
                return None
            await asyncio.sleep(wait + 0.2)
            continue
        if now >= until:
            return None
        model, key = free[0]
        try:
            return await asyncio.wait_for(
                _ask(model, key, system, listing), timeout=until - now)
        except Busy as exc:
            _rest[(model, key)] = time.monotonic() + exc.after
            log.debug("Groq עמוס: %s, חוזר בעוד %.0f שניות", exc, exc.after)
        except Exception as exc:  # noqa: BLE001 — מפתח/מודל אחר
            failures += 1
            _rest[(model, key)] = time.monotonic() + 5.0
            log.debug("Groq: %s", str(exc)[:100])
    return None


async def proofread(lines: list[str], sources: list[str]) -> dict[int, str]:
    """Groq עובר על כל השורות במנות, ומחזיר רק תיקונים נקודתיים בטוחים."""
    if not lines or not available() or not config.GROQ_PROOFREAD:
        return {}
    size = max(20, config.GROQ_PROOF_BATCH)
    batches = [list(range(i, min(i + size, len(lines))))
               for i in range(0, len(lines), size)]
    gate = asyncio.Semaphore(max(1, len(config.GROQ_API_KEYS)) * 2)
    fixed: dict[int, str] = {}

    until = time.monotonic() + config.GROQ_PROOF_TIMEOUT
    skipped: list[int] = []

    async def one(number: int, indices: list[int]) -> None:
        listing = "\n".join(f"[{i}] מקור: {sources[i]}\n[{i}] עברית: {lines[i]}"
                            for i in indices)
        async with gate:
            rows = await _any(number, PROOF_SYSTEM, listing, until)
        if rows is None:
            skipped.append(number)
            return
        for index, text in _rows(rows):
            if (index in indices and text != lines[index]
                    and _accept(text) and _close(lines[index], text)):
                fixed[index] = text

    await asyncio.gather(*(one(n, b) for n, b in enumerate(batches)))
    if skipped:
        log.warning("הגהת Groq: %d מתוך %d מנות לא נבדקו (מכסה)",
                    len(skipped), len(batches))
    if fixed:
        sample = " · ".join(f"{lines[i][:25]} ← {fixed[i][:25]}"
                            for i in list(fixed)[:6])
        log.info("הגהת Groq: %d תיקונים ב-%d שורות (%s)", len(fixed),
                 len(lines), sample)
    else:
        log.info("הגהת Groq: %d שורות, אין תיקונים", len(lines))
    return fixed


EDIT_SYSTEM = """אתה עורך ראשי של כתוביות עבריות באולפן מקצועי. תקבל שורות
ממוספרות: לכל שורה המשפט המקורי והתרגום לעברית, לפי סדר הסצנה.

מצא רק שורות שבהן יש בעיה אמיתית, ותקן אותן:
1. המשמעות שגויה או אבדה (תרגום מילולי של ביטוי: "spit me out" ← לא "להקיא
   אותי החוצה" אלא "לפלוט אותי"; "What do you say" ← לא "מה נגיד על" אלא "מה אתה אומר")
2. עברית לא טבעית שאף אחד לא היה אומר בפה, או דקדוק שבור ("החרא הזו",
   "על אתה ואני", מילה משובשת כמו "לששת")
3. התאמת מין שבורה בתוך השורה (שם עצם זכר עם כינוי נקבה וכו')

אל תיגע בשורה תקינה, גם אם היית מנסח אחרת. שמור על הסלנג, הקללות והמשלב
של המקור. מונחים מקצועיים תקינים ("ווסת" בצלילה) — אל תשנה. אל תשנה פנייה
בזכר/נקבה בין שורות — רק בתוך שורה. שורה קצרה, כמו כתובית.
החזר JSON בלבד: {"lines": [{"i": <מספר>, "he": "<השורה המתוקנת>", "why": "<קצר>"}]}
אם הכל תקין: {"lines": []}"""


async def edit(lines: list[str], sources: list[str]) -> dict[int, str]:
    """מעבר עריכה: משמעות, טבעיות ודקדוק — לא רק שגיאות כתיב.

    שלא כמו proofread, כאן מותר לנסח שורה מחדש. ההגנות אחרות: תיקון חייב
    להיות עברית נקייה, לא ארוך בהרבה מהמקור, ולא יותר מחלק קטן מכל מנה —
    עורך שמשנה חצי מהשורות אינו מתקן, הוא מתרגם מחדש
    """
    if not lines or not available() or not config.GROQ_EDIT:
        return {}
    size = max(20, config.GROQ_EDIT_BATCH)
    batches = [list(range(i, min(i + size, len(lines))))
               for i in range(0, len(lines), size)]
    gate = asyncio.Semaphore(max(1, len(config.GROQ_API_KEYS)))
    fixed: dict[int, str] = {}
    reasons: dict[int, str] = {}

    until = time.monotonic() + config.GROQ_EDIT_TIMEOUT
    skipped: list[int] = []

    async def one(number: int, indices: list[int]) -> None:
        listing = "\n".join(f"[{i}] מקור: {sources[i]}\n[{i}] עברית: {lines[i]}"
                            for i in indices)
        async with gate:
            rows = await _any(number, EDIT_SYSTEM, listing, until)
        if rows is None:
            skipped.append(number)
            return
        why = {str(row.get("i", "")).strip(): str(row.get("why", ""))[:60]
               for row in rows if isinstance(row, dict)}
        mine = {}
        for index, text in _rows(rows):
            old = lines[index] if index in indices else ""
            if (old and text != old and _accept(text)
                    and len(text) <= max(len(old) * 1.6, len(old) + 12)):
                mine[index] = text
                reasons[index] = why.get(str(index), "")
        # תקרה למנה: יותר מדי שינויים = תרגום מחדש, לא עריכה
        if len(mine) <= max(3, int(len(indices) * config.GROQ_EDIT_MAX_SHARE)):
            fixed.update(mine)
        else:
            log.warning("עריכת Groq רצתה לשנות %d מתוך %d שורות במנה — "
                        "נדחה (זו לא עריכה)", len(mine), len(indices))

    await asyncio.gather(*(one(n, b) for n, b in enumerate(batches)))
    if skipped:
        log.warning("עריכת Groq: %d מתוך %d מנות לא נבדקו (מכסה)",
                    len(skipped), len(batches))
    if fixed:
        sample = " · ".join(f"{lines[i][:22]} ← {fixed[i][:22]} ({reasons.get(i, '')})"
                            for i in list(fixed)[:6])
        log.info("עריכת Groq: %d שורות תוקנו מתוך %d (%s)", len(fixed),
                 len(lines), sample)
    return fixed
