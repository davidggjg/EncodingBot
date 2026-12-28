"""הורדה של קובץ אחד מכמה חשבונות במקביל.

טלגרם מגבילה מהירות לכל חשבון בנפרד — אצלנו נמדד כ-5MB/s לחשבון, ולא
משנה כמה חיבורים הוא פותח. לכן מעל חשבון אחד המכפיל האמיתי הוא מספר
החשבונות: כולם רואים את אותה הודעה בערוץ האחסון, כל אחד מבקש חלקים
אחרים של אותו קובץ, והחלקים נכתבים למקומם בקובץ אחד על הדיסק.

אין חלוקה קבועה מראש. יש תור אחד משותף, ומי שפנוי לוקח את החלק הבא,
ולכן חשבון מהיר מוריד יותר וחשבון איטי לא מעכב אף אחד:

  * חשבון שטלגרם האטה (FLOOD_WAIT) מחזיר את החלק לתור ונח. השאר ממשיכים.
  * חשבון שנפל — החלקים שלו חוזרים לתור.
  * בסוף הקובץ, חלק שנתקע אצל מישהו מתבקש שוב מחשבון אחר, כדי שההורדה
    לא תחכה דקה לחלק אחרון אחד.

זה מודול נפרד בכוונה: fastio._parallel_download, המסלול של חשבון יחיד,
לא השתנה. יומן החלקים משותף לשניהם, ולכן אם משהו כאן נכשל המסלול הרגיל
ממשיך מהחלק שבו עצרנו ולא מהתחלה.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from telethon import utils
from telethon.tl import functions, types

from . import config, fastio

log = logging.getLogger(__name__)

# הורדות משותפות שרצות עכשיו: תקרת החיבורים הכוללת מתחלקת ביניהן
_active = 0

# ‏FLOOD_PREMIUM_WAIT אינו מוכר לטלתון 1.36 ומגיע כשגיאה כללית בלי
# seconds. בלי הזיהוי כאן חשבון רגיל שהואט היה נחשב לחיבור שבור
_FLOOD = re.compile(r"FLOOD_(PREMIUM_)?WAIT_?(\d+)", re.IGNORECASE)


@dataclass
class Source:
    """חשבון אחד, וההודעה כפי שהוא רואה אותה."""
    client: object
    media: object
    name: str
    # ניצול ומנוחה מדווחים בחזרה לתפריט החשבונות
    note: object = None


@dataclass
class _Lane:
    source: Source
    dc_id: int
    location: object
    senders: list = field(default_factory=list)
    got: int = 0
    until: float = 0.0
    dead: bool = False
    why: str = ""


class _Flood(Exception):
    def __init__(self, seconds: float, premium: bool):
        super().__init__(f"המתנה {seconds:.0f} שניות")
        self.seconds, self.premium = seconds, premium


def flood_of(exc: BaseException) -> tuple[float, bool] | None:
    """(שניות, האם תקרה של חשבון בלי Premium), או None כשזו שגיאה אחרת."""
    text = f"{type(exc).__name__} {getattr(exc, 'message', '')} {exc}"
    found = _FLOOD.search(text)
    seconds = getattr(exc, "seconds", None)
    if found:
        return float(seconds or found.group(2)), bool(found.group(1))
    if seconds is not None and "flood" in type(exc).__name__.lower():
        return float(seconds), "premium" in text.lower()
    return None


def _identity(media):
    """מזהה הקובץ עצמו. שני חשבונות מורידים יחד רק אם זה אותו קובץ."""
    doc = getattr(media, "document", None) or media
    return getattr(doc, "id", None), getattr(doc, "size", None)


def matching(sources: list[Source]) -> list[Source]:
    """רק מי שרואה בדיוק את הקובץ של הראשון. ערבוב היה מפיק קובץ פגום."""
    if not sources:
        return []
    want = _identity(sources[0].media)
    if want[0] is None:
        return sources[:1]
    return [s for s in sources if _identity(s.media) == want]


async def download(sources: list[Source], dst: Path, size: int,
                   on_progress=None) -> dict[str, int]:
    """מוריד מכל החשבונות יחד. מחזיר כמה בייטים ירדו בכל אחד."""
    global _active
    _active += 1
    try:
        return await _download(matching(sources), dst, size, on_progress)
    finally:
        _active -= 1


async def _download(sources, dst: Path, size: int, on_progress) -> dict[str, int]:
    part = fastio._parts(size)
    total = -(-size // part)
    marks = fastio._ledger_load(dst, size, part, total)
    if not dst.exists() or dst.stat().st_size != size:
        marks = bytearray(total)
    if not any(marks):
        with dst.open("wb") as fh:
            fh.truncate(size)

    def length(index: int) -> int:
        return min(part, size - index * part)

    done = sum(length(i) for i in range(total) if marks[i])
    waiting = collections.deque(i for i in range(total) if not marks[i])
    # חלק שבדרך ← מתי התבקש לאחרונה, ומי מחזיק אותו
    flying: dict[int, list] = {}
    finished = asyncio.Event()
    if not waiting:
        finished.set()

    lanes = []
    for source in sources:
        dc_id, location = utils.get_input_location(source.media)
        lanes.append(_Lane(source, dc_id or source.client.session.dc_id, location))
    each = max(2, min(config.TG_CONNECTIONS,
                      config.TG_SWARM_TOTAL // (max(1, _active) * len(lanes))))
    each = min(each, max(1, total))

    started = last_gain = time.monotonic()
    first_error: list[str] = []
    writes: set = set()
    unsaved = unsynced = 0
    handle = os.open(dst, os.O_WRONLY)
    loop = asyncio.get_running_loop()

    def take(lane: _Lane) -> int | None:
        """החלק הבא, או חלק שנתקע אצל חשבון אחר כשהתור כבר ריק."""
        while waiting:
            index = waiting.popleft()
            if not marks[index]:
                flying.setdefault(index, [0.0, []])
                flying[index][0] = time.monotonic()
                flying[index][1].append(lane)
                return index
        now = time.monotonic()
        late = [(at, index) for index, (at, who) in flying.items()
                if not marks[index] and lane not in who and len(who) < 3
                and now - at > config.TG_SWARM_STEAL]
        if not late:
            return None
        index = min(late)[1]
        flying[index][0] = now
        flying[index][1].append(lane)
        return index

    def release(index: int, lane: _Lane) -> None:
        """החזרת חלק שלא הגיע. נכנס לראש התור: הוא כבר מאחר."""
        entry = flying.get(index)
        if entry and lane in entry[1]:
            entry[1].remove(lane)
        if not marks[index] and (not entry or not entry[1]):
            flying.pop(index, None)
            if index not in waiting:
                waiting.appendleft(index)

    async def store(index: int, block: bytes, lane: _Lane) -> None:
        nonlocal done, last_gain, unsaved, unsynced
        if marks[index]:
            return
        # הכתיבה נרשמת, ובסיום מחכים לה: סגירת הקובץ בזמן שחוט עוד
        # כותב אליו הייתה עלולה לכתוב לקובץ אחר שקיבל את אותו מספר
        job = loop.run_in_executor(
            None, fastio.write_all, handle, block, index * part)
        writes.add(job)
        job.add_done_callback(writes.discard)
        await asyncio.shield(job)
        if marks[index]:
            return
        marks[index] = 1
        flying.pop(index, None)
        lane.got += len(block)
        done += len(block)
        last_gain = time.monotonic()
        unsaved += 1
        if unsaved >= config.TG_LEDGER_EVERY:
            unsaved = 0
            fastio._ledger_save(dst, size, part, marks)
        unsynced += len(block)
        if config.TG_SYNC_EVERY and unsynced >= config.TG_SYNC_EVERY:
            unsynced = 0
            job = loop.run_in_executor(None, fastio._flush_cache, handle, 0, 0)
            writes.add(job)
            job.add_done_callback(writes.discard)
        if done >= size:
            finished.set()

    async def request(lane: _Lane, sender, index: int) -> bytes:
        """בקשה אחת, ישר על החיבור. ‏client._call היה ישן בעצמו עד דקה
        על FLOOD_WAIT כשהחלק אצלו; כאן החלק חוזר מיד לתור."""
        try:
            reply = await asyncio.wait_for(
                sender.send(functions.upload.GetFileRequest(
                    lane.location, offset=index * part, limit=part)),
                timeout=config.TG_READ_TIMEOUT)
        except Exception as exc:
            flood = flood_of(exc)
            if flood:
                raise _Flood(*flood) from exc
            raise
        if isinstance(reply, types.upload.FileCdnRedirect):
            raise RuntimeError("טלגרם הפנה ל-CDN")
        block = bytes(reply.bytes)[:length(index)]
        if len(block) != length(index):
            raise RuntimeError(f"חלק {index} הגיע חסר ({len(block)} בייט)")
        return block

    async def puller(lane: _Lane, sender) -> None:
        strikes = 0
        while not finished.is_set() and not lane.dead:
            rest = lane.until - time.monotonic()
            if rest > 0:
                await asyncio.sleep(min(rest, 1.0))
                continue
            index = take(lane)
            if index is None:
                # התור ריק אבל חלקים עוד בדרך אצל אחרים. נשארים בכוננות:
                # אם אחד מהם ייפול, מישהו חייב לקחת את החלק שלו
                await asyncio.sleep(0.25)
                continue
            try:
                await store(index, await request(lane, sender, index), lane)
                strikes = 0
            except _Flood as flood:
                wait = flood.seconds + 1
                fresh = lane.until < time.monotonic()
                lane.until = max(lane.until, time.monotonic() + wait)
                if fresh:
                    log.warning("חשבון %s הואט ל-%.0f שניות%s — השאר ממשיכים",
                                lane.source.name, wait,
                                " (בלי Premium)" if flood.premium else "")
                    if lane.source.note:
                        lane.source.note.resting(wait, flood.premium)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                strikes += 1
                if not first_error:
                    first_error.append(f"{lane.source.name}: "
                                       f"{type(exc).__name__}: {exc}")
                log.info("חלק %d אצל %s נכשל (%s: %s)", index,
                         lane.source.name, type(exc).__name__, exc)
                if strikes >= config.TG_READ_RETRIES:
                    raise
                release(index, lane)
                await asyncio.sleep(min(4, 2 ** strikes) / 2)
            finally:
                release(index, lane)

    async def drive(lane: _Lane) -> None:
        """חשבון אחד מהפתיחה ועד הסוף. נפילה שלו אינה מפילה את האחרים."""
        for life in range(config.TG_SWARM_LIVES):
            if finished.is_set():
                return
            pulling: set = set()
            first = asyncio.Event()

            def opened(sender) -> None:
                # מתחיל למשוך מיד. פתיחה סדרתית של כל החיבורים אורכת
                # עשרות שניות, ואין סיבה שהראשונים יחכו לאחרונים
                lane.senders.append(sender)
                pulling.add(asyncio.create_task(puller(lane, sender)))
                first.set()

            opening = asyncio.create_task(fastio._open_senders(
                lane.source.client, lane.dc_id, max(2, each >> life),
                media_ok=True, on_open=opened))
            opening.add_done_callback(lambda _: first.set())
            try:
                await asyncio.wait_for(
                    first.wait(),
                    config.TG_CONNECT_TIMEOUT + fastio._media_extra())
                while True:
                    live = {t for t in pulling if not t.done()}
                    if not opening.done():
                        live.add(opening)
                    if not live:
                        break
                    await asyncio.wait(live, return_when=asyncio.FIRST_COMPLETED)
                opening.result()
            except Exception as exc:  # noqa: BLE001
                lane.why = f"{type(exc).__name__}: {exc}"
                if not first_error:
                    first_error.append(f"{lane.source.name}: {lane.why}")
                log.warning("חשבון %s לא נפתח להורדה: %s",
                            lane.source.name, lane.why)
            finally:
                # גם בביטול: אף עובד לא נשאר לרוץ אחרי שההורדה הסתיימה
                left = [t for t in (opening, *pulling) if not t.done()]
                for task in left:
                    task.cancel()
                await asyncio.gather(opening, *pulling, return_exceptions=True)
            if finished.is_set():
                return
            await asyncio.sleep(2)
        lane.dead = True
        log.warning("חשבון %s יצא מההורדה (%s)", lane.source.name,
                    lane.why or "כל החיבורים נפלו")

    def status() -> str:
        now = time.monotonic()
        live = [ln for ln in lanes if not ln.dead]
        resting = [ln for ln in live if ln.until > now]
        text = f"{len(live) - len(resting)}/{len(lanes)} חשבונות"
        if resting:
            text += f" · {len(resting)} בהמתנה"
        return text

    async def ticker() -> None:
        """המסך מתעדכן מכאן ולא מהעובדים, כדי שעריכת הודעה איטית
        לא תעכב אף חלק."""
        while not finished.is_set():
            if on_progress:
                try:
                    await on_progress(done, size, status())
                except Exception as exc:  # noqa: BLE001
                    log.debug("עדכון מסך: %s", exc)
            await asyncio.sleep(1)

    async def guard() -> None:
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            if all(ln.dead for ln in lanes):
                raise RuntimeError("כל החשבונות נפלו מההורדה")
            # כשכולם נחים לפי הוראת טלגרם זו לא תקיעה. אבל המתנה ארוכה
            # מדי עדיף להעביר הלאה, למסלול הבוט
            resting = [ln.until - now for ln in lanes if not ln.dead]
            if min(resting) > config.TG_FLOOD_MAX:
                raise RuntimeError("טלגרם האטה את כל החשבונות "
                                   f"({min(resting):.0f} שניות)")
            if min(resting) <= 0 and now - last_gain > config.TG_STALL_TIMEOUT:
                raise RuntimeError(f"ההורדה תקועה על {done * 100 // size}%")

    log.info("הורדה מ-%d חשבונות: %s · %d חיבורים לכל אחד · %d חלקים של %dKB "
             "(%.0fMB)", len(lanes), ", ".join(ln.source.name for ln in lanes),
             each, total, part // 1024, size / 1048576)
    before = done
    crew = [asyncio.create_task(drive(lane)) for lane in lanes]
    screen = asyncio.create_task(ticker())
    watch = asyncio.create_task(guard())
    goal = asyncio.create_task(finished.wait())
    try:
        await asyncio.wait([goal, watch], return_when=asyncio.FIRST_COMPLETED)
        if not finished.is_set():
            raise watch.exception() or RuntimeError("ההורדה נעצרה")
    except BaseException as exc:
        if isinstance(exc, Exception) and first_error:
            raise RuntimeError(f"{exc} · {first_error[0]}") from exc
        raise
    finally:
        tasks = [*crew, screen, watch, goal]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if writes:
            await asyncio.gather(*list(writes), return_exceptions=True)
        os.close(handle)
        if done < size:
            # היומן נשאר: המסלול הבא ממשיך מכאן
            fastio._ledger_save(dst, size, part, marks)
        await asyncio.gather(*(fastio._close_senders(ln.senders)
                               for ln in lanes), return_exceptions=True)

    if not all(marks):
        fastio._ledger_save(dst, size, part, marks)
        raise RuntimeError("חסרים חלקים בקובץ")
    fastio._ledger_clear(dst)
    spent = max(0.001, time.monotonic() - started)
    shares = {}
    for lane in lanes:
        shares[lane.source.name] = lane.got
        if lane.source.note:
            lane.source.note.moved(lane.got, spent)
    log.info("ההורדה המשותפת הסתיימה: %.0fMB ב-%.0f שניות = %.1fMB/s · %s",
             (done - before) / 1048576, spent, (done - before) / 1048576 / spent,
             " · ".join(f"{name} {got / 1048576:.0f}MB"
                        for name, got in shares.items()))
    return shares
