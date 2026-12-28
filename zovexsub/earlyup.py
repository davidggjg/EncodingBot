"""[EARLY_UPLOAD] מעלים את הסרט לטלגרם בזמן שהוא עוד נצרב.

כך עובדים הבוטים שבהם "ההעלאה לוקחת שניות": היא אינה מהירה יותר, היא פשוט
קרתה קודם. התיעוד של טלגרם מתיר זאת במפורש (core.telegram.org/api/files,
"Streamed uploads"): כל חלק עולה ברגע שהמקודד הוציא אותו, עם
file_total_parts=-1 כל עוד הגודל הסופי לא ידוע. האפליקציה הרשמית לאנדרואיד
עושה את אותו הדבר בזמן המרת סרטון (FileUploadOperation: uploadFirstPartLater).

שני תנאים שהקוד כאן דואג להם:

* מה שעלה לא משתנה. ב-mp4 האינדקס (moov) וגודל המידע נכתבים בסוף, לתחילת
  הקובץ. לכן media שומר להם מקום קבוע בהתחלה, והחלקים שמכסים אותו (hold)
  עולים אחרונים.
* חלקים שעלו נשמרים אצל טלגרם "בין כמה דקות לכמה שעות". לכן לא מתחילים
  בתחילת צריבה ארוכה אלא כשנשארו לה פחות מ-EARLY_UPLOAD_WINDOW דקות.

כל תקלה כאן מבטלת את ההעלאה המוקדמת בלבד: הקובץ השלם על הדיסק, והמסלול
הרגיל מעלה אותו כמו תמיד.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
import time
from pathlib import Path

from telethon.errors import FloodWaitError
from telethon.tl import functions, types

from . import accounts, botapi, config, fastio

log = logging.getLogger(__name__)

PART = fastio.PART
# כמה זמן בין בדיקות אם הקובץ גדל
POLL = 1.0

_current: contextvars.ContextVar["Early | None"] = contextvars.ContextVar(
    "early_upload", default=None)
# (התקן, inode) → העלאה. השם של הסרט משתנה ב-unsent וב-naming, הקובץ לא
_ready: dict[tuple[int, int], "Early"] = {}


def current() -> "Early | None":
    return _current.get()


def _key(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_dev, stat.st_ino


class Early:
    """העלאה אחת. media מדווח מתי יש קובץ, כמה נשאר, ומתי הוא סופי."""

    def __init__(self) -> None:
        self.file_id = int.from_bytes(os.urandom(8), "big", signed=True)
        self.landed: set[int] = set()
        self.client = None
        self.which = ""
        self.hold = 0                    # חלקים בהתחלה שעוד ישתנו
        self.size = 0                    # 0 = הקובץ עוד גדל
        self.handle = -1
        self.key: tuple[int, int] | None = None
        self.task: asyncio.Task | None = None
        self.failed = ""
        self.tail = 0                    # כמה נשאר להעלות כשהקובץ נסגר
        self._closing = False
        self._final = asyncio.Event()
        self._next = 0
        self._again: list[int] = []      # חלקים שהחיבור שלהם נפל
        self._sealed_at = 0              # כמה חלקים עלו עד שהקובץ נסגר
        self._on_progress = None

    # ---- הצד של media ----
    def open(self, path: Path, reserved: int, estimate: float) -> None:
        """הקובץ נכתב ל-path. מתחיל להעלות ברקע, פעם אחת בלבד."""
        if self.task is not None or self.failed:
            return
        self.handle = os.open(path, os.O_RDONLY)
        # +1: כותרת ה-mdat יושבת מיד אחרי המקום השמור, וגם היא מתעדכנת בסוף
        self.hold = reserved // PART + 2
        self._next = self.hold
        self.task = asyncio.create_task(self._run(int(estimate)))

    def seal(self, path: Path) -> None:
        """הקובץ סופי ועבר בדיקה: אפשר להשלים גם את ההתחלה."""
        if self.task is None or self.failed:
            return
        self.size = os.fstat(self.handle).st_size
        self.key = _key(path)
        self._sealed_at = len(self.landed)
        self.tail = max(0, self.size - self._sealed_at * PART)
        if self.key is not None:
            _ready[self.key] = self
        self._final.set()

    def cancel(self, why: str = "") -> None:
        if why and self.task is not None and not self.failed:
            log.info("ההעלאה המוקדמת בוטלה (%s) — הסרט יעלה כרגיל", why)
        self.failed = self.failed or why or "בוטל"
        if self.key is not None:
            _ready.pop(self.key, None)
        if self.task is not None and not self.task.done():
            self.task.cancel()
        elif self.handle >= 0:
            self._close()

    def _close(self) -> None:
        if self.handle >= 0:
            os.close(self.handle)
            self.handle = -1

    # ---- ההעלאה ----
    async def _run(self, estimate: int) -> None:
        senders: list = []
        try:
            user, which = botapi.uploader(estimate, botapi.premium())
            if user is None or not config.STORAGE_CHAT:
                raise RuntimeError("אין חשבון או ערוץ אחסון")
            for client, name in await accounts.upload_order(user, which,
                                                            estimate):
                if client is not None and await accounts.can_post(client):
                    self.client, self.which = client, name
                    break
            if self.client is None:
                raise RuntimeError("אין חשבון שיכול לפרסם בערוץ")
            log.info("[EARLY_UPLOAD] מעלה תוך כדי הצריבה, חשבון %s",
                     self.which)
            # מעט חיבורים: הצריבה עוד רצה, והיא קובעת את הקצב ממילא
            count = max(1, min(config.EARLY_UPLOAD_CONNECTIONS,
                               config.TG_CONNECTIONS))
            # חיבור שיושב בין קטע לקטע נסגר לפעמים מהצד של טלגרם. זה לא
            # כישלון של ההעלאה: החלקים שעלו נשארים, ופותחים חיבורים חדשים
            alive: list = []
            stuck = 0                    # סבבים רצופים בלי אף חלק חדש
            while not self._final.is_set() and stuck <= config.TG_REVIVALS:
                if stuck:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self._final.wait(),
                                               min(30, 2 ** stuck))
                before = len(self.landed)
                alive = await self._many(self._feed,
                                         await self._open(count, senders))
                stuck = 0 if len(self.landed) > before else stuck + 1
            await self._final.wait()
            stuck = 0
            while stuck <= config.TG_REVIVALS:
                # הגודל ידוע: כל החיבורים, משלימים את הזנב ואת ההתחלה
                want = max(2, fastio._connections(
                    max(1, self.size - len(self.landed) * PART),
                    max(1, config.TG_CONNECTIONS)) >> stuck)
                if want > len(alive):
                    alive += await self._open(want - len(alive), senders)
                before = len(self.landed)
                if await self._rest(alive):
                    return
                stuck = 0 if len(self.landed) > before else stuck + 1
                await asyncio.sleep(min(8, 2 ** stuck - 1))
                alive = []
            raise RuntimeError("החלקים האחרונים לא עלו")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — המסלול הרגיל יעלה
            self.failed = f"{type(exc).__name__}: {exc}"
            log.warning("[EARLY_UPLOAD] נעצרה (%s) — הסרט יעלה כרגיל",
                        self.failed)
        finally:
            await fastio._close_senders(senders)
            self._close()

    async def _open(self, count: int, keep: list) -> list:
        fresh = await asyncio.wait_for(
            fastio._open_senders(self.client, self.client.session.dc_id,
                                 count), timeout=config.TG_CONNECT_TIMEOUT)
        keep += fresh
        return fresh

    @staticmethod
    async def _many(work, senders: list) -> list:
        """מריץ על כל החיבורים. מחזיר את אלה שלא נפלו."""
        jobs = [asyncio.ensure_future(work(s)) for s in senders]
        try:
            ends = await asyncio.gather(*jobs, return_exceptions=True)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
        for end in ends:
            if isinstance(end, Exception):
                log.info("[EARLY_UPLOAD] חיבור נפל: %s", type(end).__name__)
        return [s for s, end in zip(senders, ends)
                if not isinstance(end, BaseException)]

    async def _feed(self, sender) -> None:
        """עובד בזמן שהקובץ גדל: רק חלקים שלמים, ורק אחרי hold."""
        while not self._final.is_set():
            if self._again:
                await self._part(sender, self._again.pop(), -1)
                continue
            index = self._next
            if (index + 1) * PART <= os.fstat(self.handle).st_size:
                self._next += 1
                await self._part(sender, index, -1)
                continue
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._final.wait(), POLL)

    async def _rest(self, senders: list) -> bool:
        """משלים את מה שחסר. True כשהכול בטלגרם."""
        total = -(-self.size // PART)
        if total > config.TG_MAX_PARTS:
            raise RuntimeError(f"הקובץ גדול מדי ({total} חלקים)")
        # החלק האחרון חייב לעלות עם המספר הסופי, גם אם כבר עלה בלעדיו
        if not self._closing:
            self._closing = True
            self.landed.discard(total - 1)
        self._again = []
        # ההתחלה בסוף, כמו באפליקציה הרשמית
        left = [i for i in range(self.hold, total) if i not in self.landed]
        left += [i for i in range(min(self.hold, total))
                 if i not in self.landed]
        log.info("[EARLY_UPLOAD] משלים אחרי הצריבה: %d מתוך %d חלקים כבר "
                 "בטלגרם, נשארו %.0fMB", len(self.landed), total,
                 len(left) * PART / 1048576)

        async def worker(sender) -> None:
            while left:
                await self._part(sender, left.pop(0), total)
                if self._on_progress:
                    # רק מה שנשאר: השאר עלה בזמן הצריבה
                    done = (len(self.landed) - self._sealed_at) * PART
                    await self._on_progress(max(0, min(self.tail, done)),
                                            self.tail,
                                            "השאר עלה בזמן הצריבה")
        await self._many(worker, senders)
        return len(self.landed) >= total

    async def _part(self, sender, index: int, total: int) -> None:
        block = os.pread(self.handle, PART, index * PART)
        for attempt in range(1, config.TG_READ_RETRIES + 1):
            try:
                await asyncio.wait_for(self.client._call(
                    sender, functions.upload.SaveBigFilePartRequest(
                        file_id=self.file_id, file_part=index,
                        file_total_parts=total, bytes=block)),
                    timeout=config.TG_READ_TIMEOUT)
                break
            except FloodWaitError as flood:
                if attempt == config.TG_READ_RETRIES:
                    self._again.append(index)
                    raise
                await asyncio.sleep(min(float(flood.seconds) + 1,
                                        config.TG_FLOOD_MAX))
            except (ConnectionError, OSError):
                self._again.append(index)    # החיבור מת, אין טעם לחזור עליו
                raise
            except Exception:  # noqa: BLE001
                if attempt == config.TG_READ_RETRIES:
                    self._again.append(index)
                    raise
                await asyncio.sleep(min(8, 2 ** attempt))
        self.landed.add(index)


@contextlib.contextmanager
def session(on: bool = True):
    """צריבה שמתחילה בתוך ההקשר הזה תעלה תוך כדי. היציאה בשגיאה מבטלת."""
    if not on or not config.EARLY_UPLOAD:
        yield None
        return
    early = Early()
    mark = _current.set(early)
    try:
        yield early
    except BaseException:
        early.cancel("הצריבה לא הושלמה")
        raise
    finally:
        _current.reset(mark)
        if early.key is None:
            early.cancel("הקובץ הסופי הורכב בדרך אחרת")


def client_for(path: Path) -> tuple[object, str] | None:
    """החשבון שכבר מעלה את הקובץ הזה, או None."""
    early = _ready.get(_key(path) or (0, 0))
    if early is None or early.failed or early.client is None:
        return None
    return early.client, early.which


async def claim(client, path: Path, on_progress=None):
    """הקלט המוכן לשליחה אם הקובץ כבר עלה מהחשבון הזה, אחרת None."""
    key = _key(path)
    early = _ready.get(key) if key else None
    if early is None:
        return None
    if early.client is not client or early.size != path.stat().st_size:
        early.cancel("החשבון או הקובץ השתנו")
        return None
    early._on_progress = on_progress
    began = time.monotonic()
    try:
        await asyncio.shield(early.task)
    except asyncio.CancelledError:
        if not early.task.cancelled():
            early.cancel("העבודה נעצרה")
            raise
        return None
    finally:
        _ready.pop(key, None)
    total = -(-early.size // PART)
    if early.failed or len(early.landed) < total:
        return None
    log.info("[EARLY_UPLOAD] הסרט בטלגרם: %.0fMB, מתוכם %.0fMB אחרי שהצריבה "
             "נגמרה, המתנה %.1f שניות", early.size / 1048576,
             early.tail / 1048576, time.monotonic() - began)
    return types.InputFileBig(id=early.file_id, parts=total, name=path.name)


def discard(path: Path) -> None:
    """הסרט נמסר בדרך אחרת, או לא יימסר."""
    early = _ready.get(_key(path) or (0, 0))
    if early is not None:
        early.cancel("אין בה צורך")
