"""תפריט כפתורים בבוט, במקום "השב בתגובה".

בוט ייעודי לא צריך פקודות: המשתמש שולח סרטון, ומכאן הכל בלחיצות.
כל שאלה עורכת את אותה הודעה לשאלה הבאה, כך שהצ'אט לא מתמלא.

הלחיצות מגיעות כ-callback_query, ולכן צריך מישהו שימשוך עדכונים.
הלולאה כאן עושה זאת עם timeout בצד השרת — חיבור אחד פתוח במקום
סיבובים מיותרים.
"""
from __future__ import annotations

import json
import asyncio
import logging
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field

from . import (allowlist, config, credits, fetch, localbot, memory, naming, prefs, quickcover, tglink,
               torrent)

log = logging.getLogger(__name__)

# הצעות פתוחות לפי מזהה ההודעה שנערכת
_open: dict[int, "Choice"] = {}
_loop: asyncio.Task | None = None


@dataclass
class Choice:
    """בחירה שמתגלגלת משאלה לשאלה."""
    chat_id: int
    message_id: int = 0
    step: int = 0
    size: str = ""
    font: str = ""
    look: str = ""
    done: object = None          # נקרא עם Choice כשהמשתמש סיים
    cancelled: bool = False
    file_id: str = ""            # הסרטון שהתקבל, כשהשיחה התחילה ממנו
    source_message: int = 0      # ההודעה שבה הגיע הסרטון, להעברה לאחסון
    size_bytes: int = 0
    name: str = ""
    source: str = ""             # make / own / translate
    cover: str = ""              # תמונת תצוגה מקדימה: כן / לא
    speed: str = ""              # מהיר (H.264) / איכותי (H.265)
    url: str = ""                # קישור, כשהעבודה התחילה מקישור
    quality: str = ""            # רזולוציית ההורדה מקישור
    track: int = 0               # רצועת השמע שנבחרה, במספור של ffmpeg
    audio: str = ""              # מזהה תבנית השמע מקישור, כשנבחרה שפה
    voices: list = field(default_factory=list)   # שפות השמע שבקישור
    subs: list = field(default_factory=list)     # הכתוביות שקיימות בקישור
    sub_code: str = ""           # שפת הכתוביות שנבחרה מהקישור
    sub_auto: bool = False       # האם היא אוטומטית (תמלול מכונה)
    limit: str = ""              # תקרת גודל לצריבה ב-GB (רק למנהל). 0/ריק = בלי


# כל שלב: כותרת, שורות כפתורים, והשדה שנשמר
# כל שלב: כותרת, שורות כפתורים, השדה שנשמר, ואם הוא חל רק על קישור.
# בחירת רזולוציה חסרת משמעות לקובץ שכבר נשלח — הגודל שלו נקבע
STEPS = (
    ("📏 <b>גודל הכתוביות</b>",
     [[("קטן (מומלץ)", "size:קטן"), ("בינוני", "size:בינוני")],
      [("גדול", "size:גדול")]],
     "size", False),
    ("🔤 <b>גופן</b>",
     [[("DejaVu Sans", "font:dejavu"), ("FreeSans", "font:free")],
      [("ברירת מחדל", "font:ברירת מחדל")]],
     "font", False),
    ("🎨 <b>מראה</b>",
     [[("⬛ רקע שחור", "look:קופסה")],
      [("⬜ לבן בלבד", "look:לבן")],
      [("✒️ לבן עם קו מתאר", "look:קו")]],
     "look", False),
    ("🖼️ <b>תמונת תצוגה מקדימה?</b>\n\n"
     "התמונה שתשלח תהיה מה שרואים לפני שפותחים את הסרטון.\n"
     "<i>טלגרם מקטינה כל תצוגה מקדימה ל-320 פיקסל — זו מגבלה שלה.</i>",
     [[("🖼️ כן, אשלח תמונה", "cover:כן")],
      [("🎞️ לא, פריים מהסרטון", "cover:לא")]],
     "cover", False),
    ("⚙️ <b>איכות הצריבה</b>\n\n"
     "<b>איכותית</b> — H.265, קובץ קטן יותר באותה איכות.\n"
     "<b>מהירה</b> — H.264, מסיימת מהר יותר, קובץ גדול יותר.",
     [[("💎 איכותית (מומלץ)", "speed:איכותי")],
      [("⚡ מהירה", "speed:מהיר")]],
     "speed", False),
    # רק למנהל (ראו _applies). לסרטים כבדים: הקובץ לא יעבור את הגודל
    ("📦 <b>הגבלת גודל</b> <i>(רק לך)</i>\n\n"
     "לסרטים כבדים: הקובץ הצרוב לא יעבור את הגודל שתבחר.\n"
     "בסצנות פשוטות האיכות לא נפגעת — רק בכבדות קצב הסיביות יורד.",
     [[("♾️ בלי הגבלה", "limit:0")],
      [("עד 1GB", "limit:1"), ("עד 2GB", "limit:2")],
      [("עד 3GB", "limit:3"), ("עד 4GB", "limit:4")]],
     "limit", False),
)

QUALITY = ("🎞️ <b>באיזו איכות להוריד?</b>\n\n"
           "ככל שגבוה יותר — הורדה ארוכה יותר וצריבה ארוכה יותר.")
# רשימת גיבוי בלבד, כשבדיקת הקישור נכשלת. הרשימה האמיתית נבנית
# מהרזולוציות שקיימות בקישור עצמו
QUALITY_KEYS = [
    [("1080p", "q:1080"), ("720p", "q:720")],
    [("480p", "q:480"), ("360p", "q:360")],
    [("🔝 הטובה ביותר", "q:best")],
    [("❌ ביטול", "cancel")],
]


def quality_keys(tall: list[int]) -> list:
    """בונה את כפתורי האיכות מהרזולוציות שבאמת קיימות בקישור.

    רשימה קבועה היא הבטחה שאי אפשר לעמוד בה: לסרטון אחד יש 1080p
    ולאחר רק 360p. כאן מוצג בדיוק מה שיש, שניים בשורה
    """
    if not tall:
        return QUALITY_KEYS
    buttons = [(f"{h}p", f"q:{h}") for h in tall]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([("🔝 הטובה ביותר", "q:best")])
    rows.append([("❌ ביטול", "cancel")])
    return rows

VOICE = ("🔊 <b>באיזו שפה השמע?</b>\n\n"
         "בקישור הזה יש כמה שפות. התמלול והתרגום ייעשו מזו שתבחר.")


def voice_keys(voices: list[dict]) -> list:
    """כפתור לכל שפה שקיימת בקישור, אחת לשפה."""
    rows = []
    for voice in voices:
        label = voice.get("name") or voice.get("language") or "לא מצוין"
        if voice.get("note"):
            label = f"{label} · {voice['note']}"
        rows.append([(label, f"aud:{voice['id']}")])
    rows.append([("🔝 ברירת המחדל של האתר", "aud:")])
    rows.append([("❌ ביטול", "cancel")])
    return rows


TRACK = ("🔊 <b>לקובץ הזה יש כמה רצועות שמע</b>\n\n"
         "מאיזו רצועה לתמלל, ואיזו תיכנס לסרטון הסופי?")


def track_keys(tracks: list[dict]) -> list:
    """כפתור לכל רצועה שבאמת קיימת בקובץ.

    נבנה מהקובץ ולא מרשימה קבועה, בדיוק כמו כפתורי האיכות: לקובץ
    אחד יש אנגלית ועברית ולאחר אנגלית ופרשנות הבמאי
    """
    rows = []
    for track in tracks:
        label = track.get("label") or f"רצועה {track['index'] + 1}"
        rows.append([(f"{track['index'] + 1}. {label}",
                      f"trk:{track['index']}")])
    rows.append([("❌ ביטול", "cancel")])
    return rows


async def offer_track(chat_id, tracks: list[dict], on_done) -> None:
    """שואל מאיזו רצועת שמע לעבוד. נשלח רק כשיש יותר מאחת."""
    sent = await localbot.say(chat_id, TRACK,
                              buttons=localbot.keyboard(track_keys(tracks)))
    message_id = sent.get("message_id")
    if not message_id:
        raise RuntimeError("שאלת הרצועה נשלחה בלי מזהה הודעה")
    _open[message_id] = Choice(chat_id=int(chat_id), message_id=message_id,
                               done=on_done)
    log.info("שאלת רצועת שמע: %d רצועות (הודעה %s)", len(tracks), message_id)


ASK = ("❓ <b>לצרוב את הכתוביות על הסרטון?</b>\n\n"
       "הכתוביות כבר נשלחו למעלה.")
ASK_KEYS = [[("✅ כן", "burn:yes"), ("❌ לא", "burn:no")]]

# השאלה הראשונה, מיד אחרי שהסרטון מתקבל ולפני שמתחיל עיבוד כלשהו
# קודי השפה שיוטיוב משתמשת בהם לעברית. iw הוא הקוד הישן, והוא עדיין
# חוזר מחלק מהסרטונים
_HEBREW_CODES = ("he", "iw")


def is_hebrew_code(code: str) -> bool:
    """האם קוד השפה הזה הוא עברית. ‏he-IL ו-iw נחשבים גם הם."""
    return (code or "").split("-")[0].lower() in _HEBREW_CODES


def source_screen(chat_id, note: str = "",
                  subs: list | None = None,
                  link: bool = False) -> tuple[str, list]:
    """מסך הפתיחה: מה נבחר, ושתי דרכים להתחיל.

    קודם נשאלו חמש שאלות בכל פרק, באותן תשובות בדיוק. ההגדרות
    נשמרות עכשיו לכל צ'אט, ולכן ברירת המחדל היא להתחיל מיד —
    והשינוי נשאר זמין למי שבאמת רוצה לשנות משהו
    """
    saved = prefs.get(chat_id)
    # ההערה נכנסת לתוך המסך הזה ולא כהודעה נפרדת לפניו: הודעה נפרדת
    # נדרסת תוך שבריר שנייה על ידי המסך, והמשתמש לא רואה אותה בכלל.
    # נמדד: "זה לא שואל איזו איכות, רק רושם שהסרטון התקבל"
    text = ((f"{note}\n\n" if note else "")
            + "🎬 <b>הסרטון התקבל</b>\n\n"
            "<b>ההגדרות שלך:</b>\n"
            f"{prefs.summary(saved)}\n\n"
            "מה לעשות עם הכתוביות?")
    keys = []
    # הורדה בלבד, בלי קידוד ובלי כתוביות — רק למנהל. מי שאינו המנהל
    # אינו רואה את הכפתור בכלל, וגם לחיצה מזויפת נחסמת ב-_press
    if link and allowlist.owner() and int(chat_id) == allowlist.owner():
        keys.append([("⬇️ רק הורדה — בלי קידוד (רק לך)", "src:raw")])
    elif link and allowlist.role(int(chat_id)) == allowlist.DLBURN:
        # [ROLES] הורדה וצריבה: גם הורדה כמו שהיא
        keys.append([("⬇️ רק הורדה — בלי קידוד", "src:raw")])
    # החלפת שמע: מוחק כתוביות ושמע, מצמיד קובץ שמע שהמנהל שולח, ומוסיף
    # קרדיט — בלי לצרוב את הסרט. גם לקישור וגם לקובץ, רק למנהל
    if allowlist.owner() and int(chat_id) == allowlist.owner():
        keys.append([("🎵 החלפת שמע + קרדיט — בלי צריבה (רק לך)",
                      "src:dub")])
    # כתוביות שכבר קיימות בקישור קודמות לכל השאר: התזמונים שלהן
    # נכונים, וזה הדבר שהכי קשה לנו לייצר. קישור שיש לו כתוביות
    # אינו צריך תמלול בכלל — ואיתו גם אף אחת מההזיות שלו
    best = (subs or [None])[0]
    if best:
        tag = " (אוטומטי)" if best["auto"] else ""
        if is_hebrew_code(best["code"]):
            # כתוביות שכבר בעברית אין מה לתרגם, ולא נוגעים בהן
            keys.append([(f"📥 כתוביות עברית מהקישור{tag} — צרוב",
                          "src:linked_raw")])
        else:
            # לא בעברית: שתי האפשרויות מוצגות במפורש, כדי שהמשתמש
            # יראה מה יקרה במקום לגלות אחרי חמש דקות
            keys.append([(f"🌐 כתוביות {best['name']}{tag} — תרגם לעברית",
                          "src:linked")])
            keys.append([(f"📥 כתוביות {best['name']}{tag} — צרוב כמו שהן",
                          "src:linked_raw")])
    # תמונת תצוגה בלבד, בלי צריבה — לכולם, רק לסרטון שנשלח (לקישור
    # אין עדיין file_id אצל טלגרם)
    if not link:
        keys.append([("🖼️ רק להחליף תמונת תצוגה — בלי צריבה", "src:qcover")])
    keys += [[("🤖 תייצר לי כתוביות", "src:make")],
            [("📄 יש לי קובץ — צרוב כמו שהוא", "src:own")],
            # המסלול השלישי: הקובץ של המשתמש מסונכרן, והתזמונים שלו
            # הם בדיוק הדבר שהכי קשה לנו לייצר. כאן הם נשמרים כמו
            # שהם ורק הטקסט מתורגם
            [("🌐 יש לי קובץ — תרגם לעברית", "src:translate")],
            [("⚙️ שנה הגדרות", "settings")],
            [("❌ ביטול", "cancel")]]
    # [ROLES] כל אחד רואה רק את מה שמותר לו
    keys = [row for row in keys
            if not row[0][1].startswith("src:")
            or row[0][1] in ("src:raw", "src:dub")
            or allowlist.may_source(int(chat_id), row[0][1][4:])]
    return text, keys

# נקראים מבחוץ. on_choice כשהמשתמש בחר מה לעשות עם סרטון,
# on_subtitle כששלח קובץ כתוביות משלו
on_choice = None
on_subtitle = None
on_stop = None
# תשובה לשאלת הקרדיט האישי: (צ'אט, כן/לא) → האם הייתה שאלה פתוחה
on_credit = None

# כפתור עצור להודעת ההתקדמות. הוא יושב על הודעה שאינה חלק משיחת
# התפריט, ולכן הוא מטופל לפני חיפוש ה-Choice
def stop_keys(chat_id, job: str = "") -> str:
    """[STOP_ONE] עם job — הכפתור עוצר רק את העבודה הזאת, לא את כל הצ'אט."""
    data = f"stop:{int(chat_id)}:{job}" if job else f"stop:{int(chat_id)}"
    return localbot.keyboard([[("🛑 עצור", data)]])
on_waiting = None
# on_cover כשהמשתמש שלח תמונה לתצוגה מקדימה, on_wanting_cover כדי
# לדעת אם מחכים לאחת
on_cover = None
on_wanting_cover = None
# [AUTO_COVER] תמונה בלי שום עבודה פתוחה נשמרת לעבודה הבאה
on_loose_photo = None
on_take_loose = None
# on_studio כשהמנהל שלח כתוביות אולפן בלי וידאו, כדי שהבוט יתאמן
# עליהן. גם קובץ בודד וגם חבילת ZIP
on_studio = None
# on_audio כשהמנהל שלח קובץ שמע להחלפה, on_wanting_audio כדי לדעת אם
# עבודה ממתינה לאחד
on_audio = None
on_wanting_audio = None
on_live_cover = None
# /sendfile נתיב — העלאת קובץ מוכן מהשרת (למנהל)
on_sendfile = None
# /cut נתיב טווחים — חיתוך פרסומות בלי קידוד (למנהל)
on_cut = None

RECORD_HELP = ("🔴 <b>הורדת שידור חי בתזמון</b>\n\n"
               "<code>/record קישור תאריך שעה דקות</code>\n"
               "דוגמה: <code>/record https://…/playlist.m3u8 3/12 21:00 100</code>\n"
               "תאריך: היום, מחר, 3/12 או 03/12/2026 · שעון ישראל\n\n"
               "<code>/records</code> — רשימת השידורים\n"
               "<code>/unrecord מזהה</code> — ביטול")

AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus",
             ".ac3", ".eac3", ".mka", ".wma")


def audio_of(message: dict) -> tuple[str, str]:
    """(file_id, שם) של קובץ שמע בהודעה, או ריק."""
    for key in ("audio", "voice"):
        item = message.get(key)
        if item:
            return item.get("file_id", ""), item.get("file_name", "") or f"{key}.ogg"
    item = message.get("document") or {}
    name = (item.get("file_name") or "").lower()
    kind = (item.get("mime_type") or "").lower()
    if item and (kind.startswith("audio/") or name.endswith(AUDIO_EXT)):
        return item.get("file_id", ""), item.get("file_name", "") or "audio"
    return "", ""


def _applies(index: int, choice: "Choice") -> bool:
    """האם השלב הזה רלוונטי לעבודה הנוכחית."""
    if STEPS[index][2] == "limit":
        return bool(allowlist.owner()) and int(choice.chat_id) == allowlist.owner()
    return not STEPS[index][3] or bool(choice.url)


def _steps_for(choice: "Choice") -> list[int]:
    """רשימת השלבים שיוצגו בפועל, לפי סוג העבודה."""
    return [i for i in range(len(STEPS)) if _applies(i, choice)]


def _advance(choice: "Choice") -> int:
    """השלב הבא שרלוונטי, או len(STEPS) כשנגמרו."""
    index = choice.step + 1
    while index < len(STEPS) and not _applies(index, choice):
        index += 1
    return index


def _menu(index: int, choice: "Choice") -> tuple[str, str]:
    """מסך של שלב אחד, עם סימון מה נבחר וסיכום של כל השאר.

    בלי הסימון אי אפשר היה לדעת מה הערך הנוכחי, ובלי הסיכום כל
    מסך נראה כמו שאלה מנותקת במקום כמו שלב בתוך משהו
    """
    title, rows, field_name, _ = STEPS[index]
    shown = _steps_for(choice)
    current = getattr(choice, field_name, "") or prefs.get(
        choice.chat_id).get(field_name, "")

    marked = []
    for row in rows:
        line = []
        for label_text, data in row:
            picked = data.split(":", 1)[-1] == current
            line.append((("✅ " + label_text) if picked else label_text, data))
        marked.append(line)

    so_far = prefs.summary({name: getattr(choice, name, "")
                            or prefs.get(choice.chat_id).get(name, "")
                            for name in prefs.FIELDS})
    text = (f"{title}  <i>({shown.index(index) + 1}/{len(shown)})</i>\n\n"
            f"<i>{so_far}</i>")
    return text, localbot.keyboard(marked + [[("❌ ביטול", "cancel")]])


async def offer(chat_id, on_done, title: str = "") -> None:
    """שולח את שאלת הצריבה עם כפתורים. title — שם הקובץ, כדי שכשיש כמה
    סרטים במקביל יהיה ברור לאיזה מהם התפריט שייך [ONE_MESSAGE]"""
    head = f"📁 <b>{localbot.escape(title[:80])}</b>\n" if title else ""
    sent = await localbot.say(chat_id, head + ASK,
                              buttons=localbot.keyboard(ASK_KEYS))
    message_id = sent.get("message_id")
    if not message_id:
        raise RuntimeError("ההצעה נשלחה בלי מזהה הודעה")
    _open[message_id] = Choice(chat_id=int(chat_id), message_id=message_id,
                               done=on_done)
    log.info("הצעת צריבה עם כפתורים (הודעה %s)", message_id)


async def greet(chat_id, file_id: str, size: int, name: str,
                source_message: int = 0) -> None:
    """שואל מה לעשות עם סרטון שהתקבל, לפני שמתחיל עיבוד."""
    text, keys = source_screen(chat_id)
    sent = await localbot.say(chat_id, text,
                              buttons=localbot.keyboard(keys))
    message_id = sent.get("message_id")
    if not message_id:
        return
    choice = Choice(chat_id=int(chat_id), message_id=message_id)
    choice.file_id, choice.size_bytes, choice.name = file_id, size, name
    choice.source_message = source_message
    _open[message_id] = choice
    log.info("סרטון התקבל בבוט: %s (%.0fMB)", name, size / 1048576)


async def greet_link(chat_id, url: str) -> None:
    """מתחיל עבודה מקישור, באותו מסלול כפתורים כמו סרטון שנשלח.

    קודם קישור לא עשה כלום: _incoming בדק רק מדיה, וטקסט קיבל את
    ההודעה "שלח סרטון ואתחיל" — גם כשהיה בו קישור תקין שההורדה
    יודעת להוריד
    """
    # בדרייב אין מה לבחור: הקובץ הוא אחד, ואנחנו ממילא כופים את
    # תבנית source. שאלת האיכות שם היא לחיצה מיותרת על שאלה שאין לה
    # תשובה, ו"בודק אילו איכויות זמינות" הוא גם משפט לא נכון
    if not allowlist.may_link(int(chat_id)):
        await localbot.say(chat_id, NO_LINKS)
        return
    if not torrent.is_torrent(url):
        url = await asyncio.to_thread(fetch.expand, url)
    single = fetch._is_drive(url) or torrent.is_torrent(url)
    sent = await localbot.say(
        chat_id, "🔎 קורא את הקישור…" if single
        else "🔎 בודק אילו איכויות זמינות…")
    message_id = sent.get("message_id")
    if not message_id:
        return
    choice = Choice(chat_id=int(chat_id), message_id=message_id)
    choice.url, choice.name = url, "link.mp4"
    _open[message_id] = choice
    log.info("קישור התקבל בבוט: %s", url[:120])

    # משתמש "הורדה בלבד" לא רואה שום תפריט: הקישור יורד ועולה כמו
    # שהוא, באיכות הטובה ביותר, והפוסטר נשלח אם רוצים תוך כדי
    if allowlist.download_only(chat_id):
        choice.quality = "best"
        await _begin_raw(choice, message_id)
        return

    if single:
        # ישר למסך הבחירה. אין איכויות ואין שפות לבחור מהן
        text, keys = source_screen(chat_id, link=True)
        await localbot.edit(chat_id, message_id, text,
                            buttons=localbot.keyboard(keys))
        return

    tall, voices, subs = await asyncio.gather(fetch.heights(url),
                                              fetch.audio_options(url),
                                              fetch.subtitle_tracks(url))
    choice.voices = voices
    choice.subs = subs
    if subs:
        choice.sub_code = subs[0]["code"]
        choice.sub_auto = bool(subs[0]["auto"])

    # שאלה נשאלת רק כשיש באמת ממה לבחור.
    #
    # קודם כישלון בקריאת האיכויות הציג רשימה קבועה, וזו הבטחה שאי
    # אפשר לעמוד בה: המשתמש בחר 1080p מסרטון שאין לו, וקיבל משהו
    # אחר. ביוטיוב הקריאה נכשלת הרבה — בלי עוגיות היא נחסמת — ולכן
    # זו הייתה התנהגות יומיומית ולא מקרה קצה. נמדד אצל המשתמש:
    # "מביא לי איכויות שבכלל לא קיימות, כל פעם אותן איכויות".
    #
    # וגם רזולוציה אחת אינה שאלה. ממשיכים איתה, כמו ברצועת שמע
    if len(tall) <= 1:
        picked = str(tall[0]) if tall else "best"
        choice.quality = picked
        log.info("בלי שאלת איכות: %s",
                 f"רק {picked}p בקישור" if tall
                 else "לא הצלחתי לקרוא את האיכויות — יורד הטוב ביותר")
        await _after_quality(
            choice, message_id,
            f"🎞️ <b>איכות: {picked}p</b> — היחידה שיש בקישור" if tall
            else "🎞️ <b>איכות: הטובה ביותר</b>\n" + _why_no_list(url))
        return

    await localbot.edit(chat_id, message_id, QUALITY,
                        buttons=localbot.keyboard(quality_keys(tall)))


def _why_no_list(url: str) -> str:
    """למה אין רשימת איכויות. נכשל ואין-מה-לבחור הם שני דברים שונים."""
    why = fetch.why_no_info(url)
    if not why:
        return "<i>הקישור הזה הוא של איכות אחת.</i>"
    # הסיבה הראשונה בלבד: ההסבר המלא נשלח אם גם ההורדה נכשלת
    first = re.sub(r"<[^>]+>", "", why).strip().splitlines()[0][:200]
    return ("⚠️ <i>לא הצלחתי לקרוא את רשימת האיכויות: "
            f"{localbot.escape(first)}</i>")


async def _begin_raw(choice, message_id: int,
                     label: str = "מוריד ומעלה לך כמו שהוא, בלי קידוד…") -> None:
    """מתחיל הורדה בלבד: מוריד ומעלה כמו שהוא, בלי קידוד ובלי כתוביות."""
    choice.source = "raw"
    # הורדה בלבד אינה מבקשת תמונה. כאן, ולא לפני טעינת ההגדרות
    # השמורות: שם "כן" השמור דרס את זה, ונמדד אצל המשתמש —
    # "שלח לי את התמונה לתצוגה המקדימה" על הורדה בלי קידוד
    #
    # אבל תמונה היא אופציה: מי שרוצה פוסטר שולח אותה תוך כדי
    # ההורדה, ומי שלא — ההורדה אינה ממתינה לה
    choice.cover = "אופציונלי"
    await localbot.edit(choice.chat_id, message_id,
                        f"⬇️ <b>{label}</b>\n\n🖼️ רוצה פוסטר? שלח "
                        "תמונה תוך כדי ההורדה (עדיף כקובץ — "
                        "איכות מלאה). לא חובה.")
    _open.pop(message_id, None)
    if on_choice:
        _detach(on_choice(choice), "הורדה בלבד")


async def _after_quality(choice, message_id: int, note: str = "") -> None:
    """ממשיך משנבחרה האיכות — או משהתברר שאין מה לשאול עליה.

    שפות השמע נקראו מראש, יחד עם האיכויות. אין כאן קריאת רשת
    בכוונה: ‏_press רץ בלולאה שמושכת עדכונים מטלגרם
    """
    if len(choice.voices) > 1:
        await localbot.edit(choice.chat_id, message_id, VOICE,
                            buttons=localbot.keyboard(
                                voice_keys(choice.voices)))
        return
    text, keys = source_screen(choice.chat_id, note,
                               getattr(choice, "subs", None),
                               link=bool(choice.url))
    await localbot.edit(choice.chat_id, message_id, text,
                        buttons=localbot.keyboard(keys))


async def _press(query: dict) -> None:
    """מטפל בלחיצה אחת."""
    data = query.get("data") or ""
    message = query.get("message") or {}
    message_id = message.get("message_id")
    choice = _open.get(message_id)
    await localbot.tap(query.get("id", ""))
    if not await _permitted(query, "לחיצה על כפתור"):
        return
    chat_here = (message.get("chat") or {}).get("id") or _who(query)[0]
    # ביטול של "תמונת תצוגה": ההודעה אינה רשומה ב-_open
    if data == "qc:cancel":
        quickcover.cancel(chat_here)
        await localbot.edit(chat_here, message_id, "❌ בוטל")
        return
    # תשובה לשאלת הקרדיט האישי, אחרי הורדה מקישור
    if data.startswith("credit:"):
        yes = data == "credit:yes"
        if on_credit and on_credit(chat_here, yes):
            await localbot.edit(chat_here, message_id,
                                "✍️ <b>עם קרדיט</b> — מוסיף לפתיחה…" if yes
                                else "⬇️ <b>בלי קרדיט</b> — עולה כמו שהוא")
        return
    # [KEEP_4K] רזולוציית הצריבה. ‏press בודק בעצמו שזה המנהל
    if data.startswith("k4:"):
        from . import fullsize
        await fullsize.press(_who(query)[0], chat_here, message_id, data)
        return
    # [NAMING] שם הקובץ שיימסר
    if data.startswith("nam:"):
        await naming.press(_who(query)[0], chat_here, message_id, data)
        return
    # [ACCOUNTS] חשבונות ההורדה. ‏press בודק בעצמו שזה המנהל
    if data.startswith("acc:"):
        from . import accounts
        await accounts.press(_who(query)[0], chat_here, message_id, data)
        return
    # [UNSENT] סרט צרוב ששמור כי ההעלאה נכשלה
    if data.startswith("uns:"):
        from . import unsent
        _detach(unsent.press(_who(query)[0], chat_here, message_id, data,
                             on_sendfile), "סרט שמור")
        return
    # [CREDITS] בחירת קרדיט מ-/credit
    if data.startswith("crd:"):
        await _credit_press(query, data, chat_here, message_id)
        return
    # משתמש "הורדה בלבד" לא מקבל תפריטים, ולכן הכפתורים היחידים שיכולים
    # להגיע ממנו באמת הם "עצור" ואלה שלמעלה. כל לחיצה אחרת היא ניסיון לעקוף
    if (allowlist.download_only(_who(query)[0])
            and not data.startswith("stop:")):
        log.warning("לחיצה חסומה ממשתמש הורדה בלבד %s: %s",
                    _who(query)[0], data[:40])
        return

    # עצור קודם כל: הוא יושב על הודעת ההתקדמות, שאינה רשומה ב-_open,
    # ולכן הוא היה נופל על ה-return שלמטה בלי לעשות דבר
    if data.startswith("stop:"):
        if on_stop:
            _, _, rest = data.partition(":")
            chat_part, _, job = rest.partition(":")
            _detach(on_stop(int(chat_part or 0), job), "עצירת עבודה")
        return

    # הזיכרון המובחר יושב על הודעה משל עצמו, שאינה רשומה ב-_open —
    # ולכן, כמו "עצור", הוא חייב להיות לפני ה-return שלמטה
    if data.startswith("mem:") or data.startswith("memno:"):
        owner = allowlist.owner()
        who, _, _ = _who(query)
        # שער שני, מעל _permitted: הקטגוריה הזאת היא של המנהל בלבד,
        # ומי שהורשה להשתמש בבוט אינו מורשה לזרוע את הזיכרון שמנחה
        # את כל התרגומים הבאים
        if not owner or who != owner:
            return
        token = data.split(":", 1)[1]
        chat = (message.get("chat") or {}).get("id", who)
        if data.startswith("memno:"):
            try:
                memory._token_path(token).unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            await localbot.edit(chat, message_id,
                                "לא נשמר. הזיכרון לא השתנה.")
            return
        try:
            added = memory.accept(token)
        except (OSError, ValueError) as exc:  # noqa: BLE001
            log.warning("אישור הזיכרון המובחר נכשל (%s)", exc)
            await localbot.edit(chat, message_id,
                                "❌ לא הצלחתי לשמור. נסה שוב.")
            return
        if not added:
            await localbot.edit(chat, message_id,
                                "לא נוסף דבר — או שזה נשמר כבר, "
                                "או שהקובץ הממתין פג.")
            return
        await localbot.edit(
            chat, message_id,
            f"⭐ <b>נשמר</b> · {added} שורות נכנסו לזיכרון המובחר.\n"
            f"<i>{memory.stats()}</i>")
        return

    if choice is None:
        return

    if data == "cancel" or data == "burn:no":
        _open.pop(message_id, None)
        choice.cancelled = True
        await localbot.edit(choice.chat_id, message_id,
                            "בוטל. הכתוביות נשלחו למעלה.")
        return

    if data.startswith("trk:"):
        _open.pop(message_id, None)
        choice.track = int(data.split(":", 1)[1] or 0)
        await localbot.edit(choice.chat_id, message_id,
                            f"🔊 עובד מרצועה {choice.track + 1}.")
        if choice.done:
            # ברקע, ולא ב-await: ‏_press רץ בלולאה היחידה שמושכת
            # עדכונים מטלגרם, ותמלול שמוחזק בה הופך את הבוט לאילם
            # מרגע הלחיצה. זה הבאג שבדיקת _pump_stays_free שומרת עליו
            _detach(choice.done(choice), "עבודה מבחירת רצועה")
        return

    if data.startswith("q:"):
        choice.quality = data.split(":", 1)[1]
        await _after_quality(choice, message_id)
        return

    if data.startswith("aud:"):
        choice.audio = data.split(":", 1)[1]
        chosen = next((v for v in choice.voices
                       if v["id"] == choice.audio), None)
        log.info("שפת שמע נבחרה: %s",
                 chosen["name"] if chosen else "ברירת מחדל")
        text, keys = source_screen(choice.chat_id,
                                   subs=getattr(choice, "subs", None),
                                   link=bool(choice.url))
        await localbot.edit(choice.chat_id, message_id, text,
                            buttons=localbot.keyboard(keys))
        return

    if data == "settings":
        choice.step = next(iter(_steps_for(choice)), len(STEPS))
        text, keys = _menu(choice.step, choice)
        await localbot.edit(choice.chat_id, message_id, text, buttons=keys)
        return

    if data.startswith("src:"):
        wanted = data.split(":", 1)[1]
        if wanted not in ("raw", "dub") and not allowlist.may_source(
                _who(query)[0], wanted):
            log.warning("לחיצה חסומה לפי תפקיד %s: %s", _who(query)[0], data)
            return
        choice.source = wanted
        if choice.source == "qcover":
            if choice.url or not choice.file_id:
                return
            _open.pop(message_id, None)
            await quickcover.ask(choice.chat_id, choice.file_id, choice.name,
                                 choice.size_bytes, message_id=message_id)
            # [AUTO_COVER] התמונה כבר נשלחה לפני הסרטון — מצמידים מיד
            held = on_take_loose(choice.chat_id) if on_take_loose else None
            if held is not None:
                _detach(quickcover.take(choice.chat_id, held[0],
                                        as_file=held[1]),
                        "תמונת תצוגה בלי צריבה")
            return
        if choice.source in ("raw", "dub"):
            who, _, _ = _who(query)
            allowed = (allowlist.owner() and who == allowlist.owner()) or (
                choice.source == "raw" and (
                    allowlist.download_only(who)
                    or allowlist.role(who) == allowlist.DLBURN))
            if not allowed:
                log.warning("לחיצה על הורדה בלבד ממי שאינו המנהל: %s", who)
                return
            pass
        # ההגדרות השמורות נטענות כאן ולא בתחילת השיחה: מי שנכנס
        # ל"שנה הגדרות" כבר עדכן אותן בעצמו, ואין לדרוס אותו
        saved = prefs.get(choice.chat_id)
        for name, value in saved.items():
            if not getattr(choice, name, ""):
                setattr(choice, name, value)
        label = {
            "make": "מייצר כתוביות…",
            "own": "שלח עכשיו את קובץ הכתוביות (SRT).",
            "translate": "שלח עכשיו את קובץ הכתוביות — אתרגם אותו "
                         "לעברית והתזמונים שלו יישמרו.",
            "linked": "מושך את הכתוביות מהקישור ומתרגם לעברית…",
            "linked_raw": "מושך את הכתוביות מהקישור וצורב כמו שהן…",
            "raw": "מוריד ומעלה לך כמו שהוא, בלי קידוד…",
            "dub": "החלפת שמע: מוחק כתוביות ושמע ומוסיף קרדיט, בלי צריבה.",
        }.get(choice.source, "ממשיך…")
        if choice.source == "dub":
            choice.cover = "אופציונלי"
            await localbot.edit(choice.chat_id, message_id,
                                f"🎵 <b>{label}</b>\n\n"
                                "שלח עכשיו את קובץ השמע (אפשר גם תוך כדי "
                                "ההורדה). תמונה לפוסטר — לא חובה.")
            _open.pop(message_id, None)
            if on_choice:
                _detach(on_choice(choice), "החלפת שמע")
            return
        if choice.source == "raw":
            await _begin_raw(choice, message_id, label)
            return
        # הסיכום נשאר על המסך: אחרת אי אפשר לדעת באילו הגדרות זה רץ
        await localbot.edit(
            choice.chat_id, message_id,
            f"✅ <b>{label}</b>\n<i>"
            + prefs.summary({name: getattr(choice, name, "")
                             for name in prefs.FIELDS}) + "</i>")
        _open.pop(message_id, None)
        if on_choice:
            _detach(on_choice(choice), "עבודה מהבוט")
        return

    if data == "burn:yes":
        choice.step = next(iter(_steps_for(choice)), len(STEPS))
        text, keys = _menu(choice.step, choice)
        await localbot.edit(choice.chat_id, message_id, text, buttons=keys)
        return

    if ":" not in data:
        return
    field_name, value = data.split(":", 1)
    expected = STEPS[choice.step][2] if choice.step < len(STEPS) else ""
    if field_name != expected:
        return                      # לחיצה על כפתור של שלב קודם
    setattr(choice, field_name, value)
    choice.step = _advance(choice)

    if choice.step < len(STEPS):
        text, keys = _menu(choice.step, choice)
        await localbot.edit(choice.chat_id, message_id, text, buttons=keys)
        return

    # ההגדרות נשמרות כדי שהפרק הבא לא ישאל שוב את אותן שאלות
    prefs.remember(choice.chat_id,
                   {name: getattr(choice, name, "") for name in prefs.FIELDS})

    if choice.done is None:
        # הגענו לכאן מ"שנה הגדרות" לפני שנבחר מסלול — חוזרים למסך
        # הפתיחה, שמציג עכשיו את מה שנבחר זה עתה
        text, keys = source_screen(choice.chat_id,
                                   subs=getattr(choice, "subs", None),
                                   link=bool(choice.url))
        await localbot.edit(choice.chat_id, message_id, text,
                            buttons=localbot.keyboard(keys))
        return

    _open.pop(message_id, None)
    await localbot.edit(choice.chat_id, message_id,
                        "✅ <b>מתחיל</b>\n"
                        + prefs.summary({name: getattr(choice, name, "")
                                         for name in prefs.FIELDS}))
    _detach(choice.done(choice), "עבודה מהבוט")


# משימות רקע חיות. בלי החזקת הפניה אוסף הזבל של asyncio עלול לאסוף
# משימה באמצע ריצה, והעבודה פשוט נעלמת
_running: set = set()


def _detach(coro, label: str) -> None:
    """מריץ עבודה ארוכה ברקע כדי שלולאת העדכונים תישאר פנויה.

    זה היה הבאג: _pump קרא לעבודה ב-await ישיר, ולכן מרגע הלחיצה על
    הכפתור האחרון הבוט הפסיק להגיב לכל הודעה — הורדה, תרגום וצריבה
    החזיקו את הלולאה היחידה. מהמשתמש זה נראה כמו בוט מת.
    """
    async def free():
        # [FLOOD] עבודה ברקע רשאית להמתין לסוף חסימה; רק הלולאה לא
        localbot.PUMP.set(False)
        return await coro
    task = asyncio.ensure_future(free())
    _running.add(task)

    def finished(done) -> None:
        _running.discard(done)
        if not done.cancelled() and done.exception():
            log.error("%s נכשל: %s", label, done.exception())

    task.add_done_callback(finished)


# מתי נשלחה התראה אחרונה על כל משתמש לא מורשה. בלי זה אדם אחד
# שמנסה חמש פעמים ברצף מציף את המנהל בחמש התראות זהות
_alerted: dict[int, float] = {}
ALERT_EVERY = 600.0


def _who(payload: dict) -> tuple[int, str, str]:
    """מי שלח — מזהה, שם לתצוגה ושם משתמש."""
    sender = payload.get("from") or {}
    name = " ".join(part for part in (sender.get("first_name"),
                                      sender.get("last_name")) if part)
    handle = sender.get("username") or ""
    return int(sender.get("id") or 0), name.strip(), handle


async def _permitted(payload: dict, kind: str) -> bool:
    """שומר הסף של מסלול ה-Bot API.

    הבדיקה הזאת הייתה קיימת רק ב-bot.py, כלומר במסלול החשבון. כשכל
    העבודה עברה ל-@zooigrmbot היא נשארה מאחור, והבוט היה פתוח לכל
    מי שמצא אותו. נמדד אצל המשתמש: זרים השתמשו בו עד שכיבה של השרת
    """
    who, name, handle = _who(payload)
    if allowlist.permitted(who):
        return True

    log.warning("נדחה במסלול הבוט: %s (%s) — %s", who, name or "ללא שם", kind)
    boss = allowlist.owner()
    now = time.monotonic()
    # "מעולם לא הותרע" הוא לא אפס. ‏time.monotonic() נמדד מרגע עליית
    # המכונה, ולכן ההשוואה now - 0.0 > ALERT_EVERY יוצאת שקרית בעשר
    # הדקות הראשונות אחרי אתחול — בדיוק הזמן שבו ההתראה הכי נחוצה.
    # נתפס בבדיקה אחרי הפעלה מחדש של המכונה
    quiet = _alerted.get(who)
    if boss and (quiet is None or now - quiet > ALERT_EVERY):
        _alerted[who] = now
        when = time.strftime("%d/%m/%Y %H:%M:%S")
        await localbot.say(boss,
                           "🚨 <b>ניסיון שימוש בבוט ממשתמש לא מורשה</b>\n"
                           f"👤 שם: {localbot.escape(name) or 'ללא שם'}\n"
                           f"🔗 משתמש: {'@' + handle if handle else 'אין'}\n"
                           f"🆔 מזהה: <code>{who}</code>\n"
                           f"📨 סוג ניסיון: {kind}\n"
                           f"🕒 זמן: {when}\n\n"
                           f"לאישור: <code>/approve {who}</code>")
    # למשתמש עצמו נאמר בדיוק מה המצב, ולא נשתק: הודעה שלא נענית
    # נראית כמו בוט שבור, והוא ינסה עוד ועוד
    chat = (payload.get("chat") or (payload.get("message") or {}).get("chat") or {})
    if chat.get("id"):
        await localbot.say(chat["id"],
                           "הבוט הזה פרטי ופועל לפי אישור.\n"
                           f"המזהה שלך: <code>{who}</code>\n"
                           "בקשה נשלחה למנהל.")
    return False


ADMIN_MENU = (
    "<b>🛠️ תפריט מנהל</b>\n\n"
    "<b>👤 חשבונות הורדה</b>\n"
    "/accounts — חשבונות מחוברים, הוספה והסרה\n\n"
    "<b>🔑 מפתחות</b>\n"
    "/keys — רשימה ושימוש · /testkeys — בדיקה אמיתית של כולם\n"
    "<code>/addkey מפתח</code> — הוספה, בלי הפעלה מחדש\n"
    "<code>/delkey gemini 3</code> — מחיקה לפי מספר\n\n"
    "<b>👥 משתמשים</b>\n"
    "/users — מורשים · <code>/approve מזהה</code> · <code>/remove מזהה</code>\n"
    "<code>/role מזהה מלא|צריבה|הורדה+צריבה|הורדה</code> — תפקיד\n"
    "<code>/downloader מזהה</code> — הורדה מקישורים בלבד (ופוסטר)\n"
    "<code>/manager מזהה</code> · <code>/unmanager מזהה</code> — מנהל משתמשים\n\n"
    "<b>✍️ קרדיטים</b>\n"
    "/credit — בחירת הקרדיט שלך · <code>/credit מזהה</code> — למשתמש אחר\n"
    "/credits — הרשימה · <code>/addcredit שורה|שורה</code> · "
    "<code>/delcredit c1</code>\n"
    "<code>/allowcredit מזהה</code> · <code>/denycredit מזהה</code> — "
    "מי יכול לבחור קרדיט לעצמו\n\n"
    "<b>📡 שידור חי</b>\n"
    "/records — מתוזמנים · <code>/record</code> — תזמון · "
    "<code>/unrecord מזהה</code>\n\n"
    "<b>🎬 קבצים</b>\n"
    "<code>/cut נתיב טווחים</code> — חיתוך פרסומות · "
    "<code>/sendfile נתיב | כיתוב</code> — שליחת קובץ מהשרת\n"
    "/unsent — סרטים צרובים שההעלאה שלהם נכשלה"
)

# הפקודות שמופיעות בתפריט "/" של טלגרם — רק בצ'אט של המנהל
OWNER_COMMANDS = [
    ("admin", "תפריט מנהל"),
    ("accounts", "חשבונות הורדה"),
    ("unsent", "סרטים שלא נשלחו"),
    ("keys", "מפתחות ושימוש"),
    ("testkeys", "בדיקת כל המפתחות"),
    ("addkey", "הוספת מפתח"),
    ("delkey", "מחיקת מפתח"),
    ("users", "משתמשים מורשים"),
    ("credit", "בחירת קרדיט"),
    ("credits", "רשימת הקרדיטים"),
    ("records", "שידורים מתוזמנים"),
]


async def install_commands() -> None:
    """רושם את פקודות המנהל בתפריט של טלגרם, רק בצ'אט שלו."""
    owner = allowlist.owner()
    if not owner:
        return
    try:
        await localbot.call(
            "setMyCommands", read=30.0,
            commands=json.dumps([{"command": c, "description": d}
                                 for c, d in OWNER_COMMANDS], ensure_ascii=False),
            scope=json.dumps({"type": "chat", "chat_id": owner}))
    except Exception as exc:  # noqa: BLE001 — תפריט אינו תנאי לשום דבר
        log.warning("רישום תפריט הפקודות נכשל: %s", exc)


async def _owner_command(message: dict) -> bool:
    """פקודות ניהול מתוך הצ'אט של המנהל. מחזיר אם טופלה פקודה."""
    who, _, _ = _who(message)
    if not who or who != allowlist.owner():
        return False
    text = (message.get("text") or "").strip()
    chat = (message.get("chat") or {}).get("id")
    if not text.startswith("/"):
        return False
    parts = text.split()
    name = parts[0].split("@", 1)[0].lower()
    target = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else 0

    if name in ("/keys", "/addkey", "/delkey", "/testkeys"):
        from . import keyadmin

        async def delete(where, message_id: int) -> None:
            try:
                await localbot.call("deleteMessage", chat_id=where,
                                    message_id=message_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("לא הצלחתי למחוק את ההודעה עם המפתח: %s", exc)
                await localbot.say(where, "⚠️ לא הצלחתי למחוק את ההודעה "
                                          "עם המפתח — מחק אותה ידנית")

        await keyadmin.handle(name, text, chat, message.get("message_id") or 0,
                              localbot.say, delete)
        return True
    if name in ("/accounts", "/account"):
        from . import accounts
        if chat != who:
            await localbot.say(chat, "את החשבונות מנהלים רק בצ'אט הפרטי עם הבוט.")
            return True
        await accounts.open_menu(chat)
        return True
    if name in ("/admin", "/menu"):
        await localbot.say(chat, ADMIN_MENU)
        await install_commands()
        return True
    if name == "/cut":
        rest = text.split(None, 1)[1] if len(parts) > 1 else ""
        if on_cut is not None:
            asyncio.create_task(on_cut(chat, rest))
        return True
    if name == "/unsent":
        from . import unsent
        await unsent.listing(chat)
        return True
    if name == "/sendfile":
        where = text.split(None, 1)[1] if len(parts) > 1 else ""
        if not where:
            await localbot.say(chat, "שימוש: <code>/sendfile /נתיב/לקובץ.mp4</code>\n"
                                     "פוסטר: תמונה בשם cover.jpg באותה תיקייה.\n"
                                     "כיתוב משלך: <code>/sendfile נתיב | הכיתוב</code>")
            return True
        if on_sendfile is not None:
            asyncio.create_task(on_sendfile(chat, where))
        return True
    if name in ("/record", "/records", "/unrecord"):
        from . import record
        if name == "/records":
            items = record.load()[-15:]
            await localbot.say(chat, "\n".join(record.describe(i) for i in items)
                               or "אין שידורים מתוזמנים.")
            return True
        if name == "/unrecord":
            ok = len(parts) > 1 and record.remove(parts[1])
            await localbot.say(chat, "🗑️ בוטל." if ok else "לא נמצא שידור כזה.")
            return True
        if len(parts) < 5 or not parts[4].isdigit():
            await localbot.say(chat, RECORD_HELP)
            return True
        try:
            when = record.parse_when(parts[2], parts[3])
        except ValueError as exc:
            await localbot.say(chat, f"❌ {localbot.escape(str(exc))}\n\n{RECORD_HELP}")
            return True
        minutes = int(parts[4])
        item = record.add(chat, parts[1], when, minutes)
        record.ask_cover(chat, item["id"])
        await localbot.say(chat, f"✅ <b>מתוזמן</b>\n{record.describe(item)}\n\n"
                                 "🖼️ רוצה פוסטר? שלח תמונה עכשיו (עדיף כקובץ). "
                                 "לא חובה.")
        return True
    return False


NO_LINKS = ("🔒 ההרשאה שלך היא <b>צריבה בלבד</b>: שלח סרטון, ואחריו את "
            "קובץ הכתוביות. קישורים להורדה אינם כלולים.")

ROLE_HELP = {
    allowlist.BURN: "🔥 יש לך גישה ל<b>צריבה בלבד</b>.\n\nשלח סרטון, בחר "
                    "\"יש לי קובץ — צרוב כמו שהוא\" ושלח את קובץ הכתוביות.\n"
                    "🖼️ תמונה ששולחים לפני הסרטון או תוך כדי — תהיה התצוגה "
                    "המקדימה.",
    allowlist.DLBURN: "⬇️🔥 יש לך גישה ל<b>הורדה וצריבה</b>.\n\nשלח קישור או "
                      "סרטון: אפשר להוריד כמו שהוא, או לצרוב קובץ כתוביות "
                      "משלך / כתוביות עבריות מהקישור.\n🖼️ תמונה ששולחים לפני "
                      "הסרטון או תוך כדי — תהיה התצוגה המקדימה.",
}


def credit_screen(target: int, note: str = "") -> tuple[str, str]:
    """[CREDITS] מסך הבחירה: הקרדיט הנוכחי, וכפתור לכל קרדיט."""
    now = credits.choice_of(target)
    shown = credits.text_for_burn(target)
    whose = ("שלך" if target == allowlist.owner() or not note.startswith("👤")
             else f"של <code>{target}</code>")
    text = ((note + "\n\n" if note else "")
            + f"✍️ <b>הקרדיט {whose}</b>\n"
            + ("<i>בלי קרדיט</i>" if not shown.strip() else
               "\n".join(localbot.escape(p.strip()) for p in shown.split("|")
                         if p.strip()))
            + ("\n<i>(ברירת המחדל — לא נבחר קרדיט)</i>" if not now else "")
            + "\n\nבחר קרדיט. הבחירה נשארת עד שתבחר אחר, ומשנה רק "
              + ("לך." if whose == "שלך" else "לו."))
    rows = []
    for key in credits.presets():
        mark = "✅ " if now == key else ""
        rows.append([(mark + credits.label(key), f"crd:{target}:{key}")])
    rows.append([(("✅ " if now == credits.NONE else "") + "🚫 בלי קרדיט",
                  f"crd:{target}:{credits.NONE}")])
    rows.append([("↩️ ברירת מחדל (כמו כולם)", f"crd:{target}:reset")])
    return text, localbot.keyboard(rows)


async def _credit_press(query: dict, data: str, chat_here, message_id) -> None:
    presser, _, _ = _who(query)
    try:
        _, target_raw, key = data.split(":", 2)
        target = int(target_raw)
    except ValueError:
        return
    owner = allowlist.owner()
    if not (presser == owner or (presser == target and credits.may_choose(presser))):
        log.warning("בחירת קרדיט חסומה: %s ל-%s", presser, target)
        return
    if key == "reset":
        credits.set_choice(target, None)
    elif key == credits.NONE or key in credits.presets():
        credits.set_choice(target, key)
    else:
        return
    note = "✅ נשמר." if presser == target else f"👤 נשמר ל-{target}."
    text, keys = credit_screen(target, note)
    await localbot.edit(chat_here, message_id, text, buttons=keys)


def _role_name(uid: int) -> str:
    if uid == allowlist.owner():
        return "מנהל ראשי"
    if uid in allowlist.managers():
        return "מנהל משתמשים"
    return allowlist.ROLE_LABELS.get(allowlist.role(uid), "גישה מלאה")


async def _tell(uid: int, text: str) -> None:
    if uid <= 0:
        return
    try:
        await localbot.say(uid, text)
    except Exception as exc:  # noqa: BLE001 — עוד לא פתח את הבוט
        log.info("לא הצלחתי לשלוח הודעה ל-%s: %s", uid, exc)


async def _install_for(uid: int) -> None:
    """תפריט "/" למי שקיבל הרשאת קרדיט או ניהול. לא תנאי לשום דבר."""
    if uid <= 0 or uid == allowlist.owner():
        return
    cmds = []
    if credits.may_choose(uid):
        cmds.append(("credit", "בחירת קרדיט"))
    if allowlist.is_manager(uid):
        cmds += [("users", "משתמשים מורשים")]
    try:
        if cmds:
            await localbot.call(
                "setMyCommands", read=30.0,
                commands=json.dumps([{"command": c, "description": d}
                                     for c, d in cmds], ensure_ascii=False),
                scope=json.dumps({"type": "chat", "chat_id": uid}))
        else:
            await localbot.call("deleteMyCommands", read=30.0,
                                scope=json.dumps({"type": "chat", "chat_id": uid}))
    except Exception as exc:  # noqa: BLE001
        log.info("תפריט פקודות ל-%s נכשל: %s", uid, exc)


MANAGER_MENU = (
    "<b>👥 ניהול משתמשים</b>\n\n"
    "/users — מורשים\n"
    "<code>/approve מזהה</code> — גישה מלאה\n"
    "<code>/role מזהה מלא|צריבה|הורדה+צריבה|הורדה</code>\n"
    "<code>/downloader מזהה</code> — הורדה בלבד\n"
    "<code>/remove מזהה</code> — הסרה")


async def _people_command(message: dict) -> bool:
    """[ROLES][CREDITS] פקודות משתמשים וקרדיט.

    המנהל הראשי — הכל. מנהל משתמשים — אישור, הסרה ותפקידים, אבל לא על
    המנהל הראשי ולא על מנהלים אחרים. מי שהותר לו — /credit לעצמו."""
    who, _, _ = _who(message)
    text = (message.get("text") or "").strip()
    chat = (message.get("chat") or {}).get("id")
    if not who or not text.startswith("/"):
        return False
    parts = text.split()
    name = parts[0].split("@", 1)[0].lower()
    target = int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else 0
    owner = allowlist.owner()
    is_owner = bool(owner) and who == owner
    manager = allowlist.is_manager(who)

    # ── קרדיט ─────────────────────────────────────────────
    if name == "/credit":
        if target and is_owner:
            screen, keys = credit_screen(target, f"👤 משתמש <code>{target}</code>")
        elif credits.may_choose(who):
            screen, keys = credit_screen(who)
        else:
            return False
        await localbot.say(chat, screen, buttons=keys)
        return True
    if name in ("/credits", "/addcredit", "/delcredit", "/allowcredit",
                "/denycredit", "/manager", "/unmanager"):
        if not is_owner:
            return False
        if name == "/credits":
            rows = []
            for key, body in credits.presets().items():
                flat = " | ".join(p.strip() for p in body.split("|") if p.strip())
                users = [u for u, k in credits._load()["choice"].items() if k == key]
                rows.append(f"<code>{key}</code> — {localbot.escape(flat)}"
                            + (f"\n   👤 {', '.join(users)}" if users else ""))
            nobody = [u for u, k in credits._load()["choice"].items() if k == credits.NONE]
            if nobody:
                rows.append(f"🚫 בלי קרדיט: {', '.join(nobody)}")
            pick = sorted(credits.choosers())
            rows.append("\n🔓 בוחרים לעצמם: "
                        + (", ".join(f"<code>{u}</code>" for u in pick) or "רק אתה"))
            await localbot.say(chat, "<b>✍️ קרדיטים</b>\n\n" + "\n".join(rows))
            return True
        if name == "/addcredit":
            body = text.split(None, 1)[1] if len(parts) > 1 else ""
            body = "|".join(p.strip() for p in body.replace("\n", "|").split("|")
                            if p.strip())
            if not body:
                await localbot.say(chat, "שימוש: <code>/addcredit שורה ראשונה|שורה שנייה</code>\n"
                                         "(או כל שורה בשורה נפרדת)")
                return True
            key = credits.add(body)
            await localbot.say(chat, f"✅ נוסף כ-<code>{key}</code>. לבחירה: /credit")
            return True
        if name == "/delcredit":
            key = parts[1] if len(parts) > 1 else ""
            ok = credits.remove(key)
            await localbot.say(chat, "🗑️ נמחק." if ok else
                               "לא נמצא. אפשר למחוק רק קרדיט שנוסף ב-/addcredit "
                               "(c1, c2…). הרשימה: /credits")
            return True
        if not target:
            await localbot.say(chat, f"שימוש: <code>{name} מזהה</code>")
            return True
        if name in ("/allowcredit", "/denycredit"):
            on = name == "/allowcredit"
            credits.allow(target, on)
            await localbot.say(chat, f"{'🔓' if on else '🔒'} <code>{target}</code> "
                               + ("יכול לבחור קרדיט לעצמו ב-/credit." if on else
                                  "כבר לא בוחר קרדיט — חזר לברירת המחדל."))
            if on:
                await _tell(target, "✍️ קיבלת אפשרות לבחור את הקרדיט שלך: /credit")
            await _install_for(target)
            return True
        on = name == "/manager"
        if target == owner:
            return True
        allowlist.set_manager(target, on)
        _alerted.pop(target, None)
        await localbot.say(chat, f"{'🛡️' if on else '👤'} <code>{target}</code> "
                           + ("מנהל משתמשים: מאשר, מסיר וקובע תפקידים." if on
                              else "כבר לא מנהל משתמשים."))
        if on:
            await _tell(target, MANAGER_MENU)
        await _install_for(target)
        return True

    # ── ניהול משתמשים: מנהל ראשי ומנהלי משתמשים ───────────
    if name not in ("/users", "/approve", "/downloader", "/dlonly", "/deny",
                    "/remove", "/role"):
        return False
    if not manager:
        return False
    if name == "/users":
        rows = [f"• <code>{owner}</code> — מנהל ראשי"]
        for uid, label in allowlist.listing():
            extra = []
            if credits.may_choose(uid):
                extra.append("✍️ בוחר קרדיט")
            rows.append(f"• <code>{uid}</code>{' — ' + label if label else ''}"
                        f" — {_role_name(uid)}"
                        + (" · " + " · ".join(extra) if extra else ""))
        rows += [f"• <code>{uid}</code> — מ-.env" for uid in config.ALLOW_IDS]
        await localbot.say(chat, "<b>מורשים:</b>\n" + "\n".join(rows))
        return True
    if not target:
        await localbot.say(chat, MANAGER_MENU)
        return True
    # מנהל משתמשים אינו נוגע במנהל הראשי, במנהלים אחרים או בעצמו
    if not is_owner and (target == owner or target in allowlist.managers()
                         or target == who):
        await localbot.say(chat, "⛔ רק המנהל הראשי יכול לשנות את המשתמש הזה.")
        return True
    if name in ("/deny", "/remove"):
        gone = allowlist.remove(target)
        credits.allow(target, False)
        await localbot.say(chat, f"🚫 <code>{target}</code> "
                                 + ("הוסר." if gone else "לא היה ברשימה."))
        await _install_for(target)
        return True
    if name == "/approve":
        new_role = allowlist.FULL
    elif name in ("/downloader", "/dlonly"):
        new_role = allowlist.DOWNLOAD
    else:
        wanted = parts[2].lower() if len(parts) > 2 else ""
        if wanted not in allowlist.ROLE_NAMES:
            await localbot.say(chat, "שימוש: <code>/role מזהה מלא|צריבה|הורדה+צריבה|הורדה</code>")
            return True
        new_role = allowlist.ROLE_NAMES[wanted]
    was = int(target) in {int(u) for u, _ in allowlist.listing()}
    allowlist.set_role(target, new_role)
    _alerted.pop(target, None)
    label = allowlist.ROLE_LABELS[new_role]
    await localbot.say(chat, f"✅ <code>{target}</code> — <b>{label}</b>"
                             + ("" if was else " · אושר עכשיו"))
    if new_role == allowlist.DOWNLOAD:
        await _tell(target, DOWNLOAD_ONLY_HELP)
    elif new_role in ROLE_HELP:
        await _tell(target, ROLE_HELP[new_role])
    return True


def _is_owner(message: dict) -> bool:
    """טורנט רק למנהל, כמו הורדה בלי קידוד."""
    owner = allowlist.owner()
    return bool(owner) and (message.get("from") or {}).get("id") == owner


DOWNLOAD_ONLY_HELP = (
    "🔒 יש לך גישה <b>להורדה מקישורים בלבד</b>.\n\n"
    "שלח קישור (דרייב או כל קישור אחר) והוא יירד ויעלה אליך כמו שהוא. "
    "רוצה פוסטר? שלח תמונה תוך כדי ההורדה.\n\n"
    "🖼️ אפשר גם לשלוח סרטון ואחריו תמונה — הוא יחזור אליך עם התמונה "
    "כתצוגה מקדימה, בלי צריבה.")


async def _download_only(message: dict, chat) -> None:
    """כל מה שמשתמש "הורדה בלבד" יכול לעשות: קישור, ותמונה לפוסטר.

    ובנוסף, כמו כולם: סרטון ואחריו תמונה — תמונת תצוגה בלי צריבה
    """
    if await _quick_cover(message, chat):
        return
    if on_wanting_cover and on_wanting_cover(chat):
        shot, _ = localbot.photo_of(message)
        if shot:
            if on_cover:
                _detach(on_cover(chat, shot), "תמונת תצוגה מקדימה")
            return
    if await _hold_photo(message, chat):
        return
    text = (message.get("text") or message.get("caption") or "").strip()
    link = fetch.find_url(text) if text and not text.startswith("/") else ""
    if link:
        await greet_link(chat, link)
        return
    video, size, name, kind = quickcover.video_of(message)
    if video:
        await quickcover.ask(chat, video, name, size, kind,
                             message.get("caption") or "")
        return
    await localbot.say(chat, DOWNLOAD_ONLY_HELP)


async def _hold_photo(message: dict, chat) -> bool:
    """[AUTO_COVER] תמונה כשאין עבודה שמחכה לה: נשמרת לסרטון הבא."""
    shot, _ = localbot.photo_of(message)
    if not shot or not on_loose_photo:
        return False
    _detach(on_loose_photo(chat, shot, bool(message.get("document"))),
            "תמונה לסרטון הבא")
    return True


async def _quick_cover(message: dict, chat) -> bool:
    """תמונה לסרטון שממתין לתמונת תצוגה. מחזיר האם טופלה."""
    if not quickcover.wanting(chat):
        return False
    shot, _ = localbot.photo_of(message)
    if not shot:
        return False
    _detach(quickcover.take(chat, shot, as_file=bool(message.get("document"))),
            "תמונת תצוגה בלי צריבה")
    return True


async def _incoming(message: dict) -> None:
    """הודעה שנכנסה לבוט.

    בוט ייעודי אינו צריך פקודות: סרטון שנשלח אליו מתחיל את התהליך,
    וכל השאר קורה בכפתורים. קובץ כתוביות נשלח כשהמשתמש בחר לצרוב
    קובץ משלו, ומטופל על ידי מי שמחזיק את העבודה הפתוחה.
    """
    chat = (message.get("chat") or {}).get("id")
    if not chat:
        return
    # לפני הכול: מספר טלפון או סיסמה של חשבון שהמנהל מחבר עכשיו
    from . import accounts
    if await accounts.take_text(message):
        return
    # [NAMING] השם שהמנהל כותב לקובץ
    if await naming.take_text(message):
        return
    if await _owner_command(message):
        return
    if await _people_command(message):
        return
    # קישור להודעה בטלגרם — רק למי שמורשה (TGLINK_USERS). לפני זיהוי
    # הקישורים הרגיל, שהיה מנסה להוריד את t.me כדף אינטרנט
    said = (message.get("text") or message.get("caption") or "").strip()
    if (said and tglink.allowed((message.get("from") or {}).get("id"))
            and tglink.parse(said)):
        _detach(tglink.handle(chat, said), "קישור טלגרם")
        return
    kind = ("סרטון / קובץ" if localbot.media_of(message)[0]
            else "קישור" if fetch.find_url(message.get("text") or "")
            else "הודעה")
    if not await _permitted(message, kind):
        return
    if allowlist.download_only(_who(message)[0]):
        await _download_only(message, chat)
        return
    # תמונה לתצוגה מקדימה קודמת לכל זיהוי אחר: היא מגיעה כ-photo,
    # ש-media_of מתעלם ממנו לגמרי, ואז ההודעה הייתה נופלת לענף
    # "שלח סרטון או קישור" כאילו לא הבנו אותה
    # פוסטר לשידור שתוזמן זה עתה
    if await _quick_cover(message, chat):
        return
    from . import record
    if record.wanting_cover(chat):
        shot, _ = localbot.photo_of(message)
        if shot and on_live_cover:
            _detach(on_live_cover(chat, shot), "פוסטר לשידור")
            return
    if on_wanting_cover and on_wanting_cover(chat):
        shot, _ = localbot.photo_of(message)
        if shot:
            if on_cover:
                _detach(on_cover(chat, shot), "תמונת תצוגה מקדימה")
            return
    if await _hold_photo(message, chat):
        return

    # קובץ שמע לעבודת החלפת שמע שממתינה — לפני כל זיהוי אחר, כי שמע
    # שנשלח כמסמך היה נבלע כ"סרטון"
    if on_wanting_audio and on_wanting_audio(chat):
        sound, sound_name = audio_of(message)
        if sound:
            if on_audio:
                _detach(on_audio(chat, sound, sound_name), "קובץ שמע")
            return

    file_id, size, name = localbot.media_of(message)
    if not file_id:
        text = (message.get("text") or "").strip()
        if not text:
            return
        magnet = torrent.find_magnet(text)
        if magnet and _is_owner(message):
            await greet_link(chat, magnet)
            return
        link = fetch.find_url(text)
        if link:
            await greet_link(chat, link)
            return
        await localbot.say(chat, "שלח סרטון או קישור ואתחיל. "
                                 "אין צורך בפקודות.")
        return
    # קובץ ‎.torrent מהמנהל: שומרים אותו ומתחילים כמו קישור
    if (name or "").lower().endswith(".torrent") and _is_owner(message):
        found, why = await localbot.locate(file_id)
        if found is None:
            await localbot.say(chat, "לא הצלחתי לקרוא את קובץ הטורנט.\n"
                               + localbot.code(why))
            return
        keep = config.WORK_DIR / "torrents" / f"{uuid.uuid4().hex[:8]}.torrent"
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(found, keep)
        await greet_link(chat, torrent.PREFIX + str(keep))
        return
    # עבודה שממתינה לכתוביות גוברת על כל זיהוי: אם המשתמש ביקש לצרוב
    # קובץ משלו ושלח מסמך, זה הקובץ — גם כשהשם חסר או מטעה
    expected = bool(on_waiting and on_waiting(chat) and message.get("document")
                    and not localbot.looks_like_video(message))
    # כתוביות אולפן שנשלחו בלי וידאו, כדי שהבוט יתאמן עליהן. רק
    # המנהל, וכמובן רק כשאין עבודה שממתינה דווקא לקובץ הזה: שם
    # הכתוביות הן לצריבה ולא ללימוד
    if (not expected and on_studio and allowlist.owner()
            and (message.get("from") or {}).get("id") == allowlist.owner()
            and (localbot.looks_like_bundle(message)
                 or localbot.looks_like_subtitle(message))):
        _detach(on_studio(chat, file_id, name), "כתוביות אולפן")
        return
    if expected or localbot.looks_like_subtitle(message):
        if on_subtitle:
            _detach(on_subtitle(chat, file_id, name), "קובץ כתוביות")
        else:
            await localbot.say(chat, "קיבלתי קובץ כתוביות אבל אין לי מה לעשות "
                                     "איתו. שלח קודם סרטון.")
        return
    await greet(chat, file_id, size, name, message.get("message_id") or 0)


async def _pump() -> None:
    """מושך עדכונים מהבוט ומטפל בלחיצות."""
    localbot.PUMP.set(True)
    offset = 0
    misses = 0
    while True:
        try:
            batch = await localbot.updates(offset)
        except asyncio.CancelledError:
            raise
        except Exception as exc:    # noqa: BLE001 — רשת נופלת, ממשיכים
            # רמת debug הסתירה את התקלה הגרועה מכולן: כששרת ה-Bot API
            # המקומי אינו עולה, כל משיכה נכשלת והבוט חירש לנצח — בלי
            # קריסה, בלי שגיאה בלוג, ובלי שום סימן חיצוני
            misses += 1
            if misses in (3, 20) or misses % 100 == 0:
                log.error("משיכת עדכונים נכשלה %d פעמים ברציפות (%s) — "
                          "האם שרת ה-Bot API המקומי רץ על %s?",
                          misses, exc, config.BOT_API_URL)
            else:
                log.debug("משיכת עדכונים נכשלה: %s", exc)
            await asyncio.sleep(5)
            continue
        if misses:
            log.info("משיכת העדכונים חזרה אחרי %d כשלונות", misses)
            misses = 0
        for update in batch:
            offset = max(offset, int(update.get("update_id", 0)) + 1)
            try:
                query = update.get("callback_query")
                if query:
                    await _press(query)
                    continue
                message = update.get("message")
                if message:
                    await _incoming(message)
            except Exception as exc:  # noqa: BLE001 — עדכון אחד לא מפיל
                log.exception("טיפול בעדכון נכשל: %s", exc)


async def _supervise() -> None:
    """מחזיק את לולאת העדכונים חיה.

    _pump יוצא רק על חריגה שאינה מהרשת, ואז הבוט חי אבל חירש לנצח —
    אין קריסה, אין restart של systemd, ואין שום סימן חיצוני. כאן כל
    יציאה נרשמת והלולאה קמה מחדש.
    """
    while True:
        try:
            await _pump()
        except asyncio.CancelledError:
            raise
        except Exception:           # noqa: BLE001 — חירשות גרועה מקריסה
            log.exception("לולאת העדכונים נפלה — מרימים מחדש")
        else:
            log.error("לולאת העדכונים יצאה בלי שגיאה — מרימים מחדש")
        await asyncio.sleep(5)


def start() -> None:
    """מפעיל את ההאזנה ללחיצות, אם יש בוט."""
    global _loop
    if _loop is not None:
        log.info("לולאת הכפתורים כבר רצה")
        return
    # שתיקה כאן הייתה בלתי ניתנת לאבחון: בלי טוקן או בלי כתובת שרת
    # הבוט פשוט לא הקשיב, ושום שורה בלוג לא אמרה למה
    if not localbot.available():
        log.error("ממשק הכפתורים כבוי: BOT_TOKEN=%s, BOT_API_URL=%s",
                  "יש" if config.BOT_TOKEN else "חסר",
                  config.BOT_API_URL or "חסר")
        return
    _loop = asyncio.create_task(_supervise())
    asyncio.create_task(install_commands())
    log.info("מאזין ללחיצות כפתורים בבוט · %s", config.BOT_API_URL)


def stop() -> None:
    global _loop
    if _loop is not None:
        _loop.cancel()
        _loop = None
