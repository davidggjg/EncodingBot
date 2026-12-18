"""הורדת שידור חי בתזמון — רק למנהל.

המנהל שולח: ‎/record <קישור> <תאריך> <שעה> <דקות>‎. בשעה שנקבעה הבוט
מוריד את השידור — לא מקליט מסך: מוריד את חתיכות ה-HLS עצמן כמו שהשרת
משדר אותן, בלי קידוד, ולכן האיכות והגודל זהים למקור. אחרי מספר הדקות
שנקבע ההורדה נעצרת, הקרדיט נוסף לפתיחה בלי צריבה (media.replace_audio),
והקובץ עולה לטלגרם, עם פוסטר אם נשלח.

התזמון נשמר בקובץ ולא בזיכרון: בין התזמון לשידור יכולים לעבור ימים,
ובהם עדכונים והפעלות מחדש.

בשידורי כאן השמע הוא רצועה נפרדת. וידאו ושמע יורדים במקביל בשני
תהליכים, וכל אחד שומר את חותמות הזמן של השידור עצמו (MPEG-TS) — ולכן
החיבור ביניהם מסונכרן לפי שעון השידור, גם אם אחד התחיל שנייה אחרי השני.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config

log = logging.getLogger(__name__)

ZONE = ZoneInfo("Asia/Jerusalem")
_cover_wait: dict[int, str] = {}     # צ'אט ← מזהה התזמון שממתין לפוסטר


def _store() -> Path:
    return Path(config.RECORD_STORE)


def load() -> list[dict]:
    try:
        return json.loads(_store().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save(items: list[dict]) -> None:
    _store().parent.mkdir(parents=True, exist_ok=True)
    tmp = _store().with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(_store())


def parse_when(date: str, clock: str, now: datetime | None = None) -> datetime:
    """תאריך ושעה בשעון ישראל. תאריך: היום, מחר, 3/12, 03/12/2026, 2026-12-03."""
    now = now or datetime.now(ZONE)
    date = date.strip().lower()
    if date in ("היום", "today"):
        day = now.date()
    elif date in ("מחר", "tomorrow"):
        day = (now + timedelta(days=1)).date()
    elif re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", date):
        y, m, d = map(int, date.split("-"))
        day = datetime(y, m, d).date()
    else:
        found = re.fullmatch(r"(\d{1,2})[/.](\d{1,2})(?:[/.](\d{2,4}))?", date)
        if not found:
            raise ValueError(f"לא הבנתי את התאריך: {date}")
        d, m = int(found.group(1)), int(found.group(2))
        y = int(found.group(3)) if found.group(3) else now.year
        if y < 100:
            y += 2000
        day = datetime(y, m, d).date()
        # 3/1 בדצמבר — כנראה ינואר של השנה הבאה
        if not found.group(3) and day < now.date():
            day = datetime(y + 1, m, d).date()
    found = re.fullmatch(r"(\d{1,2}):(\d{2})", clock.strip())
    if not found:
        raise ValueError(f"לא הבנתי את השעה: {clock}")
    return datetime(day.year, day.month, day.day, int(found.group(1)),
                    int(found.group(2)), tzinfo=ZONE)


def add(chat: int, url: str, when: datetime, minutes: int) -> dict:
    item = {"id": uuid.uuid4().hex[:6], "chat": int(chat), "url": url,
            "start": when.timestamp(), "minutes": int(minutes),
            "cover": "", "status": "מתוזמן"}
    items = load()
    items.append(item)
    save(items)
    return item


def remove(item_id: str) -> bool:
    items = load()
    kept = [i for i in items if i["id"] != item_id]
    save(kept)
    return len(kept) != len(items)


def describe(item: dict) -> str:
    when = datetime.fromtimestamp(item["start"], ZONE)
    return (f"<code>{item['id']}</code> · {when:%d/%m %H:%M} · "
            f"{item['minutes']} דק׳ · {item['status']}"
            + (" · 🖼️" if item.get("cover") else ""))


# ── פוסטר ──────────────────────────────────────────────────────
def wanting_cover(chat) -> bool:
    return int(chat) in _cover_wait


def set_cover(chat, path: Path) -> bool:
    item_id = _cover_wait.pop(int(chat), "")
    items = load()
    for item in items:
        if item["id"] == item_id:
            item["cover"] = str(path)
            save(items)
            return True
    return False


def ask_cover(chat, item_id: str) -> None:
    _cover_wait[int(chat)] = item_id


# ── ההורדה עצמה ────────────────────────────────────────────────
async def _formats(url: str) -> tuple[str, str]:
    """(תבנית וידאו, תבנית שמע). שמע ריק = הווידאו כבר כולל שמע."""
    video, audio, _, _ = await _streams(url)
    return video, audio


async def _streams(url: str) -> tuple[str, str, str, str]:
    """(תבנית וידאו, תבנית שמע, כתובת הווידאו, כתובת השמע).

    הכתובות הן רשימות ה-HLS עצמן, כפי ש-yt-dlp מצא אותן. בעזרתן אפשר
    להוריד את החתיכות ישירות לפי הזמן שלהן (_grab_fragments)"""
    from . import fetch
    cmd = (fetch._command() + fetch._browser_args(url, _mode(url))
           + ["--no-config", "-4", "-J", "--no-playlist", url])
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
    if proc.returncode != 0:
        tail = err.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise RuntimeError("קריאת השידור נכשלה: " + " | ".join(tail))
    info = json.loads(out)
    formats = info.get("formats") or []
    video = [f for f in formats if f.get("vcodec") not in (None, "none")
             and (f.get("height") or 0) <= config.RECORD_MAX_HEIGHT]
    if not video:
        video = [f for f in formats if f.get("vcodec") not in (None, "none")]
    if not video:
        return "best", "", "", ""
    best = max(video, key=lambda f: ((f.get("height") or 0),
                                     (f.get("tbr") or 0)))
    vurl = best.get("url") or ""
    if best.get("acodec") not in (None, "none"):
        return best["format_id"], "", vurl, ""
    audio = [f for f in formats if f.get("vcodec") in (None, "none")
             and f.get("acodec") not in (None, "none")]
    if not audio:
        return best["format_id"], "", vurl, ""
    # שמע עברי קודם, אחרת הטוב ביותר
    audio.sort(key=lambda f: ((f.get("language") or "").startswith(("he", "iw")),
                              f.get("tbr") or 0), reverse=True)
    return (best["format_id"], audio[0]["format_id"], vurl,
            audio[0].get("url") or "")


def _mode(url: str) -> str:
    return "kan" if "kan" in url.lower() or "redge" in url.lower() else "origin"


async def _grab(url: str, fmt: str, out: Path, seconds: float,
                first: int = 0) -> None:
    """מוריד תבנית אחת מהשידור למשך seconds, ואז עוצר.

    yt-dlp עם ניסיונות חוזרים אינסופיים יכול להיתקע בלי לצאת: התהליך חי,
    והקובץ פשוט מפסיק לגדול (כך אבדה חצי שעה בשידור של 4/12). לכן יש
    שומר: אם הקובץ לא גדל STALL_SECONDS, התהליך נהרג ומופעל מחדש לקובץ
    חלק חדש (rec-v.p1, rec-v.p2…). גם יציאה מוקדמת מפעילה מחדש.
    החלקים מחוברים בסוף לפי הסדר (_join_parts)"""
    deadline = time.monotonic() + seconds
    part = first
    while True:
        left = deadline - time.monotonic()
        if left < 5:
            return
        target = out if part == 0 else out.with_name(f"{out.name}.p{part}")
        if part > first:
            log.warning("ההורדה של %s מופעלת מחדש (חלק %d, נשארו %.0f דק׳)",
                        fmt, part, left / 60)
        began = time.monotonic()
        await _grab_once(url, fmt, target, left)
        part += 1
        # יציאה מיידית שחוזרת (קישור שבור) לא תהפוך למאות הפעלות בשנייה
        pause = 3 if time.monotonic() - began > 30 else 15
        if deadline - time.monotonic() > pause + 5:
            await asyncio.sleep(pause)


def _written(target: Path) -> int:
    # כל מה שמתחיל בשם הזה. חלקים קודמים כבר לא גדלים, ולכן רק הגדילה קובעת
    return sum(p.stat().st_size for p in target.parent.glob(target.name + "*"))


async def _grab_once(url: str, fmt: str, target: Path, seconds: float) -> None:
    """הפעלה אחת של yt-dlp. חוזרת בתום הזמן, ביציאה, או כשהקובץ נתקע."""
    from . import fetch
    cmd = (fetch._command() + fetch._browser_args(url, _mode(url))
           + ["--no-config", "-4", "--no-part", "--hls-use-mpegts",
              "--retries", "infinite", "--fragment-retries", "infinite",
              "-f", fmt, "-o", str(target), url])
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    began = time.monotonic()
    size, grew = -1, time.monotonic()
    try:
        while True:
            left = seconds - (time.monotonic() - began)
            if left <= 0:
                break
            try:
                await asyncio.wait_for(proc.wait(), timeout=min(10.0, left))
                log.warning("ההורדה של %s יצאה לפני הזמן (קוד %s)",
                            fmt, proc.returncode)
                return
            except asyncio.TimeoutError:
                pass
            now_size = _written(target)
            if now_size != size:
                size, grew = now_size, time.monotonic()
            elif time.monotonic() - grew > config.RECORD_STALL_SECONDS:
                log.warning("ההורדה של %s נתקעה על %.0fMB — מפעיל מחדש",
                            fmt, size / 1024 ** 2)
                break
        # SIGINT ולא SIGKILL: yt-dlp סוגר את הקובץ בצורה מסודרת
        try:
            os.killpg(proc.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=30)
        except asyncio.TimeoutError:
            fetch.kill_tree(proc)
    finally:
        fetch.kill_tree(proc)


# ── הורדה לפי חתיכות (שרתי כאן / Redge) ─────────────────────────
# בשרתי Redge כל חתיכה נקראת לפי זמן ההתחלה שלה (startTime=…, באלפיות),
# והשרת שומר חתיכות של שעה ויותר אחורה, גם כשרשימת השידור עצמה מציגה
# רק 12 שניות. לכן אפשר לבקש כל חתיכה ישירות לפי הזמן שלה: הורדה כזו
# לא יכולה "לפספס" — אם הרשת נפלה לכמה דקות, החתיכות שפוספסו נמשכות
# אחר כך מאותו שרת. כך שוחזר השידור של 4/12 במלואו, 1561 חתיכות בלי חסר.
_START_TIME = re.compile(r"startTime=(\d+)")
_RETRY_PAUSE = 2.0     # שניות בין ניסיונות על חתיכה, והולך וגדל


def _fetch_text(url: str, timeout: float = 20) -> str:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _fetch_bytes(url: str, timeout: float = 30) -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def timeline(playlist: str, base_url: str) -> dict | None:
    """מתוך רשימת HLS: שעון החתיכות, או None אם הן לא נקראות לפי זמן.

    מחזיר את זמן החתיכה הראשונה (startTime ובשעון אמיתי), את המרווח בין
    חתיכות, ותבנית כתובת שאפשר להציב בה כל startTime"""
    from urllib.parse import urljoin
    lines = [l.strip() for l in playlist.splitlines() if l.strip()]
    stamp = next((l.split(":", 1)[1] for l in lines
                  if l.startswith("#EXT-X-PROGRAM-DATE-TIME:")), "")
    frags = [l for l in lines if not l.startswith("#") and _START_TIME.search(l)]
    if not stamp or not frags:
        return None
    try:
        wall = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    first = int(_START_TIME.search(frags[0]).group(1))
    if len(frags) > 1:
        step = int(_START_TIME.search(frags[1]).group(1)) - first
    else:
        dur = next((l for l in lines if l.startswith("#EXTINF:")), "#EXTINF:4,")
        step = int(float(dur[8:].split(",")[0] or 4) * 1000)
    if step <= 0:
        return None
    return {"first": first, "wall": wall, "step": step,
            "template": urljoin(base_url, frags[0])}


def fragment_url(line: dict, stamp: int) -> str:
    return _START_TIME.sub(f"startTime={stamp}", line["template"], count=1)


async def _grab_fragments(playlist_url: str, out: Path, start_wall: float,
                          end_wall: float) -> bool:
    """מוריד כל חתיכה מ-start_wall עד end_wall לפי הזמן שלה, ברצף.

    מחזיר False אם השרת לא תומך בזה (ואז עוברים ל-yt-dlp). חתיכה שלא
    ירדה אחרי כמה ניסיונות נרשמת ביומן, וההורדה ממשיכה — עדיף שנייה
    חסרה מסרט שנעצר"""
    try:
        line = timeline(await asyncio.to_thread(_fetch_text, playlist_url),
                        playlist_url)
    except Exception as exc:  # noqa: BLE001
        log.info("רשימת השידור לא נקראה ישירות (%s) — yt-dlp", exc)
        return False
    if line is None:
        return False
    step = line["step"]

    def at(wall: float) -> int:
        stamp = line["first"] + int((wall - line["wall"]) * 1000)
        return stamp - (stamp - line["first"]) % step

    def wall_of(stamp: int) -> float:
        return line["wall"] + (stamp - line["first"]) / 1000

    stamp, last = at(start_wall), at(end_wall)
    try:
        await asyncio.to_thread(_fetch_bytes, fragment_url(line, stamp))
    except Exception as exc:  # noqa: BLE001
        log.warning("החתיכה הראשונה לא ירדה (%s) — yt-dlp", exc)
        return False
    log.info("הורדה לפי חתיכות: %d חתיכות של %.0f שניות",
             (last - stamp) // step + 1, step / 1000)
    got = missed = streak = 0
    with out.open("ab") as sink:
        while stamp <= last:
            ready = wall_of(stamp) + step / 1000 + 6
            while time.time() < ready:
                await asyncio.sleep(min(2.0, ready - time.time()))
            data = b""
            for attempt in range(8):
                try:
                    data = await asyncio.to_thread(
                        _fetch_bytes, fragment_url(line, stamp))
                    if data:
                        break
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(_RETRY_PAUSE * (1 + attempt))
            if data:
                sink.write(data)
                got, streak = got + 1, 0
            else:
                missed, streak = missed + 1, streak + 1
                log.warning("חתיכה %d לא ירדה", stamp)
                if streak >= 30:
                    raise RuntimeError("30 חתיכות ברצף לא ירדו")
            stamp += step
    log.info("הורדה לפי חתיכות הסתיימה: %d ירדו, %d חסרות", got, missed)
    return True


async def _grab_any(url: str, fmt: str, stream_url: str, out: Path,
                    start_wall: float, end_wall: float) -> None:
    """חתיכות לפי זמן כשהשרת תומך, אחרת yt-dlp עם שומר."""
    if stream_url and ".m3u8" in stream_url:
        try:
            if await _grab_fragments(stream_url, out, start_wall, end_wall):
                return
        except Exception:  # noqa: BLE001
            log.exception("ההורדה לפי חתיכות נפלה — ממשיך עם yt-dlp")
            left = end_wall - time.time()
            if left > 5:
                await _grab(url, fmt, out, left, first=90)
            return
    await _grab(url, fmt, out, max(5.0, end_wall - time.time()))


def _parts(base: Path) -> list[Path]:
    """הקובץ הראשי ואחריו החלקים שנוספו בהפעלות מחדש, לפי הסדר."""
    found = []
    for p in base.parent.glob(base.name + "*"):
        hit = re.fullmatch(re.escape(base.name) + r"(?:\.p(\d+))?"
                           r"(?:\.(?:ts|mp4|mkv|m4a|aac|webm))?", p.name)
        if hit and "joined" not in p.name and p.stat().st_size > 0:
            found.append((int(hit.group(1) or 0), p))
    return [p for _, p in sorted(found)]


async def _join_parts(base: Path) -> Path | None:
    """מחבר את כל החלקים לקובץ אחד. חלק בודד מוחזר כמו שהוא."""
    from . import media
    parts = _parts(base)
    if len(parts) <= 1:
        return parts[0] if parts else _found(base)
    joined = base.with_name(base.name + ".joined.ts")
    log.info("מחבר %d חלקים של %s", len(parts), base.name)
    await media._run(["ffmpeg", "-nostdin", "-y", "-i",
                      "concat:" + "|".join(str(p) for p in parts),
                      "-map", "0", "-c", "copy", "-f", "mpegts", str(joined)])
    return joined


def _found(base: Path) -> Path | None:
    """yt-dlp מוסיף סיומת משלו — מוצאים את הקובץ שנכתב בפועל."""
    hits = sorted(base.parent.glob(base.name + "*"),
                  key=lambda p: p.stat().st_size, reverse=True)
    return hits[0] if hits and hits[0].stat().st_size > 0 else None


async def record(item: dict, work: Path, on_progress=None) -> Path:
    """מוריד את השידור לפי התזמון ומחזיר MP4 עם קרדיט."""
    from . import media
    url, seconds = item["url"], item["minutes"] * 60
    work.mkdir(parents=True, exist_ok=True)
    video_fmt, audio_fmt, video_url, audio_url = await _streams(url)
    log.info("הורדת שידור %s: וידאו %s, שמע %s, %d דקות", item["id"],
             video_fmt, audio_fmt or "(בתוך הווידאו)", item["minutes"])
    began = time.monotonic()

    async def ticker() -> None:
        while True:
            await asyncio.sleep(30)
            if on_progress:
                done = int(time.monotonic() - began)
                size = sum(p.stat().st_size for p in work.glob("rec-*"))
                await on_progress(
                    f"🔴 מוריד שידור · {done // 60}/{item['minutes']} דק׳ · "
                    f"{size / 1024 ** 3:.2f}GB")

    pulse = asyncio.ensure_future(ticker())
    try:
        # הורדה לפי חתיכות יכולה גם למשוך אחורה: בוט שהופעל מחדש באמצע
        # משלים מתחילת השידור, עד RECORD_BACKFILL שניות אחורה
        now = time.time()
        start_wall = max(min(item.get("start", now), now),
                         now - config.RECORD_BACKFILL)
        end_wall = now + seconds
        jobs = [_grab_any(url, video_fmt, video_url, work / "rec-v",
                          start_wall, end_wall)]
        if audio_fmt:
            jobs.append(_grab_any(url, audio_fmt, audio_url, work / "rec-a",
                                  start_wall, end_wall))
        await asyncio.gather(*jobs)
    finally:
        pulse.cancel()

    video = await _join_parts(work / "rec-v")
    if video is None:
        raise RuntimeError("השידור לא ירד — לא נכתב שום קובץ")
    merged = work / "merged.mkv"
    if audio_fmt:
        audio = await _join_parts(work / "rec-a")
        if audio is None:
            raise RuntimeError("השמע של השידור לא ירד")
        if on_progress:
            await on_progress("🎵 מחבר וידאו ושמע לפי שעון השידור…")
        # ‎-copyts‎: שני הקבצים נושאים את חותמות הזמן של השידור עצמו,
        # ולכן הם מסונכרנים גם אם תהליך אחד התחיל שנייה אחרי השני
        await media._run(["ffmpeg", "-nostdin", "-y", "-copyts",
                          "-i", str(video), "-i", str(audio),
                          "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                          "-start_at_zero", str(merged)])
    else:
        await media._run(["ffmpeg", "-nostdin", "-y", "-i", str(video),
                          "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                          str(merged)])
    for part in work.glob("rec-*"):
        part.unlink(missing_ok=True)

    # הקרדיט: אותו מנגנון של החלפת שמע — רק הפתיחה מקודדת, השאר מועתק.
    # השמע נלקח מאותו קובץ עצמו, ולכן נשאר מסונכרן
    out = work / f"live-{item['id']}.mp4"
    sound = merged if await media.has_audio(merged) else None
    from . import credits
    with credits.using(item.get("chat") or 0):
        await media.replace_audio(merged, sound, out, on_progress=on_progress)
    merged.unlink(missing_ok=True)
    log.info("שידור %s ירד: %.2fGB ב-%.0f דקות", item["id"],
             out.stat().st_size / 1024 ** 3, (time.monotonic() - began) / 60)
    return out


# ── מתזמן ──────────────────────────────────────────────────────
_running: set[str] = set()


async def run_forever(deliver) -> None:
    """בודק כל חצי דקה אם הגיע זמן של שידור, ומפעיל אותו.

    deliver(item, path) מעלה את התוצאה. תזמון שעבר בזמן שהבוט היה כבוי
    מתחיל מיד אם עוד לא עבר כל החלון שלו — עדיף חלק מהשידור משום כלום
    """
    while True:
        try:
            now = time.time()
            for item in load():
                if item["status"] != "מתוזמן" or item["id"] in _running:
                    continue
                end = item["start"] + item["minutes"] * 60
                if now >= end:
                    _mark(item["id"], "פוספס — הבוט היה כבוי")
                    continue
                if now >= item["start"] - 5:
                    left = (end - now) / 60
                    if left < item["minutes"] - 1:
                        log.warning("שידור %s מתחיל באיחור — נשארו %.0f דקות",
                                    item["id"], left)
                        item = {**item, "minutes": max(1, int(left))}
                    _running.add(item["id"])
                    asyncio.ensure_future(_one(item, deliver))
        except Exception:  # noqa: BLE001 — המתזמן לא מת
            log.exception("מתזמן השידורים נכשל בסבב")
        await asyncio.sleep(30)


def _mark(item_id: str, status: str) -> None:
    items = load()
    for item in items:
        if item["id"] == item_id:
            item["status"] = status
    save(items)


async def _one(item: dict, deliver) -> None:
    _mark(item["id"], "מוריד")
    try:
        await deliver(item)
        _mark(item["id"], "הסתיים")
    except Exception as exc:  # noqa: BLE001
        log.exception("הורדת שידור %s נכשלה", item["id"])
        _mark(item["id"], f"נכשל: {str(exc)[:80]}")
    finally:
        _running.discard(item["id"])
