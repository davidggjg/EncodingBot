"""[KEEP_4K] לצרוב ברזולוציה המקורית במקום להקטין ל-1080p. למנהל הראשי בלבד.

ברירת המחדל מקטינה כל מקור גבוה מ-BURN_MAX_HEIGHT. כשסרט כזה יורד אצל
המנהל נשלחת שאלה לסרט הזה בלבד; שום דבר לא נשמר לסרט הבא. כמו בשאלת השם,
התמלול ממשיך בינתיים והתשובה נדרשת רק כשהצריבה מתחילה.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import allowlist, config, localbot, media

log = logging.getLogger(__name__)

SMALL, KEEP, CAPPED = "small", "keep", "capped"
# טלגרם דוחה קובץ מעל 4GB, גם מחשבון Premium
CAP_GB = 4


@dataclass
class Ask:
    chat: int
    width: int
    height: int
    gigabytes: float
    message: int = 0
    pick: str = ""
    asked: float = field(default_factory=time.monotonic)
    done: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def label(self) -> str:
        name = "4K" if max(self.width, self.height) >= 3200 else "הרזולוציה המקורית"
        return f"{name} ({self.width}×{self.height})"

    @property
    def heavy(self) -> bool:
        """הפלט בקצב המקור, ולכן גודלו כגודל המקור."""
        return self.gigabytes * 1024 > config.UPLOAD_CEILING_MB


_open: dict[str, Ask] = {}


def _is_boss(user_id) -> bool:
    boss = allowlist.owner()
    return bool(boss) and int(user_id or 0) == boss


def _screen(code: str, ask: Ask) -> tuple[str, str]:
    keep = ((f"🖥️ השאר {ask.label} · עד {CAP_GB}GB", f"k4:{CAPPED}:{code}")
            if ask.heavy else (f"🖥️ השאר {ask.label}", f"k4:{KEEP}:{code}"))
    text = (f"🖥️ <b>הסרט הזה ב־{ask.label}.</b> באיזו רזולוציה לצרוב?\n\n"
            "ברזולוציה המקורית הצריבה איטית יותר והקובץ גדול יותר.")
    if ask.heavy:
        text += (f"\n\nהמקור {ask.gigabytes:.1f}GB, וטלגרם לא מקבלת מעל "
                 f"{CAP_GB}GB. לכן הקובץ יוגבל לגודל הזה.")
    return text, localbot.keyboard([
        [keep], [(f"📺 להקטין ל־{config.BURN_MAX_HEIGHT}p (רגיל)",
                  f"k4:{SMALL}:{code}")]])


async def offer(chat_id, work: Path, source: Path) -> str:
    """שואל רק את המנהל, ורק על סרט שבאמת היה מוקטן.

    כשאין שאלה מחזיר למנהל שורה שמסבירה למה: סרט "4K" שירד ב-1080p נראה
    אחרת כמו שאלה שנשכחה.
    """
    if not _is_boss(chat_id):
        return ""
    try:
        info = await media.probe(source)
        stream = next((s for s in info.get("streams", [])
                       if s.get("codec_type") == "video"), {})
        width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
        if not width or not height:
            raise ValueError("אין מידות וידאו בקובץ")
        if not config.BURN_MAX_HEIGHT:
            return f"📐 הסרט ב־{width}×{height}, וייצרב בלי הקטנה."
        if height <= config.BURN_MAX_HEIGHT:
            return (f"📐 הקובץ שהגיע הוא {width}×{height}, ולא 4K. "
                    "הוא ייצרב באותה רזולוציה.")
        ask = Ask(int(chat_id), width, height, source.stat().st_size / 1024 ** 3)
        text, keys = _screen(work.name, ask)
        _open[str(work)] = ask
        ask.message = (await localbot.say(chat_id, text, buttons=keys)
                       ).get("message_id", 0)
    except Exception as exc:  # noqa: BLE001 — בלי שאלה: מוקטן כרגיל
        log.warning("שאלת הרזולוציה לא נשלחה: %s", exc)
        _open.pop(str(work), None)
        return ("⚠️ לא הצלחתי לשאול על הרזולוציה. סרט גבוה מ־"
                f"{config.BURN_MAX_HEIGHT}p יוקטן.")
    return ""


async def press(who: int, chat, message_id: int, data: str) -> None:
    if not _is_boss(who):
        log.warning("לחיצה חסומה על בחירת רזולוציה: %s", who)
        return
    _, pick, code = (data.split(":", 2) + ["", ""])[:3]
    ask = next((a for k, a in _open.items() if Path(k).name == code), None)
    if ask is None:
        await localbot.edit(chat, message_id,
                            "הצריבה כבר התחילה או נעצרה, ואי אפשר לשנות.")
        return
    if pick == "back":
        ask.pick, ask.asked = "", time.monotonic()
        ask.done.clear()
        text, keys = _screen(code, ask)
        await localbot.edit(chat, message_id, text, buttons=keys)
        return
    if pick not in (SMALL, KEEP, CAPPED):
        return
    ask.pick = pick
    ask.done.set()
    await localbot.edit(
        chat, message_id, _chosen(ask),
        buttons=localbot.keyboard([[("🔄 שינוי", f"k4:back:{code}")]]))


def _chosen(ask: Ask) -> str:
    if ask.pick in (KEEP, CAPPED):
        return (f"✅ נצרב ב־<b>{ask.label}</b>"
                + (f", עד {CAP_GB}GB" if ask.pick == CAPPED else ""))
    return f"✅ מוקטן ל־<b>{config.BURN_MAX_HEIGHT}p</b>"


def pending(work: Path) -> bool:
    ask = _open.get(str(work))
    return ask is not None and not ask.done.is_set()


async def wait(work: Path, say=None) -> None:
    """ממתין לתשובה עד KEEP_ASK_WAIT מרגע השאלה. נקרא לפני התור, כדי לא
    להחזיק את הצריבות של האחרים בזמן שהמנהל מחליט"""
    ask = _open.get(str(work))
    if ask is None:
        return
    told = False
    while not ask.done.is_set():
        left = ask.asked + config.KEEP_ASK_WAIT - time.monotonic()
        if left <= 0:
            return
        if say is not None and not told:
            told = True
            await say("⏳ ממתין שתבחר רזולוציה לצריבה")
        try:
            await asyncio.wait_for(ask.done.wait(), min(left, 5))
        except asyncio.TimeoutError:
            continue


async def take(work: Path) -> str:
    """הבחירה הסופית, ברגע שהצריבה מתחילה. בלי תשובה — מוקטן כרגיל."""
    ask = _open.pop(str(work), None)
    if ask is None or not _is_boss(ask.chat):
        return SMALL
    pick = ask.pick or SMALL
    if ask.message:
        try:
            await localbot.edit(ask.chat, ask.message, _chosen(ask)
                                + ("" if ask.pick else " (לא נבחרה רזולוציה)"))
        except Exception as exc:  # noqa: BLE001
            log.info("הודעת הרזולוציה לא עודכנה: %s", exc)
    return pick


def forget(work: Path) -> None:
    _open.pop(str(work), None)
