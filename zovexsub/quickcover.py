"""תמונת תצוגה לסרטון — בלי צריבה, בלי קידוד ובלי העלאה מחדש.

המשתמש שולח סרטון ואחריו תמונה, ומקבל בחזרה את אותו סרטון עם התמונה
כתצוגה מקדימה. הסרטון כבר יושב אצל טלגרם, ולכן נשלח שוב לפי ה-file_id
שלו עם שדה cover (Bot API 8.3) — זה לוקח פחות משנייה, גם לשני ג'יגה.
כך עובדים בוטים כמו VideosCoverBot.

רק כשטלגרם מסרבת (קובץ שנשלח כמסמך ולא כסרטון) הקובץ נשלח מהדיסק,
עם thumbnail ו-cover מהתמונה. זה עדיין בלי קידוד, רק לוקח יותר זמן.

פתוח לכולם, גם למשתמשי "הורדה בלבד".
"""
from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path

from . import config, localbot, media

log = logging.getLogger(__name__)

# צ'אט → הסרטון שממתין לתמונה
_wait: dict[int, dict] = {}

VIDEO_EXT = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".wmv",
             ".flv", ".3gp")

PROMPT = ("🖼️ <b>שלח עכשיו תמונה</b>\n\n"
          "אחזיר לך את הסרטון עם התמונה כתצוגה מקדימה — בלי צריבה ובלי "
          "קידוד, תוך שנייה.\n"
          "<i>עדיף לשלוח את התמונה כקובץ — איכות מלאה.</i>")


def video_of(message: dict) -> tuple[str, int, str, str]:
    """(file_id, גודל, שם, סוג) של סרטון בהודעה, או ריק.

    סוג הוא "video" לסרטון רגיל ו-"document" לסרטון שנשלח כקובץ.
    מסמך שאינו סרטון (תמונה, כתוביות, zip) אינו נחשב
    """
    item = message.get("video")
    if item:
        return (item.get("file_id", ""), int(item.get("file_size", 0) or 0),
                item.get("file_name", "") or "video.mp4", "video")
    item = message.get("document") or {}
    mime = (item.get("mime_type") or "").lower()
    name = item.get("file_name", "") or ""
    if item and (mime.startswith("video/") or name.lower().endswith(VIDEO_EXT)):
        return (item.get("file_id", ""), int(item.get("file_size", 0) or 0),
                name or "video.mp4", "document")
    return "", 0, "", ""


def wanting(chat_id) -> bool:
    return int(chat_id) in _wait


def cancel(chat_id) -> bool:
    return _wait.pop(int(chat_id), None) is not None


def keys() -> str:
    return localbot.keyboard([[("❌ ביטול", "qc:cancel")]])


async def ask(chat_id, file_id: str, name: str = "", size: int = 0,
              kind: str = "video", caption: str = "",
              message_id: int = 0) -> None:
    """רושם את הסרטון ומבקש תמונה. message_id: הודעה לערוך במקום חדשה."""
    _wait[int(chat_id)] = {"file_id": file_id, "name": name, "size": size,
                           "kind": kind, "caption": caption}
    log.info("תמונת תצוגה: ממתין לתמונה ל-%s (%s, %.0fMB)", name or "סרטון",
             kind, size / 1048576)
    if message_id:
        await localbot.edit(chat_id, message_id, PROMPT, buttons=keys())
    else:
        await localbot.say(chat_id, PROMPT, buttons=keys())


async def _by_id(chat_id, item: dict, photo_id: str, photo_path: Path | None) -> None:
    """שולח שוב לפי file_id — מיידי. תמונה שנשלחה כקובץ עולה מהדיסק."""
    fields = {"chat_id": str(chat_id), "video": item["file_id"],
              "supports_streaming": "true",
              "cover": (localbot._to_container(photo_path) if photo_path
                        else photo_id)}
    if item.get("caption"):
        fields["caption"] = item["caption"]
    try:
        await localbot.call("sendVideo", read=120.0, **fields)
    finally:
        if photo_path:
            localbot.clear_outbox(photo_path)


async def _from_disk(chat_id, item: dict, photo: Path, work: Path) -> None:
    """הדרך האיטית: הסרטון נשלח מהדיסק, עדיין בלי קידוד."""
    found, why = await localbot.locate(item["file_id"])
    if found is None:
        raise RuntimeError(f"לא הצלחתי לקרוא את הסרטון: {why}")
    if found.stat().st_size > localbot.MAX_BYTES:
        raise RuntimeError("הסרטון גדול מדי לשליחה מחדש מהדיסק")
    video = work / (Path(item.get("name") or "video.mp4").name or "video.mp4")
    shutil.copyfile(found, video)
    full = work / ("full" + (photo.suffix or ".jpg"))
    shutil.copyfile(photo, full)
    thumb = await media.thumb_from_image(full, work)
    info = await media.probe(video)
    stream = next((s for s in info.get("streams", [])
                   if s.get("codec_type") == "video"), {})
    await localbot.send_video(
        chat_id, video, caption=item.get("caption", ""),
        duration=int(float(info.get("format", {}).get("duration", 0) or 0)),
        width=int(stream.get("width", 0) or 0),
        height=int(stream.get("height", 0) or 0), thumb=thumb, cover=full)


async def take(chat_id, photo_id: str, as_file: bool = False) -> None:
    """התמונה הגיעה: מחזיר את הסרטון איתה."""
    item = _wait.pop(int(chat_id), None)
    if item is None:
        return
    note = await localbot.say(chat_id, "🖼️ מצמיד את התמונה…")
    work = config.WORK_DIR / f"qcover-{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        photo_path = None
        if as_file:
            # תמונה שנשלחה כקובץ אינה "תמונה" אצל טלגרם, ולכן ה-file_id
            # שלה אינו מתקבל כ-cover. היא עולה מהדיסק — היא קטנה
            found, why = await localbot.locate(photo_id)
            if found is None:
                raise RuntimeError(f"לא הצלחתי לקרוא את התמונה: {why}")
            photo_path = work / ("cover" + (found.suffix or ".jpg"))
            shutil.copyfile(found, photo_path)
        try:
            await _by_id(chat_id, item, photo_id, photo_path)
            log.info("תמונת תצוגה הוצמדה לפי file_id")
        except Exception as exc:  # noqa: BLE001 — מסמך ולא סרטון: מהדיסק
            log.info("שליחה לפי file_id נכשלה (%s) — שולח מהדיסק", exc)
            if photo_path is None:
                found, why = await localbot.locate(photo_id)
                if found is None:
                    raise RuntimeError(f"לא הצלחתי לקרוא את התמונה: {why}")
                photo_path = work / ("cover" + (found.suffix or ".jpg"))
                shutil.copyfile(found, photo_path)
            await localbot.edit(chat_id, note.get("message_id", 0),
                                "🖼️ מצמיד את התמונה… (הסרטון נשלח כקובץ, "
                                "זה לוקח קצת יותר)")
            await _from_disk(chat_id, item, photo_path, work)
        await localbot.edit(chat_id, note.get("message_id", 0),
                            "✅ הסרטון עם התמונה החדשה — למעלה")
    except Exception as exc:  # noqa: BLE001
        log.exception("תמונת תצוגה נכשלה")
        await localbot.edit(chat_id, note.get("message_id", 0),
                            f"❌ לא הצלחתי להצמיד את התמונה: "
                            f"{localbot.escape(str(exc))}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
