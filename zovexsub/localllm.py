"""תרגום גיבוי במודל מקומי (DictaLM 3.0 דרך שרת llama.cpp).

השרת מדבר בפורמט OpenAI (/v1/chat/completions), כך שאותו קוד עובד גם
עם llama-server וגם עם llama_cpp.server. הפלט מבוקש כשורות ממוספרות
ולא כ-JSON: מודל של 12B שומר על "3. טקסט" טוב יותר מאשר על סכמה.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
import re
import time

import httpx

from . import config

log = logging.getLogger(__name__)

SYSTEM = (
    "אתה מתרגם כתוביות מקצועי לעברית. תרגם כל שורה לעברית טבעית ודבורה, "
    "קצרה כמו כתובית. שמור על המספור: שורה אחת לכל מספר, באותו סדר. "
    "אל תוסיף תגיות דובר בסוגריים מרובעים. הקפד על מגדר הדוברים והנמענים "
    "לפי ההנחיות. החזר רק את התרגום הממוספר, בלי הסברים."
)

_LINE = re.compile(r"^\s*(\d+)\s*[.):-]\s*(.*?)\s*$", re.M)
_TAG = re.compile(r"^\s*\[[^\]]{1,40}\]\s*")

_down_until = 0.0


def enabled() -> bool:
    return bool(config.LOCAL_LLM_URL)


def available() -> bool:
    """השרת המקומי מוגדר ועונה. כישלון משבית אותו לעשר דקות."""
    global _down_until
    if not enabled() or time.monotonic() < _down_until:
        return False
    try:
        httpx.get(f"{config.LOCAL_LLM_URL}/v1/models", timeout=5).raise_for_status()
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("המודל המקומי לא עונה (%s) — מושבת ל-10 דקות", exc)
        _down_until = time.monotonic() + 600
        return False


async def _systemctl(*args: str) -> int:
    # הבוט לא תמיד רץ כ-root; ‏local_llm_setup.sh נותן לו sudo לשתי
    # הפקודות האלה בלבד
    cmd = ["systemctl", *args]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n", *cmd]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    return await proc.wait()


_started = False


async def ensure() -> bool:
    """מוודא שהמודל עונה, ומפעיל את השירות שלו אם צריך (עד 4 דקות)."""
    global _started, _down_until
    if not enabled():
        return False
    if available():
        return True
    if not config.LOCAL_LLM_SERVICE:
        return False
    log.info("מפעיל את המודל המקומי (%s)", config.LOCAL_LLM_SERVICE)
    try:
        await _systemctl("start", config.LOCAL_LLM_SERVICE)
    except OSError as exc:
        log.error("לא הצלחתי להפעיל את %s: %s", config.LOCAL_LLM_SERVICE, exc)
        return False
    _started = True
    _down_until = 0.0
    for _ in range(48):
        await asyncio.sleep(5)
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                (await client.get(f"{config.LOCAL_LLM_URL}/v1/models")).raise_for_status()
            return True
        except Exception:  # noqa: BLE001
            continue
    log.error("המודל המקומי לא עלה תוך 4 דקות")
    await release()
    return False


async def release() -> None:
    """מכבה את השירות — רק אם אנחנו הפעלנו אותו."""
    global _started
    if _started and config.LOCAL_LLM_SERVICE:
        _started = False
        try:
            await _systemctl("stop", config.LOCAL_LLM_SERVICE)
            log.info("המודל המקומי כובה (זיכרון שוחרר)")
        except OSError:
            pass


def clean(source: str, text: str) -> str:
    """מסיר תגית דובר שהמודל הוסיף, כשבמקור אין סוגריים בתחילת השורה."""
    text = (text or "").strip().strip('"').strip()
    if not source.lstrip().startswith("["):
        text = _TAG.sub("", text)
    return text


def parse(reply: str, count: int) -> dict[int, str]:
    got: dict[int, str] = {}
    for m in _LINE.finditer(reply or ""):
        n = int(m.group(1))
        if 1 <= n <= count and m.group(2) and n not in got:
            got[n] = m.group(2)
    return got


def aligned(source: str, echo: str) -> bool:
    """המודל החזיר את שורת המקור הנכונה ליד התרגום.

    נמדד בבדיקה על Omega: משפט שנחתך בין שתי כתוביות הודבק לאחת, ומשם
    כל התרגומים זזו שורה למטה — תרגום נכון על תזמון לא נכון, גרוע
    משורה שלא תורגמה. ההד של המקור הוא העוגן שמאפשר לזהות את זה.
    """
    def norm(t):
        return re.sub(r"[^\w]+", " ", (t or "").lower()).strip()
    a, b = norm(source), norm(echo)
    if not a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.6


def _schema(count: int) -> dict:
    return {
        "type": "object",
        "properties": {"lines": {
            "type": "array", "minItems": count, "maxItems": count,
            "items": {"type": "object",
                      "properties": {"src": {"type": "string"},
                                     "he": {"type": "string"}},
                      "required": ["src", "he"]}}},
        "required": ["lines"],
    }


async def _ask(lines: list[str], language: str, guide: str,
               before: list[str], after: list[str]) -> list[str]:
    def listing(items):
        return "\n".join(f"- {t}" for t in items)

    parts = []
    if guide:
        parts.append(f"הנחיות:\n{guide}\n")
    if before:
        parts.append(f"הקשר קודם (לא לתרגם):\n{listing(before)}\n")
    if after:
        parts.append(f"הקשר הבא (לא לתרגם):\n{listing(after)}\n")
    parts.append(f"תרגם מ{language} לעברית את {len(lines)} השורות הבאות. "
                 "כל שורה בנפרד — גם כשמשפט נמשך לשורה הבאה, תרגם רק את "
                 "החלק שבשורה עצמה. החזר JSON: "
                 '{"lines":[{"src":"<שורת המקור כפי שהיא>","he":"<עברית>"}]}')
    parts.append("\n".join(f"{k}. {t}" for k, t in enumerate(lines, 1)))
    body = {
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": "\n".join(parts)}],
        "temperature": 0.2,
        "max_tokens": 90 * len(lines) + 200,
        "response_format": {"type": "json_object", "schema": _schema(len(lines))},
    }
    async with httpx.AsyncClient(timeout=config.LOCAL_LLM_TIMEOUT) as client:
        resp = await client.post(f"{config.LOCAL_LLM_URL}/v1/chat/completions",
                                 json=body)
        resp.raise_for_status()
        reply = resp.json()["choices"][0]["message"]["content"]
    try:
        items = json.loads(reply).get("lines") or []
    except (ValueError, AttributeError):
        items = []
    got = []
    for k, src in enumerate(lines):
        item = items[k] if k < len(items) and isinstance(items[k], dict) else {}
        ok = aligned(src, str(item.get("src", "")))
        got.append(clean(src, str(item.get("he", ""))) if ok else None)
    return got


async def translate(lines: list[str], language: str, guide: str = "",
                    before: list[str] | None = None,
                    after: list[str] | None = None,
                    depth: int = 0) -> list[str]:
    """מתרגם רשימת שורות. מחזיר רשימה באותו אורך; שורה שנכשלה = "".

    קטע שבו שורה כלשהי לא מיושרת לא נלקח בכלל — הוא נחצה לשניים
    ומתורגם שוב, עד שורה בודדת, שאי אפשר להזיז.
    """
    before, after = list(before or []), list(after or [])
    got = await _ask(lines, language, guide, before, after)
    if all(g is not None for g in got):
        return got
    if len(lines) == 1 or depth >= 8:
        return [g or "" for g in got] if len(lines) == 1 else [""] * len(lines)
    log.warning("מודל מקומי: %d/%d שורות לא מיושרות — חוצה ומתרגם שוב",
                sum(g is None for g in got), len(lines))
    half = len(lines) // 2
    left, right = lines[:half], lines[half:]
    return (await translate(left, language, guide, before, right[:3], depth + 1)
            + await translate(right, language, guide,
                              (before + left)[-4:], after, depth + 1))
