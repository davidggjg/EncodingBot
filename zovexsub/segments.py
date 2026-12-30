"""[SEGMENTS] הורדת סרטון במקטעים (HLS) שהגיע מדף, מכמה יציאות יחד.

למה לא yt-dlp. נמדד אצל המשתמש (28/12) על NOW:
1. הכתובת חתומה ל-IP. כשהפרוקסי החליף IP כל מקטע סורב, וההורדה עמדה
   תשע דקות. yt-dlp אינו יודע לבקש כתובת חדשה באמצע.
2. אי אפשר להמשיך אחריו: כשמורידים במקביל, המונה שהוא רושם ב-.ytdl סופר
   גם מקטעים שעוד לא נכתבו לקובץ, ובהמשך נעלם מקטע של עשר שניות בלי
   שגיאה. שוחזר בבדיקה.
3. הוא יוצא מדרך אחת. דרך חו"ל התקבלו 0.8–1.2MB/s ודרך WARP כ-3, ו-NOW
   לא עונה לשרת ישירות. WARP עצמו מפיל חלק מהפניות, ולכן יציאה שנפלה
   ממשיכה לנסות כל עוד ההורדה מתקדמת, ואינה נפסלת.

כאן כל מקטע הוא קובץ שמקבל את שמו רק כשהוא שלם. לכל יציאה כתובת משלה,
והמקטעים מחולקים בתור אחד: מי שמהיר לוקח יותר, ומי שנפסל מתחדש לבדו.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import urllib.parse
from collections import deque
from pathlib import Path

from . import config, links, media

log = logging.getLogger(__name__)

GIVE_UP = 180.0                  # בלי אף מקטע חדש, מכל היציאות יחד
RENEW_PAUSE, RENEW_LONGEST = 3.0, 20.0
CRAWL_BYTES, CRAWL_SECONDS = 8000, 20       # חיבור איטי מזה מוחלף
PART_TIMEOUT = 180.0
TICK = 2.0


class Unsupported(RuntimeError):
    """רשימה שהמוריד הזה אינו מתאים לה, ו-yt-dlp כן."""


PROBLEMS = (links.PageError, Unsupported, OSError, asyncio.TimeoutError,
            ValueError)


def _lines(text: str) -> list[str]:
    return [x.strip() for x in text.splitlines() if x.strip()]


def pick(master: str, base: str, fmt: str) -> str:
    """כתובת הרשימה באיכות שנבחרה. ריק כשזו כבר רשימת מקטעים."""
    rows = _lines(master)
    if re.search(r"^#EXT-X-MEDIA:.*TYPE=AUDIO.*URI=", master, re.M):
        raise Unsupported("שמע ברצועה נפרדת")
    found = []
    for row, after in zip(rows, rows[1:]):
        if row.startswith("#EXT-X-STREAM-INF") and not after.startswith("#"):
            high = re.search(r"RESOLUTION=\d+x(\d+)", row)
            rate = re.search(r"[:,]BANDWIDTH=(\d+)", row)
            found.append((int(high.group(1)) if high else 0,
                          int(rate.group(1)) if rate else 0, after))
    if not found:
        return ""
    limit = re.search(r"height<=(\d+)", fmt or "")
    fits = [x for x in found if not limit or x[0] <= int(limit.group(1))]
    best = max(fits) if fits else min(found)
    return urllib.parse.urljoin(base, best[2])


def parts_of(playlist: str, base: str) -> tuple[list[str], list[float]]:
    """(כתובות המקטעים, האורך של כל אחד בשניות)"""
    key = re.search(r"^#EXT-X-KEY:.*METHOD=([\w-]+)", playlist, re.M)
    if key and key.group(1) != "NONE":
        raise Unsupported("מוצפן")
    for tag in ("#EXT-X-MAP", "#EXT-X-BYTERANGE"):
        if tag in playlist:
            raise Unsupported(tag)
    if "#EXT-X-ENDLIST" not in playlist:
        raise Unsupported("שידור חי")
    urls, times, last = [], [], 0.0
    for row in _lines(playlist):
        if row.startswith("#EXTINF:"):
            last = float(re.match(r"#EXTINF:\s*([\d.]+)", row).group(1))
        elif not row.startswith("#"):
            urls.append(urllib.parse.urljoin(base, row))
            times.append(last)
    if not urls:
        raise Unsupported("רשימה ריקה")
    return urls, times


class Exit:
    """יציאה אחת לרשת, עם הכתובות שנחתמו עבורה."""

    def __init__(self, job: "Job", way: str):
        self.job, self.way = job, way
        self.name = links._named(way) if way else "הדרך שנפתחה"
        self.urls: list[str] = []
        self.times: list[float] = []
        self.route = links.Route()
        self.turn = 0                       # איזו כתובת בשימוש
        self.empty = 0                      # חידושים ברצף בלי מקטע
        self.bad = 0                        # כישלונות ברצף
        self.got = self.renewed = 0
        self.dead = self.why = ""
        self.lock = asyncio.Lock()
        # [HOME] האינטרנט של המשתמש איטי מקו של שרת
        self.home = bool(way) and way == config.FETCH_PROXY_HOME
        self.lanes = (max(1, config.FETCH_HOME_CONNECTIONS) if self.home
                      else job.lanes)

    async def open(self) -> None:
        video, route, body = await links.open_page(self.job.page, self.way)
        chosen = pick(body, video, self.job.fmt)
        if chosen:
            code, body = await links._again(chosen, route)
            if code != 200:
                raise links.PageError(f"HTTP {code}")
            video = chosen
        self.urls, self.times = parts_of(body, video)
        self.route = route
        self.turn += 1

    async def renew(self, turn: int, why: str) -> None:
        """כתובת חדשה, פעם אחת לכל העובדים שנכשלו על אותה כתובת."""
        async with self.lock:
            if self.dead or self.turn != turn:
                return
            while True:                     # Job עוצר כשאין התקדמות
                self.empty += 1
                await asyncio.sleep(min(RENEW_LONGEST,
                                        RENEW_PAUSE * (self.empty - 1)))
                try:
                    await self.open()
                except PROBLEMS as exc:
                    self.why = why = str(exc) or type(exc).__name__
                    if self.empty == 1:
                        log.info("[SEGMENTS] %s לא נפתח: %s", self.name, why)
                    continue
                if self.times != self.job.times:
                    self.dead = "רשימה אחרת"
                    log.warning("[SEGMENTS] %s מסר רשימה אחרת", self.name)
                    return
                self.renewed += 1
                self.bad = 0
                log.info("[SEGMENTS] %s: כתובת חדשה (%s)", self.name, why)
                return

    async def fetch(self, index: int, copy: int) -> tuple[bool, str]:
        target = self.job.file(index)
        temp = target.with_suffix(f".{copy}.part")
        proxy = {links.DIRECT: "", "": ""}.get(self.route.proxy,
                                               self.route.proxy)
        if self.route.proxy == "":
            from . import fetch
            proxy = config.FETCH_PROXY if fetch.proxied(self.urls[index]) else ""
        cmd = ["curl", "-sSL", "--connect-timeout", "10",
               "--max-time", f"{PART_TIMEOUT * (4 if self.home else 1):.0f}",
               "--speed-limit", str(CRAWL_BYTES),
               "--speed-time", str(CRAWL_SECONDS),
               "--proto", "=http,https", "--proto-redir", "=http,https",
               "-A", config.FETCH_UA or "Mozilla/5.0",
               "-w", "%{http_code}", "-o", str(temp)]
        if proxy:
            cmd += ["--proxy", proxy]
        where = urllib.parse.urlsplit(self.urls[index])
        ref = {"origin": config.FETCH_REFERER
               or f"{where.scheme}://{where.netloc}/",
               "kan": links.KAN}.get(self.route.mode, "")
        if ref:
            cmd += ["-e", ref, "-H", f"Origin: {ref.rstrip('/')}"]
        proc = await asyncio.create_subprocess_exec(
            *cmd, "--", self.urls[index], stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await proc.communicate()
            code = out.decode("ascii", "replace").strip()
            if proc.returncode == 0 and code == "200" and _is_ts(temp):
                if index not in self.job.done:
                    size = temp.stat().st_size
                    os.replace(temp, target)
                    self.job.done[index] = size
                    self.job.gained = time.monotonic()
                    self.got += size
                return True, ""
            return False, (f"HTTP {code}" if code not in ("000", "200", "")
                           else "החיבור נקטע")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            temp.unlink(missing_ok=True)


def _is_ts(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(1) == b"\x47"
    except OSError:
        return False


class Job:
    def __init__(self, page: str, work: Path, fmt: str):
        self.page, self.fmt = page, fmt
        self.folder = work / "segments"
        self.times: list[float] = []
        self.done: dict[int, int] = {}          # מקטע → גודל
        self.queue: deque[int] = deque()
        self.flying: dict[int, int] = {}        # מקטע → כמה עותקים באוויר
        self.gained = time.monotonic()          # מתי הגיע המקטע האחרון
        self.lanes = max(1, config.FETCH_PAGE_CONNECTIONS)

    def file(self, index: int) -> Path:
        return self.folder / f"{index:06d}.ts"

    def take(self) -> int | None:
        while self.queue:
            index = self.queue.popleft()
            if index not in self.done:
                return index
        # התור ריק: עוזרים למקטע שנתקע אצל אחר, כדי שהזנב לא יחכה לאיטי
        late = [i for i, n in self.flying.items()
                if n == 1 and i not in self.done]
        return min(late) if late else None

    async def worker(self, exit_: Exit, number: int) -> None:
        while not exit_.dead and len(self.done) < len(self.times):
            if not exit_.urls:
                await exit_.renew(0, "")        # עוד לא נפתחה
                continue
            index = self.take()
            if index is None:
                await asyncio.sleep(0.3)
                continue
            turn = exit_.turn
            self.flying[index] = self.flying.get(index, 0) + 1
            try:
                ok, why = await exit_.fetch(index, number)
            finally:
                self.flying[index] -= 1
                if not self.flying[index]:
                    del self.flying[index]
                    if index not in self.done:
                        self.queue.appendleft(index)
            if ok:
                exit_.empty = exit_.bad = 0
                continue
            exit_.bad += 1
            # סירוב הוא כתובת שמתה. ניתוק בודד הוא רק ניתוק
            exit_.why = why
            if why.startswith("HTTP 4") or exit_.bad >= max(6, exit_.lanes):
                await exit_.renew(turn, why)
            else:
                await asyncio.sleep(0.5)

    def bytes_now(self) -> int:
        live = 0
        for path in self.folder.glob("*.part"):
            try:
                live += path.stat().st_size
            except OSError:
                continue
        return sum(self.done.values()) + live


async def _first(exits: list[Exit]) -> Exit | None:
    """היציאה הראשונה שנפתחה. לא מחכים לאיטיות: העובדים שלהן יפתחו אותן."""
    for turn in range(3):
        if turn:
            await asyncio.sleep(RENEW_PAUSE)
        tasks = {asyncio.ensure_future(e.open()): e for e in exits}
        waiting = set(tasks)
        try:
            while waiting:
                finished, waiting = await asyncio.wait(
                    waiting, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    try:
                        task.result()
                        return tasks[task]
                    except Unsupported:
                        raise
                    except PROBLEMS as exc:
                        tasks[task].why = str(exc) or type(exc).__name__
        finally:
            for task in waiting:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    return None


async def _join(job: Job, target: Path) -> None:
    """מחבר את המקטעים לקובץ אחד. כל מקטע נמחק אחרי שנכתב, כדי שסרט של
    2.5GB לא יתפוס פעמיים."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-v", "error", "-y", "-f", "mpegts", "-i", "pipe:0",
        "-map", "0:v:0", "-map", "0:a?", "-c", "copy", str(target),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE)
    errors = asyncio.ensure_future(proc.stderr.read())
    try:
        try:
            for index in range(len(job.times)):
                path = job.file(index)
                proc.stdin.write(await asyncio.to_thread(path.read_bytes))
                await proc.stdin.drain()
                path.unlink(missing_ok=True)
            proc.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass                            # הסיבה תגיע מ-stderr
        await proc.wait()
        text = (await errors).decode("utf-8", "replace").strip()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        errors.cancel()
    if proc.returncode != 0:
        from . import fetch
        raise fetch.FetchError(f"חיבור החלקים נכשל: {text[-200:]}")


async def download(page: str, work: Path, on_progress=None,
                   fmt: str = "") -> Path | None:
    """מוריד את הסרטון שבדף. None = הרשימה מתאימה רק ל-yt-dlp."""
    from . import fetch
    job = Job(page, work, fmt)
    exits = [Exit(job, way) for way in await links.sources(page)]
    try:
        first = await _first(exits)
    except Unsupported as exc:
        log.info("[SEGMENTS] עובר ל-yt-dlp: %s", exc)
        return None
    if first is None:
        why = next((e.why for e in exits if e.why), "אין חיבור")
        raise fetch.FetchError(f"הסרטון לא נפתח ({why}).")
    job.times = first.times
    job.gained = time.monotonic()
    for other in exits:
        if other.urls and other.times != job.times:
            other.dead = "רשימה אחרת"
    job.queue.extend(range(len(job.times)))
    job.folder.mkdir(parents=True, exist_ok=True)
    for old in job.folder.iterdir():
        old.unlink(missing_ok=True)
    home = next((e for e in exits if e.home), None)
    patience = max(GIVE_UP, config.FETCH_HOME_WAIT) if home else GIVE_UP
    log.info("[SEGMENTS] מוריד %d מקטעים (%.0f דקות), התחיל דרך %s, מנסה גם %s",
             len(job.times), sum(job.times) / 60, first.name,
             " + ".join(e.name for e in exits if e is not first) or "אין")
    began = time.monotonic()

    async def report() -> None:
        while on_progress:
            await asyncio.sleep(TICK)
            have = job.bytes_now()
            size = sum(job.done.values())
            total = size / len(job.done) * len(job.times) if job.done else 0
            waiting = all(e.lock.locked() or e.dead for e in exits)
            note = "🔁 מחדש את הקישור" if waiting else ""
            if waiting and home and config.FETCH_PROXY_HOME not in links._extra():
                note = "📱 החיבור מהטלפון נותק, מחכה שיחזור"
            try:
                await on_progress(have, max(total, have) if total else 0, 0.0,
                                  note)
            except asyncio.CancelledError:
                raise
            except Exception as exc:        # noqa: BLE001
                log.debug("דיווח נכשל: %s", exc)

    crew = [asyncio.ensure_future(job.worker(e, n * 1000 + i))
            for n, e in enumerate(exits) for i in range(e.lanes)]
    ticker = asyncio.ensure_future(report())
    try:
        # העובד האחרון שמסיים עוצר גם עותקים מיותרים שעוד באוויר
        pending = set(crew)
        while pending and len(job.done) < len(job.times):
            finished, pending = await asyncio.wait(
                pending, timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
            for task in finished:
                task.result()
            if time.monotonic() - job.gained > patience:
                break
    finally:
        ticker.cancel()
        for task in crew:
            task.cancel()
        await asyncio.gather(ticker, *crew, return_exceptions=True)
    took = max(0.1, time.monotonic() - began)
    log.info("[SEGMENTS] %d/%d מקטעים ב-%.0f שניות · %s", len(job.done),
             len(job.times), took, " · ".join(
                 f"{e.name} {e.got / 1048576:.0f}MB "
                 f"({e.got / 1048576 / took:.1f}MB/s, {e.renewed} חידושים)"
                 for e in exits))
    if len(job.done) < len(job.times):
        raise fetch.FetchError(
            f"האתר הפסיק למסור את הסרטון אחרי {len(job.done)} מתוך "
            f"{len(job.times)} חלקים ({first.why or 'לא ידוע'}).")
    target = work / "source.mp4"
    await _join(job, target)
    length = await media.duration_seconds(target)
    wanted = sum(job.times)
    if abs(length - wanted) > max(3.0, wanted * 0.005):
        raise fetch.FetchError(f"ירדו {length / 60:.1f} דקות מתוך "
                               f"{wanted / 60:.1f}. אפשר לשלוח את הקישור שוב.")
    log.info("הורד: %s (%.1f MB)", target.name,
             target.stat().st_size / 1048576)
    return target
