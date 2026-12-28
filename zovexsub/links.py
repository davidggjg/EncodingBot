"""[ROUTES] דרך אל קישור, ודפים שהווידאו שלהם מוסתר בנגן.

שתי תקלות שנמדדו אצל המשתמש:

1. "בקושי מביא לי רשימת איכויות". ההורדה ידעה לנסות כותרות אחרות אחרי 403,
   אבל קריאת האיכויות ניסתה דרך אחת בלבד ונכשלה. עכשיו לשתיהן אותה דרך:
   קישור ישיר נבדק בכל הדרכים בבת אחת (שנייה, קובץ טקסט קטן), והדרך
   שעבדה נזכרת לפי שרת ומשמשת גם את ההורדה.
2. דף של TvDiziler אינו מוכר ל-yt-dlp. הנגן שלו מצביע ליוטיוב או לרשימת
   HLS, והרשימה מסרבת דווקא למי ששולח Referer (נמדד: 403 איתו, 200 בלעדיו).

3. דף של NOW (nowtv.com.tr): הנגן מבקש את כתובת הווידאו בקריאה נפרדת,
   והיא חתומה לפי ה-IP שביקש. לכן הבקשה וההורדה יוצאות מאותה דרך.

דרך = (כותרות, פרוקסי). הבקשות כאן ב-curl, כי httpx אינו יודע SOCKS.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import shutil
import time
import urllib.parse
from typing import NamedTuple

from . import config

log = logging.getLogger(__name__)

DIRECT = "direct"                 # לעקוף את FETCH_PROXY ולצאת ישר מהשרת
KAN = "https://www.kan.org.il/"
MODES = ("origin", "bare", "kan")
PROBE_WAIT = 12.0
# כמה לחכות לדרך מועדפת אחרי שדרך אחרת כבר ענתה
GRACE = 0.8
KEEP = 6 * 3600.0
PAGE_KEEP = 600.0
PREFER_KEEP = 1800.0
RACE_SECONDS = 6.0
MAX_TEXT = 6 * 1024 * 1024


class Route(NamedTuple):
    mode: str = "origin"
    proxy: str = ""               # ריק = לפי FETCH_PROXY, DIRECT, או כתובת


class PageError(RuntimeError):
    """הדף נקרא, ואין בו סרטון שאפשר להוריד."""


_known: dict[str, tuple[Route, float]] = {}
_pages: dict[str, tuple[str, str, float]] = {}     # דף → (וידאו, שם, מתי)
_ids: dict[str, str] = {}                          # דף NOW → מספר הסרטון
_prefer: dict[str, tuple[str, float]] = {}         # שרת → (יציאה מהירה, מתי)
_origin: dict[str, str] = {}                       # רשימת HLS → הדף שמסר אותה


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def is_playlist(url: str) -> bool:
    return urllib.parse.urlsplit(url).path.lower().endswith((".m3u8", ".m3u"))


def remember(url: str, route: Route) -> None:
    _known[_host(url)] = (route, time.monotonic())


def forget(url: str) -> None:
    _known.pop(_host(url), None)


def known(url: str) -> Route | None:
    route, at = _known.get(_host(url), (None, 0.0))
    if route is None or time.monotonic() - at > KEEP:
        return None
    # הפרוקסי הוחלף ב-.env: הדרך הישנה אינה קיימת יותר
    if route.proxy not in ("", DIRECT, config.FETCH_PROXY,
                           config.FETCH_PROXY_GEO):
        return None
    return route


def routes(url: str) -> list[Route]:
    """כל הדרכים, המועדפת ראשונה: ברירת המחדל, הצד השני שלה, חו"ל."""
    from . import fetch
    ways = [""]
    if fetch.proxied(url):
        ways.append(DIRECT)
    elif config.FETCH_PROXY:
        ways.append(config.FETCH_PROXY)
    if config.FETCH_PROXY_GEO:
        ways.append(config.FETCH_PROXY_GEO)
    return [Route(mode, way) for way in ways for mode in MODES]


async def _get(url: str, route: Route, referer: str = "",
               timeout: float = PROBE_WAIT, form: str = "") -> tuple[int, str]:
    """(קוד HTTP, גוף) בדרך אחת. 0 כשלא היה חיבור."""
    from . import fetch
    proxy = {"": config.FETCH_PROXY if fetch.proxied(url) else "",
             DIRECT: ""}.get(route.proxy, route.proxy)
    where = urllib.parse.urlsplit(url)
    ref = referer or {"origin": config.FETCH_REFERER
                      or f"{where.scheme}://{where.netloc}/",
                      "kan": KAN}.get(route.mode, "")
    cmd = ["curl", "-sSL", "--compressed", "--max-time", f"{timeout:.0f}",
           "--connect-timeout", "8", "--max-filesize", str(MAX_TEXT),
           "--proto", "=http,https", "--proto-redir", "=http,https",
           "-w", "\n%{http_code}", "-A", config.FETCH_UA or "Mozilla/5.0"]
    if proxy:
        cmd += ["--proxy", proxy]
    if form:
        cmd += ["--data-raw", form]
    if ref:
        cmd += ["-e", ref]
        if not referer:
            cmd += ["-H", f"Origin: {ref.rstrip('/')}"]
    proc = await asyncio.create_subprocess_exec(
        *cmd, "--", url, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout + 3)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    body, _, code = out.decode("utf-8", "replace").rpartition("\n")
    return (int(code) if code.isdigit() else 0), body


async def find(url: str, good, referer: str = "",
               modes=MODES) -> tuple[Route | None, str, str]:
    """מנסה את כל הדרכים בבת אחת. מחזיר (דרך, גוף, למה נכשל)."""
    if not shutil.which("curl"):
        return None, "", "curl אינו מותקן"
    order = [r for r in routes(url) if r.mode in modes]
    first = known(url)
    if first in order:
        order.remove(first)
        order.insert(0, first)

    async def attempt(route: Route) -> tuple[int, str]:
        try:
            return await _get(url, route, referer)
        except (asyncio.TimeoutError, OSError) as exc:
            log.debug("דרך %s נכשלה: %s", route.mode, exc)
            return 0, ""

    jobs = {asyncio.ensure_future(attempt(r)): i for i, r in enumerate(order)}
    won: dict[int, str] = {}
    codes: list[int] = []
    waiting = set(jobs)
    try:
        while waiting:
            done, waiting = await asyncio.wait(
                waiting, timeout=GRACE if won else None,
                return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                code, body = job.result()
                if code == 200 and good(body):
                    won[jobs[job]] = body
                else:
                    codes.append(code)
            if won and (not done or min(won) == 0
                        or all(jobs[j] > min(won) for j in waiting)):
                break
    finally:
        for job in waiting:
            job.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
    if not won:
        real = [c for c in codes if c]
        why = (f"HTTP {max(set(real), key=real.count)}" if real
               else "אין חיבור לשרת")
        log.warning("אף דרך לא עבדה ל-%s (%s, %d ניסיונות)", _host(url), why,
                    len(order))
        return None, "", why
    best = min(won)
    log.info("הדרך ל-%s: כותרות %s, %s", _host(url), order[best].mode,
             _named(order[best].proxy))
    return order[best], won[best], ""


def _named(proxy: str) -> str:
    """שם הפרוקסי ללוג. הכתובת עצמה מחזיקה סיסמה ואינה נכתבת."""
    if proxy == "":
        return "ברירת המחדל"
    if proxy == DIRECT:
        return "ישיר"
    return "הפרוקסי של חו\"ל" if proxy == config.FETCH_PROXY_GEO else "הפרוקסי"


async def open_playlist(url: str) -> tuple[Route | None, str, str]:
    """קורא רשימת HLS, וזוכר את הדרך שבה היא נפתחה."""
    route, body, why = await find(
        url, lambda text: text.lstrip("\ufeff \r\n").startswith("#EXTM3U"))
    if route is not None:
        remember(url, route)
    return route, body, why


def heights_in(master: str) -> list[int]:
    """הגבהים שברשימת HLS ראשית. ריק ברשימה של איכות אחת."""
    found = {int(m.group(1)) for m in re.finditer(
        r"^#EXT-X-STREAM-INF:.*?RESOLUTION=\d+x(\d+)", master, re.M)}
    return sorted(found, reverse=True)


# --- דפים ---------------------------------------------------------------

def _is_now(url: str) -> bool:
    return bool(re.search(r"(^|\.)nowtv\.com\.tr$", _host(url)))


def is_page(url: str) -> bool:
    """דף של TvDiziler או של NOW. הסיומת של TvDiziler מתחלפת כשהיא נחסמת."""
    return (bool(re.search(r"(^|\.)tvdiziler\.[a-z]{2,}$", _host(url)))
            or _is_now(url))


def title_of(url: str) -> str:
    return _pages.get(url, ("", "", 0.0))[1]


def _title(page: str) -> str:
    match = (re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"',
                       page) or re.search(r"<title>([^<]+)", page))
    text = html.unescape(match.group(1)) if match else ""
    text = re.sub(r"\s*\|.*$", "", text)
    text = re.sub(r"\s+izle\b.*$", "", text, flags=re.I)
    # NOW כותבים "Sahtekarlar Dizisi 1 Bölüm"
    text = re.sub(r"\s+Dizisi(?=\s+\d+\.?\s*Bölüm)", "", text)
    return re.sub(r"(\d+)\.?\s*Bölüm", r"\1. Bölüm", text).strip()


def _in_player(player: str, base: str) -> str:
    """הווידאו שבדף הנגן: רשימת HLS, קובץ, או נגן של אתר אחר."""
    text = player.replace("\\/", "/")
    match = re.search(r"""\bfile["']?\s*:\s*["']([^"']+)["']""", text)
    if match:
        return urllib.parse.urljoin(base, html.unescape(match.group(1)))
    match = re.search(r"""<iframe[^>]+src=["']([^"']+)["']""", text, re.I)
    if not match:
        return ""
    inner = urllib.parse.urljoin(base, html.unescape(match.group(1)))
    tube = re.search(r"youtube(?:-nocookie)?\.com/embed/([\w-]{11})", inner)
    return f"https://www.youtube.com/watch?v={tube.group(1)}" if tube else inner


def _exits(url: str, opened: str = "") -> list[str]:
    """היציאות לרשת בשמן המלא. "ברירת המחדל" תלויה בשרת, וכאן שני שרתים
    שונים חייבים לראות אותו IP. opened = היציאה שפתחה את הדף, ראשונה:
    נמדד אצל המשתמש ש-NOW לא עונה לשרת ישירות, רק דרך הפרוקסי."""
    from . import fetch
    first = config.FETCH_PROXY if fetch.proxied(url) else DIRECT
    return list(dict.fromkeys(x for x in (
        opened, first, DIRECT, config.FETCH_PROXY, config.FETCH_PROXY_GEO)
        if x))


async def renew(page: str) -> str:
    """כתובת חדשה לאותו דף: הישנה נחתמה ל-IP שכבר התחלף, או פגה."""
    old = _pages.pop(page, None)
    if old:
        forget(old[0])
    video = await resolve(page)
    if is_playlist(video) and known(video) is None:
        await open_playlist(video)
    return video


async def _now_video(url: str, page: str, opened: str = "") -> str:
    """כתובת הווידאו של NOW, אחרי שנפתחה באמת מאותה יציאה שביקשה אותה."""
    # בדפי רשימה ("/bolumler") הנגן מחזיק סרטון אחר לגמרי, בלי שום רמז
    found = re.search(r'\bdata-video-id="(\d+)"', page)
    if not found or not re.search(r"/\d+(/|$)", urllib.parse.urlsplit(url).path):
        raise PageError("אין פרק בדף הזה. שלח קישור לדף של <b>פרק</b>, "
                        "למשל nowtv.com.tr/Sahtekarlar/bolum/1")
    while len(_ids) > 200:
        _ids.pop(next(iter(_ids)))
    _ids[url] = found.group(1)
    why = "אין חיבור לשרת"
    for way in _exits(url, _preferred(url) or opened):
        video, route, _, reason = await _now_ask(url, way)
        if video:
            if route is not None:
                remember(video, route)
            return video
        why = reason or why
    raise PageError(f"NOW לא מסר את הסרטון ({why}).")


async def _now_ask(url: str, way: str
                   ) -> tuple[str, Route | None, str, str]:
    """(וידאו, הדרך אליו, הרשימה, למה נכשל), הכול דרך יציאה אחת."""
    where = urllib.parse.urlsplit(url)
    try:
        code, body = await _get(
            f"{where.scheme}://{where.netloc}/ajax/stream", Route("bare", way),
            referer=url, form=f"video_id={_ids[url]}")
        answer = json.loads(body) if code == 200 else {}
        video = (answer.get("video_url") or ""
                 if isinstance(answer, dict) else "")
        if not video.startswith(("http://", "https://")):
            return "", None, "", (f"HTTP {code}" if code != 200
                                  else "האתר לא מסר כתובת לסרטון")
        if not is_playlist(video):
            return video, None, "", ""
        for mode in ("bare", "origin"):
            code, body = await _get(video, Route(mode, way))
            if code == 200 and body.lstrip().startswith("#EXTM3U"):
                return video, Route(mode, way), body, ""
        return "", None, "", f"שרת הווידאו סירב, HTTP {code}"
    except (asyncio.TimeoutError, OSError, ValueError) as exc:
        log.debug("NOW: יציאה %s נכשלה: %s", _named(way), exc)
        return "", None, "", ""


# --- [RACE] איזו יציאה מהירה יותר -----------------------------------------

def _preferred(url: str) -> str:
    way, at = _prefer.get(_host(url), ("", 0.0))
    return way if way and time.monotonic() - at < PREFER_KEEP else ""


def drop_preferred(url: str) -> None:
    _prefer.pop(_host(url), None)


async def _pull(url: str, way: str, seconds: float) -> int:
    """כמה בייטים ירדו מהקישור בזמן הזה. התוכן עצמו נזרק."""
    cmd = ["curl", "-sL", "--max-time", f"{seconds:.1f}", "-o", "/dev/null",
           "-A", config.FETCH_UA or "Mozilla/5.0",
           "-w", "%{http_code} %{size_download}"]
    if way != DIRECT:
        cmd += ["--proxy", way]
    proc = await asyncio.create_subprocess_exec(
        *cmd, "--", url, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), seconds + 3)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    code, _, size = out.decode().partition(" ")
    return int(float(size or 0)) if code == "200" else 0


async def _speed(page: str, way: str, lanes: int) -> float:
    """בייטים לשנייה דרך יציאה אחת, על מקטעים אמיתיים של הסרטון."""
    def lines(text: str) -> list[str]:
        return [x.strip() for x in text.splitlines()
                if x.strip() and not x.startswith("#")]
    try:
        video, route, body, _ = await _now_ask(page, way)
        if route is None or not lines(body):
            return 0.0
        if "#EXT-X-STREAM-INF" in body:
            video = urllib.parse.urljoin(video, lines(body)[-1])
            code, body = await _get(video, route)
            if code != 200:
                return 0.0
        parts = [urllib.parse.urljoin(video, x) for x in lines(body)]
        # מהאמצע: הפתיחה משותפת לכולם ועשויה לשבת קרוב יותר
        queue = iter(parts[len(parts) // 3:])
        until = time.monotonic() + RACE_SECONDS

        async def lane() -> int:
            got = 0
            while (left := until - time.monotonic()) > 0.5:
                part = next(queue, None)
                if part is None:
                    break
                got += await _pull(part, way, left)
            return got
        got = await asyncio.gather(*(lane() for _ in range(lanes)))
        return sum(got) / RACE_SECONDS
    except (asyncio.TimeoutError, OSError, ValueError) as exc:
        log.debug("מדידת %s נכשלה: %s", _named(way), exc)
        return 0.0


async def race(page: str, video: str, lanes: int) -> bool:
    """מודד את היציאות של NOW יחד ובוחר את המהירה. True = צריך כתובת חדשה.

    נמדד אצל המשתמש: כ-3MB/s דרך הפרוקסי ו-0.8–1.2MB/s ישירות, והבוט לקח
    את מי שענה ראשון. הפרוקסי של חו"ל אינו משתתף, הוא מיועד לחסימות."""
    ways = [w for w in _exits(page) if w in (DIRECT, config.FETCH_PROXY)]
    if not _is_now(page) or page not in _ids or len(ways) < 2:
        return False
    if not _preferred(page):
        found = await asyncio.gather(*(_speed(page, w, lanes) for w in ways))
        log.info("[RACE] מהירות מ-NOW: %s", " · ".join(
            f"{_named(w)} {s / 1048576:.1f}MB/s" for w, s in zip(ways, found)))
        if not max(found):
            return False
        _prefer[_host(page)] = (ways[found.index(max(found))],
                                time.monotonic())
    route = known(video)
    return route is None or route.proxy != _preferred(page)


def page_of(video: str) -> str:
    """הדף שממנו הגיעה הרשימה, כדי לבקש ממנו כתובת חדשה. ריק = אין."""
    return _origin.get(video, "")


def _keep(page: str, video: str, title: str) -> str:
    _pages[page] = (video, title, time.monotonic())
    if is_playlist(video):
        while len(_origin) > 200:
            _origin.pop(next(iter(_origin)))
        _origin[video] = page
    return video


async def resolve(url: str) -> str:
    """כתובת הווידאו של דף, או הקישור עצמו כשאינו דף שאנחנו מכירים."""
    if not is_page(url):
        return url
    video, _, at = _pages.get(url, ("", "", 0.0))
    if video and time.monotonic() - at < PAGE_KEEP:
        return video
    route, page, why = await find(url, lambda t: "<html" in t[:2000].lower(),
                                  modes=("origin",))
    if not page:
        site = "NOW" if _is_now(url) else "TvDiziler"
        raise PageError(f"הדף של {site} לא נפתח ({why}).")
    if _is_now(url):
        # פרק שאינו קיים מופנה לדף הבית, ושם אין נגן
        video = await _now_video(url, page, route.proxy)
        title = _title(page)
        log.info("NOW: %s ← %s", title or "בלי שם", _host(video))
        return _keep(url, video, title)
    players = list(dict.fromkeys(re.findall(r'data-hhs="([^"]+)"', page)))
    if not players:
        raise PageError("אין נגן בדף הזה. שלח קישור לדף של <b>פרק</b> "
                        "ולא לדף של הסדרה.")
    for found in players:
        inner = urllib.parse.urljoin(url, html.unescape(found))
        _, player, why = await find(inner, bool, referer=url,
                                    modes=("origin",))
        video = _in_player(player, inner)
        if video:
            title = _title(page)
            log.info("TvDiziler: %s ← %s", title or "בלי שם", _host(video))
            return _keep(url, video, title)
    raise PageError("הנגן של TvDiziler לא מסר סרטון"
                    + (f" ({why})." if why else ". ייתכן שהאתר השתנה."))
