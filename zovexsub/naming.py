"""[NAMING] שם הקובץ שנמסר, לפי בחירת המנהל.

כל סרט ירד לשרת בשם source, ולכן כל הקבצים נמסרו כ-source.he.mp4. אצל
המנהל, אחרי שההורדה הסתיימה, נשלחת שאלה עם השם המקורי: להשתמש בו, להשאיר
את השם הקבוע, או לכתוב שם אישי.

השאלה אינה עוצרת כלום: התמלול והצריבה ממשיכים, והתשובה נקראת רק לפני
ההעלאה. הסיומת אינה חלק מהבחירה — היא תמיד של הקובץ שנמסר בפועל.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import allowlist, config, localbot

log = logging.getLogger(__name__)

# fetch רושם לכאן את שם הסרט מהקישור: הקובץ עצמו תמיד נקרא source
ORIGIN_FILE = "origin-name.txt"
_VIDEO = re.compile(r"\.(mp4|mkv|avi|mov|m4v|webm|ts|m2ts|mpe?g|wmv|flv|3gp)$",
                    re.IGNORECASE)
# מה שמומצא כשאין שם: media_of, greet_link, ו-fetch
_NAMELESS = {"", "link", "source", "video", "document", "animation", "file",
             "movie", "videoplayback"}
# מגבלת מערכת הקבצים היא 255 בתים, ואות עברית היא שניים
MAX_BYTES = 180


@dataclass
class Ask:
    chat: int
    original: str
    default: str
    note: str = ""                       # שורת הרזולוציה, מ-fullsize
    message: int = 0
    pick: str = ""                       # original / default / custom
    custom: str = ""
    asked: float = field(default_factory=time.monotonic)
    typing: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)


_open: dict[str, Ask] = {}               # תיקיית עבודה → השאלה שלה


def clean(name: str, spaces: bool = True) -> str:
    """שם בטוח לקובץ, בלי סיומת וידאו. ריק כשלא נשאר שם."""
    text = _VIDEO.sub("", " ".join((name or "").split()))
    # הלוכסנים אסורים בנתיב, "|" מפריד כיתוב ב-/sendfile, וסימני כיווניות
    # נסתרים מגיעים מהעתקה בטלפון
    text = re.sub(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    text = re.sub(r'[\\/|:*?"<>]+', " " if spaces else "_", text)
    text = re.sub(r"\s+", " " if spaces else "_", text.strip()).strip(" .")
    while len(text.encode("utf-8")) > MAX_BYTES:
        text = text[:-1]
    return text.strip(" .")


def original_of(work: Path, given: str) -> str:
    """השם שבו הסרט הגיע: מהקישור אם נרשם, אחרת מההודעה בטלגרם."""
    try:
        lines = (work / ORIGIN_FILE).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        lines = []
    for name in (*reversed(lines), given):
        name = clean(name)
        if name.lower() not in _NAMELESS and name != "NA":
            return name
    return ""


def note_origin(work: Path, name: str) -> None:
    try:
        (work / ORIGIN_FILE).write_text(name + "\n", encoding="utf-8")
    except OSError as exc:
        log.info("השם המקורי לא נרשם: %s", exc)


def _question(ask: Ask) -> tuple[str, str]:
    code = _code(ask)
    shown = (f"השם המקורי:\n{localbot.code(ask.original)}" if ask.original
             else "לסרט הזה לא הגיע שם מקורי.")
    rows = [[("📁 השם המקורי", f"nam:original:{code}")]] if ask.original else []
    rows += [[(f"🔁 השם הקבוע ({ask.default})", f"nam:default:{code}")],
             [("✏️ שם לבחירתי", f"nam:custom:{code}")]]
    return ("✅ <b>ההורדה הסתיימה.</b> איזה שם לתת לקובץ?\n\n"
            + (ask.note + "\n\n" if ask.note else "") + shown
            + "\n\nהסיומת לא משתנה. בשם לבחירתך <b>אי אפשר רווחים</b>.",
            localbot.keyboard(rows))


def _code(ask: Ask) -> str:
    return next((Path(k).name for k, a in _open.items() if a is ask), "")


def _find(code: str) -> Ask | None:
    return next((a for k, a in _open.items() if Path(k).name == code), None)


async def offer(chat_id, work: Path, given: str, default: str,
                note: str = "") -> None:
    """שואל את המנהל על השם. אצל כל אחד אחר לא קורה כלום."""
    if not allowlist.owner() or int(chat_id) != allowlist.owner():
        return
    ask = Ask(int(chat_id), original_of(work, given), default, note)
    _open[str(work)] = ask
    text, keys = _question(ask)
    try:
        ask.message = (await localbot.say(chat_id, text, buttons=keys)
                       ).get("message_id", 0)
    except Exception as exc:  # noqa: BLE001 — שאלה על שם לא מפילה סרט
        log.warning("שאלת השם לא נשלחה: %s", exc)
        _open.pop(str(work), None)


def _result(ask: Ask) -> str:
    """השם שנבחר, או ריק כשנשאר השם הקבוע."""
    if ask.pick == "custom":
        return ask.custom
    if ask.pick == "default":
        return ""
    return ask.original                  # גם כשלא נענתה: זה השם המבדיל


async def press(who: int, chat, message_id: int, data: str) -> None:
    if not who or who != allowlist.owner():
        return
    _, action, code = (data.split(":", 2) + ["", ""])[:3]
    ask = _find(code)
    if ask is None:
        await localbot.edit(chat, message_id,
                            "הסרט הזה כבר נשלח או נעצר, ואי אפשר לשנות את שמו.")
        return
    if action == "custom":
        # שם אחד נכתב בכל רגע, אחרת ההודעה הבאה הייתה שייכת לשניים
        for other in _open.values():
            other.typing = False
        ask.typing, ask.asked = True, time.monotonic()
        ask.pick = ""
        ask.done.clear()
        await localbot.edit(
            chat, message_id,
            "✏️ <b>כתוב עכשיו את השם לקובץ.</b>\n\n"
            "⚠️ אי אפשר רווחים. במקום רווח כתוב _ או נקודה.\n"
            "בלי סיומת — היא נשארת כמו שהיא.\n\n"
            "לדוגמה: <code>Batman_2022</code>",
            buttons=localbot.keyboard([[("↩️ חזרה", f"nam:back:{code}")]]))
        return
    ask.typing = False
    if action in ("original", "default"):
        ask.pick = action
        ask.done.set()
        await _confirm(ask, message_id)
        return
    ask.pick = ""
    ask.done.clear()
    ask.asked = time.monotonic()
    text, keys = _question(ask)
    await localbot.edit(chat, message_id, text, buttons=keys)


async def _confirm(ask: Ask, message_id: int) -> None:
    await localbot.edit(
        ask.chat, message_id,
        f"✅ שם הקובץ: {localbot.code(_result(ask) or ask.default)}",
        buttons=localbot.keyboard([[("🔄 שינוי", f"nam:back:{_code(ask)}")]]))


async def take_text(message: dict) -> bool:
    """השם שהמנהל כתב. מחזיר אם ההודעה הייתה שם."""
    who = (message.get("from") or {}).get("id")
    chat = (message.get("chat") or {}).get("id")
    text = (message.get("text") or "").strip()
    if not text or not who or who != allowlist.owner():
        return False
    ask = next((a for a in _open.values() if a.typing and a.chat == chat), None)
    if ask is None or text.startswith("/") or "://" in text \
            or text.lower().startswith("magnet:"):
        return False
    if re.search(r"\s", text):
        fixed = clean(text, spaces=False)
        await localbot.say(
            chat, "⚠️ <b>אי אפשר רווחים בשם.</b> כתוב אותו שוב בלי רווחים"
                  + (f", למשל:\n{localbot.code(fixed)}" if fixed else "."))
        return True
    name = clean(text, spaces=False)
    if not name:
        await localbot.say(chat, "⚠️ השם הזה לא תקין לקובץ. כתוב שם אחר.")
        return True
    ask.custom, ask.pick, ask.typing = name, "custom", False
    ask.done.set()
    await _confirm(ask, ask.message)
    return True


async def settle(work: Path, say=None) -> str:
    """השם לקובץ, רגע לפני ההעלאה. ריק = השם הקבוע.

    מחכה לתשובה רק את מה שנשאר מ-NAME_ASK_WAIT: אחרי צריבה ארוכה בדרך כלל
    לא נשאר כלום. בלי תשובה — השם המקורי
    """
    ask = _open.get(str(work))
    if ask is None:
        return ""
    told = False
    while not ask.done.is_set():
        left = ask.asked + config.NAME_ASK_WAIT - time.monotonic()
        if left <= 0:
            break
        if say is not None and not told:
            told = True
            await say("⏳ ממתין שתבחר שם לקובץ")
        try:
            await asyncio.wait_for(ask.done.wait(), min(left, 5))
        except asyncio.TimeoutError:
            continue
    answered = ask.done.is_set()
    name = _result(ask)
    _open.pop(str(work), None)
    if ask.message:
        try:
            await localbot.edit(
                ask.chat, ask.message,
                ("✅" if answered else "⌛ לא בחרת שם, אז")
                + f" שם הקובץ: {localbot.code(name or ask.default)}")
        except Exception as exc:  # noqa: BLE001
            log.info("הודעת השם לא עודכנה: %s", exc)
    return name


def forget(work: Path) -> None:
    _open.pop(str(work), None)


def rename(path: Path, name: str) -> Path:
    """משנה את שם הקובץ ומשאיר את הסיומת. בכשל — הנתיב הקודם."""
    if not name:
        return path
    target = path.with_name(name + path.suffix)
    if target == path:
        return path
    try:
        if target.exists():
            return path
        return path.rename(target)
    except OSError as exc:
        log.warning("שם הקובץ לא שונה (%s)", exc)
        return path
