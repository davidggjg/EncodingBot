"""הורדת וידאו מקישור, עם אותן סטטיסטיקות כמו הורדה מטלגרם."""
from __future__ import annotations

import asyncio
import time
import pathlib
import os
import importlib.util
import json
import logging
import urllib.parse
import re
import shutil
import sys
from pathlib import Path

from . import config, links, media, naming

log = logging.getLogger(__name__)

URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.I)
# תבנית שמוציאה מ-yt-dlp שורה אחת שקל לקרוא לכל עדכון
TEMPLATE = "zx %(progress.downloaded_bytes)s %(progress.total_bytes)s " \
           "%(progress.total_bytes_estimate)s %(progress.speed)s " \
           "%(progress.eta)s %(progress.fragment_index)s " \
           "%(progress.fragment_count)s"


class FetchError(RuntimeError):
    pass


class StalePlayer(FetchError):
    """הכישלון נבע מגרסה ישנה, ו-yt-dlp עודכן זה עתה.

    נפרד מ-FetchError כדי שהקורא יידע שיש טעם בניסיון נוסף. המודול
    שכבר נטען לזיכרון נשאר ישן, אבל ההרצה היא תת-תהליך ולכן הניסיון
    הבא כבר מקבל את הגרסה החדשה
    """


# מקצרי קישורים: yt-dlp ישן אינו מכיר אותם ("Unsupported URL"), ואילו
# הכתובת המלאה שאליה הם מפנים נתמכת. נמדד אצל המשתמש: vt.tiktok.com
SHORTENERS = ("vt.tiktok.com", "vm.tiktok.com", "tiktok.com/t/", "youtu.be/",
              "fb.watch", "instagr.am", "t.co/", "bit.ly/", "pin.it/")


def expand(url: str) -> str:
    """פורש קישור מקוצר לכתובת המלאה שאליה הוא מפנה. כישלון = הקישור כמו שהוא."""
    if not any(s in url for s in SHORTENERS) or "youtu.be/" in url:
        return url
    # אתר שעובר בפרוקסי — לא פורשים ישירות מהשרת: נמדד אצל המשתמש שטיקטוק
    # מפנה כתובת של שרת ל-"/hk/about" במקום לסרטון. yt-dlp יפרוש בעצמו,
    # דרך הפרוקסי
    if proxied(url):
        return url
    import urllib.request
    request = urllib.request.Request(url, method="GET",
                                     headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            final = answer.geturl()
    except Exception as exc:  # noqa: BLE001
        log.info("פריסת קישור מקוצר נכשלה (%s) — ממשיכים עם המקורי", exc)
        return url
    # הפניה לדף כללי (about, login, הדף הראשי) ולא לתוכן — האתר חוסם את
    # הכתובת שלנו. אז עדיף הקישור המקורי מאשר להוריד את הדף הלא נכון
    path = urllib.parse.urlsplit(final or "").path.rstrip("/")
    if not path or re.search(r"/(about|login|signup|explore)$", path) \
            or ("tiktok.com" in final and "/video/" not in final):
        log.warning("הקישור המקוצר הפנה לדף כללי (%s) — כנראה חסימה; "
                    "ממשיכים עם המקורי", final)
        return url
    if final and final != url:
        log.info("קישור מקוצר נפרש: %s ← %s", final[:120], url)
        return final
    return url


def find_url(text: str) -> str | None:
    match = URL_PATTERN.search(text or "")
    return match.group(0) if match else None


def available() -> bool:
    """yt-dlp מותקן כחבילה בסביבה, לא בהכרח כפקודה ב-PATH."""
    return importlib.util.find_spec("yt_dlp") is not None or \
        shutil.which("yt-dlp") is not None


def _command() -> list[str]:
    """מריץ דרך אותו פייתון, כדי לא להיות תלויים ב-PATH של השירות."""
    if importlib.util.find_spec("yt_dlp") is not None:
        return [sys.executable, "-m", "yt_dlp"]
    return ["yt-dlp"]


def _is_youtube(url: str) -> bool:
    """האם זה קישור יוטיוב. שם חלים כללים אחרים לגמרי."""
    host = urllib.parse.urlsplit(url).netloc.lower()
    return any(part in host for part in
               ("youtube.com", "youtu.be", "youtube-nocookie.com"))


def _is_drive(url: str) -> bool:
    """האם זה קישור לקובץ בגוגל דרייב."""
    host = urllib.parse.urlsplit(url).netloc.lower()
    return any(part in host for part in
               ("drive.google.com", "drive.usercontent.google.com",
                "docs.google.com"))


def _format_for(url: str, fmt: str = "") -> str:
    """בורר התבנית לקישור הזה.

    בדרייב זה לא עניין של טעם. המחלץ של yt-dlp מציע שני סוגים:
    הזרמים שגוגל מקודדת מחדש בשביל הנגן שלה, ובנוסף תבנית אחת
    בשם source — הקובץ המקורי עצמו. לזרמי הנגן יש height, vcodec
    ו-acodec, ול-source אין אף אחד מהם (נבדק במקור של המחלץ:
    googledrive.py, הוא מוסיף ל-source רק url, ext ו-quality).

    התבנית שלנו היא bestvideo[height<=1080]+bestaudio/best[...]/best,
    וכל איבר בה דורש height או vcodec — כלומר source נפסל תמיד,
    ובדרייב ירדו אצלנו **זרמי הנגן** ולא הקובץ. זה מסביר את הכל:
    ‏"אין בזה איכויות", ההורדה שנתקעת על קצב של פחות ממגה־בייט
    (ה-CDN של הנגן מצומצם, ולא זה של הקבצים), ואותו קובץ שיורד
    בטלפון בדקות — הטלפון מוריד את הקובץ, אנחנו הורדנו תמלול וידאו.

    המחלץ גם כופה על זרמי הנגן http_chunk_size של 10MB, כלומר
    בקשות טווח טוריות, וזה מבטל את ההורדה המקבילית לגמרי
    """
    if _is_drive(url):
        return config.FETCH_FORMAT_DRIVE
    return fmt or config.FETCH_FORMAT


def proxied(url: str) -> bool:
    """האם הקישור הזה יורד דרך הפרוקסי.

    בלי FETCH_PROXY_HOSTS — כל קישור, כמו קודם. איתו — רק האתרים
    שברשימה
    """
    if not config.FETCH_PROXY:
        return False
    if not config.FETCH_PROXY_HOSTS:
        return True
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h)
               for h in config.FETCH_PROXY_HOSTS)


# סולם כותרות לקישורים שאינם יוטיוב, לפי הסדר שבו מנסים אחרי 403.
# נמדד אצל המשתמש: קישור m3u8 של כאן החזיר 403 מהשרת, ואותו קישור
# עבר משרת אחר בישראל — כלומר לא חסימת IP ולא חסימה גיאוגרפית. מה
# שהיה שונה הוא הכותרות: אנחנו שלחנו Referer ו-Origin של רשת ההפצה
# עצמה, ורשת הפצה שמגנה מפני קישור חיצוני מסרבת בדיוק לזה
HEADER_LADDER = ("origin", "bare", "kan")
_KAN = links.KAN


def _browser_args(url: str, mode: str = "origin",
                  proxy: str = "") -> list[str]:
    """כותרות שגורמות לבקשה להיראות כמו דפדפן.

    רשתות הפצה חוסמות בקשה שאינה נראית כך. נמדד על קישור m3u8 שעבד
    בכל דפדפן וחזר כאן כ-"HTTP Error 403: Forbidden": ‏yt-dlp שולח
    User-Agent משלו ואינו שולח Referer כלל, ורוב ה-CDN בודקים בדיוק
    את השניים האלה.

    ביוטיוב לא נוגעים: שם ה-UA חלק מזרימת ה-PO token, ושינוי שלו
    שובר מסלול שעובד
    """
    args: list[str] = []
    if proxy == DIRECT:
        args += ["--proxy", ""]          # ריק = בלי פרוקסי, גם אם מוגדר
    elif proxy:
        args += ["--proxy", proxy]
    elif proxied(url):
        args += ["--proxy", config.FETCH_PROXY]
    if _is_youtube(url):
        # יוטיוב דורשת פתרון אתגר JavaScript ("n challenge") לפני
        # שהיא מוסרת פורמטים, ו-yt-dlp צריך לכך סקריפט פותר שהוא
        # מוריד בנפרד. בלעדיו הוא מדווח "No video formats found" —
        # שגיאה שנראית כמו חסימה או כמו עוגיות פגות, ואינה לא זה
        # ולא זה. נמדד אצל המשתמש עם עוגיות תקינות לגמרי:
        #   "n challenge solving failed ... solver script (deno)
        #    were skipped ... enable with --remote-components"
        #
        # הדגל אינו חל על קישורים אחרים: רק יוטיוב מציבה את האתגר
        if config.YTDLP_COMPONENTS:
            args += ["--remote-components", config.YTDLP_COMPONENTS]
        return args
    if mode == "bare":
        # בלי כותרות בכלל — כמו שנבדק בהצלחה מהשרת האחר
        return args
    where = urllib.parse.urlsplit(url)
    origin = (_KAN if mode == "kan" else config.FETCH_REFERER
              or (f"{where.scheme}://{where.netloc}/"
                  if where.scheme and where.netloc else ""))
    if config.FETCH_UA:
        args += ["--user-agent", config.FETCH_UA]
    if origin:
        args += ["--referer", origin,
                 "--add-header", f"Origin:{origin.rstrip('/')}"]
    return args


def _base_args() -> list[str]:
    """מה שכל קריאה ל-yt-dlp צריכה, גם רשימת האיכויות וגם ההורדה.

    הרשימה רצה בלי הדגלים האלה: יוטיוב קיבלה לקוח אחר ובלי PO token,
    סירבה, והתפריט יצא ריק — בזמן שההורדה עצמה עברה.
    --no-config: קובץ הגדרות אישי בשרת שינה התנהגות בלי שאיש ידע.
    -4: רזולוציית IPv6 נכשלת בשקט אצל חלק מהספקים ועולה בזמן.
    player_client: הלקוח שיוטיוב מגישה לו את הנגן, משתנה מגרסה לגרסה
    """
    args = ["--no-config", "-4", "--extractor-args",
            f"youtube:player_client={config.FETCH_CLIENTS}"]
    if config.FETCH_POT_URL:
        args += ["--extractor-args",
                 f"youtubepot-bgutilhttp:base_url={config.FETCH_POT_URL}"]
    return args


def _aria2_args(url: str = "", proxy: str = "") -> list[str]:
    """מעביר את ההורדה ל-aria2c אם הוא מותקן.

    aria2c פותח כמה חיבורים לאותו קובץ ומנצל את הקו טוב יותר מההורדה
    הפנימית של yt-dlp. זה לא עוקף את רוחב הפס של השרת — רק מתקרב אליו.

    aria2c אינו יודע לעבוד דרך פרוקסי SOCKS. כשהקישור עובר דרך פרוקסי
    כזה ההורדה נשארת אצל yt-dlp, שכן יודע
    """
    if config.FETCH_ARIA2 in ("0", "off", "no", ""):
        return []
    # כל פרוקסי SOCKS — של כאן או של חו"ל. נמדד אצל המשתמש: הקובץ הגיע
    # ל-100% דרך הפרוקסי של חו"ל, ו-aria2c נפל ב-"exited with code 28"
    # על הפרוקסי שקיבל, כי הבדיקה כאן ידעה רק על FETCH_PROXY
    active = "" if proxy == DIRECT else (
        proxy or (config.FETCH_PROXY if url and proxied(url) else ""))
    if active.lower().startswith("socks"):
        return []
    if not shutil.which("aria2c"):
        if config.FETCH_ARIA2 not in ("auto", "1", "on", "yes"):
            log.warning("aria2c אינו מותקן — ממשיכים בהורדה הפנימית")
        return []
    count = max(1, config.ARIA2_CONNECTIONS)
    return [
        "--downloader", "aria2c",
        "--downloader-args",
        f"aria2c:-x{count} -s{count} -k1M --file-allocation=none "
        "--console-log-level=warn",
    ]


# שמות הקבצים החלקיים שכל מוריד משאיר אחריו בדרך
_PARTIALS = ("source.*", "*.part", "*.frag", "*.ytdl", "*.aria2")


def disk_bytes(work: Path) -> int:
    """כמה בייטים באמת יושבים על הדיסק בתיקיית העבודה.

    זה מקור האמת כשהמוריד עצמו שותק: aria2c הוא תת-תהליך חיצוני,
    ו-yt-dlp אינו מדווח עליו דרך --progress-template בכלל. בלי זה
    המסך קופא על "מוריד" לאורך כל ההורדה וזה נראה כמו תקיעה
    """
    # התבניות חופפות — source.mp4.part תופס גם את source.* וגם את
    # ‏*.part — ובלי איחוד הגודל נספר פעמיים
    sizes = {}
    for pattern in _PARTIALS:
        for path in work.glob(pattern):
            try:
                sizes[path] = path.stat().st_size
            except OSError:
                continue
    return sum(sizes.values())


def _number(token: str) -> float:
    try:
        value = float(token)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if value != value else value


# בדיקה שהקוקיז עובדות. סרטון ציבורי ויציב שקיים שנים
COOKIE_PROBE = "https://www.youtube.com/watch?v=jNQXAC9IVRw"

# העוגיות שיוטיוב באמת נשענת עליהן. תפוגה שלהן היא תפוגת החיבור
_KEY_COOKIES = ("SID", "SSID", "HSID", "SAPISID", "__Secure-1PSID",
                "__Secure-3PSID", "LOGIN_INFO")


def read_cookie_file(text: str) -> tuple[int, float, list[str]]:
    """בודק קובץ עוגיות בתבנית Netscape.

    מחזיר (כמה שורות תקפות, מתי התפוגה הקרובה, אילו עוגיות מפתח יש).
    תפוגה 0 פירושה שאין תאריך — עוגיית סשן, שתמות עם סגירת הדפדפן
    """
    rows, soonest, keys = 0, 0.0, []
    for line in text.splitlines():
        line = line.rstrip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _, _, _, expiry, name, _ = parts[:7]
        if "youtube.com" not in domain and "google.com" not in domain:
            continue
        rows += 1
        if name in _KEY_COOKIES:
            keys.append(name)
            try:
                when = float(expiry)
            except ValueError:
                continue
            if when > 0 and (soonest == 0.0 or when < soonest):
                soonest = when
    return rows, soonest, sorted(set(keys))


async def cookies_work(path: Path, timeout: float = 45.0) -> tuple[bool, str]:
    """מנסה למשוך סרטון ציבורי עם העוגיות. לא מוריד דבר."""
    cmd = _command() + ["--cookies", str(path), "--simulate",
                        "--no-warnings", "--no-playlist",
                        "--print", "%(title)s", COOKIE_PROBE]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=child_env())
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, OSError) as exc:
        return False, f"הבדיקה לא הסתיימה: {exc}"
    if proc.returncode == 0 and out.strip():
        return True, out.decode("utf-8", "replace").strip()[:80]
    reason = err.decode("utf-8", "replace").strip().splitlines()
    return False, (reason[-1][:200] if reason else "yt-dlp נכשל בלי הסבר")


# [ROUTES] אותו קישור נשאל שלוש פעמים בבת אחת (איכויות, שמע, כתוביות).
# קריאה אחת משותפת: מהיר פי שלושה, ושליש מהבקשות מול אתר שחוסם
INFO_KEEP = 120.0
_info_done: dict[str, tuple[float, bytes]] = {}
_info_busy: dict[str, asyncio.Future] = {}
_info_why: dict[str, str] = {}


def why_no_info(url: str) -> str:
    """למה הקריאה האחרונה של הקישור נכשלה, או ריק."""
    return _info_why.get(url, "")


async def _info_json(url: str, timeout: float, what: str) -> bytes | None:
    """פרטי הקישור מ-yt-dlp (-J), או None בכישלון. קריאה אחת לכל השואלים."""
    at, kept = _info_done.get(url, (0.0, b""))
    if kept and time.monotonic() - at < INFO_KEEP:
        return kept
    job = _info_busy.get(url)
    if job is None or job.get_loop() is not asyncio.get_running_loop():
        job = asyncio.ensure_future(_read_info(url, timeout, what))
        _info_busy[url] = job
        job.add_done_callback(lambda _: _info_busy.pop(url, None))
    out = await asyncio.shield(job)
    if out:
        for old in [k for k, (t, _) in _info_done.items()
                    if time.monotonic() - t > INFO_KEEP]:
            del _info_done[old]
        _info_done[url] = (time.monotonic(), out)
    return out


def _next_route(url: str, err: str, tried: list[links.Route]
                ) -> links.Route | None:
    """הדרך הבאה לנסות, לפי מה שהשתבש. None = אין טעם להמשיך."""
    low = err.lower()
    bot = _is_youtube(url) and ("not a bot" in low or "sign in to" in low
                                or "429" in low)
    if _geo_blocked(err):
        # סרטון שחסום בישראל: רק FETCH_PROXY_GEO עוזר
        order = [links.Route("origin", config.FETCH_PROXY_GEO)
                 ] if config.FETCH_PROXY_GEO else []
    elif _proxy_down(err) or bot:
        # כותרות אחרות לא ישנו דבר, רק יציאה אחרת
        order = [r for r in links.routes(url) if r.mode == "origin"]
    elif "403" in low or "forbidden" in low:
        order = [r for r in links.routes(url)
                 if r.mode == "origin" or not _is_youtube(url)]
    else:
        return None
    return next((r for r in order if r not in tried), None)


async def _read_info(url: str, timeout: float, what: str) -> bytes | None:
    """קורא בכל דרך שיש לה סיכוי, וזוכר את זו שעבדה גם להורדה."""
    _info_why.pop(url, None)
    try:
        link = await links.resolve(url)
    except links.PageError as exc:
        _info_why[url] = str(exc)
        return None
    playlist = ""
    if links.is_playlist(link):
        _, playlist, why = await links.open_playlist(link)
        if not playlist:
            _info_why[url] = f"השרת של הסרטון סירב בכל הדרכים ({why})."
            return None

    async def attempt(mode: str, proxy: str):
        cmd = _command() + _browser_args(link, mode, proxy) + _base_args() + [
            "-J", "--no-warnings", "--no-playlist", link]
        # בחו"ל בלי העוגיות של החשבון הישראלי
        if config.FETCH_COOKIES and proxy != (config.FETCH_PROXY_GEO or "-"):
            cmd += ["--cookies", config.FETCH_COOKIES]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=child_env(),
            start_new_session=True)
        try:
            out, err = await asyncio.wait_for(proc.communicate(),
                                              timeout=timeout)
        except asyncio.TimeoutError:
            kill_tree(proc)
            raise
        return proc.returncode, out, err.decode("utf-8", "replace")

    route = links.known(link) or links.Route()
    tried: list[links.Route] = []
    err = ""
    until = time.monotonic() + timeout * 2
    while route is not None and time.monotonic() < until:
        tried.append(route)
        try:
            code, out, err = await attempt(route.mode, route.proxy)
        except (asyncio.TimeoutError, OSError) as exc:
            log.warning("%s נכשלה (%s)", what, exc or type(exc).__name__)
            err = "timed out"
            break
        if code == 0 and out:
            if route != links.Route():
                links.remember(link, route)
            return out
        route = _next_route(link, err, tried)
        if route is not None:
            log.info("%s: מנסה דרך אחרת (%s)", what, route.mode)
    if playlist:
        # הרשימה עצמה נקראה: האיכויות ידועות גם בלי yt-dlp
        return json.dumps({"formats": [
            {"height": h, "vcodec": "avc1", "acodec": "mp4a"}
            for h in links.heights_in(playlist)]}).encode()
    if err:
        # השגיאה נזרקה עד כה ל-DEVNULL, והקורא קיבל רשימה ריקה בלי
        # שום רמז למה. נמדד: שעה שלמה של חיפוש תקלה אצלנו
        _info_why[url] = ("הקישור לא ענה בזמן." if err == "timed out"
                          else _explain(err, link))
        log.warning("קריאת הקישור נכשלה — %s", _info_why[url])
    return None


async def heights(url: str, timeout: float = 45.0) -> list[int]:
    """הרזולוציות שבאמת קיימות בקישור, מהגבוהה לנמוכה.

    רשימה קבועה היא ניחוש: לסרטון אחד יש 1080p ולאחר רק 360p, ולהציע
    למשתמש איכות שאינה קיימת זה להבטיח לו משהו שלא יקבל. yt-dlp כבר
    יודע מה יש — שואלים אותו.

    כישלון אינו מפיל כלום: הקורא נופל לרשימה הקבועה
    """
    out = await _info_json(url, timeout, "בדיקת איכויות")
    if out is None:
        return []
    try:
        info = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        return []

    found = set()
    for item in info.get("formats") or ():
        # רק מסלולי וידאו אמיתיים. מסלול שמע נקי מדווח vcodec="none"
        if (item.get("vcodec") or "none") == "none":
            continue
        tall = item.get("height")
        if isinstance(tall, int) and tall > 0:
            found.add(tall)
    ordered = sorted(found, reverse=True)
    log.info("איכויות זמינות בקישור: %s",
             ", ".join(f"{h}p" for h in ordered) or "לא נמצאו")
    return ordered


async def subtitle_tracks(url: str, timeout: float = 45.0) -> list[dict]:
    """הכתוביות שקיימות בקישור, הידניות לפני האוטומטיות.

    זה הקיצור הגדול ביותר שיש לנו. כתוביות שהועלו לסרטון נושאות
    תזמונים נכונים — בדיוק הדבר שהכי קשה לנו לייצר — ולכן קישור שיש
    לו כתוביות אינו צריך תמלול בכלל: לא Groq, לא ג'מיני, ואף אחת
    מההזיות שהתמלול מביא איתו. נשאר רק לתרגם.

    כתוביות ידניות קודמות לאוטומטיות תמיד: האוטומטיות הן תמלול מכונה
    של יוטיוב, ואין להן יתרון על התמלול שלנו — חוץ מהתזמון
    """
    out = await _info_json(url, timeout, "בדיקת כתוביות")
    if out is None:
        return []
    try:
        info = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        return []

    found: list[dict] = []
    seen: set[str] = set()
    for store, made in (("subtitles", False), ("automatic_captions", True)):
        for code, items in (info.get(store) or {}).items():
            if code in seen or not items:
                continue
            seen.add(code)
            found.append({
                "code": code,
                "name": media.LANGUAGE_NAMES.get(code.split("-")[0], code),
                "auto": made,
            })
    # ידניות קודם, ובתוך כל קבוצה לפי שם
    found.sort(key=lambda t: (t["auto"], t["name"]))
    log.info("כתוביות בקישור: %s", ", ".join(
        f"{t['name']}{' (אוטומטי)' if t['auto'] else ''}"
        for t in found) or "אין")
    return found


def _unroll(work: Path) -> Path | None:
    """פורס VTT אוטומטי שירד לקובץ SRT עם שורה לכל משפט, או None."""
    from . import srt
    for found in sorted(work.glob("linked*.vtt")):
        try:
            cues = srt.unroll_vtt(found.read_text(encoding="utf-8",
                                                  errors="replace"))
        except OSError as exc:
            log.warning("קריאת ה-VTT נכשלה (%s)", exc)
            continue
        if not cues:
            continue
        target = found.with_suffix(".srt")
        target.write_text(srt.render(cues), encoding="utf-8")
        log.info("כתוביות אוטומטיות נפרסו: %d משפטים מתוך %s",
                 len(cues), found.name)
        return target
    log.warning("לא ירד VTT שאפשר לפרוס")
    return None


async def grab_subtitles(url: str, work: Path, code: str,
                         auto: bool = False,
                         timeout: float = 120.0) -> Path | None:
    """מוריד את קובץ הכתוביות מהקישור וממיר ל-SRT. ללא הווידאו."""
    work.mkdir(parents=True, exist_ok=True)
    target = work / "linked"
    try:
        url = await links.resolve(url)
    except links.PageError as exc:
        log.warning("הורדת הכתוביות נכשלה (%s)", exc)
        return None
    route = links.known(url) or links.Route()
    cmd = _command() + _browser_args(url, route.mode, route.proxy
                                     ) + _base_args() + [
        "--skip-download", "--no-playlist", "--no-warnings",
        "--write-auto-subs" if auto else "--write-subs",
        "--sub-langs", code,
    ]
    # כתוביות אוטומטיות יורדות כ-VTT ונפרסות אצלנו. ההמרה ל-SRT של
    # yt-dlp מאבדת את הכתובית שבה כל משפט שאחרי שתיקה נאמר — ראו
    # srt.unroll_vtt. כתוביות ידניות אינן מתגלגלות, ושם ההמרה תקינה
    cmd += (["--sub-format", "vtt"] if auto else ["--convert-subs", "srt"])
    cmd += ["-o", str(target) + ".%(ext)s", url]
    if config.FETCH_COOKIES:
        cmd += ["--cookies", config.FETCH_COOKIES]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE, env=child_env())
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, OSError) as exc:
        log.warning("הורדת הכתוביות נכשלה (%s)", exc)
        return None
    if proc.returncode != 0:
        log.warning("הורדת הכתוביות נכשלה: %s",
                    err.decode("utf-8", "replace").strip()[-200:])
        return None
    if auto:
        unrolled = _unroll(work)
        if unrolled is not None:
            return unrolled
    # ‏yt-dlp מוסיף את קוד השפה לשם, ולא תמיד בדיוק כפי שביקשנו
    hits = sorted(work.glob("linked*.srt"))
    if not hits:
        log.warning("הורדת הכתוביות הסתיימה בלי קובץ SRT")
        return None
    log.info("כתוביות הורדו מהקישור: %s (%d בתים)",
             hits[0].name, hits[0].stat().st_size)
    return hits[0]


async def audio_options(url: str, timeout: float = 45.0) -> list[dict]:
    """שפות השמע שקיימות בקישור, אחת לכל שפה.

    ‏heights() מדלגת בכוונה על כל מסלול שמע — היא נבנתה לקרוא
    רזולוציות. התוצאה הייתה שקישור עם כמה שפות נראה לבוט כמו קישור
    עם אחת, והתבנית bestvideo+bestaudio הורידה את מה ש-yt-dlp חשב
    שהוא "הטוב ביותר" — כלומר שפת ברירת המחדל של האתר, לא זו שרוצים.

    לכל שפה יש בדרך כלל כמה מסלולים בקצבי סיב שונים. נשמר הטוב
    ביותר לכל שפה, אחרת המשתמש היה מקבל שתים־עשרה כפתורים כדי
    לבחור בין שתי שפות
    """
    out = await _info_json(url, timeout, "בדיקת שפות שמע")
    if out is None:
        return []
    try:
        info = json.loads(out.decode("utf-8", "replace"))
    except ValueError:
        return []

    best: dict[str, dict] = {}
    for item in info.get("formats") or ():
        # מסלול שמע נקי בלבד: יש קול ואין וידאו
        if (item.get("vcodec") or "none") != "none":
            continue
        if (item.get("acodec") or "none") == "none":
            continue
        ident = str(item.get("format_id") or "")
        if not ident:
            continue
        code = str(item.get("language") or "und").lower()
        rate = float(item.get("abr") or 0.0)
        if code not in best or rate > best[code]["abr"]:
            best[code] = {
                "id": ident,
                "language": code,
                "name": media.LANGUAGE_NAMES.get(code, code),
                "abr": rate,
                "note": str(item.get("format_note") or "").strip(),
            }
    found = sorted(best.values(), key=lambda t: t["name"])
    log.info("שפות שמע בקישור: %s",
             ", ".join(f"{t['name']} ({t['id']})" for t in found) or "לא נמצאו")
    return found


def format_for(quality: str, audio: str = "") -> str:
    """בוחר תבנית yt-dlp לפי הרזולוציה שהמשתמש ביקש.

    "best" מוריד את הקיים הטוב ביותר, כולל 4K. כל השאר תוקרה בגובה,
    עם נפילה אחורה לכל מה שקיים — אחרת סרטון שאין לו את הרזולוציה
    המדויקת פשוט נכשל במקום לרדת דרגה
    """
    # רצועת שמע מפורשת גוברת על "הטוב ביותר": זו כל המטרה של הבחירה.
    # הנפילה האחורית נשארת bestaudio, כדי שמזהה שפג תוקפו לא יפיל
    # את ההורדה כולה
    want = f"{audio}/bestaudio" if audio else "bestaudio"
    if not quality or quality == "best":
        if not quality:
            return (f"bestvideo+{want}/best" if audio else config.FETCH_FORMAT)
        return f"bestvideo+{want}/best"
    if not quality.isdigit():
        return (f"bestvideo+{want}/best" if audio else config.FETCH_FORMAT)
    return (f"bestvideo[height<={quality}]+{want}/"
            f"best[height<={quality}]/best")


def prefer_avc(fmt: str) -> str:
    """אותה תבנית, אבל עם עדיפות לווידאו H.264 (avc1) ולשמע m4a."""
    base = fmt or "bestvideo+bestaudio/best"
    picks = []
    for option in base.split("/"):
        if option.startswith("bestvideo"):
            picks.append(option.replace("bestvideo", "bestvideo[vcodec^=avc1]", 1))
        elif option.startswith("best") and "+" not in option:
            picks.append(option.replace("best", "best[vcodec^=avc1]", 1))
    return "/".join(picks + [base])


async def download(url: str, work: Path, on_progress=None,
                   fmt: str = "") -> Path:
    """מוריד מקישור. cobalt קודם אם הוגדר, אחרת yt-dlp."""
    from . import torrent
    if torrent.is_torrent(url):
        try:
            return await torrent.download(url, work, on_progress)
        except torrent.TorrentError as exc:
            raise FetchError(str(exc)) from exc
    page = url
    try:
        url = await links.resolve(page)
    except links.PageError as exc:
        raise FetchError(str(exc)) from exc
    if links.is_playlist(url) and links.known(url) is None:
        await links.open_playlist(url)     # זוכר את הדרך שעובדת
    got = await _download(url, work, on_progress, fmt)
    if page != url and links.title_of(page):
        naming.note_origin(work, links.title_of(page))
    return got


async def _renewing(page: str, url: str, work: Path, on_progress=None,
                    fmt: str = "") -> Path:
    """[RENEW] רשימת מקטעים מדף, שמתחדשת כשהכתובת מפסיקה לעבוד באמצע.

    נמדד אצל המשתמש (28/12): NOW ירד דרך הפרוקסי, ואחרי 192MB נעצר לתשע
    דקות. הכתובת חתומה ל-IP, וכשהוא מתחלף כל מקטע מסורב; yt-dlp עבר
    אחד אחד על כל שאר הסרט, וכישלון רגיל היה מוחק את מה שכבר ירד.
    כאן נשארים הקבצים החלקיים, מבקשים כתובת חדשה, ו-yt-dlp ממשיך משם
    """
    most, idle = 0, 0
    lanes = max(1, config.FETCH_PAGE_CONNECTIONS)
    if await links.race(page, url, lanes):
        url = ""
    while True:
        try:
            if not url:
                url = await links.renew(page)
            route = links.known(url) or links.Route()
            return await _ytdlp_once(
                url, work, on_progress, fmt, route.mode, proxy=route.proxy,
                cookies_ok=route.proxy != (config.FETCH_PROXY_GEO or "-"),
                steady=lanes)
        except StalePlayer:
            raise
        except (FetchError, links.PageError) as exc:
            have = disk_bytes(work)
            idle = 0 if have > most + 1048576 else idle + 1
            most = max(most, have)
            low = str(exc).lower()
            if (idle >= RENEW_TRIES or "no space" in low
                    or "אין מקום" in low):
                raise FetchError(str(exc)) from exc
            log.warning("[RENEW] ההורדה נקטעה ב-%.0fMB (%s) — כתובת חדשה "
                        "וממשיכים משם", have / 1048576, str(exc)[:80])
            if on_progress:
                try:
                    await on_progress(have, 0, 0.0, "🔁 הקישור נקטע — ממשיך "
                                                    "מאותה נקודה…")
                except Exception:  # noqa: BLE001
                    pass
            url = ""
            if idle > 1:
                links.drop_preferred(page)      # המהירה מתה: גם האחרות
            lanes = max(min(4, lanes), lanes // 2)
            await asyncio.sleep(RENEW_PAUSE * idle)


async def _download(url: str, work: Path, on_progress=None,
                    fmt: str = "") -> Path:
    if config.COBALT_URL:
        try:
            return await _cobalt(url, work, on_progress)
        except FetchError as exc:
            log.warning("cobalt נכשל (%s), עוברים ל-yt-dlp", exc)
    try:
        got = await _ytdlp(url, work, on_progress, fmt)
    except StalePlayer:
        # yt-dlp עודכן באמצע הכישלון. ניסיון אחד נוסף, ורק אחד:
        # אם גם הגרסה החדשה נכשלת זו כבר לא בעיית גרסה
        log.warning("מנסה שוב עם הגרסה המעודכנת")
        for leftover in work.glob("source.*"):
            leftover.unlink(missing_ok=True)
        got = await _ytdlp(url, work, on_progress, fmt)
    # קישורי HLS (m3u8) מחזיקים את השמע כרצועה נפרדת. כשהתבנית נופלת
    # ל-best[height<=…] יורד וידאו בלבד — וסרט שקט. נבדק כאן ולא בונים
    # על התבנית: אם אין שמע, מורידים שוב עם בקשה מפורשת לווידאו ולשמע
    if not await media.audio_tracks(got) and "+ba" not in (fmt or ""):
        log.warning("הקובץ שירד בלי שמע — מוריד שוב וידאו ושמע בנפרד")
        for stale in work.glob("source.*"):
            stale.unlink(missing_ok=True)
        height = re.search(r"height<=(\d+)", fmt or "")
        again = (f"bv*[height<={height.group(1)}]+ba/bv*+ba" if height
                 else "bv*+ba")
        got = await _audible(url, work, on_progress, again)
    return got


async def _audible(url: str, work: Path, on_progress, fmt: str) -> Path:
    """הורדה חוזרת שדורשת שמע במפורש. נפרדת כדי שהניסיון החוזר אחרי
    עדכון yt-dlp יישאר יחיד ב-download, ולא יתערבב עם זה"""
    return await _ytdlp(url, work, on_progress, fmt)


async def _cobalt(url: str, work: Path, on_progress=None) -> Path:
    """מוריד דרך שרת cobalt מקומי.

    שולחים לו קישור, הוא מחזיר כתובת הורדה ישירה.

    B14: כאן היה כתוב ש-cobalt "פותר את זה בלי מפתחות ובלי חשבון". זה
    כבר לא מדויק ליוטיוב: גם cobalt נתקל היום בדרישת "הוכח שאינך בוט",
    וה-README שלו עצמו ממליץ לחבר אליו שרת PO token. הוא עדיין שווה
    כמסלול ראשון — הוא מצליח בחלק מהמקרים שבהם yt-dlp נכשל, ונפילה
    ממנו ל-yt-dlp היא מיידית — אבל אינו פתרון קסם, ועדיף שזה יהיה
    כתוב מאשר שיתגלה בשטח.
    """
    import httpx

    body = {
        "url": url,
        "videoQuality": config.COBALT_QUALITY,
        "filenameStyle": "basic",
        "downloadMode": "auto",
    }
    headers = {"Accept": "application/json", "Content-Type": "application/json"}

    async with httpx.AsyncClient(timeout=httpx.Timeout(900.0, connect=20.0)) as http:
        try:
            answer = await http.post(config.COBALT_URL + "/", json=body,
                                     headers=headers)
            data = answer.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise FetchError(f"שרת cobalt לא הגיב: {exc}") from None

        status = data.get("status")
        if status == "error":
            code = (data.get("error") or {}).get("code", "")
            raise FetchError(f"cobalt סירב: {code or data}")
        if status == "picker":
            items = [i for i in data.get("picker", []) if i.get("type") != "photo"]
            if not items:
                raise FetchError("cobalt החזיר רק תמונות")
            link, name = items[0].get("url"), "source.mp4"
        elif status in ("tunnel", "redirect", "local-processing"):
            link = data.get("url") or next(iter(data.get("tunnel") or []), None)
            name = data.get("filename") or "source.mp4"
        else:
            raise FetchError(f"תשובה לא מוכרת מ-cobalt: {status}")
        if not link:
            raise FetchError("cobalt לא החזיר כתובת הורדה")

        suffix = Path(name).suffix or ".mp4"
        target = work / f"source{suffix}"
        done = 0
        naming.note_origin(work, name)
        log.info("מוריד דרך cobalt: %s", name)
        try:
            async with http.stream("GET", link) as stream:
                stream.raise_for_status()
                total = int(stream.headers.get("content-length") or 0)
                with target.open("wb") as fh:
                    async for block in stream.aiter_bytes(1024 * 256):
                        fh.write(block)
                        done += len(block)
                        if on_progress:
                            await on_progress(done, total, 0.0)
        except httpx.HTTPError as exc:
            target.unlink(missing_ok=True)
            raise FetchError(f"ההורדה מ-cobalt נקטעה: {exc}") from None

    if not target.exists() or target.stat().st_size < 1024:
        raise FetchError("cobalt החזיר קובץ ריק")
    log.info("הורד דרך cobalt: %s (%.1f MB)",
             target.name, target.stat().st_size / 1048576)
    return target


# מפסק זרם: אחרי כמה כשלונות רצופים אין טעם להמשיך לדפוק על אותה דלת.
# יוטיוב מחמירה את החסימה כשממשיכים לנסות, ולכן עדיף לעצור, להודיע
# בבירור, ולתת לזה לנוח
_failures = 0
_blocked_until = 0.0


def _breaker_open() -> float:
    """כמה שניות נותרו לחסימה העצמית, או 0 אם פתוח."""
    return max(0.0, _blocked_until - time.monotonic())


def _note_failure() -> None:
    global _failures, _blocked_until
    _failures += 1
    if _failures >= config.FETCH_BREAKER_FAILS:
        _blocked_until = time.monotonic() + config.FETCH_BREAKER_REST
        log.warning("%d כשלונות רצופים — עוצרים הורדות מקישור ל-%.0f דקות",
                    _failures, config.FETCH_BREAKER_REST / 60)


def _note_success() -> None:
    global _failures, _blocked_until
    _failures = 0
    _blocked_until = 0.0


# כמה סבבים נוספים לקישור שעובר בפרוקסי, ובאיזה מרווח. נמדד אצל המשתמש
# (4/12): טיקטוק דרך WARP נכשל ב-403 ו-"Connection refused", ואותו קישור
# בדיוק ירד דקות אחר כך בלי שום שינוי — הפרוקסי החינמי פשוט מתנדנד
PROXY_ROUNDS = 2
PROXY_PAUSE = 20.0
# [RENEW] כמה ניסיונות ברצף בלי אף מגה־בייט חדש עד שמוותרים, והמרווח
RENEW_TRIES = 5
RENEW_STALL = 25.0
RENEW_PAUSE = 10.0
# סימן ל-_browser_args: לעקוף את FETCH_PROXY ולהוריד ישר מהשרת
DIRECT = links.DIRECT


def _proxy_down(text: str) -> bool:
    """הפרוקסי עצמו לא מגיע לאתר — לא האתר שסירב.

    נמדד אצל המשתמש: "Socks5Error(4, 'Host unreachable')" מ-WARP. התקלה
    בצד הפרוקסי, ולכן כותרות אחרות או המתנה של 20 שניות לא עוזרות
    תמיד — אבל הורדה ישירה מהשרת לרוב כן"""
    low = (text or "").lower()
    # נמדד גם: "SocksHTTPSConnection(host=...): Failed to establish a new
    # connection: [Errno 111] Connection refused" — הפרוקסי עצמו לא מאזין
    # (WARP נפל). ‏SocksHTTPSConnection אומר שהחיבור נכשל מול הפרוקסי
    socks_dead = ("socks" in low and "connection" in low
                  and ("connection refused" in low or "errno 111" in low))
    return socks_dead or any(k in low for k in (
        "socks5error", "proxyerror", "socks error",
        "host unreachable", "network unreachable",
        "general socks server failure",
        "unable to connect to proxy"))


def _server_blocked(text: str, url: str) -> bool:
    """האתר מסרב לכתובת של השרת, ולכן יציאה אחרת עשויה לעזור."""
    # ההודעה מגיעה גם אחרי _explain, בנוסח העברי
    return "403" in text or (_is_youtube(url) and (
        _is_block(text) or "אימות שאינך בוט" in text or "(429)" in text))


def _flaky(text: str) -> bool:
    low = (text or "").lower()
    return _proxy_down(text) or any(
        k in low for k in ("403", "forbidden", "connection refused",
                           "timed out", "connection reset", "giving up after"))


async def _ytdlp(url: str, work: Path, on_progress=None,
                 fmt: str = "") -> Path:
    """כמו _ytdlp_ladder, ובקישור שעובר בפרוקסי — עוד סבב אחרי הפסקה."""
    if links.page_of(url):
        return await _renewing(links.page_of(url), url, work, on_progress, fmt)
    rounds = 1 + (PROXY_ROUNDS if proxied(url) else 0)
    for turn in range(rounds):
        try:
            return await _ytdlp_ladder(url, work, on_progress, fmt)
        except StalePlayer:
            raise
        except FetchError as exc:
            if (config.FETCH_PROXY and not proxied(url)
                    and _server_blocked(str(exc), url)):
                # האתר אינו ברשימת FETCH_PROXY_HOSTS, והוא חוסם את השרת
                # באותה צורה: הפרוקסי עדיף על כישלון
                log.warning("האתר חוסם את השרת — מנסה דרך הפרוקסי")
                for leftover in work.glob("source.*"):
                    leftover.unlink(missing_ok=True)
                return await _ytdlp_ladder(url, work, on_progress, fmt,
                                           proxy=config.FETCH_PROXY)
            if turn == rounds - 1 and proxied(url) and _proxy_down(str(exc)):
                # הפרוקסי מת לגמרי. ניסיון אחרון בלעדיו — עדיף הורדה ישירה
                # שאולי תיחסם מאשר כישלון ודאי
                log.warning("הפרוקסי לא מגיע לאתר (%s) — מנסה הורדה ישירה",
                            str(exc)[:80])
                for leftover in work.glob("source.*"):
                    leftover.unlink(missing_ok=True)
                if on_progress:
                    try:
                        await on_progress(0, 0, 0.0,
                                          "🔁 הפרוקסי לא זמין — מוריד ישירות…")
                    except Exception:  # noqa: BLE001
                        pass
                return await _ytdlp_ladder(url, work, on_progress, fmt,
                                           proxy=DIRECT)
            if turn == rounds - 1 or not _flaky(str(exc)):
                raise
            log.warning("הורדה דרך הפרוקסי נכשלה (%s) — ניסיון נוסף בעוד "
                        "%.0f שניות", str(exc)[:80], PROXY_PAUSE)
            for leftover in work.glob("source.*"):
                leftover.unlink(missing_ok=True)
            if on_progress:
                try:
                    await on_progress(0, 0, 0.0, "🔁 הפרוקסי התנדנד — מנסה שוב…")
                except Exception:  # noqa: BLE001
                    pass
            await asyncio.sleep(PROXY_PAUSE)
    raise FetchError("ההורדה נכשלה")


async def _ytdlp_ladder(url: str, work: Path, on_progress=None,
                        fmt: str = "", proxy: str = "") -> Path:
    """מוריד, ואחרי 403 מנסה שוב עם כותרות אחרות. ראו HEADER_LADDER."""
    ladder = ("origin",) if _is_youtube(url) else HEADER_LADDER
    route = None if proxy else links.known(url)
    if route is not None:
        # [ROUTES] הדרך שכבר הוכיחה את עצמה בקריאת האיכויות
        try:
            return await _ytdlp_once(
                url, work, on_progress, fmt, route.mode, proxy=route.proxy,
                cookies_ok=route.proxy != (config.FETCH_PROXY_GEO or "-"))
        except StalePlayer:
            raise
        except FetchError as exc:
            if not _flaky(str(exc)) and not _geo_blocked(str(exc)):
                raise
            log.warning("הדרך הזכורה נכשלה (%s) — מתחיל מהתחלה",
                        str(exc)[:80])
            links.forget(url)
            for leftover in work.glob("source.*"):
                leftover.unlink(missing_ok=True)
    for step, mode in enumerate(ladder):
        try:
            return await _ytdlp_once(url, work, on_progress, fmt, mode,
                                     **({"proxy": proxy} if proxy else {}))
        except FetchError as exc:
            text = str(exc)
            if _geo_blocked(text) and config.FETCH_PROXY_GEO:
                # חסום בישראל: ניסיון אחד דרך פרוקסי במדינה אחרת
                log.warning("הסרטון חסום גיאוגרפית — מנסה דרך הפרוקסי "
                            "של חו\"ל")
                for leftover in work.glob("source.*"):
                    leftover.unlink(missing_ok=True)
                return await _ytdlp_once(url, work, on_progress, fmt, mode,
                                         proxy=config.FETCH_PROXY_GEO,
                                         cookies_ok=False)
            if "403" not in text or step == len(ladder) - 1:
                raise
            log.warning("403 עם כותרות '%s' — מנסה '%s'", mode,
                        ladder[step + 1])
            for leftover in work.glob("source.*"):
                leftover.unlink(missing_ok=True)
    raise FetchError("ההורדה נכשלה")


def _geo_blocked(text: str) -> bool:
    low = (text or "").lower()
    # ההודעה מגיעה כבר מתורגמת ב-_explain, ולכן גם הנוסח העברי שלה
    return ("available in your country" in low or "geo restrict" in low
            or "חסום לצפייה מישראל" in text)


async def _ytdlp_once(url: str, work: Path, on_progress=None,
                      fmt: str = "", mode: str = "origin",
                      proxy: str = "", cookies_ok: bool = True,
                      steady: int = 0) -> Path:
    """מוריד את הווידאו הטוב ביותר שנכנס במגבלה, וממזג לקובץ אחד.

    steady: כמה מקטעים במקביל בהורדה שמתחדשת. תקיעה מפילה את הניסיון,
    ומי שקרא ממשיך משם (_renewing). 0 = הורדה רגילה"""
    if not available():
        raise FetchError("yt-dlp לא מותקן על השרת. התקנה: pip install yt-dlp")
    rest = _breaker_open()
    if rest:
        raise FetchError(
            f"יוטיוב חוסמת את השרת כרגע. ניסינו {config.FETCH_BREAKER_FAILS} "
            f"פעמים ברצף ונכשלנו, ולכן ההורדות מקישור מושהות עוד "
            f"{rest / 60:.0f} דקות כדי לא להחמיר את החסימה.\n"
            "בינתיים אפשר לשלוח את הקובץ ישירות לבוט.")

    target = work / "source.%(ext)s"
    cookies = (Path(config.FETCH_COOKIES)
               if config.FETCH_COOKIES and cookies_ok else None)
    if cookies and not cookies.exists():
        log.warning("קובץ העוגיות לא נמצא ב-%s", cookies)
        cookies = None

    cmd = _command() + _browser_args(url, mode, proxy) + _base_args() + [
        "--no-playlist", "--newline",
        "--progress-template", TEMPLATE,
        "-f", _format_for(url, fmt),
        "--merge-output-format", "mp4",
        "--retries", "10", "--fragment-retries", "10",
        "--concurrent-fragments", str(steady or config.FETCH_CONNECTIONS),
    ] + _aria2_args(url, proxy) + [
        "-o", str(target),
        # [NAMING] הקובץ תמיד נקרא source, ולכן השם האמיתי נרשם בצד
        "--print-to-file", "before_dl:%(title)s",
        str(work / naming.ORIGIN_FILE).replace("%", "%%"),
    ] + (["--cookies", str(cookies)] if cookies else []) + (
        # מקטע לעולם לא מדולג: הוא חוזר עד שהשעון שלמטה עוצר הכול.
        # --abort-on-unavailable-fragments נבדק ונפסל: yt-dlp סוגר את הקובץ
        # ואז רושם את המקטע שלפני התקלה כגמור, והוא נעלם בהמשך ההורדה
        ["--fragment-retries", "infinite", "--retries", "infinite",
         "--retry-sleep", "fragment:2"] if steady else []) + [url]
    log.info("מוריד מקישור: %s", url)
    # איזה מוריד באמת פועל קובע אם ההתקדמות מדווחת מהמוריד או מהדיסק,
    # ובלי השורה הזאת אין דרך לדעת זאת מהלוג
    log.info("מוריד: %s · חלקים במקביל: %s · תבנית: %s",
             # aria2c אינו יודע רשימות HLS, ו-yt-dlp מוריד אותן בעצמו
             "aria2c" if "--downloader" in cmd and not steady
             else "פנימי של yt-dlp",
             steady or config.FETCH_CONNECTIONS, _format_for(url, fmt))

    # קבוצת תהליכים משלו: yt-dlp מפעיל ffmpeg או aria2c כתהליכי בן, וכשעוצרים
    # רק אותו הם ממשיכים לרוץ יתומים. נמדד אצל המשתמש: "העבודה נעצרה"
    # הופיע על המסך, ו-ffmpeg המשיך להוריד את הקישור שש שעות אחר כך
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=child_env(), start_new_session=True,
    )

    # מצב משותף בין המוריד לשעון הדיסק: מתי דווח לאחרונה וכמה בסך הכל
    seen = {"at": 0.0, "total": 0.0, "stuck": 0.0, "hole": 0.0}

    async def pump() -> None:
        assert proc.stdout
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if steady and "skipping fragment" in line.lower():
                seen["hole"] = 1.0
                kill_tree(proc)
            if not line.startswith("zx ") or not on_progress:
                if line and not line.startswith("zx "):
                    log.debug("yt-dlp: %s", line[:120])
                continue
            parts = line.split()
            if len(parts) < 5:
                continue
            done = _number(parts[1])
            total = _number(parts[2]) or _number(parts[3])
            # ה-ETA של yt-dlp מחושב על הקצב שלו עצמו, והוא מדויק
            # יותר מהערכה שנבנה מבחוץ על ממוצע נע
            eta = _number(parts[5]) if len(parts) > 5 else 0.0
            # קישורי HLS (m3u8) אינם מוסרים גודל כולל — רק כמה חלקים
            # יש וכמה ירדו. נמדד אצל המשתמש: "מוריד · 3355MB" בלי
            # אחוזים ובלי זמן משוער. מהחלקים אפשר להעריך את שניהם
            index = _number(parts[6]) if len(parts) > 6 else 0.0
            count = _number(parts[7]) if len(parts) > 7 else 0.0
            if not total and index > 0 and count >= index:
                total = done * count / index
            speed = _number(parts[4])
            if not eta and total > done and speed > 0:
                eta = (total - done) / speed
            seen["at"] = time.monotonic()
            seen["total"] = total or seen["total"]
            await on_progress(done, total, eta)

    async def watch() -> None:
        """מדווח מהדיסק כשהמוריד שותק, ומזהה תקיעה אמיתית."""
        if not on_progress and not steady:
            return
        grew_at = time.monotonic()
        most = 0
        while proc.returncode is None:
            await asyncio.sleep(config.FETCH_WATCH_EVERY)
            now = time.monotonic()
            if steady:
                done = disk_bytes(work)
                if done != most:
                    most, grew_at = done, now
                # אחרי המקטע האחרון נשארת רק האריזה, והיא אינה תקיעה
                if (now - grew_at > min(RENEW_STALL, config.FETCH_STALL)
                        and any(work.glob("*.ytdl"))):
                    seen["stuck"] = now - grew_at
                    kill_tree(proc)
                    return
            if not on_progress:
                continue
            if now - seen["at"] < config.FETCH_WATCH_EVERY * 2.5:
                continue        # המוריד מדווח בעצמו — לא מתערבים
            done = disk_bytes(work)
            if done > most:
                most, grew_at = done, now
            note = ""
            idle = now - grew_at
            if idle > config.FETCH_STALL:
                note = f"לא זז {int(idle)}ש"
            try:
                await on_progress(done, seen["total"], 0.0, note)
            except asyncio.CancelledError:
                raise
            except Exception as exc:        # noqa: BLE001
                log.debug("דיווח מהדיסק נכשל: %s", exc)

    watcher = asyncio.ensure_future(watch())
    try:
        _, err = await asyncio.gather(
            pump(), proc.stderr.read() if proc.stderr else _none())
        await proc.wait()
    finally:
        watcher.cancel()
        # עצירה, שגיאה או כל יציאה אחרת לפני הסוף: כל העץ מת יחד
        kill_tree(proc)

    if seen["hole"]:
        # אי אפשר להמשיך מקובץ שחסר בו מקטע באמצע
        for leftover in work.glob("source.*"):
            leftover.unlink(missing_ok=True)
        raise FetchError("חלק מהסרט לא ירד")
    if seen["stuck"]:
        raise FetchError(f"האתר הפסיק לשלוח נתונים ({seen['stuck']:.0f} שניות)")
    if proc.returncode != 0:
        stderr = (err or b"").decode("utf-8", "replace")
        # רק חסימה אמיתית מקדמת את המפסק. קישור שגוי או סרטון פרטי הם
        # כישלון של הבקשה הזו ולא סימן שיוטיוב חוסמת את השרת
        if _is_block(stderr):
            _note_failure()
        if _stale_player(stderr) and await update_nightly():
            raise StalePlayer(_explain(stderr, url))
        raise FetchError(_explain(stderr, url))

    files = sorted(work.glob("source.*"), key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise FetchError("ההורדה הסתיימה אבל לא נוצר קובץ")
    _note_success()
    log.info("הורד: %s (%.1f MB)", files[0].name, files[0].stat().st_size / 1048576)
    return files[0]


def kill_tree(proc) -> None:
    """הורג תהליך שרץ בקבוצה משלו, יחד עם כל התהליכים שהוא הפעיל."""
    if proc is None or proc.returncode is not None:
        return
    import os
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
        log.warning("ההורדה נעצרה — המוריד ותהליכי הבן שלו נהרגו")
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


# מקומות התקנה מקובלים של deno, מעבר למה שנמצא ב-PATH
_DENO_DIRS = ("~/.deno/bin", "/usr/local/bin", "/opt/deno/bin", "/root/.deno/bin")


def deno_dir() -> str:
    """היכן נמצא deno, או מחרוזת ריקה אם אינו מותקן.

    B15: deno מותקן כברירת מחדל ל-~/.deno/bin, וה-PATH של systemd אינו
    כולל אותה. yt-dlp מדווח אז "אין סביבת JavaScript" אף שהכלי מותקן
    ועובד מצוין מהטרמינל — תקלה שנראית כמו חסימה של יוטיוב ואינה כזו.
    """
    found = shutil.which("deno")
    if found:
        return str(pathlib.Path(found).parent)
    for raw in _DENO_DIRS:
        candidate = pathlib.Path(raw).expanduser() / "deno"
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate.parent)
    return ""


def deno_ready() -> bool:
    return bool(deno_dir())


def child_env() -> dict:
    """סביבה לתהליכי הבן, עם deno ב-PATH גם כשה-שירות לא יודע עליו."""
    env = dict(os.environ)
    extra = deno_dir()
    if extra and extra not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = extra + os.pathsep + env.get("PATH", "")
    return env


# סימנים לכך שיוטיוב חוסמת את השרת, להבדיל מתקלה בבקשה עצמה
_BLOCK_SIGNS = ("sign in to confirm", "not a bot", "429", "too many requests",
                "failed to extract", "player response", "po token",
                "unable to download api page")


# סימנים לכך שהגרסה המותקנת ישנה ולא שהבקשה שגויה. יוטיוב משנה את
# הנגן כל כמה ימים, והתיקון נכנס ל-nightly תוך שעות
_STALE_SIGNS = (
    "failed to extract", "player response", "unable to extract",
    "nsig extraction failed", "signature extraction failed",
    "please report this issue", "update to the latest version",
)
_updated_at = 0.0


def _stale_player(stderr: str) -> bool:
    low = stderr.lower()
    return any(sign in low for sign in _STALE_SIGNS)


async def update_nightly() -> bool:
    """מעדכן את yt-dlp לערוץ nightly. מחזיר אם העדכון הצליח.

    ‏nightly ולא יציב: יוטיוב שוברת את הנגן כל כמה ימים, התיקון נכנס
    לערוץ הזה תוך שעות ולערוץ היציב רק אחרי שבועות. זה גם מה שהתיעוד
    של yt-dlp ממליץ למי שמוריד מיוטיוב.

    מרווח מינימלי בין ניסיונות, אחרת כל הורדה שנכשלת מריצה pip.
    """
    global _updated_at
    if not config.YTDLP_AUTO_UPDATE:
        return False
    now = time.monotonic()
    if _updated_at and now - _updated_at < config.YTDLP_UPDATE_EVERY:
        log.info("עדכון yt-dlp דולג — עודכן לפני %.0f דקות",
                 (now - _updated_at) / 60)
        return False
    _updated_at = now

    log.warning("יוטיוב שברה את הנגן — מעדכן את yt-dlp לערוץ nightly")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pip", "install", "-U", "--pre",
        "--disable-pip-version-check", "yt-dlp[default]",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    text = (out or b"").decode("utf-8", "replace")
    if proc.returncode != 0:
        log.error("עדכון yt-dlp נכשל:\n%s", text.strip()[-800:])
        return False

    # הגרסה החדשה נטענת רק בתהליך חדש. המודול שכבר מיובא נשאר ישן,
    # ולכן ההרצה הבאה חייבת להיות כתת-תהליך — וכך זה ממילא עובד כאן
    line = next((x for x in text.splitlines()
                 if "Successfully installed" in x), "")
    log.warning("yt-dlp עודכן. %s", line.strip() or "ללא שינוי גרסה")
    return "Successfully installed" in text


def _is_block(stderr: str) -> bool:
    low = stderr.lower()
    return any(sign in low for sign in _BLOCK_SIGNS)


def _explain(stderr: str, url: str = "") -> str:
    """הופך את השגיאה של yt-dlp להסבר שאפשר לפעול לפיו.

    יוטיוב חסמו הורדות מכתובות של שרתים, והשגיאה הגולמית לא מסבירה מה
    לעשות. שלוש התקלות הנפוצות מקבלות כאן הסבר ופתרון.

    ההסברים של יוטיוב חלים על קישורי יוטיוב בלבד. בלי התנאי הזה
    קישור שנכשל מסיבה אחרת לגמרי קיבל הסבר על PO token ועל עוגיות
    של יוטיוב — נמדד אצל המשתמש על קישור HLS שאין לו שום קשר אליה,
    והוא שלח אותו לרדוף אחרי פתרון שאינו קשור לתקלה
    """
    log.error("yt-dlp נכשל:\n%s", stderr.strip()[-2000:])
    low = stderr.lower()
    if _proxy_down(stderr):
        return ("הפרוקסי של ההורדות (FETCH_PROXY) לא זמין — הוא לא עונה "
                "או לא מגיע לאתר, וגם ניסיון ישיר מהשרת נכשל.\n"
                "בדרך כלל זה WARP שנפל. בשרת:\n"
                "<code>warp-cli status</code> ואם מנותק: "
                "<code>warp-cli connect</code>\n"
                "ואז לשלוח את הקישור שוב.")
    tube = _is_youtube(url) if url else True

    if tube and ("sign in" in low or "confirm you" in low
            or "not a bot" in low or "po token" in low):
        if config.FETCH_POT_URL:
            return ("יוטיוב דורשת אימות שאינך בוט, וגם שרת ה-PO token "
                    f"שהוגדר ({config.FETCH_POT_URL}) לא עזר. ודא שהוא רץ, "
                    "או הוסף קובץ עוגיות ב-FETCH_COOKIES.")
        return ("יוטיוב דורשת אימות שאינך בוט מכתובות של שרתים.\n"
                "שלוש דרכים, מהקלה לכבדה:\n"
                "1. לשלוח את הקובץ ישירות לבוט במקום קישור\n"
                "2. להפעיל שרת PO token ולהצביע עליו ב-FETCH_POT_URL:\n"
                "   docker run -d --name bgutil-provider -p 4416:4416 \\\n"
                "     brainicism/bgutil-ytdlp-pot-provider\n"
                "   FETCH_POT_URL=http://127.0.0.1:4416\n"
                "3. לייצא עוגיות מדפדפן מחובר ולהצביע ב-FETCH_COOKIES")
    # חסימה גיאוגרפית: המעלה בחר באילו מדינות הסרטון זמין, וישראל
    # אינה ביניהן. זו אינה חסימה של יוטיוב על השרת ואינה תקלה אצלנו,
    # ולכן גם לא עוגיות ולא PO token יעזרו — רק יציאה ממדינה אחרת.
    # נמדד אצל המשתמש: heights ו-subtitle_tracks חזרו ריקים, והוא
    # חיפש את התקלה אצלנו שעה שלמה
    if "available in your country" in low or "geo restrict" in low:
        if config.FETCH_PROXY_GEO:
            return ("הסרטון חסום לצפייה מישראל, וגם הפרוקסי של חו\"ל "
                    "לא עקף את זה — כנראה שגם הוא יושב במדינה חסומה, "
                    "או שיוטיוב דורשת ממנו אימות שאינו בוט.")
        return ("הסרטון הזה חסום לצפייה מישראל. המעלה הגביל את "
                "המדינות שבהן הוא זמין.\n"
                "זו אינה תקלה אצלנו: עוגיות ו-PO token לא יעזרו כאן.\n"
                "הפתרון הוא לצאת ממדינה מותרת — "
                "הגדר FETCH_PROXY_GEO לפרוקסי במדינה כזו.")
    if tube and ("429" in low or "too many requests" in low):
        return ("יוטיוב חוסם זמנית את כתובת השרת (429). נסה שוב בעוד "
                "כמה דקות, או הוסף קובץ עוגיות ב-FETCH_COOKIES.")
    if tube and ("failed to extract" in low or "player response" in low):
        return ("yt-dlp לא הצליח לקרוא את הנגן של יוטיוב — הגרסה שמותקנת "
                "ישנה מדי.\n"
                "עדכון: pip install -U --pre \"yt-dlp[default]\"")
    if "javascript runtime" in low:
        if deno_ready():
            return ("deno מותקן ב-" + deno_dir() + " אבל yt-dlp עדיין לא "
                    "מצא סביבת JavaScript. ודא שהשירות הופעל מחדש אחרי "
                    "ההתקנה.")
        return ("yt-dlp דורש סביבת JavaScript להורדה מיוטיוב, ו-deno "
                "אינו מותקן.\nהתקנה: curl -fsSL https://deno.land/install.sh | sh"
                "\nואז: systemctl restart zovexsub")
    if _is_drive(url) and ("too many users have viewed" in low
                           or "quota" in low
                           or "no video formats found" in low):
        # המכסה של דרייב היא על הקובץ ועל בעליו, לא על המוריד. היא
        # חוסמת בדיוק את מסלול הקובץ (source), ולכן yt-dlp נשאר בלי
        # שום תבנית ומדווח "No video formats found" — הודעה שאינה
        # מרמזת על הסיבה האמיתית ושולחת לפתוח באג
        return ("גוגל דרייב חסמה את הקובץ הזה במכסת הורדות: הוא נצפה "
                "או הורד יותר מדי בזמן קצר. זה על הקובץ עצמו ועל מי "
                "שהעלה אותו, ולא על השרת שלנו — ולכן גם החלפת IP או "
                "פרוקסי לא תעזור.\n"
                "שלוש דרכים, מהקלה לכבדה:\n"
                "1. לשלוח את הקובץ ישירות לבוט במקום קישור\n"
                "2. לפתוח את הקישור בדרייב, לעשות \"צור עותק\" "
                "לדרייב שלך, ולשלוח את הקישור לעותק — למכסה של "
                "העותק החדש אין היסטוריה\n"
                "3. לחכות. דרייב משחררת את המכסה תוך 24 שעות")
    if "403" in low or "forbidden" in low:
        # נמדד: curl חשוף מהשרת מקבל 403, ואותו קישור בדיוק עובר
        # מטלפון סלולרי באותה עיר. רשתות הפצה חוסמות טווחי אחסון
        # בלי קשר למדינה, והמסנן פועל לפני שהבקשה נקראת — ולכן אין
        # כותרת, גרסה או דגל שמשנים את זה
        if config.FETCH_PROXY:
            return ("האתר חוסם את הבקשה (403), גם דרך הפרוקסי שהוגדר "
                    "(FETCH_PROXY). ייתכן שגם הוא מזוהה ככתובת של שרת, "
                    "או שהקישור פג תוקף — העתק קישור טרי ונסה שוב.")
        return ("הקישור החזיר 403 (גישה נדחתה), גם אחרי שלושה ניסיונות "
                "עם כותרות שונות.\n"
                "סיבות אפשריות:\n"
                "• הקישור פג תוקף — קישורי m3u8 תקפים לזמן קצר. העתק "
                "קישור טרי ונסה שוב.\n"
                "• האתר חוסם רשתות של שרתים. זה נמדד בעבר על רשת הפצה "
                "אחרת, אבל לא כל אתר עושה את זה.\n"
                "אפשרויות: לשלוח את הקובץ ישירות לבוט, או להגדיר "
                "FETCH_PROXY לפרוקסי ברשת ביתית.")
    if "unsupported url" in low:
        return "הקישור הזה לא נתמך."
    if "private video" in low or "members-only" in low:
        return "הסרטון פרטי או למנויים בלבד."

    lines = [l for l in stderr.strip().splitlines() if l.strip()]
    return "\n".join(lines[-4:]) or "ההורדה מהקישור נכשלה"


async def _none() -> bytes:
    return b""
