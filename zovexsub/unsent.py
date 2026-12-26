"""סרטים צרובים שעוד לא נמסרו.

נמדד אצל המשתמש: הצריבה הסתיימה, החשבון שמעלה לא היה מחובר, והבוט מחק את
הקובץ המוכן יחד עם תיקיית העבודה. שעת צריבה נזרקה בגלל תקלה של דקה.

עכשיו הקובץ עובר לכאן ברגע שהצריבה מסתיימת, לפני ההעלאה, ונמחק רק אחרי
שנמסר. כשל בהעלאה, קריסה או הפעלה מחדש באמצע לא מאבדים אותו: נשלחת
הודעה עם כפתור לשליחה חוזרת ועם כפתור מחיקה, כדי שגם לא יצטבר זבל.

התיקייה מחוץ ל-WORK_DIR בכוונה: זו מתנקה בכל עלייה של הבוט.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import uuid
from pathlib import Path

from . import allowlist, config, localbot

log = logging.getLogger(__name__)

# מה שנמצא כרגע בהעלאה: אין לשלוח פעמיים ואין למחוק באמצע
_busy: set[str] = set()


def _root() -> Path:
    return Path(config.UNSENT_DIR)


def _folder(key: str) -> Path | None:
    if not re.fullmatch(r"[0-9a-f]{10}", key or ""):
        return None
    folder = _root() / key
    return folder if folder.is_dir() else None


def _meta(folder: Path) -> dict:
    try:
        data = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(folder: Path, **fields) -> None:
    data = {**_meta(folder), **fields}
    (folder / "meta.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _film(folder: Path) -> Path | None:
    path = folder / str(_meta(folder).get("file") or "-")
    return path if path.is_file() else None


async def hold(chat_id, film: Path, caption: str) -> tuple[str, Path]:
    """מעביר סרט מוכן לכאן. מחזיר (מפתח, הנתיב החדש).

    כשההעברה נכשלת המפתח ריק והקובץ נשאר במקומו: ההעלאה חשובה מהגיבוי
    """
    key = uuid.uuid4().hex[:10]
    folder = _root() / key
    try:
        folder.mkdir(parents=True)
        _write(folder, chat=int(chat_id), caption=caption, file=film.name)
        await asyncio.to_thread(shutil.move, str(film), folder / film.name)
    except OSError as exc:
        log.warning("הסרט המוכן לא נשמר בצד (%s)", exc)
        if film.is_file():
            shutil.rmtree(folder, ignore_errors=True)
            return "", film
        raise
    _busy.add(key)
    return key, folder / film.name


def rename(key: str, film: Path, name: str, caption: str) -> Path:
    """[NAMING] השם שהמנהל בחר. הרישום קודם לקובץ מתעדכן יחד איתו."""
    from . import naming
    folder = _folder(key)
    fresh = naming.rename(film, name)
    if folder is not None:
        try:
            _write(folder, file=fresh.name, caption=caption)
        except OSError as exc:
            log.warning("השם החדש לא נרשם (%s)", exc)
            if fresh != film:
                fresh = fresh.rename(film)
    return fresh


def add_cover(key: str, cover: Path | None) -> None:
    """הפוסטר נשמר ליד הסרט, ו-send_file מוצא אותו לפי השם."""
    folder = _folder(key)
    if folder is None or cover is None or not cover.is_file():
        return
    try:
        shutil.copy2(cover, folder / f"cover{cover.suffix.lower()}")
    except OSError as exc:
        log.info("הפוסטר לא נשמר ליד הסרט: %s", exc)


def drop(key: str) -> None:
    """נמסר, או שהמשתמש ביקש למחוק."""
    _busy.discard(key)
    folder = _folder(key)
    if folder is not None:
        shutil.rmtree(folder, ignore_errors=True)


def _title(folder: Path) -> str:
    caption = str(_meta(folder).get("caption") or "")
    name = caption.rsplit("📁 ", 1)[-1].strip() if "📁 " in caption else ""
    film = _film(folder)
    size = film.stat().st_size / 1024 ** 3 if film else 0
    return f"{localbot.escape(name or 'סרט צרוב')} · {size:.2f}GB"


def _keys(key: str) -> str:
    return localbot.keyboard([[("📤 שלח שוב", f"uns:send:{key}"),
                               ("🗑️ מחק", f"uns:ask:{key}")]])


async def failed(chat_id, key: str) -> None:
    """ההעלאה נכשלה: הסרט שמור, והמשתמש יודע איך לקבל אותו."""
    _busy.discard(key)
    folder = _folder(key)
    if folder is None or _film(folder) is None:
        return
    _write(folder, told=True)
    await localbot.say(
        chat_id, f"💾 <b>הסרט הצרוב לא נמחק</b>\n{_title(folder)}\n\n"
                 "אחרי שהחשבון מחובר לחץ <b>שלח שוב</b>. לא צריך לצרוב מחדש.",
        buttons=_keys(key))


def _waiting() -> list[Path]:
    try:
        folders = sorted((f for f in _root().iterdir() if f.is_dir()),
                         key=lambda f: f.stat().st_mtime)
    except OSError:
        return []
    return [f for f in folders if f.name not in _busy and _film(f)]


async def announce() -> None:
    """בעלייה: סרט שההעלאה שלו נקטעה בהפעלה מחדש, ועוד לא דווח."""
    for folder in _waiting():
        meta = _meta(folder)
        if meta.get("told") or not meta.get("chat"):
            continue
        try:
            await failed(meta["chat"], folder.name)
        except Exception as exc:  # noqa: BLE001 — הסרט נשאר, /unsent מציג אותו
            log.warning("ההודעה על סרט ששמור לא נשלחה: %s", exc)


async def listing(chat_id) -> None:
    folders = _waiting()
    if not folders:
        await localbot.say(chat_id, "✅ אין סרטים שמחכים לשליחה.")
        return
    for folder in folders[-10:]:
        await localbot.say(chat_id, f"💾 {_title(folder)}", buttons=_keys(folder.name))


async def press(who: int, chat, message_id: int, data: str, send) -> None:
    """לחיצה על כפתור. ‏send(chat, "נתיב|כיתוב") מחזיר אם הועלה."""
    _, _, rest = data.partition(":")
    action, _, key = rest.partition(":")
    folder = _folder(key)
    if folder is None or _film(folder) is None:
        await localbot.edit(chat, message_id, "הסרט הזה כבר לא שמור בשרת.")
        return
    meta = _meta(folder)
    if who != allowlist.owner() and who != meta.get("chat"):
        log.warning("לחיצה חסומה על סרט שמור: %s", who)
        return
    if key in _busy:
        return                                   # כבר בשליחה
    title = _title(folder)
    if action == "ask":
        await localbot.edit(
            chat, message_id, f"למחוק לתמיד?\n{title}",
            buttons=localbot.keyboard([[("🗑️ כן, מחק", f"uns:drop:{key}"),
                                        ("↩️ לא", f"uns:back:{key}")]]))
    elif action == "drop":
        drop(key)
        await localbot.edit(chat, message_id, f"🗑️ נמחק\n{title}")
    elif action == "send":
        _busy.add(key)
        try:
            await localbot.edit(chat, message_id, f"📤 בשליחה\n{title}")
            sent = await send(chat, f"{_film(folder)}|{meta.get('caption') or ''}")
        finally:
            _busy.discard(key)
        if sent:
            drop(key)
            await localbot.edit(chat, message_id, f"✅ נשלח\n{title}")
        else:
            await localbot.edit(chat, message_id,
                                f"❌ לא נשלח. הסרט עדיין שמור.\n{title}",
                                buttons=_keys(key))
    else:
        await localbot.edit(chat, message_id, f"💾 {title}", buttons=_keys(key))
