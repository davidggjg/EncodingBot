"""מריץ עבודה שהתחילה בבוט, מקצה לקצה.

מסלול נפרד מזה של חשבון המשתמש, בכוונה: הצינור הישן בנוי סביב אירועי
Telethon, והבוט עובד מול שרת HTTP מקומי. במקום לכופף אחד לשני, לכל
אחד נהג משלו — וכך תקלה בחדש אינה נוגעת בישן.

את הסרטון מביאים במסלול המקבילי שלנו ולא דרך getFile: שרת ה-Bot API
מוריד בחיבור סדרתי אחד, ועל מכונה שמושכת 80MB/s מהאינטרנט הוא נתן
1.2MB/s. getFile נשאר כגיבוי.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
import uuid
import weakref
import zipfile
from pathlib import Path

from . import (accounts, allowlist, botapi, botmenu, config, credits, earlyup, fastio, fetch, fileid,
               fullsize, learn, localbot, media, memory, naming, pipeline, swarm,
               unsent)
from . import progress as prog
from . import srt as srt_tools

log = logging.getLogger(__name__)

# עבודות שממתינות לקובץ כתוביות מהמשתמש, לפי צ'אט. הערך None פירושו
# שהעבודה כבר מצפה לקובץ אבל הסרטון עדיין יורד
_waiting: dict[int, Path | None] = {}
# קובץ כתוביות שהגיע לפני שההורדה הסתיימה. זה המצב הרגיל ולא חריג:
# ההודעה "שלח עכשיו את קובץ הכתוביות" מופיעה מיד עם הלחיצה, וההורדה
# נמשכת דקות — המשתמש שולח תוך כדי, ובלי המתנה הקובץ שלו נזרק בשקט
_given: dict[int, Path] = {}
# צ'אטים שבחרו "תרגם לעברית" ולא "צרוב כמו שהוא". שני המסלולים
# ממתינים לקובץ מהמשתמש באותה צורה, ונפרדים רק אחרי שהוא הגיע
_translating: set[int] = set()
# רצועת השמע שנבחרה, לכל צ'אט. קובץ הכתוביות מגיע בהודעה נפרדת
# אחרי הבחירה, ולכן היא חייבת לשרוד עד אז
_track: dict[int, int] = {}


def _brings_own(choice) -> bool:
    """האם המשתמש ישלח קובץ כתוביות משלו — בשני המסלולים."""
    return getattr(choice, "source", "") in ("own", "translate")


class Screen:
    """הודעה אחת שמתעדכנת, עם ויסות כדי לא להציף את טלגרם."""

    def __init__(self, chat_id, message_id: int, buttons: str = "",
                 work: Path | None = None):
        self.chat_id = chat_id
        self.message_id = message_id
        # [ONE_MESSAGE] תיקיית העבודה, כדי שכל עדכון יישא את שם הקובץ:
        # כשרצות כמה עבודות במקביל אחרת אי אפשר לדעת איזו הודעה של מי
        self.work = work
        self.tag = ""
        self.last = 0.0
        self.shown = ""
        # הכפתורים נשלחים מחדש בכל עריכה, ולא פעם אחת. ‏localbot.edit
        # שולח reply_markup ריק כשלא מעבירים לו כפתורים, ולכן כפתור
        # על הודעת ההתקדמות נמחק בעדכון הבא — שניות אחרי שהופיע. זה
        # מה שנראה כמו "הכפתור פג תוקף"
        self.buttons = buttons

    async def show(self, text: str, *, force: bool = False) -> None:
        text = _banner(self.chat_id) + _head(self.work, self.tag) + text
        now = time.monotonic()
        if not force and (now - self.last < config.BOT_EDIT_EVERY
                          or text == self.shown):
            return
        self.last, self.shown = now, text
        try:
            await localbot.edit(self.chat_id, self.message_id, text,
                                buttons=self.buttons, quiet=not force)
        except Exception as exc:  # noqa: BLE001 — דיווח לא מפיל עבודה
            log.debug("עדכון מסך נכשל: %s", exc)


# העבודה שרצה בכל צ'אט, כדי שכפתור עצור יוכל לבטל אותה. העבודה
# רצה מנותקת (botmenu._detach), ולכן יש מה לבטל
_jobs: dict[int, set] = {}
# כל העבודות של הצ'אט, ולא רק האחרונה. כשהיה כאן מקום אחד, עבודה חדשה
# שנשלחה בזמן שצריבה רצה דרסה אותה ברישום: "עצור" ביטל רק את החדשה,
# והצריבה הישנה המשיכה בלי שום דרך לעצור אותה. נמדד אצל המשתמש:
# "עשיתי ביטול על צריבה וזה ממשיך לצרוב"


def _live(chat: int) -> set:
    tasks = {t for t in _jobs.get(chat, set()) if not t.done()}
    if tasks:
        _jobs[chat] = tasks
    else:
        _jobs.pop(chat, None)
    return tasks


def busy() -> bool:
    return any(_live(chat) for chat in list(_jobs))


def _publish() -> None:
    """כותב לדיסק אילו עבודות רצות עכשיו, בשביל update.sh.

    בלי זה update.sh ניחש לפי "יש ffmpeg כלשהו", ו-ffmpeg יתום מעבודה
    שנעצרה מזמן גרם לו לסרב להפעיל מחדש — "עבודה רצה כרגע" כשלא רצה
    שום עבודה. הבוט הוא היחיד שיודע באמת
    """
    live = {str(chat): int(time.time())
            for chat in list(_jobs) if _live(chat)}
    try:
        config.WORK_DIR.mkdir(parents=True, exist_ok=True)
        (config.WORK_DIR / "active.json").write_text(
            json.dumps(live), encoding="utf-8")
    except OSError as exc:
        log.debug("רישום העבודות הפעילות נכשל: %s", exc)


# [STOP_ONE] משימה → העבודה שהיא שייכת לה (שם תיקיית העבודה). עבודה אחת
# עוברת בין כמה משימות (הורדה, תרגום, תור, צריבה), וכולן נושאות אותו שם
_task_job: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
# מי העבודה שמחכה עכשיו לקלט מהמשתמש (כתוביות/תמונה/שמע) בכל צ'אט
_input_owner: dict[int, str] = {}


# משימות שהמשתמש עצר בעצמו. ביטול אחר (הבוט יורד) לא מוחק סרט מוכן
_user_stopped: weakref.WeakSet = weakref.WeakSet()


def _job_id(work) -> str:
    return Path(work).name if work else ""


def claim(chat_id, work=None) -> None:
    """רושם את העבודה הנוכחית כאחת מעבודות הצ'אט."""
    task = asyncio.current_task()
    if task is not None:
        _jobs.setdefault(int(chat_id), set()).add(task)
        if work is not None:
            _task_job[task] = _job_id(work)
        _publish()


def release(chat_id) -> None:
    """משחרר רק את העבודה הנוכחית — לא את האחרות שרצות באותו צ'אט."""
    task = asyncio.current_task()
    tasks = _jobs.get(int(chat_id))
    if tasks is not None:
        tasks.discard(task)
        if not tasks:
            _jobs.pop(int(chat_id), None)
    _publish()


async def stop(chat_id, job: str = "") -> None:
    """מבטל עבודה. עם job — רק אותה; בלי — את כל העבודות בצ'אט.

    [STOP_ONE] קודם לכל הודעת התקדמות היה כפתור עצור, וכל אחד מהם עצר
    את כל העבודות בצ'אט: לחיצה על "עצור" בפרק אחד ביטלה גם את הצריבה
    של הפרק השני ואת ההורדה של השלישי"""
    if job:
        await _stop_one(int(chat_id), job)
        return
    tasks = _live(int(chat_id))
    _jobs.pop(int(chat_id), None)
    _publish()
    _forget_inputs(int(chat_id))
    if not tasks:
        await localbot.say(chat_id, "אין עבודה פעילה לעצור.")
        return
    log.warning("המשתמש עצר %d עבודות בצ'אט %s", len(tasks), chat_id)
    for task in tasks:
        _user_stopped.add(task)
        task.cancel()
    await localbot.say(chat_id, "🛑 העבודה נעצרה." if len(tasks) == 1
                       else f"🛑 נעצרו {len(tasks)} עבודות.")


async def _stop_one(chat: int, job: str) -> None:
    # שם עבודה הוא תמיד 10 תווי hex (uuid). כל דבר אחר — לא נוגעים בדיסק
    if not re.fullmatch(r"[0-9a-f]{10}", job or ""):
        log.warning("כפתור עצור עם מזהה לא תקין: %r", (job or "")[:40])
        return
    work = config.WORK_DIR / job
    screen = _screens.get(str(work))
    tasks = {t for t in _live(chat) if _task_job.get(t) == job}
    owned = _input_owner.get(chat) == str(work)
    if not tasks and screen is None and not owned:
        await localbot.say(chat, "העבודה הזאת כבר הסתיימה.")
        return
    log.warning("המשתמש עצר עבודה אחת (%s) בצ'אט %s — %d משימות",
                job, chat, len(tasks))
    if screen is not None:
        screen.buttons = ""
        await screen.show("🛑 <b>נעצר</b> — רק העבודה הזאת. השאר ממשיכות.",
                          force=True)
    for task in tasks:
        _jobs.get(chat, set()).discard(task)
        _user_stopped.add(task)
        task.cancel()
    _publish()
    if owned:
        _forget_inputs(chat)
    if tasks:
        # כל שלב מנקה אחרי עצמו כשהוא מבוטל, אבל לא כולם (תרגום, למשל).
        # מחכים שיסיימו ומוודאים שלא נשאר כלום מהעבודה הזאת
        await asyncio.wait(tasks, timeout=30)
    # עבודה שלא רצה כרגע (מחכה לכתוביות או לבחירה בתפריט) אין לה משימה
    # לבטל, ולכן גם היא מנוקה כאן
    _forget_job(work)
    if work.is_dir() and work.parent == config.WORK_DIR:
        pipeline.cleanup(work)


def _banner(chat_id) -> str:
    """שורה אחת בראש כל הודעה: מה נדרש ממך עכשיו.

    זו הייתה התלונה המדויקת — "לא ברור מה לשלוח ומתי". הבוט ידע בכל
    רגע מה הוא מחכה לו, אבל זה היה מפוזר בין הודעות שונות שנדחפו זו
    את זו. כאן זה חוזר בראש כל עדכון מסך, כך שהתשובה תמיד מול העיניים
    ואין צורך לגלול אחורה כדי למצוא אותה.

    כשלא נדרש כלום אין באנר בכלל: שורה שאומרת "לא צריך כלום" בכל
    עדכון היא רעש
    """
    chat = int(chat_id)
    if chat in _cover_wait:
        line = "👉 <b>עכשיו: שלח לי את התמונה לתצוגה המקדימה</b>"
        if chat in _waiting:
            line += "\n📄 אחר כך אבקש את קובץ הכתוביות"
        return line + "\n\n"
    if chat in _waiting:
        if _waiting[chat] is not None:
            return "👉 <b>עכשיו: שלח לי את קובץ הכתוביות</b>\n\n"
        return "⏳ אבקש את קובץ הכתוביות ברגע שההורדה תסתיים\n\n"
    return ""


def _head(work, tag: str = "") -> str:
    """[ONE_MESSAGE] שורת השם בראש הודעת העבודה: איזה סרט/פרק זה."""
    name = _names.get(str(work), "") if work is not None else ""
    if not name:
        return f"{tag}\n" if tag else ""
    line = f"📁 <b>{localbot.escape(name[:80])}</b>"
    return f"{line} · {tag}\n" if tag else line + "\n"


# [ONE_MESSAGE] הודעת המצב של כל עבודה, לפי תיקיית העבודה. קודם כל שלב
# שלח הודעה חדשה ("קורא", "בתור", "נתיב מהיר", "צורב", "מתרגם") והקודמת
# נשארה קפואה באמצע הצ'אט — עם כמה עבודות במקביל זה נראה "מבולגן רצח".
# עכשיו לכל עבודה יש הודעה אחת חיה: שלב חדש מעביר אותה לתחתית הצ'אט
# (שולח חדשה ומוחק את הקודמת), ושאר העדכונים עורכים אותה במקום
_screens: dict[str, "Screen"] = {}
MOVE_AFTER = 60.0


async def _job_screen(chat_id, work: Path, text: str, *,
                      buttons: str = "", tag: str | None = None) -> "Screen":
    key = str(work)
    screen = _screens.get(key)
    if screen is None:
        screen = Screen(chat_id, 0, buttons=buttons, work=work)
        _screens[key] = screen
    screen.buttons = buttons
    if tag is not None:
        screen.tag = tag
    fresh = time.monotonic() - getattr(screen, "born", 0.0) < MOVE_AFTER
    if screen.message_id and fresh:
        # ההודעה עוד בתחתית — עורכים במקום, בלי לשלוח עוד אחת
        await screen.show(text, force=True)
        return screen
    old = screen.message_id
    body = _banner(chat_id) + _head(work, screen.tag) + text
    note = await localbot.say(chat_id, body, buttons=buttons)
    screen.message_id = note.get("message_id", 0)
    screen.shown, screen.last = body, time.monotonic()
    screen.born = time.monotonic()
    if old and old != screen.message_id:
        try:
            await localbot.call("deleteMessage", read=30.0,
                                chat_id=str(chat_id), message_id=str(old))
        except Exception as exc:  # noqa: BLE001 — הודעה ישנה היא לא תקלה
            log.debug("מחיקת הודעת המצב הקודמת נכשלה: %s", exc)
    return screen


def _forget_job(work: Path) -> None:
    naming.forget(work)
    fullsize.forget(work)
    for table in (_names, _credit_at, _screens):
        table.pop(str(work), None)


def _folder_size(folder: str) -> int:
    """כמה נתונים יש כבר בתיקיית השרת — סימן שההורדה מתקדמת."""
    if not folder:
        return 0
    root = Path(folder)
    if not root.exists():
        return 0
    try:
        return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
    except OSError:
        return 0


def _as_document(found: "fileid.Located", size: int, name: str):
    """עוטף את המיקום המפוענח בצורה שהצינור המקבילי כבר יודע לקרוא."""
    from telethon.tl import types

    return types.Document(
        id=found.id, access_hash=found.access_hash,
        file_reference=found.file_reference,
        date=None, mime_type="video/mp4", size=size,
        dc_id=found.dc_id, attributes=[types.DocumentAttributeFilename(name)])


class _Carrier:
    """הודעה מדומה — fastio קורא ממנה רק media וגודל."""

    def __init__(self, document):
        self.media = document
        self.document = document
        self.file = type("F", (), {"size": document.size})()


def chat_id_of(screen: "Screen"):
    """הצ'אט שאליו שייך המסך. _fast מקבל מסך ולא מזהה צ'אט."""
    return screen.chat_id


# עד מתי להימנע ממסלול החשבון. FLOOD_PREMIUM_WAIT הוא תקרת מהירות
# שטלגרם מצמידה לחשבון ללא Premium אחרי עשרות ג'יגה־בייט מצטברים,
# והיא אינה חולפת תוך שניות. בלי הזיכרון הזה כל קובץ הבא שורף עוד
# רבע שעה על אותו מסלול ונכשל באותו אופן בדיוק
_premium_flood_until = 0.0


def _account_rested() -> float:
    """כמה שניות נותרו להימנעות ממסלול החשבון, או 0."""
    return max(0.0, _premium_flood_until - time.monotonic())


def _note_premium_flood() -> None:
    global _premium_flood_until
    _premium_flood_until = time.monotonic() + config.PREMIUM_FLOOD_REST
    log.warning("טלגרם הצמידה תקרת מהירות לחשבון (FLOOD_PREMIUM_WAIT) — "
                "מדלגים על מסלול החשבון ל-%.0f דקות",
                config.PREMIUM_FLOOD_REST / 60)


async def _swarm(there: int, size: int, target: Path, screen: "Screen",
                 began: float, least: int = 2) -> bool:
    """[ACCOUNTS] מוריד מכל החשבונות יחד. False = להמשיך במסלול הרגיל.

    בכשל הקובץ ויומן החלקים נשארים על הדיסק, והמסלול של חשבון יחיד
    ממשיך מהם במקום להתחיל מאפס
    """
    if size < config.TG_SWARM_FROM or not accounts.ready():
        return False
    try:
        sources = await accounts.storage_views(there)
        if len(sources) < least:
            log.info("רק %d חשבונות רואים את הקובץ — הורדה רגילה", len(sources))
            return False

        async def on_progress(done: int, total: int, note: str) -> None:
            rate = done / max(0.1, time.monotonic() - began) / 1048576
            await screen.show(
                f"📥 מוריד · {done * 100 // max(1, total)}% · "
                f"{done / 1048576:.0f}/{total / 1048576:.0f}MB · "
                f"{rate:.1f}MB/s · {note}")

        await swarm.download(sources, target, size, on_progress)
        return True
    except Exception as exc:  # noqa: BLE001 — המסלול הרגיל ממשיך מכאן
        log.warning("ההורדה מכמה חשבונות נכשלה (%s: %s) — חשבון יחיד",
                    type(exc).__name__, exc)
        return False


async def _via_storage(chat_id, source_message: int, size: int,
                       target: Path, screen: "Screen") -> bool:
    """מוריד בחשבון משתמש, דרך ערוץ האחסון. מחזיר False כדי ליפול הלאה.

    זה המסלול המהיר האמיתי, והוא קיים כי לטוקן של בוט יש תקרה משלו
    ב-MTProto שאי אפשר לכוונן מסביבה. חשבון משתמש אינו כפוף לה — וזה
    ההסבר לכל הבוטים שמורידים "כמו טיל": הם אינם בוטים אלא חשבונות.

    הקושי הוא שחשבון אינו רואה את הצ'אט הפרטי שבין האדם לבוט, ולכן
    אינו יכול להוריד משם. ערוץ האחסון פותר בדיוק את זה: הבוט מעביר
    אליו את ההודעה — העברה מיידית, הקובץ כבר אצל טלגרם — והחשבון,
    שהוא חבר בערוץ, מוריד משם בהרשאות שלו ובמקבול מלא.

    אותו ערוץ שימש עד כה רק בכיוון ההעלאה. כאן הוא עובד גם בכיוון
    ההורדה, וזאת החוליה שהייתה חסרה
    """
    # לא Premium בהכרח: ברוב ההתקנות מחובר רק החשבון הרגיל, ודרישת
    # Premium הייתה מבטלת את כל המסלול בשקט ונופלת חזרה לבוט. להורדה
    # אין ממילא מגבלת גודל כמו להעלאה — כל חשבון שרואה את ההודעה
    # יכול להוריד אותה
    rest = _account_rested()
    # התקרה היא של חשבון אחד. כשיש עוד חשבונות הם ממשיכים בלעדיו
    if rest and not accounts.ready():
        log.info("מסלול החשבון בהמתנה עוד %.0f דקות (תקרת מהירות) — "
                 "ישר למסלול הבוט", rest / 60)
        return False

    user = botapi.downloader(size, botapi.premium())[0] \
        if size else None
    user = user or botapi.lite() or botapi.premium()
    if user is None or not config.STORAGE_CHAT or not source_message or not size:
        log.info("מסלול החשבון לא זמין (חשבון=%s, ערוץ=%s) — מסלול הבוט",
                 "יש" if user else "אין", config.STORAGE_CHAT or "לא הוגדר")
        return False
    try:
        where = await botapi.storage(user)
        if where is None and await accounts.admit(user):
            where = await botapi.storage(user)
    except Exception as exc:  # noqa: BLE001 — ערוץ לא נפתר, נופלים הלאה
        log.info("ערוץ האחסון לא נפתר (%s) — מסלול הבוט", exc)
        where = None
    # הראשי מחוץ לערוץ אינו עוצר את החשבונות הנוספים שכן נמצאים בו
    if where is None and not accounts.ready():
        return False

    began = time.monotonic()
    await screen.show("📤 מעביר לערוץ האחסון…", force=True)
    try:
        moved_msg = await localbot.forward(config.STORAGE_CHAT, chat_id,
                                           source_message)
        there = int(moved_msg.get("message_id") or 0)
        if not there:
            raise RuntimeError("ההעברה לא החזירה מזהה הודעה")
        message = (await user.get_messages(where, ids=there)
                   if where is not None else None)
        if where is not None and (message is None or message.media is None):
            raise RuntimeError("ההודעה המועברת לא נמצאה בערוץ")
    except Exception as exc:  # noqa: BLE001 — כל כשל כאן הוא נפילה הלאה
        log.warning("ההעברה לאחסון נכשלה (%s: %s) — מסלול הבוט",
                    type(exc).__name__, exc)
        return False

    if await _swarm(there, size, target, screen, began,
                    2 if where is not None else 1):
        return True
    if where is None:
        target.unlink(missing_ok=True)
        return False

    workers = fastio._connections(size, max(1, config.TG_CONNECTIONS))
    me = await user.get_me()
    log.info("הורדה בחשבון %s דרך האחסון: %d חיבורים",
             getattr(me, "username", None) or me.first_name, workers)
    moved = {"at": 0}

    async def on_progress(done: int, total: int, note: str) -> None:
        moved["at"] = done
        elapsed = max(0.1, time.monotonic() - began)
        await screen.show(
            f"📥 מוריד (חשבון) ·{workers}× · "
            f"{done * 100 // max(1, total)}% · "
            f"{done / elapsed / 1048576:.1f}MB/s"
            f"{' · ' + note if note else ''}")

    try:
        await fastio._parallel_download(user, message, target, size,
                                        workers, on_progress)
    except Exception as exc:  # noqa: BLE001 — נופלים למסלול הבוט
        if "PREMIUM" in str(exc).upper():
            _note_premium_flood()
        log.warning("ההורדה בחשבון נכשלה (%s: %s) — מסלול הבוט",
                    type(exc).__name__, exc)
        await localbot.say(chat_id_of(screen),
                           f"⚠️ המסלול של החשבון נפל, מנסה את הבוט.\n"
                           + localbot.code(f"{type(exc).__name__}: {exc}"))
        target.unlink(missing_ok=True)
        return False
    if target.stat().st_size < size:
        target.unlink(missing_ok=True)
        return False
    log.info("ירד בחשבון משתמש: %.0fMB ב-%.0f שניות (%.1fMB/s)",
             size / 1048576, time.monotonic() - began,
             size / 1048576 / max(0.1, time.monotonic() - began))
    return True


async def _fast(file_id: str, size: int, name: str, target: Path,
                screen: "Screen") -> bool:
    """מנסה להוריד במסלול המקבילי. מחזיר False כדי ליפול לגיבוי."""
    # הבוט ולא חשבון משתמש. file_id קשור לבוט שקיבל אותו ואינו ניתן
    # להעברה — חשבון אחר שמנסה להשתמש בו מקבל אפס בייטים, וזה בדיוק
    # מה שנמדד. ההנחה שבוט אינו יכול auth.exportAuthorization הייתה
    # שגויה: התיעוד הרשמי מתיר אותה גם לבוטים, והתקיעה שנראתה אז
    # נגרמה מלולאת העדכונים החסומה. כך בנויים בוטי ההזרמה המהירים
    client, which = botapi.bot(), "בוט"
    if client is None or not size:
        return False
    try:
        found = fileid.decode(file_id)
    except ValueError as exc:
        # הודעה נפרדת ולא עריכה: הגיבוי מתחיל מיד ודורס את המסך,
        # ואז הסיבה נעלמת לפני שמספיקים לקרוא אותה
        log.info("file_id לא נפענח (%s) — מסלול השרת", exc)
        await localbot.say(chat_id_of(screen),
                           f"ℹ️ המסלול המהיר לא זמין לקובץ הזה: {exc}")
        return False

    began = time.monotonic()
    workers = fastio._connections(size, max(1, config.TG_CONNECTIONS))
    # הערכים שבאמת בתוקף, לא אלה שבקוד: .env גובר על ברירות המחדל,
    # ודריסה ישנה של TG_CONNECTIONS הסתירה שעות של כוונון
    log.info("הורדה מקבילית: %d חיבורים (תקרה %d), %d בקשות לחיבור, "
             "תקרת באוויר %d",
             workers, config.TG_CONNECTIONS, config.TG_PIPELINE,
             config.TG_INFLIGHT_MAX)
    moved = {"at": 0}

    async def on_progress(done: int, total: int, note: str) -> None:
        moved["at"] = done
        elapsed = max(0.1, time.monotonic() - began)
        rate = done / elapsed / 1048576
        await screen.show(
            f"📥 מוריד ·{workers}× · {done * 100 // max(1, total)}% · "
            f"{rate:.1f}MB/s{' · ' + note if note else ''}")

    # דופק: פתיחת שישה־עשר חיבורים נפרדת לוקחת שניות, ועד הבייט
    # הראשון on_progress לא נקרא אף פעם. בלי זה המסך נשאר על ההודעה
    # הראשונה והכל נראה תקוע — וזה בדיוק מה שדווח
    async def beat() -> None:
        while True:
            await asyncio.sleep(config.BOT_EDIT_EVERY)
            if moved["at"]:
                continue
            waited = int(time.monotonic() - began)
            if waited > config.FAST_START_TIMEOUT:
                # אף בייט לא הגיע. עדיף ליפול לגיבוי מאשר להישאר תקוע
                raise TimeoutError(
                    f"לא התחיל להוריד תוך {config.FAST_START_TIMEOUT:.0f} שניות")
            # כמה מתוך כמה, גם כאן. שעון לבדו אינו אומר אם משהו
            # קורה או שהמסלול מת — וארבע דקות של מספר שמתקדם בלי
            # שום נתון אחר הן בדיוק מה שנראה תקוע
            await screen.show(
                f"🔌 פותח {workers} חיבורים ({which}) · "
                f"0 מתוך {size / 1048576:.0f}MB · 0% · "
                f"{waited // 60}:{waited % 60:02d} "
                f"מתוך {config.FAST_START_TIMEOUT / 60:.0f} דק'")

    # קוראים ל-_parallel_download ישירות ולא ל-download: האחרון בולע כשל
    # מקבילי ועובר בשקט למסלול סדרתי, וזה בדיוק מה שהסתיר קצב של
    # 1.2MB/s שנראה כאילו המקבול עובד. כאן כשל הוא כשל, והוא נאמר
    carrier = _Carrier(_as_document(found, size, name))
    pulse = asyncio.create_task(beat())
    puller = asyncio.ensure_future(fastio._parallel_download(
        client, carrier, target, size, workers, on_progress))
    try:
        done, _ = await asyncio.wait([puller, pulse],
                                     return_when=asyncio.FIRST_COMPLETED)
        if pulse in done:          # הדופק נפל על פסק זמן — אין התחלה
            puller.cancel()
            raise pulse.exception() or TimeoutError("ההורדה לא התחילה")
        await puller
    except Exception as exc:  # noqa: BLE001 — נופלים לגיבוי, לא מפילים
        log.warning("המסלול המקבילי נכשל (%s: %s) — מסלול השרת",
                    type(exc).__name__, exc)
        # הודעה נפרדת ולא עריכה. דופק הגיבוי מתחיל תוך שניות ומוחק
        # כל עריכה, ולכן הסיבה מעולם לא הגיעה לעיניים
        await localbot.say(chat_id_of(screen),
                           f"⚠️ המסלול המהיר נפל, עובר לגיבוי האיטי.\n"
                           + localbot.code(f"{type(exc).__name__}: {exc}"))
        target.unlink(missing_ok=True)
        return False
    finally:
        pulse.cancel()
        puller.cancel()
    if target.stat().st_size < size:
        target.unlink(missing_ok=True)
        return False
    log.info("ירד במסלול המקבילי: %.0fMB ב-%.0f שניות",
             size / 1048576, time.monotonic() - began)
    return True


async def _send_extras(chat_id, work: Path) -> None:
    """הקבצים שבאו עם טורנט — כתוביות, תמונות, nfo — נשלחים למשתמש.

    הסרטון עצמו אינו נשלח: הוא ממשיך לתרגום ולצריבה. המשתמש רואה מה
    הגיע ומחליט אם לצרוב את הכתוביות שבטורנט או קובץ משלו
    """
    from . import torrent
    folder = work / torrent.EXTRAS_DIR
    files = sorted(p for p in folder.glob("*") if p.is_file()) if folder.is_dir() else []
    if not files:
        return
    await localbot.say(chat_id, f"📦 בטורנט היו עוד {len(files)} קבצים — "
                                "שולח אותם. כדי לצרוב אחד מהם בחר "
                                "״קובץ קיים״ ושלח אותו בחזרה.")
    for item in files:
        try:
            await localbot.call("sendDocument", chat_id=str(chat_id),
                                document=localbot._to_container(item))
        except Exception as exc:  # noqa: BLE001 — קובץ נלווה אינו תנאי
            log.warning("שליחת %s נכשלה: %s", item.name, exc)
        finally:
            localbot.clear_outbox(item)


async def _from_link(choice, work: Path, screen: "Screen") -> Path | None:
    """מוריד מקישור, עם הרזולוציה שנבחרה בכפתורים."""
    began = time.monotonic()

    async def on_progress(done: float, total: float, eta: float = 0.0,
                          note: str = "") -> None:
        elapsed = max(0.1, time.monotonic() - began)
        parts = [f"{done / 1048576:.0f}MB"]
        if total:
            parts[0] = (f"{done / 1048576:.0f}/{total / 1048576:.0f}MB · "
                        f"{done * 100 / total:.0f}%")
        parts.append(f"{done / 1048576 / elapsed:.1f}MB/s")
        if eta > 0:
            parts.append(f"נותרו {int(eta) // 60}:{int(eta) % 60:02d}")
        if note:
            parts.append(note)
        await screen.show("🔗 מוריד · " + " · ".join(parts))

    want = fetch.format_for(choice.quality, getattr(choice, "audio", ""))
    if choice.source == "dub":
        # החלפת שמע מוסיפה קרדיט בלי צריבה רק ב-H.264 או HEVC. יוטיוב
        # נותן ברירת מחדל VP9/AV1, ושם הקרדיט היה נופל — לכן מבקשים
        # H.264 קודם, ונופלים לכל השאר רק אם אין
        want = fetch.prefer_avc(want)
    log.info("הורדה מקישור באיכות %s (%s)", choice.quality or "ברירת מחדל", want)
    await screen.show(f"🔗 מוריד מהקישור · {choice.quality or 'איכות ברירת מחדל'}",
                      force=True)
    try:
        got = await fetch.download(choice.url, work, on_progress, fmt=want)
        await _send_extras(choice.chat_id, work)
        return got
    except fetch.FetchError as exc:
        # ההסבר של fetch כבר מנוסח למשתמש ומפרט מה לעשות
        await localbot.say(choice.chat_id, f"❌ {exc}")
        return None


async def _fetch(chat_id, file_id: str, name: str, work: Path,
                 screen: "Screen", size: int = 0,
                 source_message: int = 0) -> Path | None:
    """מביא את הסרטון לתיקיית העבודה.

    שלושה מסלולים בסדר יורד של מהירות: חשבון משתמש דרך ערוץ האחסון,
    הבוט במקבול, ולבסוף getFile של השרת המקומי בחיבור אחד
    """
    target = work / f"source{Path(name).suffix or '.mp4'}"

    # סדר הניסיונות. החשבון היה ראשון כשחשבנו שהוא מהיר יותר, אבל
    # התיעוד של טלגרם אומר ש-FLOOD_PREMIUM_WAIT מתקבל "רק כאשר
    # המשתמש העלה עשרות ג'יגה־בייט או יותר": ההעלאות מהטלפון ממלאות
    # את תקציב החשבון, והשרת שמוריד באותו חשבון משלם את המחיר. טוקן
    # הבוט הוא ישות נפרדת ואינו כפוף לעונש הזה
    async def by_account() -> bool:
        return await _via_storage(chat_id, source_message, size, target,
                                  screen)

    async def by_bot() -> bool:
        return await _fast(file_id, size, name, target, screen)

    order = ((by_bot, by_account) if config.DOWNLOAD_FIRST == "bot"
             else (by_account, by_bot))
    for attempt in order:
        if await attempt():
            return target
    # getFile במצב --local מוריד את הקובץ מטלגרם לפני שהוא מחזיר נתיב.
    # זו הורדה אמיתית שלוקחת זמן, ובלי דופק המסך נראה תקוע — בדיוק
    # אותה תקלה שתוקנה כבר בשאר הצינור
    async def beat() -> None:
        began = time.monotonic()
        # מדידת גידול ולא גודל מוחלט: התיקייה מחזיקה גם הורדות קודמות,
        # ולכן המונה הראה 1555MB לקובץ של 949MB. ההפרש הוא מה שירד עכשיו
        before = _folder_size(config.BOT_API_DATA)
        while True:
            await asyncio.sleep(config.BOT_EDIT_EVERY)
            waited = int(time.monotonic() - began)
            grown = max(0, _folder_size(config.BOT_API_DATA) - before)
            extra = f" · {grown / 1048576:.0f}MB" if grown else ""
            await screen.show(f"📥 השרת מוריד את הסרטון · "
                              f"{waited // 60}:{waited % 60:02d}{extra}")

    pulse = asyncio.create_task(beat())
    try:
        found, why = await localbot.locate(file_id)
    finally:
        pulse.cancel()
    if found is None:
        # הסיבה נשלחת למשתמש ולא רק ללוג: בלעדיה כל כשל נראה זהה,
        # וההודעה הכללית הקודמת שלחה לחפש בכיוון הלא נכון
        log.warning("קריאת הסרטון נכשלה: %s", why)
        await localbot.say(chat_id, "לא הצלחתי לקרוא את הסרטון.\n" + localbot.code(why))
        return None
    # העתקה ולא הזזה: הקובץ שייך לשרת, והוא עשוי להידרש לו שוב
    await asyncio.get_running_loop().run_in_executor(
        None, shutil.copy2, found, target)
    log.info("הסרטון נקרא מהדיסק (%.0fMB) — בלי הורדה מטלגרם",
             target.stat().st_size / 1048576)
    return target


async def run(choice) -> None:
    """מריץ עבודה שהתחילה בלחיצה על כפתור."""
    chat_id = choice.chat_id
    credits.use(chat_id)
    missing = _pending_input(int(chat_id))
    if missing:
        await localbot.say(
            chat_id, f"✋ הסרט הקודם עוד מחכה ל<b>{missing}</b> שלו.\n"
                     f"שלח קודם את {missing}, ואחר כך שלח שוב את הסרט הזה.")
        return
    if len(_live(int(chat_id))) >= config.BOT_QUEUE_MAX:
        await localbot.say(
            chat_id, f"✋ יש כבר {config.BOT_QUEUE_MAX} עבודות בתור. "
                     "שלח את הסרט הזה כשאחת מהן תסתיים.")
        return
    work = config.WORK_DIR / uuid.uuid4().hex[:10]
    work.mkdir(parents=True, exist_ok=True)
    # [CREDIT_PIN] הקרדיט של הסרט הזה נקבע עכשיו, כשהוא נשלח
    _credit_at[str(work)] = credits.text_for_burn(chat_id)
    credits.pin(_credit_at[str(work)])
    note = await localbot.say(chat_id, "📥 קורא את הסרטון…")
    screen = Screen(chat_id, note.get("message_id", 0),
                    buttons=botmenu.stop_keys(chat_id, _job_id(work)), work=work)
    screen.born = time.monotonic()
    _screens[str(work)] = screen
    claim(chat_id, work)
    # רק עבודה אחת בצ'אט מחכה לקלט בכל רגע (ראו _pending_input למעלה)
    _input_owner[int(chat_id)] = str(work)
    _prelock.setdefault(int(chat_id), set()).add(id(choice))
    # [AUTO_COVER] תמונה שנשלחה לפני הסרטון — היא התצוגה המקדימה, ואין
    # צורך לבקש תמונה שוב
    early_shot = take_loose(chat_id)
    if early_shot is not None:
        await take_cover(chat_id, early_shot[0])

    # נרשמים כממתינים לפני ההורדה ולא אחריה: הקובץ של המשתמש מגיע
    # כמעט תמיד תוך כדי, וקודם הוא נפל בין הכיסאות
    if _brings_own(choice):
        _waiting[int(chat_id)] = None
        if choice.source == "translate":
            _translating.add(int(chat_id))
        else:
            _translating.discard(int(chat_id))
    # אותו טעם: התמונה מגיעה כמעט תמיד תוך כדי ההורדה, ובלי להירשם
    # מראש ההודעה שלה הייתה נופלת לענף "שלח סרטון או קישור"
    # בקשה אחת בכל פעם, ובסדר קבוע: קודם התמונה ואז הכתוביות. קודם
    # שתי הבקשות נפתחו במקביל ואף אחת לא ידעה על השנייה — המשתמש ראה
    # שני דברים פתוחים ולא ידע מה לשלוח ראשון
    both = choice.cover == "כן" and _brings_own(choice)
    if early_shot is not None and int(chat_id) in _cover:
        both = False
    if choice.source == "dub":
        _audio_wait[int(chat_id)] = asyncio.get_running_loop().create_future()
    if choice.cover == "אופציונלי":
        # הורדה בלבד: מקבלים תמונה אם תגיע, ולא מחכים לה
        _cover_wait.add(int(chat_id))
    if choice.cover == "כן" and int(chat_id) not in _cover:
        _cover_wait.add(int(chat_id))
        _cover_need.add(int(chat_id))
        await localbot.say(
            chat_id,
            "🖼️ <b>שלב 1 מתוך 2</b> — שלח עכשיו את התמונה לתצוגה "
            "המקדימה.\nאחריה אבקש את קובץ הכתוביות."
            if both else
            "🖼️ שלח עכשיו את התמונה לתצוגה המקדימה. "
            "אפשר גם תוך כדי ההורדה.")

    try:
        if choice.url:
            source = await _from_link(choice, work, screen)
        else:
            source = await _fetch(chat_id, choice.file_id, choice.name,
                                  work, screen, choice.size_bytes,
                                  choice.source_message)
        if source is None:
            _cover_wait.discard(int(chat_id))
            _waiting.pop(int(chat_id), None)
            _given.pop(int(chat_id), None)
            _translating.discard(int(chat_id))
            _track.pop(int(chat_id), None)
            _forget_job(work)
            pipeline.cleanup(work)
            return

        _remember_name(work, choice.name, source.name)
        # [KEEP_4K] לפני שאלת השם, שמציגה גם למה אין מה לשאול
        size_note = ("" if choice.source in ("raw", "dub")
                     else await fullsize.offer(chat_id, work, source))
        # [NAMING] רק אצל המנהל, והעבודה ממשיכה בלי לחכות לתשובה
        await naming.offer(
            chat_id, work, choice.name,
            source.name if choice.source == "raw" else
            f"{source.stem}.dub.mp4" if choice.source == "dub" else
            f"{source.stem}.he.mp4", size_note)
        if choice.source == "raw":
            ready = await _maybe_credit(chat_id, source, work, screen)
            await _deliver_raw(chat_id, ready, work, screen,
                               like=None if ready == source else source)
            pipeline.cleanup(work)
            return

        if choice.source == "dub":
            await _dub(chat_id, source, work, screen)
            pipeline.cleanup(work)
            return

        if choice.source in ("linked", "linked_raw"):
            # הכתוביות כבר קיימות בקישור, והתזמונים שלהן נכונים.
            # אין כאן תמלול בכלל: לא Groq, לא ג'מיני, ואף אחת
            # מההזיות שהתמלול מביא איתו — רק תרגום
            async def linked_ready(track: int) -> None:
                await screen.show("📥 מוריד את הכתוביות מהקישור…",
                                  force=True)
                given = await fetch.grab_subtitles(
                    choice.url, work, choice.sub_code, choice.sub_auto)
                if given is None:
                    # נפילה למסלול הרגיל עדיפה על עבודה שמתה: המשתמש
                    # יקבל כתוביות, רק בדרך הארוכה
                    await screen.show("⚠️ לא הצלחתי למשוך את הכתוביות "
                                      "מהקישור — מתמלל במקום.", force=True)
                    await _make_subtitles(chat_id, source, work, screen,
                                          track)
                    return
                # כתוביות אוטומטיות נושאות חותמת זמן לכל מילה בתוך
                # הטקסט, ושורה שחוזרת מהכתובית הקודמת. בלי ניקוי זה
                # נכנס ישר לתרגום ומופיע על המסך
                if choice.sub_auto:
                    cues = srt_tools.parse(srt_tools.read_subtitle(given))
                    washed = srt_tools.clean_auto_captions(cues)
                    cues = [c for c in cues if c.text.strip()]
                    # רשת ביטחון: משפט ששרד רק בכתובית של 10
                    # מילישניות מקבל חזרה את הזמן שבו נאמר
                    moved = srt_tools.backfill_slivers(cues)
                    if moved:
                        log.info("%d משפטים הוחזרו לזמן שבו נאמרו", moved)
                    given.write_text(srt_tools.render(cues),
                                     encoding="utf-8")
                    log.info("נוקו %d כתוביות אוטומטיות, נשארו %d",
                             washed, len(cues))
                if choice.source == "linked":
                    _translating.add(int(chat_id))
                else:
                    # כבר בעברית, או שהמשתמש ביקש כמו שהן
                    _translating.discard(int(chat_id))
                    log.info("הכתוביות מהקישור נצרבות כמו שהן (%s)",
                             choice.sub_code)
                await _after_subtitle(chat_id, source, given, work, track)

            await _with_track(chat_id, source, work, screen, linked_ready)
            return

        if _brings_own(choice):
            _waiting[int(chat_id)] = source

            async def own_ready(track: int) -> None:
                # הרצועה נבחרה לפני הכל, ונשמרת לצ'אט: קובץ הכתוביות
                # מגיע בהודעה נפרדת, ובלי לשמור אותה כאן הבחירה
                # הייתה אובדת עד שהוא מגיע
                _track[int(chat_id)] = track
                early = _given.pop(int(chat_id), None)
                if early is not None and early.exists():
                    # הקובץ כבר הגיע תוך כדי ההורדה
                    srt_path = work / "given.srt"
                    shutil.move(str(early), srt_path)
                    from . import multisub
                    multisub.move(early, srt_path)
                    _waiting.pop(int(chat_id), None)
                    await screen.show("✅ ממשיך עם הכתוביות ששלחת.",
                                      force=True)
                    await _after_subtitle(chat_id, source, srt_path, work,
                                          track)
                    return
                if int(chat_id) in _cover_wait:
                    # התמונה עדיין לא הגיעה. הבקשה לכתוביות תישלח מיד
                    # כשהיא תגיע, ב-take_cover — שתי בקשות פתוחות בבת
                    # אחת הן בדיוק מה שבלבל
                    await screen.show("🖼️ ממתין לתמונה שביקשתי. "
                                      "אחריה אבקש את קובץ הכתוביות.",
                                      force=True)
                    return
                await screen.show(
                    "📄 <b>שלב 2 מתוך 2</b> — שלח עכשיו את קובץ "
                    "הכתוביות." if choice.cover == "כן" else
                    "📄 שלח עכשיו את קובץ הכתוביות.", force=True)

            await _with_track(chat_id, source, work, screen, own_ready)
            return

        await _make_subtitles(chat_id, source, work, screen,
                              getattr(choice, "track", 0) or 0)
    except asyncio.CancelledError:
        # כפתור עצור. מנקים את תיקיית העבודה ומודיעים, ואז נותנים
        # לביטול להמשיך — תהליך שמתעלם מביטול הוא תהליך שלא נעצר
        log.warning("העבודה בוטלה על ידי המשתמש")
        _forget_inputs(int(chat_id), work)
        _forget_job(work)
        pipeline.cleanup(work)
        raise
    except Exception as exc:  # noqa: BLE001 — מדווחים ולא מפילים את הבוט
        log.exception("עבודת הבוט נכשלה")
        await screen.show(f"❌ {exc}", force=True)
        _forget_inputs(int(chat_id), work)
        _forget_job(work)
        pipeline.cleanup(work)
    finally:
        _unlock(int(chat_id), id(choice))
        release(chat_id)


def _forget_inputs(chat: int, work=None) -> None:
    """עבודה שנפלה לא משאירה את הצ'אט נעול בהמתנה לכתוביות או לתמונה.

    עם work — רק אם ההמתנה שייכת לעבודה הזאת [STOP_ONE]. אחרת עצירה של
    פרק שבתמלול מחקה את ההמתנה לכתוביות של פרק אחר"""
    owner = _input_owner.get(chat)
    if work is not None and owner is not None and owner != str(work):
        return
    _input_owner.pop(chat, None)
    _waiting.pop(chat, None)
    _cover_need.discard(chat)
    _cover_wait.discard(chat)


# החלפת שמע: הצ'אט ממתין לקובץ שמע, והקובץ עצמו כשהגיע. מקום נרשם
# לפני ההורדה, כדי שקובץ שנשלח תוך כדי לא ייזרק
_audio_wait: dict[int, "asyncio.Future"] = {}


def wanting_audio(chat_id) -> bool:
    future = _audio_wait.get(int(chat_id))
    return future is not None and not future.done()


async def take_audio(chat_id, file_id: str, name: str) -> None:
    """קובץ שמע שהמנהל שלח לעבודת החלפת שמע."""
    chat = int(chat_id)
    future = _audio_wait.get(chat)
    if future is None or future.done():
        return
    found, why = await localbot.locate(file_id)
    if found is None:
        await localbot.say(chat_id, "לא הצלחתי לקרוא את קובץ השמע.\n"
                           + localbot.code(why))
        return
    keep = config.WORK_DIR / f"audio-{chat}-{uuid.uuid4().hex[:6]}{Path(name).suffix or '.audio'}"
    keep.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(found, keep)
    future.set_result(keep)
    log.info("קובץ שמע להחלפה התקבל (%s, %.1fMB)", name,
             keep.stat().st_size / 1048576)
    await localbot.say(chat_id, "✅ קיבלתי את קובץ השמע.")


async def _dub(chat_id, source: Path, work: Path, screen) -> None:
    """מחליף את השמע ומוסיף קרדיט, בלי צריבה, ומעלה."""
    chat = int(chat_id)
    future = _audio_wait.get(chat)
    if future is None:
        future = asyncio.get_running_loop().create_future()
        _audio_wait[chat] = future
    try:
        if not future.done():
            await screen.show("🎵 הסרטון ירד. שלח עכשיו את קובץ השמע.",
                              force=True)
        audio = await asyncio.wait_for(future, timeout=config.DUB_WAIT)
    except asyncio.TimeoutError:
        await screen.show("⌛ לא הגיע קובץ שמע — העבודה בוטלה.", force=True)
        return
    finally:
        _audio_wait.pop(chat, None)

    async def say(text: str) -> None:
        await screen.show(text, force=True)

    dst = work / f"{source.stem}.dub.mp4"
    try:
        await media.replace_audio(source, audio, dst, on_progress=say)
    finally:
        Path(audio).unlink(missing_ok=True)
    await _deliver_raw(chat_id, dst, work, screen,
                       caption="🎵 עלה וקודד ע״י zovex & עולם הדרמות הטורקיות",
                       like=source)


async def deliver_live(item: dict) -> None:
    """מוריד שידור מתוזמן ומעלה אותו. נקרא מהמתזמן ב-record."""
    from . import record
    chat = int(item["chat"])
    note = await localbot.say(chat, f"🔴 מתחיל להוריד את השידור "
                                    f"{localbot.code(item['id'])} · {item['minutes']} דק׳")
    screen = Screen(chat, note.get("message_id", 0))
    work = config.WORK_DIR / f"live-{item['id']}"

    async def say(text: str) -> None:
        await screen.show(text, force=True)

    try:
        out = await record.record(item, work, on_progress=say)
        # קבצי השידור נשמרים בתיקייה קבועה ואינם נמחקים בסוף העבודה —
        # המנהל מוחק אותם בעצמו, בפקודה
        keep = Path(config.RECORD_KEEP_DIR)
        keep.mkdir(parents=True, exist_ok=True)
        saved = keep / out.name
        shutil.move(str(out), saved)
        out = saved
        log.info("קובץ השידור נשמר ב-%s", saved)
        # דוחסים רק מעל התקרה האמיתית של טלגרם (4GB), לא מעל סף שמרני:
        # קובץ של 3.9GB עולה כמו שהוא. טלגרם אינו דוחס בעצמו — קובץ מעל
        # התקרה פשוט נדחה, ולכן מעליה x265 מוריד לגודל שנכנס
        async def squeeze(source: Path) -> Path:
            megabytes = source.stat().st_size / 1024 ** 2
            await say(f"🗜️ הקובץ {megabytes / 1024:.2f}GB — דוחס ב-x265 "
                      "לגודל שטלגרם מקבל…")
            small = keep / f"{source.stem}.small.mp4"
            await media.shrink(source, small, config.UPLOAD_CEILING_MB,
                               on_progress=say)
            # המקור אינו נמחק: הדחיסה מאבדת איכות, והמנהל ביקש שלא יימחק
            # שום קובץ שידור בלי פקודה ממנו
            return small

        if out.stat().st_size / 1024 ** 2 > config.TG_HARD_LIMIT_MB:
            out = await squeeze(out)
        cover = Path(item.get("cover") or "")
        if cover.is_file():
            # הפוסטר שנשלח בזמן התזמון — כעטיפה מלאה וכתמונה מוקטנת
            thumb = await media.thumb_from_image(cover, work)
            if thumb is not None:
                _cover[chat] = thumb
                _cover_full[chat] = cover
        caption = "🔴 עלה וקודד ע״י zovex & עולם הדרמות הטורקיות"
        try:
            await _deliver_raw(chat, out, work, screen, caption=caption)
        except Exception as exc:
            # ההעלאה נכשלה ולא דחסנו — כנראה גבולי לתקרה. דוחסים ומנסים שוב
            if out.name.endswith(".small.mp4"):
                raise
            log.warning("העלאת השידור נכשלה (%s) — דוחסים ומנסים שוב", exc)
            out = await squeeze(out)
            # הניסיון הראשון כבר צרך את הפוסטר — מחזירים אותו
            if cover.is_file():
                thumb = await media.thumb_from_image(cover, work)
                if thumb is not None:
                    _cover[chat] = thumb
                    _cover_full[chat] = cover
            await _deliver_raw(chat, out, work, screen, caption=caption)
    except Exception as exc:
        await screen.show(f"❌ הורדת השידור {localbot.code(item['id'])} נכשלה:\n"
                          + localbot.escape(str(exc))[:600], force=True)
        raise
    finally:
        pipeline.cleanup(work)
        if item.get("cover"):
            Path(item["cover"]).unlink(missing_ok=True)


async def take_live_cover(chat_id, file_id: str) -> None:
    """פוסטר לשידור מתוזמן."""
    from . import record
    found, why = await localbot.locate(file_id)
    if found is None:
        await localbot.say(chat_id, "לא הצלחתי לקרוא את התמונה.\n"
                           + localbot.code(why))
        return
    keep = Path(config.RECORD_STORE).parent / "live-covers" / f"{uuid.uuid4().hex[:8]}{found.suffix or '.jpg'}"
    keep.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(found, keep)
    if record.set_cover(chat_id, keep):
        await localbot.say(chat_id, "✅ הפוסטר נשמר לשידור.")


# צ'אטים שממתינים לתמונת תצוגה מקדימה, והתמונה המוכנה כשהגיעה.
# אותו דפוס כמו _waiting/_given לכתוביות: התמונה מגיעה כמעט תמיד
# תוך כדי ההורדה, ובלי מקום להחזיק אותה היא הייתה נזרקת בשקט
_cover_wait: set[int] = set()
_cover: dict[int, Path] = {}
# התמונה המקורית, במלוא הרזולוציה, לשימוש כ-video_cover
_cover_full: dict[int, Path] = {}


def wanting_cover(chat_id) -> bool:
    """האם תמונה שנשלחה עכשיו שייכת לעבודה. [AUTO_COVER] גם כשלא נשאלה
    שאלת תמונה, או שהתשובה הייתה "לא": תמונה שנשלחת בזמן שהבוט עובד
    בשבילך היא תמונת התצוגה של הסרטון — בלי לבחור שום דבר"""
    chat = int(chat_id)
    return chat in _cover_wait or bool(_live(chat))


# [AUTO_COVER] תמונה שנשלחה כשאין שום עבודה — לפני הסרטון. נשמרת לעבודה
# הבאה של אותו צ'אט: צריבה, הורדה או "רק להחליף תמונת תצוגה".
# צ'אט → (file_id, זמן, נשלחה כקובץ)
_loose: dict[int, tuple[str, float, bool]] = {}
LOOSE_TTL = 3 * 3600


async def hold_photo(chat_id, file_id: str, as_file: bool = False) -> None:
    _loose[int(chat_id)] = (file_id, time.time(), bool(as_file))
    log.info("תמונה נשמרה לעבודה הבאה של %s", chat_id)
    await localbot.say(
        chat_id, "🖼️ <b>קיבלתי את התמונה.</b>\n"
                 "שלח עכשיו את הסרטון או הקישור — התמונה תהיה התצוגה "
                 "המקדימה שלו, בכל מה שתבחר (צריבה, הורדה, או רק החלפת "
                 "תמונת תצוגה).")


def take_loose(chat_id) -> tuple[str, bool] | None:
    """התמונה ששמורה לצ'אט, אם יש ולא פג תוקפה. מוציאה אותה מהשמירה."""
    held = _loose.pop(int(chat_id), None)
    if held is None or time.time() - held[1] > LOOSE_TTL:
        return None
    return held[0], held[2]


# עבודות שעוד לא נעלו לעצמן תמונה. תמונה שמגיעה באמצע צריבה נלקחת
# לצריבה רק כשאין עבודה אחרת בצ'אט שהתמונה יכולה להיות שלה
_prelock: dict[int, set[int]] = {}


def _unlock(chat: int, token: int) -> None:
    held = _prelock.get(chat)
    if held is not None:
        held.discard(token)
        if not held:
            _prelock.pop(chat, None)


async def take_cover(chat_id, file_id: str) -> None:
    """תמונה שהמשתמש שלח לשמש תצוגה מקדימה."""
    chat = int(chat_id)
    found, why = await localbot.locate(file_id)
    if found is None:
        await localbot.say(chat_id,
                           "לא הצלחתי לקרוא את התמונה.\n" + localbot.code(why))
        return

    holding = config.WORK_DIR / f"cover-{chat}-{uuid.uuid4().hex[:6]}"
    holding.mkdir(parents=True, exist_ok=True)
    # המקור נשמר לצד המוקטנת, ולא נזרק. ‏video_cover ב-MTProto מקבל
    # תמונה מלאה ואינו כפוף לתקרת 320 הפיקסלים של thumbnail — אבל עד
    # כה שמרנו רק את המוקטנת, ולכן בזמן ההעלאה כבר לא היה מה לשלוח
    # באיכות גבוהה. זה מקור הטשטוש, והוא היה אצלנו ולא בטלגרם
    full = holding / f"full{found.suffix or '.jpg'}"
    try:
        shutil.copy2(found, full)
    except OSError as exc:  # noqa: BLE001 — נמשיך עם המוקטנת בלבד
        log.warning("שמירת התמונה המקורית נכשלה: %s", exc)
        full = None
    ready = await media.thumb_from_image(found, holding)
    if ready is None:
        await localbot.say(chat_id, "התמונה לא התאימה לתצוגה מקדימה. "
                                    "נמשיך עם פריים מהסרטון.")
        _cover_wait.discard(chat)
        _cover_need.discard(chat)
        return

    _cover[chat] = ready
    if full is not None and full.exists():
        _cover_full[chat] = full
    _cover_wait.discard(chat)
    _cover_need.discard(chat)
    log.info("תצוגה מקדימה התקבלה לצ'אט %s (%dKB מוקטנת%s)",
             chat, ready.stat().st_size // 1024,
             f", מקור {full.stat().st_size // 1024}KB"
             if full is not None and full.exists() else "")
    # ומיד הבקשה הבאה בתור, אם יש כזאת. זה מה שהופך שתי בקשות
    # פתוחות בבת אחת לשיחה: קיבלתי, עכשיו תשלח את הדבר הבא
    if chat in _waiting and _waiting[chat] is not None:
        await localbot.say(chat_id,
                           "✅ קיבלתי את התמונה.\n\n"
                           "📄 <b>שלב 2 מתוך 2</b> — שלח עכשיו את קובץ "
                           "הכתוביות.")
    elif chat in _waiting:
        await localbot.say(chat_id,
                           "✅ קיבלתי את התמונה.\n\n"
                           "📄 אבקש את קובץ הכתוביות ברגע שההורדה "
                           "תסתיים.")
    else:
        await localbot.say(chat_id, "✅ קיבלתי את התמונה. היא תהיה "
                                    "התצוגה המקדימה של הסרטון.")


async def _unpack_bundle(chat_id, found: Path, target: Path) -> bool:
    """ZIP של כתוביות בכמה שפות: המקור ל-target, השאר כגרסאות. False אם לא ZIP."""
    from . import multisub
    if not multisub.is_zip(found):
        return False
    try:
        summary = multisub.unpack(found, target)
    except Exception as exc:  # noqa: BLE001
        await localbot.say(chat_id, "❌ לא הצלחתי לפתוח את ה-ZIP.\n"
                           + localbot.code(str(exc)))
        raise
    main = summary.pop("*")
    extra = ["שמות דוברים מ-SDH" if c == "who" else multisub.NAMES.get(c, c)
             for c in summary if c != main]
    await localbot.say(
        chat_id,
        f"📦 ZIP: מתרגם מ<b>{multisub.NAMES.get(main, main)}</b> "
        f"({summary.get(main, 0)} כתוביות, התזמונים שלה נשמרים)"
        + (f"\nגרסאות לעזרה במשמעות ובזכר/נקבה: {', '.join(extra)}" if extra
           else "\nאין גרסאות נוספות בשפות אחרות"))
    return True


async def take_subtitle(chat_id, file_id: str, name: str) -> None:
    """קובץ כתוביות שהמשתמש שלח לעבודה שממתינה.

    None בתוך _waiting פירושו שהעבודה קיימת אבל הסרטון עדיין יורד.
    קודם הוא לא הובחן מ"אין עבודה כלל", ולכן קובץ ששלחו תוך כדי
    ההורדה — המקרה הרגיל — נענה ב"אין עבודה שממתינה" או בשתיקה
    """
    chat = int(chat_id)
    if chat not in _waiting:
        await localbot.say(chat_id, "אין עבודה שממתינה לקובץ. "
                                    "שלח קודם סרטון ובחר ״קובץ קיים״.")
        return

    found, why = await localbot.locate(file_id)
    if found is None:
        await localbot.say(chat_id,
                           "לא הצלחתי לקרוא את קובץ הכתוביות.\n" + localbot.code(why))
        return
    # [BIG_SUB_GUARD] רשת ביטחון אחרונה: קובץ ענק אינו כתוביות. לא
    # מפענחים אותו בכלל — פענוח שלו תקע את כל הבוט
    from . import multisub
    try:
        weight = found.stat().st_size
    except OSError:
        weight = 0
    if weight > localbot.SUBTITLE_MAX_BYTES and not multisub.is_zip(found):
        log.warning("קובץ של %.0fMB נשלח ככתוביות (%s) — נדחה",
                    weight / 1048576, name)
        await localbot.say(
            chat_id, f"✋ <b>{localbot.escape(name or 'הקובץ')}</b> שוקל "
                     f"{weight / 1048576:.0f}MB — זה לא קובץ כתוביות (סרטון?).\n"
                     "הסרט הקודם עדיין מחכה לקובץ ה-SRT שלו. שלח את "
                     "הכתוביות, ואת הפרק הבא אחרי זה.")
        return

    source = _waiting[chat]
    if source is None:
        # ההורדה עדיין רצה. שומרים את הקובץ ומאשרים מיד, כדי שלא
        # יישאר ספק אם הוא נקלט
        holding = config.WORK_DIR / f"given-{chat}-{uuid.uuid4().hex[:6]}.srt"
        holding.parent.mkdir(parents=True, exist_ok=True)
        if not await _unpack_bundle(chat_id, found, holding):
            srt_tools.normalize(found, holding)
        _given[chat] = holding
        log.info("כתוביות התקבלו לפני סיום ההורדה (%s)", name)
        await localbot.say(chat_id, "✅ קיבלתי את הכתוביות. "
                                    "ממתין לסיום ההורדה ואז נמשיך.")
        return

    _waiting.pop(chat, None)
    work = source.parent
    srt_path = work / "given.srt"
    # נורמליזציה כבר כאן: כל מי שקורא אחר כך מקבל UTF-8 ודאי, ואם
    # הקידוד מוזר המשתמש שומע על כך מיד ולא באמצע הצריבה
    if not await _unpack_bundle(chat_id, found, srt_path):
        srt_tools.normalize(found, srt_path)
    await localbot.say(chat_id, "✅ קיבלתי את הכתוביות.")
    await _after_subtitle(chat_id, source, srt_path, work,
                          _track.pop(chat, 0))


async def take_studio(chat_id, file_id: str, name: str) -> None:
    """כתוביות אולפן שהמנהל שלח בלי וידאו, כדי שהבוט יתאמן עליהן.

    קובץ בודד או חבילת ZIP — אותו מנוע. כל מה שנשלח נשמר בספרייה
    שעל השרת, ולא רק נקרא: קובץ מקור שהגיע בלי העברית שלו ממתין שם
    לה, ואם נשפר את שיטת הלימוד נוכל ללמוד מחדש מהכל בלי לבקש
    מהמשתמש לשלוח שוב
    """
    if int(chat_id) != allowlist.owner():
        return
    found, why = await localbot.locate(file_id)
    if found is None:
        await localbot.say(chat_id, "לא הצלחתי לקרוא את הקובץ.\n"
                           + localbot.code(why))
        return
    note = await localbot.say(chat_id, "📚 קולט לספרייה…")
    screen = Screen(chat_id, note.get("message_id", 0))
    work = config.WORK_DIR / f"studio-{uuid.uuid4().hex[:8]}"
    try:
        # הלימוד הוא קריאת קבצים וחישוב חפיפות — עבודת מעבד שחוסמת.
        # בלולאה היחידה שמושכת עדכונים מטלגרם היא הופכת את הבוט
        # לאילם, ובחבילה של עשרות קבצים זה דקות
        if zipfile.is_zipfile(found):
            report = await asyncio.to_thread(learn.absorb_zip, found, work)
        else:
            report = await asyncio.to_thread(learn.absorb, found, name)
    except Exception as exc:  # noqa: BLE001 — קובץ פגום אינו מפיל בוט
        log.exception("לימוד מכתוביות אולפן נכשל")
        await screen.show("❌ הלימוד נכשל.\n" + localbot.code(str(exc)),
                          force=True)
        return
    finally:
        pipeline.cleanup(work)
    await screen.show(
        f"📚 <b>נקלט לספרייה</b>\n\n{report.text()}\n\n"
        f"<i>ספרייה: {learn.shelf()} · זיכרון: {memory.stats()}</i>",
        force=True)


async def _from_embedded(chat_id, source: Path, work: Path, screen,
                         track: int) -> bool:
    """עובד מכתוביות שיושבות בתוך הקובץ, אם יש. מחזיר אם טיפל.

    סרט שמגיע כ-MKV נושא כמעט תמיד רצועת כתוביות באנגלית. הטקסט שלה
    הוא מה שנאמר, והתזמון שלה נעשה ביד — שני הדברים שתמלול רק מנסה
    לשחזר. לכן קודם בודקים אותה, ורק בלעדיה מקשיבים לאודיו.
    כל כשל כאן מחזיר False, והעבודה ממשיכה לתמלול כרגיל
    """
    if not config.EMBEDDED_SUBS:
        return False
    try:
        streams = await media.subtitle_streams(source)
        best = media.best_subtitle(streams)
        if best is None:
            return False
        given = await media.extract_subtitle(
            source, best["index"], work / "embedded.srt")
        cues = srt_tools.parse(srt_tools.read_subtitle(given))
    except Exception as exc:  # noqa: BLE001 — נופלים לתמלול
        log.warning("שליפת הכתוביות מהקובץ נכשלה (%s) — מתמלל", exc)
        return False
    # רצועה של כמה שורות היא שלטים, לא הסרט
    if len(cues) < 30:
        log.info("רצועת הכתוביות שבקובץ קצרה מדי (%d) — מתמלל", len(cues))
        return False
    hebrew = best["language"][:2] in ("he", "iw")
    refs: list[str] = []
    if not hebrew and len(streams) > 1:
        # שאר הרצועות שבקובץ — גרסאות לאותו תרגום, בעיקר בשביל זכר ונקבה.
        # בלי ZIP מהמשתמש: MKV של סרט נושא לרוב עשרות רצועות
        from . import multisub
        try:
            refs = await multisub.from_streams(source, streams, best, given)
        except Exception as exc:  # noqa: BLE001 — בלי גרסאות התרגום עדיין רץ
            log.warning("גרסאות מהרצועות הנוספות נכשלו (%s)", exc)
    log.info("נמצאו כתוביות בתוך הקובץ: %s, %d שורות%s", best["name"],
             len(cues), " (SDH)" if best["sdh"] else "")
    await screen.show(
        f"🎞 <b>נמצאו כתוביות {best['name']} בתוך הקובץ</b> "
        f"({len(cues)} שורות)\n"
        + ("הן כבר בעברית — ממשיך איתן כמו שהן."
           if hebrew else
           "מתרגם אותן לעברית במקום לתמלל: הטקסט והתזמון שלהן "
           "מדויקים יותר מכל תמלול.")
        + (f"\n🌍 נעזר גם ב-{len(refs)} רצועות נוספות מהקובץ "
           f"({_refs_names(refs)}) לזכר ונקבה." if refs else ""),
        force=True)
    if hebrew:
        _translating.discard(int(chat_id))
    else:
        _translating.add(int(chat_id))
    await _after_subtitle(chat_id, source, given, work, track)
    return True


def _refs_names(refs: list[str]) -> str:
    from . import multisub
    return ", ".join("שמות דוברים" if code == "who"
                     else multisub.NAMES.get(code, code) for code in refs)


async def _make_subtitles(chat_id, source: Path, work: Path, screen,
                          track: int = 0) -> None:
    """המסלול המלא: תמלול, תרגום, ואז הצעת צריבה.

    הוצא מתוך run כדי שגם מסלול הכתוביות-מהקישור יוכל ליפול לכאן
    כשהמשיכה נכשלת. נפילה למסלול הארוך עדיפה על עבודה שמתה
    """
    async def progress(text: str) -> None:
        await screen.show(text)

    async def go(picked: int) -> None:
        if await _from_embedded(chat_id, source, work, screen, picked):
            return
        try:
            result = await pipeline.run(source, work, progress=progress,
                                        track=picked)
        except Exception as exc:
            # ההודעה על הכישלון נשארת אצל מי שתופס למעלה; כאן רק הטיוטה
            await send_draft(chat_id, exc)
            raise
        await screen.show(
            f"✅ <b>{result.cues} כתוביות</b> · "
            f"{result.duration / 60:.1f} דק׳ · "
            f"שפת מקור: {result.language}", force=True)
        srt_file = Path(result.srt_path)
        try:
            await localbot.call("sendDocument", chat_id=str(chat_id),
                                document=localbot._to_container(srt_file))
        finally:
            localbot.clear_outbox(srt_file)
        if result.suspects:
            from . import qa_checks
            await localbot.say(chat_id, "🔎 <b>כדאי לבדוק בעין</b> "
                               f"({len(result.suspects)}):\n"
                               + qa_checks.format_suspects(result.suspects))
        await _offer_memory(chat_id, work, source.name)
        await _offer_burn(chat_id, source, srt_file, work, track=picked)

    # הרצועה כבר נבחרה כשנפלנו לכאן ממסלול אחר, ואין לשאול פעמיים
    if track:
        await go(track)
        return
    await _with_track(chat_id, source, work, screen, go)


async def _with_track(chat_id, source: Path, work: Path, screen,
                      then) -> None:
    """שואל מאיזו רצועת שמע לעבוד, ואז ממשיך.

    רצועה אחת היא הרוב המוחלט ואין מה לשאול עליה. קובץ עם כמה
    רצועות — מקור ודיבוב, אנגלית וצרפתית — מקבל שאלה.

    קודם זה ישב בתוך מסלול "תייצר לי כתוביות" בלבד, ולכן מי שהביא
    קובץ כתוביות משלו נצרב תמיד מהרצועה הראשונה בלי להישאל. הרצועה
    חשובה בשני המסלולים: היא קובעת איזה שמע נשאר בקובץ הצרוב, וגם
    ממה מזוהים הדוברים כשמתרגמים
    """
    tracks = await media.audio_tracks(source)
    if len(tracks) <= 1:
        await then(0)
        return
    for item in tracks:
        item["label"] = media.track_label(item)
    log.info("נמצאו %d רצועות שמע: %s", len(tracks),
             ", ".join(t["label"] for t in tracks))
    await screen.show("🔊 יש כמה רצועות שמע — בחר למעלה.", force=True)

    async def picked(pick) -> None:
        if pick.cancelled:
            pipeline.cleanup(work)
            release(chat_id)
            return
        # הבחירה רצה במשימה חדשה, אחרי ש-run כבר יצא ושחרר את הצ'אט.
        # בלי רישום מחדש כפתור העצירה לא מצא אותה, והיא המשיכה לרוץ
        # ברקע גם אחרי "עצור" — ונערמה מתחת לעבודה הבאה שנשלחה
        claim(chat_id, work)
        try:
            await then(pick.track)
        except asyncio.CancelledError:
            log.warning("העבודה בוטלה על ידי המשתמש")
            pipeline.cleanup(work)
            raise
        except Exception as exc:  # noqa: BLE001
            log.exception("עבודת הבוט נכשלה")
            await screen.show(f"❌ {exc}", force=True)
            pipeline.cleanup(work)
        finally:
            release(chat_id)

    await botmenu.offer_track(chat_id, tracks, picked)


async def _after_subtitle(chat_id, source: Path, srt_path: Path,
                          work: Path, track: int = 0) -> None:
    """מה שקורה אחרי שקובץ הכתוביות של המשתמש הגיע.

    שני המסלולים ממתינים לקובץ באותה צורה ונפרדים רק כאן: "צרוב כמו
    שהוא" הולך ישר לצריבה, ו"תרגם לעברית" עובר קודם תרגום ששומר את
    התזמונים המקוריים
    """
    if int(chat_id) not in _translating:
        await _offer_burn(chat_id, source, srt_path, work, track)
        return

    _translating.discard(int(chat_id))
    # [STOP_ONE] התרגום רץ במשימה של קובץ הכתוביות, שלא הייתה רשומה —
    # כפתור העצירה שעל הודעת התרגום לא מצא אותה ולא עשה דבר
    claim(chat_id, work)
    screen = await _job_screen(
        chat_id, work, "🌐 מתרגם את הכתוביות שלך לעברית…\n"
                       "<i>התזמונים שלך יישמרו בדיוק כפי שהם.</i>",
        buttons=botmenu.stop_keys(chat_id, _job_id(work)))

    async def say(text: str) -> None:
        await screen.show(text, force=True)

    try:
        hebrew_srt = await pipeline.translate_given(
            source, srt_path, work, on_progress=say, track=track)
    except Exception as exc:  # noqa: BLE001
        log.exception("תרגום הכתוביות שהובאו נכשל")
        await localbot.say(chat_id,
                           "❌ התרגום נכשל.\n" + localbot.code(str(exc)))
        await send_draft(chat_id, exc)
        release(chat_id)
        return

    await screen.show("✅ <b>הכתוביות תורגמו</b> · "
                      "התזמונים המקוריים נשמרו", force=True)
    try:
        await localbot.call("sendDocument", chat_id=str(chat_id),
                            document=localbot._to_container(hebrew_srt))
    finally:
        localbot.clear_outbox(hebrew_srt)
    release(chat_id)
    await _offer_memory(chat_id, work, srt_path.name)
    await _offer_burn(chat_id, source, hebrew_srt, work, track)


async def send_draft(chat_id, exc: BaseException) -> None:
    """התרגום החלקי של עבודה שנכשלה — כטיוטה לעבודה ידנית, לא כתוצאה."""
    draft = getattr(exc, "draft", None)
    if not draft or not Path(draft).is_file():
        return
    done = len(getattr(exc, "lines", [])) - len(getattr(exc, "untranslated", []))
    try:
        await localbot.say(chat_id, f"📝 <b>טיוטה חלקית</b> — {max(0, done)} שורות "
                                    "תורגמו, השאר נשארו בשפת המקור. לעבודה ידנית "
                                    "בלבד, לא לפרסום.")
        await localbot.call("sendDocument", chat_id=str(chat_id),
                            document=localbot._to_container(Path(draft)))
    except Exception as exc2:  # noqa: BLE001 — הטיוטה היא בונוס
        log.warning("שליחת הטיוטה נכשלה: %s", exc2)
    finally:
        localbot.clear_outbox(Path(draft))


async def _offer_memory(chat_id, work: Path, label: str) -> None:
    """מציע למנהל לשמור את התרגום הזה כדוגמה לתרגומים הבאים.

    רק למנהל, ורק כהצעה: דוגמה אחת גרועה בפרומפט מקלקלת את התוצאה
    בכל הסרטים שאחריה, ולכן השער הוא לחיצה שלו ולא "כל תרגום שיצא".
    הזוגות עוברים עכשיו לתיקיית ההמתנה, כי תיקיית העבודה נמחקת
    בסוף העבודה — והלחיצה עשויה לבוא שעות אחר כך
    """
    owner = allowlist.owner()
    if not owner or int(chat_id) != owner:
        return
    pairs = memory.read_pairs(work)
    if not pairs:
        return
    try:
        token = memory.stage(pairs, source=label)
    except OSError as exc:  # noqa: BLE001 — זיכרון הוא שיפור, לא תנאי
        log.warning("שמירת התרגום להמתנה נכשלה (%s)", exc)
        return
    if not token:
        return
    await localbot.say(
        chat_id,
        f"⭐ <b>תרגום מובחר?</b>\n"
        f"אם התרגום הזה ברמה שאתה רוצה שהמודל יחקה — שמור אותו, "
        f"ו-{len(pairs)} השורות שלו ישמשו דוגמה בתרגומים הבאים.\n"
        f"<i>{memory.stats()}</i>",
        buttons=localbot.keyboard([
            [("⭐ הוסף לזיכרון המובחר", f"mem:{token}")],
            [("לא, תודה", f"memno:{token}")],
        ]))


async def _offer_burn(chat_id, source: Path, srt_path: Path, work: Path,
                      track: int = 0) -> None:
    async def chosen(choice) -> None:
        if choice.cancelled:
            _forget_job(work)
            pipeline.cleanup(work)
            return
        # הרצועה נבחרה לפני התמלול, והבחירה הזאת חייבת להגיע גם
        # לצריבה: אחרת נתמלל מרצועה אחת ונצרוב אחרת
        choice.track = track
        await _burn(chat_id, source, srt_path, work, choice)

    await botmenu.offer(chat_id, chosen, title=_names.get(str(work), ""))


# תור צריבה: כמה סרטים נשלחים אחד אחרי השני (עד BOT_QUEUE_MAX), כל אחד
# עם הפרטים שלו, והם נצרבים לפי הסדר — BOT_BURN_JOBS בכל פעם. קודם כל
# צריבה רצה מיד, כך שעשרה סרטים היו עשר צריבות במקביל על אותו מעבד
_gate: asyncio.Semaphore | None = None
_burns_waiting = 0
# צ'אט שעבודה בו עדיין מחכה לתמונה חובה. ראו _pending_input
_cover_need: set[int] = set()


def _burn_gate() -> asyncio.Semaphore:
    global _gate
    if _gate is None:
        _gate = asyncio.Semaphore(max(1, config.BOT_BURN_JOBS))
    return _gate


_fast_gate: asyncio.Semaphore | None = None


def _fast_lane(choice) -> bool:
    """צריבה מהירה (H.264) נכנסת לנתיב המהיר ולא לתור הרגיל."""
    return (config.FAST_LANE_JOBS > 0
            and getattr(choice, "speed", "") == "מהיר")


def _lane_gate(choice) -> asyncio.Semaphore:
    global _fast_gate
    if not _fast_lane(choice):
        return _burn_gate()
    if _fast_gate is None:
        _fast_gate = asyncio.Semaphore(max(1, config.FAST_LANE_JOBS))
    return _fast_gate


def _pending_input(chat: int) -> str:
    """מה עבודה קודמת עוד מחכה לקבל מהמשתמש. ריק = כלום.

    סרט חדש לפני שהקודם קיבל את הכתוביות או התמונה שלו היה מערבב
    ביניהם: התמונה או הכתוביות היו נתפסות בעבודה הלא נכונה"""
    if chat in _waiting and chat not in _given:
        return "קובץ הכתוביות"
    if chat in _cover_need:
        return "התמונה"
    return ""


async def _burn(chat_id, source: Path, srt_path: Path, work: Path,
                choice) -> None:
    """צריבה דרך התור. התמונה ננעלת לעבודה הזאת כבר עכשיו, לפני ההמתנה:
    אחרת התמונה של הסרט הבא, שנשלחת בזמן שזה מחכה, הייתה נתפסת כאן"""
    global _burns_waiting
    chat = int(chat_id)
    # [CREDITS] הצריבה מגיעה לפעמים ממשימה אחרת (כתוביות שנשלחו אחר כך)
    credits.use(chat)
    credits.pin(_credit_at.get(str(work), credits.text_for_burn(chat)))
    poster = _cover.pop(chat, None)
    full_cover = _cover_full.pop(chat, None)
    _unlock(chat, id(choice))
    # [KEEP_4K] ההמתנה לבחירה לפני התור, ולא על חשבון הצריבות של האחרים
    if fullsize.pending(work):
        screen = _screens.get(str(work))
        claim(chat_id, work)
        try:
            await fullsize.wait(work, (lambda text: screen.show(text, force=True))
                                if screen else None)
        except asyncio.CancelledError:
            if poster is not None:
                shutil.rmtree(poster.parent, ignore_errors=True)
            _forget_job(work)
            pipeline.cleanup(work)
            raise
        finally:
            release(chat_id)
    gate = _lane_gate(choice)
    fast = _fast_lane(choice)
    if fast and _burn_gate().locked() and not gate.locked():
        # [ONE_MESSAGE] תגית בשורת השם, ולא הודעה נפרדת
        if str(work) in _screens:
            _screens[str(work)].tag = "⚡ נתיב מהיר"
    if gate.locked():
        _burns_waiting += 1
        claim(chat_id, work)
        try:
            await _job_screen(
                chat_id, work,
                f"⏳ <b>בתור לצריבה</b> · מקום {_burns_waiting}\n"
                "יתחיל לבד כשהצריבה שלפניו תסתיים — אפשר לשלוח "
                "את הסרט הבא.",
                buttons=botmenu.stop_keys(chat_id, _job_id(work)))
            await gate.acquire()
        except asyncio.CancelledError:
            if poster is not None:
                shutil.rmtree(poster.parent, ignore_errors=True)
            _forget_job(work)
            pipeline.cleanup(work)
            raise
        finally:
            _burns_waiting -= 1
            release(chat_id)
    else:
        await gate.acquire()
    try:
        # בנתיב המהיר העבודה מוגבלת לכמה מקומות בבריכת הליבות, כדי
        # שהסרט הגדול שרץ לידה ימשיך כמעט במלוא הקצב
        mark = media.LIGHT_CAP.set(config.FAST_LANE_SLOTS if fast else 0)
        try:
            await _burn_now(chat_id, source, srt_path, work, choice,
                            poster, full_cover)
        finally:
            media.LIGHT_CAP.reset(mark)
    finally:
        gate.release()


async def _burn_now(chat_id, source: Path, srt_path: Path, work: Path,
                    choice, chosen_poster: Path | None = None,
                    chosen_full: Path | None = None) -> None:
    screen = await _job_screen(chat_id, work, "🔥 צורב…",
                               buttons=botmenu.stop_keys(chat_id, _job_id(work)))
    # הצריבה וההעלאה הן השלבים הארוכים, ובהם כפתור עצור נחוץ יותר
    # מכל. הן רצות מנותקות מהתפריט, ולכן יש להן משימה משלהן לבטל
    claim(chat_id, work)
    dst = work / f"{source.stem}.he.mp4"
    held = ""
    early = None
    # [ADMIT] לגלות עכשיו שאין מי שיעלה, ולא אחרי שעה של צריבה. ברקע
    botmenu._detach(accounts.check_delivery(), "בדיקת ערוץ האחסון")
    try:
        said_fallback = False
        # אותו מנוע התקדמות של שאר הצינור, ולא טקסט שנבנה כאן ביד.
        # ‏Stage כבר נותן פס, אחוזים, שעון, זמן משוער והתראת תקיעה —
        # הצריבה כתבה "צורב · 45% · 2.3x" ישירות למסך, ולכן דווקא
        # השלב הארוך ביותר היה היחיד בלי "נותרו ~"
        burning = prog.Stage(
            lambda text: screen.show(text, force=True), "🔥 צורב")

        async def on_burn(fraction: float, speed: str) -> None:
            # סיבת הנפילה למסלול האיטי מגיעה דרך אותו ערוץ של ההתקדמות,
            # ועד כה היא נכתבה למסך שמתעדכן מיד אחריה ונבלעה. היא
            # ההסבר היחיד לשאלה "למה זה צורב פעמיים ולוקח שעה", ולכן
            # היא נשלחת כהודעה נפרדת שנשארת בצ'אט
            nonlocal said_fallback
            if speed.startswith("נפל למסלול יחיד") and not said_fallback:
                said_fallback = True
                await localbot.say(
                    chat_id,
                    "⚠️ הצריבה המקבילית נפלה, ממשיך בתהליך יחיד "
                    "(איטי יותר).\n"
                    + localbot.code(speed.split(":", 1)[-1].strip()))
            await burning.show(fraction, note=speed)

        style = media.Style(size=choice.size, font=choice.font,
                            look=choice.look)
        # "מהיר" פורץ את הסולם האוטומטי, שהוא HEVC בלבד: H.264 מקודד
        # מהר בהרבה ומנגן בכל מקום, במחיר קובץ גדול יותר.
        #
        # "איכותי" ממופה ל-fast265 ולא ל-balanced. נמדד על 1080p עם
        # כתוביות, אותו CRF 23: superfast נותן 1.40x ו-veryfast רק
        # 1.06x — שליש מהמהירות תמורת הפרש איכות שאינו נראה לעין.
        # ה-preset הוא מנוף גדול יותר מה-CRF, ש-30 מול 23 עולה 14%
        # בלבד, ולכן אפשר להחזיק גם איכות וגם מהירות
        # "איכותי" הצביע על fast265, כלומר x265 ב-superfast ו-CRF 22.
        # זה היה הפרופיל המהיר שבין ה-HEVC, לא האיכותי שבהם
        profile = {"מהיר": "fast", "איכותי": "quality"}.get(choice.speed, "")
        # תקרת גודל שהמנהל בחר: "cap:<MB>:<פרופיל בסיס>". האיכות נשארת
        # של הפרופיל, ורק קצב הסיביות נחסם כך שהקובץ לא יעבור את התקרה
        limit = str(getattr(choice, "limit", "") or "")
        size_pick = await fullsize.take(work)
        # תקרה קטנה יותר שכבר נבחרה בהגדרות נשארת
        if size_pick == fullsize.CAPPED and not (limit.isdigit() and int(limit) > 0):
            limit = str(fullsize.CAP_GB)
        if limit.isdigit() and int(limit) > 0:
            profile = f"cap:{int(limit) * 1000}:{profile or 'quality'}"
        # [EARLY_UPLOAD] הסרט עולה בזמן שהוא נצרב
        with earlyup.session(bool(config.UPLOAD_VIA_ACCOUNT)) as early, \
                media.full_size(size_pick != fullsize.SMALL):
            await media.burn(source, srt_path, dst, on_progress=on_burn,
                             style=style, profile=profile,
                             track=getattr(choice, "track", 0) or 0)
        # [UNSENT] הצריבה הצליחה. מכאן הקובץ נמחק רק אחרי שנמסר
        burned_caption = _with_name("🔥 וידאו עם כתוביות צרובות", work)
        held, dst = await unsent.hold(chat_id, dst, burned_caption)
        # [NAMING] אחרי שהסרט שמור, כדי שההמתנה לשם לא תסכן אותו
        named = await naming.settle(
            work, lambda text: screen.show(text, force=True))
        if named:
            _names[str(work)] = named
            burned_caption = _with_name("🔥 וידאו עם כתוביות צרובות", work)
            dst = (unsent.rename(held, dst, named, burned_caption) if held
                   else naming.rename(dst, named))
        info = await media.probe(dst)
        stream = next((s for s in info.get("streams", [])
                       if s.get("codec_type") == "video"), {})
        megabytes = dst.stat().st_size / 1048576
        await screen.show(f"📤 שולח {megabytes:.0f}MB…", force=True)

        # דופק להעלאה. השליחה היא קריאה אחת לשרת המקומי, ואין ממנה
        # דיווח בייטים — אבל קובץ של כמה ג'יגה לוקח דקות, וההודעה
        # הקפואה "שולח…" לא נבדלת משירות שמת. שעון רץ כן נבדל
        async def beat() -> None:
            began = time.monotonic()
            while True:
                await asyncio.sleep(config.BOT_EDIT_EVERY)
                waited = int(time.monotonic() - began)
                # אין כאן התקדמות אמיתית: השרת המקומי קורא את הקובץ
                # מהדיסק בקריאה אחת. לפחות שהגודל והשעון יהיו תמיד שם
                await screen.show(
                    f"📤 שולח {megabytes:.0f}MB · "
                    f"{waited // 60}:{waited % 60:02d} · דרך השרת המקומי",
                    force=True)

        # הדופק מופעל רק במסלול הבוט, ובכוונה. מסלול החשבון מדווח
        # בייטים אמיתיים — כמה מתוך כמה, אחוז, קצב וזמן נותר — והדופק
        # דרס אותו כל כמה שניות בהודעה כללית שגם אינה נכונה יותר
        # ("דרך השרת המקומי" כשהמסירה בכלל עוברת בחשבון). המשתמש ראה
        # את ההתקדמות האמיתית מהבהבת ונעלמת
        pulse = None
        try:
            # [AUTO_COVER] תמונה שנשלחה תוך כדי הצריבה, אחרי שהעבודה
            # כבר נעלה את התמונה שלה. נלקחת רק כשאין בצ'אט עבודה אחרת
            # שעוד מחכה לתמונה — אחרת זו התמונה של הסרט הבא
            if ((chosen_poster is None or not chosen_poster.exists())
                    and not _prelock.get(int(chat_id))
                    and int(chat_id) in _cover):
                chosen_poster = _cover.pop(int(chat_id))
                chosen_full = _cover_full.pop(int(chat_id), None)
                log.info("תצוגה מקדימה: תמונה שנשלחה תוך כדי הצריבה")
            # תמונה שהמשתמש שלח גוברת על פריים מהסרטון
            poster, full_cover = chosen_poster, chosen_full
            unsent.add_cover(held, full_cover)
            if poster is not None and poster.exists():
                log.info("תצוגה מקדימה: תמונה שהמשתמש שלח")
            else:
                poster = await media.poster(dst, work)
            # המסירה עוברת בחשבונות ולא בבוט. קודם זה היה תלוי בגודל:
            # מעל תקרת הבוט דרך האחסון, ומתחתיה דרך הבוט — שני מסלולים
            # שונים לאותה פעולה, כלומר שני מקומות שבהם משהו יכול
            # להישבר. החשבון עובד בשני המקרים, ולכן הוא ראשון תמיד,
            # והבוט נשאר גיבוי. UPLOAD_VIA_ACCOUNT=0 מחזיר את ההתנהגות
            # הקודמת
            size_gb = dst.stat().st_size / 1024 ** 3
            big = dst.stat().st_size > localbot.MAX_BYTES
            relayed = False
            if config.UPLOAD_VIA_ACCOUNT or big:
                log.info("מוסר %.2fGB דרך ערוץ האחסון (חשבון)", size_gb)
                relayed = await _relay_video(chat_id, dst, info, stream,
                                             poster, screen, full_cover,
                                             caption=burned_caption)
                if not relayed and big:
                    raise RuntimeError(
                        f"{size_gb:.2f}GB מעל תקרת הבוט, והמסירה דרך ערוץ "
                        "האחסון לא זמינה. ודא ש-STORAGE_CHAT מוגדר "
                        "ושחשבון המשתמש חבר בערוץ.")
                if not relayed:
                    log.warning("מסלול החשבון לא זמין — נופלים לבוט")
            if not relayed:
                pulse = asyncio.create_task(beat())
                _delivered[int(chat_id)] = await localbot.send_video(
                    chat_id, dst, caption=burned_caption,
                    duration=int(float(info.get("format", {}).get("duration", 0) or 0)),
                    width=int(stream.get("width", 0) or 0),
                    height=int(stream.get("height", 0) or 0),
                    thumb=poster, cover=full_cover)
            unsent.drop(held)
            held = ""
        finally:
            if pulse is not None:
                pulse.cancel()
        await _sharpen_cover(chat_id, full_cover)
        # [ONE_MESSAGE] בלי כפתור "עצור" על עבודה שהסתיימה
        screen.buttons = ""
        await screen.show("✅ הסתיים — הסרטון נשלח למטה", force=True)
    except asyncio.CancelledError:
        log.warning("הצריבה בוטלה")
        if asyncio.current_task() in _user_stopped:
            unsent.drop(held)
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("הצריבה בבוט נכשלה")
        screen.buttons = ""
        await screen.show(f"❌ {exc}", force=True)
        if held:
            await unsent.failed(chat_id, held)
    finally:
        if early is not None:
            early.cancel()               # אחרי מסירה זה לא עושה כלום
        release(chat_id)
        # רק התמונה של העבודה הזאת. התמונה של הסרט הבא בתור, אם כבר
        # נשלחה, שייכת לו — קודם היא נמחקה כאן
        if chosen_poster is not None:
            shutil.rmtree(chosen_poster.parent, ignore_errors=True)
        if not _live(int(chat_id)):
            _cover_wait.discard(int(chat_id))
        _forget_job(work)
        pipeline.cleanup(work)


# שאלת קרדיט פתוחה לכל צ'אט: Future שמקבל כן/לא מהכפתור
_credit_ask: dict[int, asyncio.Future] = {}


def answer_credit(chat_id, yes: bool) -> bool:
    """תשובה מהכפתור. מחזיר האם הייתה שאלה פתוחה."""
    waiting = _credit_ask.get(int(chat_id))
    if waiting is None or waiting.done():
        return False
    waiting.set_result(bool(yes))
    return True


async def _maybe_credit(chat_id, source: Path, work: Path, screen) -> Path:
    """קרדיט אישי בפתיחה, למי שיש לו (config.USER_CREDITS) — אם ירצה.

    נשאל אחרי שההורדה הסתיימה. "כן": רק הפתיחה מקודדת מחדש עם הקרדיט,
    באותו קודק כמו המקור, והשאר מועתק כמו שהוא — כמו בהחלפת שמע,
    אבל השמע המקורי נשאר. "לא", או בלי תשובה: עולה כמו שהוא
    """
    text = credits.text_for_download(chat_id)
    if not text:
        return source
    possible, codec = await media.credit_supported(source)
    if not possible:
        await localbot.say(
            chat_id, f"ℹ️ לסרטון הזה ({localbot.escape(codec or '?')}) אי "
                     "אפשר להוסיף קרדיט בלי לקודד את כולו — עולה כמו שהוא.")
        return source
    chat = int(chat_id)
    waiting = asyncio.get_running_loop().create_future()
    _credit_ask[chat] = waiting
    shown = "\n".join(localbot.escape(line.strip())
                      for line in text.split("|") if line.strip())
    await localbot.say(
        chat_id, "✅ <b>ההורדה הסתיימה.</b>\n\nלשים קרדיט בפתיחת הסרט?\n\n"
                 f"<i>{shown}</i>",
        buttons=localbot.keyboard([[("✍️ כן, עם קרדיט", "credit:yes")],
                                   [("⬇️ לא, כמו שהוא", "credit:no")]]))
    await screen.show("⏳ ממתין לתשובה: קרדיט או בלי", force=True)
    try:
        yes = await asyncio.wait_for(waiting, config.CREDIT_ASK_WAIT)
    except asyncio.TimeoutError:
        yes = False
        await localbot.say(chat_id, "⌛ לא הגיעה תשובה — עולה בלי קרדיט.")
    finally:
        _credit_ask.pop(chat, None)
    if not yes:
        return source
    out = work / "credited.mp4"

    async def progress(line: str) -> None:
        await screen.show(line, force=True)

    sound = source if await media.has_audio(source) else None
    try:
        await media.replace_audio(source, sound, out, on_progress=progress,
                                  credit_text=text)
    except Exception as exc:  # noqa: BLE001 — בלי קרדיט עדיף על סרטון שבור
        log.exception("הוספת הקרדיט האישי נכשלה")
        out.unlink(missing_ok=True)
        await localbot.say(chat_id, "⚠️ לא הצלחתי להוסיף את הקרדיט בלי לשבור "
                                    "את הסרטון — עולה כמו שהוא, בלי קרדיט.\n"
                                    + localbot.code(str(exc)[:300]))
        return source
    log.info("קרדיט אישי נוסף ל-%s", chat)
    return out


async def _deliver_raw(chat_id, source: Path, work: Path, screen,
                       caption: str = "⬇️ הורדה מקישור",
                       like: Path | None = None) -> None:
    """מעלה את הקובץ שירד כמו שהוא: בלי קידוד, בלי כתוביות. למנהל בלבד.

    like: קובץ אחר שממנו לקחת אורך ומידות, כשאת הקובץ עצמו אי אפשר
    לבדוק. נמדד אצל המשתמש: אחרי החלפת שמע ל-xHE-AAC הבדיקה נכשלה,
    והסרטון עלה עם "0:00" — מתנגן, אבל בלי אורך ובלי מידות
    """
    info = await media.probe(source)
    if like is not None and not info.get("format", {}).get("duration"):
        info = await media.probe(like)
    stream = next((s for s in info.get("streams", [])
                   if s.get("codec_type") == "video"), {})
    # תמונה שהמשתמש שלח תוך כדי ההורדה גוברת על פריים מהסרטון, ונשלחת
    # גם כעטיפה במלוא הרזולוציה — כמו בסרטון צרוב
    named = await naming.settle(work, lambda text: screen.show(text, force=True))
    if named:
        _names[str(work)] = named
        source = naming.rename(source, named)
    caption = _with_name(caption, work)
    _forget_job(work)
    _cover_wait.discard(int(chat_id))
    poster = _cover.pop(int(chat_id), None)
    full_cover = _cover_full.pop(int(chat_id), None)
    if poster is None or not poster.exists():
        poster = await media.poster(source, work)
    else:
        log.info("הורדה בלבד עם פוסטר שהמשתמש שלח")
    size_gb = source.stat().st_size / 1024 ** 3
    log.info("הורדה בלבד: %.2fGB, %sx%s", size_gb,
             stream.get("width"), stream.get("height"))
    await screen.show(f"📤 מעלה כמו שהוא · {size_gb:.2f}GB", force=True)
    relayed = await _relay_video(chat_id, source, info, stream, poster,
                                 screen, full_cover=full_cover,
                                 caption=caption)
    if not relayed:
        if source.stat().st_size > localbot.MAX_BYTES:
            raise RuntimeError(
                f"{size_gb:.2f}GB מעל תקרת הבוט, והמסירה דרך ערוץ "
                "האחסון לא זמינה.")
        _delivered[int(chat_id)] = await localbot.send_video(
            chat_id, source, caption=caption,
            duration=int(float(info.get("format", {}).get("duration", 0) or 0)),
            width=int(stream.get("width", 0) or 0),
            height=int(stream.get("height", 0) or 0), thumb=poster,
            cover=full_cover)
    await _sharpen_cover(chat_id, full_cover)
    await screen.show("✅ הועלה", force=True)


def default_caption(path: Path) -> str:
    """כתוביות צרובות רק לקובץ עברי צרוב; שידור או קובץ אחר — בלי הטענה."""
    name = path.name.lower()
    if ".he." in name or "burn" in str(path).lower() or "צרוב" in name:
        return "🔥 וידאו עם כתוביות צרובות"
    return "🎬"


async def send_file(chat_id, raw_path: str) -> bool:
    """/sendfile נתיב [| כיתוב] — מעלה קובץ מוכן מהשרת, למנהל בלבד.

    בודק שהאורך תקין ומתקן בלי קידוד אם לא, ומעלה עם פוסטר: תמונה בשם
    cover/poster/full באותה תיקייה, אחרת פריים מהסרטון. מחזיר אם הועלה
    """
    raw_path, _, wanted = raw_path.partition("|")
    path = Path(raw_path.strip().strip("'\"")).expanduser()
    if not path.is_file():
        await localbot.say(chat_id, "❌ לא נמצא קובץ:\n" + localbot.code(str(path)))
        return False
    note = await localbot.say(chat_id, f"📦 בודק את {localbot.code(path.name)}…")
    screen = Screen(chat_id, note.get("message_id", 0))
    claim(chat_id)
    work = config.WORK_DIR / f"send-{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        info = await media.probe(path)
        listed = float(info.get("format", {}).get("duration", 0) or 0)
        real = await media.real_length(path)
        if real > 0 and abs(listed - real) > max(2.0, real * 0.01):
            await screen.show(f"🔧 האורך בקובץ {listed / 60:.0f} דק׳ במקום "
                              f"{real / 60:.0f} — מתקן בלי קידוד…", force=True)
            fixed = path.with_name(path.stem + ".fixed.mp4")
            if not await media.repair_length(path, fixed, real):
                raise RuntimeError("תיקון האורך לא הצליח — הקובץ לא נשלח")
            path = fixed
            info = await media.probe(path)
        stream = next((s for s in info.get("streams", [])
                       if s.get("codec_type") == "video"), {})
        pictures = sorted(p for p in path.parent.iterdir()
                          if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
                          and p.stem.lower().startswith(("cover", "poster", "full")))
        full_cover = pictures[0] if pictures else None
        poster = (await media.thumb_from_image(full_cover, work)
                  if full_cover else None) or await media.poster(path, work)
        size_gb = path.stat().st_size / 1024 ** 3
        await screen.show(f"📤 מעלה {size_gb:.2f}GB"
                          + (" עם הפוסטר שלך" if full_cover else ""), force=True)
        caption = wanted.strip() or default_caption(path)
        relayed = await _relay_video(chat_id, path, info, stream, poster,
                                     screen, full_cover=full_cover,
                                     caption=caption)
        if not relayed:
            if path.stat().st_size > localbot.MAX_BYTES:
                raise RuntimeError(f"{size_gb:.2f}GB מעל תקרת הבוט, והמסירה "
                                   "דרך ערוץ האחסון לא זמינה.")
            await localbot.send_video(
                chat_id, path, caption=caption,
                duration=int(float(info.get("format", {}).get("duration", 0) or 0)),
                width=int(stream.get("width", 0) or 0),
                height=int(stream.get("height", 0) or 0), thumb=poster,
                cover=full_cover)
        await screen.show("✅ הועלה", force=True)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("שליחת קובץ מהשרת נכשלה")
        await screen.show(f"❌ {localbot.escape(str(exc))}", force=True)
        return False
    finally:
        release(chat_id)
        # רק תיקיית העבודה הזמנית. הקובץ עצמו והתיקון נשארים בשרת
        shutil.rmtree(work, ignore_errors=True)


_CLOCK = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})(?:\.(\d+))?$")


def parse_clock(text: str) -> float:
    """1:36:23 / 27:19 / 27:19.5 → שניות. "סוף"/"end" → אינסוף."""
    text = text.strip()
    if text in ("סוף", "end", "הסוף"):
        return float("inf")
    found = _CLOCK.match(text)
    if not found:
        raise ValueError(f"לא הבנתי את הזמן: {text}")
    h, m, sec, frac = found.groups()
    return (int(h or 0) * 3600 + int(m) * 60 + int(sec)
            + (float("0." + frac) if frac else 0.0))


def keep_ranges(cuts: list[tuple[float, float]], total: float
                ) -> list[tuple[float, float]]:
    """הטווחים שנשארים אחרי הוצאת הטווחים שנחתכים (ממוינים וממוזגים)."""
    keep, at = [], 0.0
    for start, end in sorted((max(0.0, a), min(total, b)) for a, b in cuts):
        if end <= start:
            continue
        if start > at + 0.05:
            keep.append((at, start))
        at = max(at, end)
    if total - at > 0.05:
        keep.append((at, total))
    return keep


def parse_cut(text: str) -> tuple[str, list[tuple[float, float]], str]:
    """'/cut נתיב 0:00-1:00 27:19-30:19 1:36:23-סוף | כיתוב' → (נתיב, טווחים, כיתוב)."""
    body, _, caption = text.partition("|")
    words = body.split()
    ranges, path_words = [], []
    for word in words:
        if "-" in word and _CLOCK.match(word.split("-", 1)[0].strip() or "x"):
            a, b = word.split("-", 1)
            start, end = parse_clock(a), parse_clock(b)
            if end <= start:
                raise ValueError(f"טווח הפוך: {word}")
            ranges.append((start, end))
        elif not ranges:
            path_words.append(word)
        else:
            raise ValueError(f"לא הבנתי: {word}")
    if not path_words or not ranges:
        raise ValueError("צריך נתיב ולפחות טווח אחד")
    return " ".join(path_words), ranges, caption.strip()


async def cut_file(chat_id, text: str) -> None:
    """/cut — מוציא פרסומות וקטעים מיותרים בלי קידוד, ומעלה.

    כל טווח שנכתב נחתך החוצה; השאר מחובר כמו שהוא. אם נחתכה הפתיחה
    (ושם יושב הקרדיט), הקרדיט נוסף מחדש — רק הפתיחה מקודדת. התוצאה
    נשמרת ליד המקור בשם ‎<שם>.cut.mp4‎, והמקור לא נוגע"""
    credits.use(chat_id)
    try:
        raw, cuts, caption = parse_cut(text)
    except ValueError as exc:
        await localbot.say(chat_id, f"❌ {localbot.escape(str(exc))}\n\n{CUT_HELP}")
        return
    src = Path(raw.strip("'\"")).expanduser()
    if not src.is_file():
        await localbot.say(chat_id, "❌ לא נמצא קובץ:\n" + localbot.code(str(src)))
        return
    note = await localbot.say(chat_id, f"✂️ חותך את {localbot.code(src.name)}…")
    screen = Screen(chat_id, note.get("message_id", 0))
    claim(chat_id)
    work = config.WORK_DIR / f"cut-{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    dst = src.with_name(src.stem + ".cut.mp4")
    try:
        info = await media.probe(src)
        total = float(info.get("format", {}).get("duration", 0) or 0)
        if total <= 0:
            raise RuntimeError("לא הצלחתי לקרוא את אורך הקובץ")
        keep = keep_ranges(cuts, total)
        if not keep:
            raise RuntimeError("הטווחים מכסים את כל הקובץ")
        pieces = []
        for n, (start, end) in enumerate(keep):
            piece = work / f"s{n}.ts"
            await media._run(["ffmpeg", "-nostdin", "-y", "-ss", f"{start:.3f}",
                              "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
                              "-c", "copy", "-t", f"{end - start:.3f}",
                              "-avoid_negative_ts", "make_zero", str(piece)])
            pieces.append(piece)
        joined = work / "joined.mkv"
        await media._run(["ffmpeg", "-nostdin", "-y", "-i",
                          "concat:" + "|".join(str(p) for p in pieces),
                          "-map", "0", "-c", "copy", str(joined)])
        if keep[0][0] > 0.05:
            await screen.show("🎬 מוסיף את הקרדיט לפתיחה…", force=True)
            sound = joined if await media.has_audio(joined) else None
            await media.replace_audio(joined, sound, dst)
        else:
            await media._run(["ffmpeg", "-nostdin", "-y", "-i", str(joined),
                              "-map", "0", "-c", "copy", "-movflags", "+faststart",
                              str(dst)])
        length = sum(b - a for a, b in keep)
        await screen.show(f"✂️ נחתכו {len(cuts)} קטעים · נשארו {int(length // 60)}:{int(length % 60):02d}\n"
                          + localbot.code(str(dst)), force=True)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("חיתוך נכשל")
        await screen.show(f"❌ {localbot.escape(str(exc))}", force=True)
        return
    finally:
        release(chat_id)
        shutil.rmtree(work, ignore_errors=True)
    await send_file(chat_id, str(dst) + (f" | {caption}" if caption else ""))


CUT_HELP = ("שימוש: <code>/cut /נתיב/לקובץ.mp4 0:00-1:00 27:19-30:19 1:36:23-סוף</code>\n"
            "כל טווח נחתך החוצה (פרסומות, פתיחה, סוף). אפשר להוסיף בסוף "
            "<code>| כיתוב</code>. בלי קידוד — דקות ספורות, והמקור נשאר.")


# [FILE_NAME] שם הקובץ המקורי לכל עבודה (לפי תיקיית העבודה), כדי שהכיתוב
# יגיד איזה פרק זה. בלעדיו עשרה פרקים של סדרה חזרו עם אותו כיתוב בדיוק
_names: dict[str, str] = {}
# [CREDIT_PIN] תיקיית עבודה → הקרדיט שננעל לה כשהסרט נשלח
_credit_at: dict[str, str] = {}
_GENERIC = {"link", "source", "video", "file", "movie", ""}


def _remember_name(work: Path, *names: str) -> None:
    for name in names:
        stem = Path(name or "").stem.strip()
        if stem.lower() not in _GENERIC and not stem.lower().startswith("source"):
            _names[str(work)] = stem
            return


def _with_name(caption: str, work: Path) -> str:
    name = _names.get(str(work), "")
    if not name:
        return caption
    return f"{caption}\n📁 {name}"[:1000]


# [SHARP_COVER] ההודעה האחרונה שנמסרה לכל צ'אט (מהבוט או מהעברה)
_delivered: dict[int, dict] = {}


async def _sharpen_cover(chat_id, full_cover) -> None:
    """[SHARP_COVER] שולח שוב את הסרטון שנמסר, לפי file_id, עם התמונה ששלח
    המשתמש כתצוגה מקדימה — ומוחק את ההודעה הקודמת.

    זה בדיוק מה שהמשתמש עשה ידנית אחרי כל צריבה: התמונה שיוצאת
    מההעלאה (ובמיוחד אחרי העברה מערוץ האחסון) מטושטשת, ו"רק להחליף
    תמונת תצוגה" — sendVideo לפי file_id עם cover — מוציא אותה חדה.
    התמונה המוטמעת (thumbnail) נשארת בקובץ כמו קודם, ולכן גם מי
    שמעביר את הסרטון הלאה הלאה, ושם ה-cover נשבר, עדיין רואה אותה.
    כל כשל כאן רך: הסרטון כבר אצל המשתמש"""
    got = _delivered.pop(int(chat_id), None) or {}
    if not config.SHARP_COVER or not full_cover or not Path(full_cover).exists():
        return
    item = got.get("video") or {}
    file_id = item.get("file_id", "")
    if not file_id:
        log.info("תצוגה חדה: אין file_id של סרטון בהודעה שנמסרה — מדלג")
        return
    fields = {"chat_id": str(chat_id), "video": file_id,
              "supports_streaming": "true",
              "cover": localbot._to_container(Path(full_cover))}
    staged_cover = Path(full_cover)
    if got.get("caption"):
        fields["caption"] = got["caption"]
        if got.get("caption_entities"):
            fields["caption_entities"] = json.dumps(got["caption_entities"],
                                                    ensure_ascii=False)
    try:
        await localbot.call("sendVideo", read=120.0, **fields)
    except Exception as exc:  # noqa: BLE001
        log.warning("תצוגה חדה נכשלה (%s) — נשאר הסרטון הראשון", exc)
        return
    finally:
        localbot.clear_outbox(staged_cover)
    log.info("תצוגה חדה: הסרטון נשלח שוב עם התמונה במלוא האיכות")
    if got.get("message_id"):
        try:
            await localbot.call("deleteMessage", read=30.0,
                                chat_id=str(chat_id),
                                message_id=str(got["message_id"]))
        except Exception as exc:  # noqa: BLE001
            log.info("מחיקת ההודעה הקודמת נכשלה: %s", exc)


async def _relay_video(chat_id, dst: Path, info: dict, stream: dict,
                       thumb, screen: "Screen", full_cover=None,
                       caption: str = "🔥 וידאו עם כתוביות צרובות") -> bool:
    """מעלה מחשבון משתמש לערוץ האחסון, והבוט מעביר משם. מחזיר הצלחה.

    לבוט יש תקרת העלאה קשיחה, ומעליה הוא פשוט מסרב — "נדרש חשבון
    Premium". זו אינה גזירה: התשתית לעקוף אותה קיימת מזמן ופשוט לא
    הייתה מחוברת למסלול הזה.

    חשבון משתמש אינו יכול לכתוב לצ'אט פרטי שבין אדם לבוט, ולכן הוא
    מעלה לערוץ האחסון — שם הוא חבר — והבוט מעביר משם למשתמש. העברה
    אינה העלאה, ולכן תקרת הבוט אינה חלה עליה כלל. זה המבנה שבו
    בוטים מוסרים קבצים גדולים, וזה בדיוק הכיוון ההפוך להורדה
    """
    size = dst.stat().st_size
    user, which = botapi.uploader(size, botapi.premium())
    # המזהה עצמו ולא רק שם התפקיד: נמדד שבערוץ ההודעה נראתה כאילו
    # עלתה מה-Premium בעוד הלוג אמר "רגיל". רק המזהה מכריע
    try:
        who = (await user.get_me()).id if user is not None else "אין"
    except Exception:  # noqa: BLE001
        who = "?"
    log.info("העלאה: %.2fGB ← חשבון %s (id=%s)", size / 1024 ** 3, which, who)
    order = await accounts.upload_order(user, which, size)
    # [EARLY_UPLOAD] החשבון שהסרט כבר אצלו קודם, אם מותר לו הגודל הסופי
    ahead = earlyup.client_for(dst)
    order.sort(key=lambda item: ahead is None or item[0] is not ahead[0])
    for client, name in order:
        if await _relay_with(client, name, chat_id, dst, info, stream,
                             thumb, screen, full_cover, caption):
            return True
        log.warning("ההעלאה מחשבון %s לא הצליחה — עוברים לבא בתור", name)
    if which != "רגיל" or botapi.premium() is None:
        return False
    # החשבון הרגיל נכשל — לרוב כי אינו חבר בערוץ האחסון. קודם זה נפל
    # ישר לבוט, בלי שום סימן, ונראה כאילו הרגיל פשוט לא מעלה כלום
    log.warning("ההעלאה מהחשבון הרגיל נכשלה — מנסה מחשבון Premium")
    return await _relay_with(botapi.premium(), "Premium", chat_id, dst,
                             info, stream, thumb, screen, full_cover,
                             caption)


async def _relay_with(user, which: str, chat_id, dst: Path, info: dict,
                      stream: dict, thumb, screen: "Screen", full_cover,
                      caption: str) -> bool:
    """מעלה מחשבון אחד מסוים לערוץ האחסון, והבוט מעביר. מחזיר הצלחה."""
    size = dst.stat().st_size
    if user is None or not config.STORAGE_CHAT:
        log.info("אין מסלול אחסון להעלאה (חשבון=%s, ערוץ=%s)",
                 which if user else "אין", config.STORAGE_CHAT or "לא הוגדר")
        return False
    try:
        where = await botapi.storage(user)
        if where is None and await accounts.admit(user):
            where = await botapi.storage(user)
    except Exception as exc:  # noqa: BLE001
        log.warning("ערוץ האחסון לא נפתר (%s) — אין מסירה גדולה", exc)
        return False
    if where is None:
        return False
    if not await accounts.can_post(user):
        log.warning("חשבון %s בערוץ האחסון בלי הרשאת פרסום — לא מעלה", which)
        return False

    began = time.monotonic()

    # שלושה ארגומנטים ל-fastio.upload ושניים ל-progress_callback של
    # טלתון. הערה אופציונלית מספקת את שניהם
    async def on_upload(done, total, note: str = "") -> None:
        elapsed = max(0.1, time.monotonic() - began)
        # כמה מתוך כמה, תמיד. אחוז לבדו אינו אומר אם נשארו 40 מגה
        # או 2 ג'יגה, ועל קובץ גדול זה כל ההבדל
        rate = done / elapsed / 1048576
        left = (total - done) / 1048576 / rate if rate > 0.01 else 0
        parts = [f"{done / 1048576:.0f}/{total / 1048576:.0f}MB",
                 f"{done * 100 // max(1, total)}%",
                 f"{rate:.1f}MB/s",
                 f"{int(elapsed) // 60}:{int(elapsed) % 60:02d}"]
        if left > 1:
            parts.append(f"נותרו ~{int(left) // 60}:{int(left) % 60:02d}")
        if note:
            parts.append(note)
        await screen.show(f"📤 מעלה (חשבון {which}) · " + " · ".join(parts))

    seconds = float(info.get("format", {}).get("duration", 0) or 0)
    attributes = fastio.video_attributes(
        dst, seconds, int(stream.get("width", 0) or 0),
        int(stream.get("height", 0) or 0))
    # parse_mode=None: שם קובץ עם __ או ** לא יהפוך לעיצוב
    common = dict(caption=caption, parse_mode=None,
                  supports_streaming=True, attributes=attributes,
                  thumb=str(thumb) if thumb else None)
    async def with_cover(handle):
        """שולח עם תמונת עטיפה במלוא הרזולוציה, או None אם אי אפשר.

        ‏video_cover ב-MTProto מקבל InputPhoto — תמונה שהועלתה כתמונה
        מלאה — ולכן הוא אינו כפוף לתקרת 320 הפיקסלים ו-200KB שחלה על
        thumbnail. זו הדרך היחידה להציג פוסטר חד, וזה בדיוק ההבדל
        שנראה בין הבוט שלנו לערוצים אחרים.

        עטוף בכשל רך בכוונה: שדה שאינו נתמך בשרת או בגרסה אינו שווה
        סרט שלא נמסר אחרי ארבעים דקות צריבה
        """
        if not full_cover or not Path(full_cover).exists():
            return None
        try:
            from telethon.tl import functions as tl, types as tt
            picture = await user.upload_file(str(full_cover))
            answer = await user(tl.messages.UploadMediaRequest(
                peer=where, media=tt.InputMediaUploadedPhoto(file=picture)))
            photo = answer.photo
            parcel = tt.InputMediaUploadedDocument(
                file=handle, attributes=attributes,
                # הורדה בלבד מעלה גם mkv ו-webm כמו שהם
                mime_type={".mkv": "video/x-matroska", ".webm": "video/webm"}
                .get(dst.suffix.lower(), "video/mp4"),
                thumb=await user.upload_file(str(thumb)) if thumb else None,
                video_cover=tt.InputPhoto(
                    id=photo.id, access_hash=photo.access_hash,
                    file_reference=photo.file_reference),
            )
            out = await user.send_file(
                where, parcel, caption=common["caption"], parse_mode=None)
            log.info("עטיפה במלוא הרזולוציה נשלחה (%dKB)",
                     Path(full_cover).stat().st_size // 1024)
            return out
        except Exception as exc:  # noqa: BLE001 — נופלים למסלול הרגיל
            log.warning("שליחת עטיפה מלאה נכשלה (%s: %s) — "
                        "ממשיכים עם תצוגה מקדימה רגילה",
                        type(exc).__name__, exc)
            return None

    try:
        async def finishing(done, total, note: str = "") -> None:
            await screen.show(
                f"📤 משלים העלאה · {done / 1048576:.0f}/"
                f"{total / 1048576:.0f}MB אחרונים · {note}")

        sent = None
        handle = await earlyup.claim(user, dst, on_progress=finishing)
        if handle is not None:
            try:
                sent = (await with_cover(handle)
                        or await user.send_file(where, handle, **common))
                got_size = getattr(getattr(sent, "file", None), "size", size)
                if got_size and got_size != size:
                    sent = None
                    raise RuntimeError(f"התקבלו {got_size} בתים מתוך {size}")
            except Exception as exc:  # noqa: BLE001 — חלק שפג אצל טלגרם
                log.warning("ההעלאה המוקדמת לא התקבלה (%s: %s) — מעלה "
                            "מחדש", type(exc).__name__, exc)
        if sent is None:
            handle = await fastio.upload(user, dst, on_progress=on_upload)
            sent = await with_cover(handle) if handle is not None else None
        if sent is not None:
            pass
        elif handle is not None:
            sent = await user.send_file(where, handle, **common)
        else:
            # המסלול האיטי — שיראו את זה על המסך ולא יחשבו שזה המהיר
            async def single(done, total):
                await on_upload(done, total, "חיבור יחיד")
            sent = await user.send_file(where, str(dst),
                                        progress_callback=single, **common)
        await screen.show("📨 מעביר אליך…", force=True)
        got = await localbot.forward(chat_id, config.STORAGE_CHAT, sent.id)
        _delivered[int(chat_id)] = got if isinstance(got, dict) else {}
    except Exception as exc:  # noqa: BLE001 — הקורא יודיע למשתמש
        log.warning("המסירה דרך האחסון נכשלה (%s: %s)",
                    type(exc).__name__, exc)
        return False
    log.info("נמסר דרך האחסון: %.2fGB מחשבון %s ב-%.0f שניות",
             size / 1024 ** 3, which, time.monotonic() - began)
    return True


def waiting_for(chat_id) -> bool:
    """האם העבודה בצ'אט הזה ממתינה לקובץ כתוביות מהמשתמש."""
    return int(chat_id) in _waiting


def install() -> None:
    """מחבר את הבוט לנהג הזה."""
    # תהליך חדש: אין עבודות. קובץ שנשאר מהתהליך הקודם אינו אמת
    _jobs.clear()
    _publish()
    botmenu.on_choice = run
    botmenu.on_stop = stop
    botmenu.on_subtitle = take_subtitle
    botmenu.on_waiting = waiting_for
    botmenu.on_cover = take_cover
    botmenu.on_credit = answer_credit
    botmenu.on_wanting_cover = wanting_cover
    botmenu.on_loose_photo = hold_photo
    botmenu.on_take_loose = take_loose
    botmenu.on_studio = take_studio
    botmenu.on_audio = take_audio
    botmenu.on_live_cover = take_live_cover
    botmenu.on_wanting_audio = wanting_audio
    botmenu.on_sendfile = send_file
    botmenu.on_cut = cut_file
