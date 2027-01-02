"""עבודה עם ffmpeg: אורך, חילוץ אודיו, חיתוך לחלקים, צריבה."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from . import config

log = logging.getLogger(__name__)


class FFmpegError(RuntimeError):
    pass


def _nice_prefix() -> list[str]:
    """מריץ ffmpeg בעדיפות נמוכה כדי לא להעמיס שרת תפוס.

    "נמוכה" ולא "אפסית". מחלקת ionice 3 היא idle, כלומר התהליך מקבל
    גישה לדיסק רק כשאף אחד אחר לא רוצה אותה — וצריבה מקבילית היא תשעה
    תהליכים שקוראים בו-זמנית ממקומות שונים בקובץ של מאות מגה־בייט. כל
    פעילות דיסק אחרת על השרת, אפילו העלאה או כתיבה ללוג, דוחקת את כולם
    יחד. קובץ קטן נשאר במטמון העמודים ולכן לא מרגיש את זה, וקובץ גדול
    נחנק — וזה בדיוק ההבדל בין פרק שרץ מהר לסרט שזוחל.
    מחלקה 2 בעדיפות 7 היא הנמוכה ביותר שעדיין מקבלת תור: מפנה את הדרך
    לכל דבר אחר, אבל לעולם לא מורעבת לגמרי.
    """
    prefix: list[str] = []
    if config.NICE and shutil.which("nice"):
        prefix += ["nice", "-n", str(config.NICE)]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c", str(config.IONICE_CLASS),
                   "-n", str(config.IONICE_LEVEL)]
    return prefix


async def _run(cmd: list[str], *, nice: bool = True,
               timeout: float | None = None) -> str:
    full = (_nice_prefix() if nice else []) + cmd
    proc = await asyncio.create_subprocess_exec(
        *full, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise FFmpegError(
            f"הצריבה עברה את תקרת הזמן ({timeout / 60:.0f} דקות) ונעצרה. "
            f"להעלאת התקרה: BURN_TIMEOUT_FACTOR ב-.env"
        ) from None
    except asyncio.CancelledError:
        # בלי זה ffmpeg היה ממשיך לרוץ יתום אחרי ביטול העבודה
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        tail = err.decode("utf-8", "replace").strip().splitlines()[-12:]
        # "exit 1" לבדו לא אמר כלום — לא איזה כלי ולא על מה. הפקודה
        # המקוצרת נכנסת להודעה וללוג, כדי שאפשר יהיה לדעת מה נכשל
        brief = " ".join(cmd[:12])[:300]
        log.warning("פקודה נכשלה (exit %s): %s", proc.returncode, brief)
        raise FFmpegError("\n".join(tail)
                          or f"exit {proc.returncode}: {brief}")
    return out.decode("utf-8", "replace")


async def probe(path: Path) -> dict:
    try:
        raw = await _run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            nice=False,
        )
    except FFmpegError as exc:
        # ffprobe נופל כולו כשרצועה אחת בקובץ בפורמט שהוא אינו יודע
        # לפענח. נמדד אצל המשתמש: שמע xHE-AAC בפלט של החלפת שמע — הקובץ
        # תקין, אבל הבדיקה שלפני ההעלאה יצאה "exit 1" והעבודה נכשלה.
        # בדיקה של רצועת הווידאו בלבד אינה נוגעת בשמע
        log.warning("ffprobe נכשל על %s (%s) — בודקים רק את הווידאו",
                    path.name, str(exc)[:80])
        try:
            raw = await _run(
                ["ffprobe", "-v", "error", "-print_format", "json",
                 "-select_streams", "v:0", "-show_format", "-show_streams",
                 str(path)],
                nice=False,
            )
        except FFmpegError:
            # בלי שום מידע: הקורא שולח את הקובץ בלי מידות ובלי משך,
            # במקום להפיל עבודה שכבר הסתיימה
            log.warning("גם בדיקת הווידאו נכשלה על %s — ממשיכים בלי מידע",
                        path.name)
            return {"streams": [], "format": {}}
    return json.loads(raw)


async def video_height(path: Path) -> int:
    """גובה הווידאו בפיקסלים, או 0 כשלא ניתן לקרוא.

    B17: הערכת גודל הפלט הניחה קצב סיביות קבוע לכל פרופיל, בלי קשר
    לרזולוציה. אותו פרופיל על 480p ועל 1080p מייצר קבצים שונים בסדר
    גודל, ולכן הבחירה האוטומטית ירדה דרגה גם כשלא היה צורך
    """
    try:
        out = await _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=height", "-of", "default=nw=1:nk=1",
            str(path),
        ], timeout=60)
    except (FFmpegError, OSError):
        return 0
    digits = "".join(c for c in out if c.isdigit())
    return int(digits) if digits else 0


_cfr_flag: list[str] = []


async def cfr_args(fps: float) -> list[str]:
    """דגלי קצב קבוע, בצורה שהגרסה המותקנת מבינה.

    ‏-fps_mode נוסף ב-ffmpeg 5.0. על 4.x הוא אופציה לא מוכרת,
    ו-ffmpeg נופל מיד — כלומר כל הצריבה המקבילית נכשלה ועברה למסלול
    יחיד. השם הישן הוא -vsync, שעדיין נתמך גם בחדשות.
    """
    if fps <= 0:
        return []
    if not _cfr_flag:
        try:
            out = await _run(["ffmpeg", "-hide_banner", "-h", "full"],
                             nice=False, timeout=30)
        except (FFmpegError, OSError):
            out = ""
        _cfr_flag.append("-fps_mode" if "-fps_mode" in out else "-vsync")
        log.info("דגל קצב קבוע: %s", _cfr_flag[0])
    return [_cfr_flag[0], "cfr", "-r", f"{fps:.6f}",
            "-video_track_timescale", "90000"]


async def is_vfr(path: Path) -> bool:
    """האם למקור קצב פריימים משתנה.

    רק מקור כזה זקוק לכפיית קצב קבוע בהרכבה. על מקור CFR, שהוא רוב
    מוחלט, הדגלים מיותרים — והם עלו ביוקר: -fps_mode אינו קיים
    ב-ffmpeg 4.x והפיל את כל הצריבה המקבילית. מוסיפים אותם רק
    כשהם באמת נדרשים.

    הסימן המקובל: פער של יותר מאחוז בין r_frame_rate ל-avg_frame_rate.
    """
    try:
        out = await _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=r_frame_rate,avg_frame_rate",
            "-of", "default=nw=1:nk=1", str(path),
        ], timeout=60)
    except (FFmpegError, OSError):
        return False

    def ratio(text: str) -> float:
        try:
            top, _, bottom = text.strip().partition("/")
            return float(top) / float(bottom or 1)
        except (ValueError, ZeroDivisionError):
            return 0.0

    values = [ratio(line) for line in out.strip().splitlines() if line.strip()]
    values = [v for v in values if v > 0]
    if len(values) < 2:
        return False
    nominal, average = values[0], values[1]
    drift = abs(nominal - average) / max(nominal, average)
    if drift > 0.01:
        log.info("מקור VFR: %.3f מול %.3f — נכפה קצב קבוע", nominal, average)
        return True
    return False


async def video_fps(path: Path) -> float:
    """קצב הפריימים הנומינלי של המקור, או 0 כשלא ניתן לקרוא.

    נדרש להרכבה המקבילית. מכולת MP4 אינה תומכת בקצב משתנה, ולכן
    ffmpeg מנחש קצב לכל קטע בנפרד — ובמקור VFR הניחושים נבדלים, צירי
    הזמן אינם תואמים, וההרכבה יוצאת עם חותמות זמן שבורות. זה מה
    שהפיק קובץ של 0.374 פריימים לשנייה במקום 23.976
    """
    try:
        out = await _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=r_frame_rate", "-of", "default=nw=1:nk=1",
            str(path),
        ], timeout=60)
    except (FFmpegError, OSError):
        return 0.0
    text = out.strip().splitlines()[0] if out.strip() else ""
    try:
        if "/" in text:
            top, bottom = text.split("/", 1)
            return float(top) / float(bottom) if float(bottom) else 0.0
        return float(text)
    except (ValueError, ZeroDivisionError):
        return 0.0


async def frame_count(path: Path) -> int:
    """כמה פריימים יש בפועל בזרם הווידאו."""
    try:
        out = await _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-count_frames", "-show_entries", "stream=nb_read_frames",
            "-of", "default=nw=1:nk=1", str(path),
        ], timeout=1800)
    except (FFmpegError, OSError):
        return 0
    digits = "".join(c for c in out if c.isdigit())
    return int(digits) if digits else 0


async def duration_seconds(path: Path) -> float:
    info = await probe(path)
    try:
        return float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        for stream in info.get("streams", []):
            if stream.get("duration"):
                return float(stream["duration"])
    raise FFmpegError("לא הצלחתי לקרוא את אורך הקובץ")


async def has_audio(path: Path) -> bool:
    info = await probe(path)
    return any(s.get("codec_type") == "audio" for s in info.get("streams", []))


# שפות שהתווית שלהן בקובץ נכתבת בכמה צורות. ffprobe מחזיר מה שהמקודד
# כתב, וזה לא אחיד: "he", "heb", "iw" (הקוד הישן של עברית) כולם אותה שפה
LANGUAGE_NAMES = {
    "heb": "עברית", "he": "עברית", "iw": "עברית",
    "eng": "אנגלית", "en": "אנגלית",
    "ara": "ערבית", "ar": "ערבית",
    "rus": "רוסית", "ru": "רוסית",
    "fre": "צרפתית", "fra": "צרפתית", "fr": "צרפתית",
    "spa": "ספרדית", "es": "ספרדית",
    "ger": "גרמנית", "deu": "גרמנית", "de": "גרמנית",
    "und": "לא מצוין",
}


async def audio_tracks(path: Path) -> list[dict]:
    """רצועות השמע בקובץ, בסדר שבו ffmpeg ממספר אותן ב--map 0:a:N.

    קובץ עם שתי רצועות הוא מצב רגיל: דיבוב ועוד מקור, או מקור ופרשנות
    הבמאי. ‏extract_audio לקח תמיד 0:a:0 — הרצועה הראשונה — ולכן סרט
    שהרצועה הראשונה בו אינה השפה שרוצים תומלל מהשפה הלא נכונה, בלי
    שום דרך לבחור אחרת
    """
    try:
        info = await probe(path)
    except Exception as exc:  # noqa: BLE001 — בלי מידע נשארים ברצועה 0
        log.warning("לא ניתן לקרוא את רצועות השמע (%s)", exc)
        return []
    out = []
    for position, stream in enumerate(
            s for s in info.get("streams", []) if s.get("codec_type") == "audio"):
        tags = stream.get("tags") or {}
        code = str(tags.get("language") or "und").lower()
        out.append({
            "index": position,
            "language": code,
            "name": LANGUAGE_NAMES.get(code, code),
            "title": str(tags.get("title") or "").strip(),
            "codec": (stream.get("codec_name") or "").lower(),
            "channels": int(stream.get("channels") or 0),
        })
    return out


def track_label(track: dict) -> str:
    """תיאור קצר לרצועה, לכפתור או ללוג."""
    parts = [track["name"]]
    if track["title"]:
        parts.append(track["title"])
    if track["channels"] > 2:
        parts.append(f"{track['channels']} ערוצים")
    return " · ".join(parts)


# קודקים של כתוביות טקסט. ‏PGS ו-VobSub הם תמונות, ואין מה לתרגם בהן
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}


async def subtitle_streams(path: Path) -> list[dict]:
    """רצועות כתוביות הטקסט שבתוך הקובץ, במספור של ffmpeg ‏(0:s:N)."""
    try:
        info = await probe(path)
    except Exception as exc:  # noqa: BLE001 — בלי מידע אין כתוביות
        log.warning("לא ניתן לקרוא את רצועות הכתוביות (%s)", exc)
        return []
    out = []
    for position, stream in enumerate(
            s for s in info.get("streams", [])
            if s.get("codec_type") == "subtitle"):
        if str(stream.get("codec_name") or "").lower() not in TEXT_SUBS:
            continue
        tags = stream.get("tags") or {}
        flags = stream.get("disposition") or {}
        title = str(tags.get("title") or "").strip()
        code = str(tags.get("language") or "und").lower()
        out.append({
            "index": position,
            "language": code,
            "name": LANGUAGE_NAMES.get(code, code),
            "title": title,
            "forced": bool(flags.get("forced")) or "forced" in title.lower(),
            "sdh": bool(flags.get("hearing_impaired"))
                   or "sdh" in title.lower(),
        })
    return out


def best_subtitle(streams: list[dict]) -> dict | None:
    """הרצועה שכדאי לעבוד ממנה, או None.

    עברית קודמת לכל (אין מה לתרגם), אחריה אנגלית, אחריה כל שפה.
    רצועת forced מחזיקה רק שלטים ושורות בשפה זרה, ולכן אינה נבחרת.
    רצועה רגילה עדיפה על SDH, אבל SDH עדיפה על תמלול
    """
    full = [s for s in streams if not s["forced"]]
    if not full:
        return None

    def rank(stream: dict) -> tuple:
        code = stream["language"][:2]
        order = 0 if code in ("he", "iw") else 1 if code == "en" else 2
        return (order, stream["sdh"], stream["index"])

    return sorted(full, key=rank)[0]


async def extract_subtitle(src: Path, index: int, dst: Path) -> Path:
    """שולף רצועת כתוביות טקסט מהקובץ כ-SRT."""
    await _run([
        "ffmpeg", "-nostdin", "-y", "-i", str(src),
        "-map", f"0:s:{max(0, index)}", "-c:s", "srt", str(dst),
    ], nice=False, timeout=300)
    return dst


async def extract_audio(src: Path, dst: Path, track: int = 0) -> Path:
    """FLAC 16kHz מונו — מה ש-Whisper אוהב, וגם הקטן ביותר ללא איבוד דיוק.

    ‏track הוא המספור של ffmpeg: 0 היא הרצועה הראשונה, וזו ברירת
    המחדל שהייתה קשיחה כאן קודם
    """
    await _run([
        "ffmpeg", "-nostdin", "-y", "-threads", str(config.FFMPEG_THREADS),
        "-i", str(src), "-vn", "-map", f"0:a:{max(0, track)}",
        "-ac", "1", "-ar", "16000", "-c:a", "flac", "-compression_level", "8",
        str(dst),
    ])
    return dst


async def small_copy(source: Path, dst: Path, track: int = 0) -> Path:
    """עותק זעיר של הסרט לצפייה של המודל: שני פריימים בשנייה וקול מונו.

    המודל דוגם פריים אחד בשנייה, ולכן אין טעם ביותר. פריים מפתח בדיוק כל
    שתי שניות (g=4, בלי פריימים נוספים בחיתוכים) — כך אפשר לגזור ממנו קטע
    בלי קידוד נוסף, ושנייה 0 בקטע היא בדיוק השנייה שביקשנו
    """
    await _run([
        "ffmpeg", "-nostdin", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", f"0:a:{max(0, track)}?", "-sn", "-dn",
        "-vf", "fps=2,scale=-2:360", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "32", "-g", "4", "-sc_threshold", "0", "-bf", "0",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(dst)])
    return dst


async def cut_copy(small: Path, start: float, end: float, dst: Path) -> bytes:
    """גוזר קטע מהעותק הזעיר. start חייב להיות כפולה של 2."""
    try:
        await _run(["ffmpeg", "-nostdin", "-y", "-ss", f"{start:.3f}",
                    "-i", str(small), "-t", f"{end - start:.3f}",
                    "-c", "copy", str(dst)], timeout=120)
        return dst.read_bytes()
    finally:
        dst.unlink(missing_ok=True)


async def cut_audio(audio: Path, start: float, end: float, dst: Path) -> Path:
    """חותך קטע אודיו לבדיקה חוזרת."""
    await _run([
        "ffmpeg", "-nostdin", "-y", "-threads", str(config.FFMPEG_THREADS),
        "-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.2, end - start):.3f}",
        "-i", str(audio), "-ac", "1", "-ar", "16000", "-c:a", "flac", str(dst),
    ])
    return dst


async def _run_progress(cmd: list[str], total: float, on_progress, *,
                        timeout: float | None = None) -> dict[str, int]:
    """מריץ ffmpeg וקורא את ההתקדמות שלו תוך כדי ריצה.

    מחזיר את המונים של ffmpeg עצמו: כמה פריימים יצאו, כמה מהם שוכפלו
    וכמה נזרקו. פריים משוכפל הוא תמונה קפואה, ורק כאן רואים אותו
    """
    counts = {"frame": 0, "dup_frames": 0, "drop_frames": 0}
    full = _nice_prefix() + cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    proc = await asyncio.create_subprocess_exec(
        *full, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )

    # stderr נקרא תוך כדי ריצה ולא אחרי הסיום. ffmpeg כותב לשם אזהרות,
    # ובצריבה ארוכה הן ממלאות את חוצץ הצינור (כ-64KB) — ואז ffmpeg נחסם
    # על הכתיבה בזמן שאנחנו ממתינים שהוא יסתיים. תקיעה הדדית מושלמת,
    # שנגמרת רק בתקרת הזמן ומדווחת כאילו הקידוד היה איטי מדי
    tail: list[str] = []

    async def drain() -> None:
        assert proc.stderr
        async for raw in proc.stderr:
            tail.append(raw.decode("utf-8", "replace").rstrip())
            del tail[:-40]

    async def pump() -> None:
        speed = ""
        assert proc.stdout
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("speed="):
                speed = line.split("=", 1)[1].strip()
            elif line.partition("=")[0] in counts:
                name, _, value = line.partition("=")
                if value.strip().isdigit():
                    counts[name] = int(value)
            elif line.startswith("out_time_us=") and total > 0:
                try:
                    done = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    continue
                await on_progress(min(1.0, done / total), speed)

    try:
        await asyncio.wait_for(
            asyncio.gather(pump(), drain(), proc.wait()), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise FFmpegError(
            f"הצריבה עברה את תקרת הזמן ({timeout / 60:.0f} דקות) ונעצרה. "
            f"להעלאת התקרה: BURN_TIMEOUT_FACTOR ב-.env"
        ) from None
    except asyncio.CancelledError:
        # בלי זה ffmpeg היה ממשיך לרוץ יתום אחרי ביטול העבודה
        proc.kill()
        await proc.wait()
        raise

    if proc.returncode != 0:
        raise FFmpegError("\n".join(tail[-12:]) or f"ffmpeg נכשל (exit {proc.returncode})")
    return counts


@dataclass
class Chunk:
    path: Path
    offset: float  # שנייה שבה החלק מתחיל בתוך המקור


async def split_audio(audio: Path, out_dir: Path, total: float,
                      workers: int = 1) -> list[Chunk]:
    """מחלק אודיו לחלקים שנכנסים במגבלת הגודל של ה-API.

    החלוקה היא לפי זמן, וה-offset נשמר כדי שחותמות הזמן יחזרו למקום הנכון.
    כשיש הרבה מפתחות שווה לחתוך דק יותר: כל חלק רץ על מפתח אחר, וכך
    כולם עובדים בו-זמנית במקום שחלקם ימתינו בתור.
    """
    size = audio.stat().st_size
    if size <= config.STT_CHUNK_BYTES and total <= config.STT_CHUNK_SECONDS and workers <= 1:
        return [Chunk(audio, 0.0)]

    # אורך חלק שמבטיח גם גודל וגם תקרת זמן
    by_size = total * (config.STT_CHUNK_BYTES / size) * 0.9
    chunk_len = max(60.0, min(float(config.STT_CHUNK_SECONDS), by_size))

    # להעסיק את כל המפתחות: חלק לכל אחד, אבל לא קצר מהמינימום
    if workers > 1:
        even = total / workers
        chunk_len = min(chunk_len, max(float(config.STT_CHUNK_MIN_SECONDS), even))

    if size <= config.STT_CHUNK_BYTES and total <= chunk_len:
        return [Chunk(audio, 0.0)]

    chunks: list[Chunk] = []
    start = 0.0
    idx = 0
    while start < total - 0.25:
        dst = out_dir / f"part{idx:03d}.flac"
        await _run([
            "ffmpeg", "-nostdin", "-y", "-threads", str(config.FFMPEG_THREADS),
            "-ss", f"{start:.3f}", "-t", f"{chunk_len:.3f}", "-i", str(audio),
            "-ac", "1", "-ar", "16000", "-c:a", "flac", "-compression_level", "8",
            str(dst),
        ])
        chunks.append(Chunk(dst, start))
        start += chunk_len
        idx += 1
    log.info("האודיו חולק ל-%d חלקים של ~%.0f שניות", len(chunks), chunk_len)
    return chunks


async def mean_volume(audio: Path) -> float:
    """עוצמת הקול הממוצעת בדציבלים — בסיס לסף שמסתגל לתוכן."""
    proc = await asyncio.create_subprocess_exec(
        *(_nice_prefix() + ["ffmpeg", "-nostdin", "-i", str(audio),
                            "-af", "volumedetect", "-f", "null", "-"]),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    match = re.search(r"mean_volume: *(-?[\d.]+) dB", err.decode("utf-8", "replace"))
    return float(match.group(1)) if match else -30.0


# יחס הדיבור שאנחנו מצפים לו בתוכן דיאלוגי. סף שמוצא הרבה יותר מזה
# מחשיב מוזיקת רקע כדיבור; סף שמוצא הרבה פחות חותך תחילת מילים.
TARGET_SPEECH_RATIO = 0.60


async def speech_spans(audio: Path, min_silence: float = 0.18) -> list[tuple[float, float]]:
    """מאתר את הקטעים שבהם באמת מדברים.

    סף קבוע לא עובד: בתוכן עם מוזיקת רקע שום דבר לא יורד מתחת לסף נמוך,
    והכול מסווג כדיבור. לכן נבדקים כמה ספים סביב עוצמת הקול הממוצעת,
    ונבחר זה שמייצר יחס דיבור קרוב למצופה — לא הראשון שמחזיר משהו.
    """
    average = await mean_volume(audio)
    total = await duration_seconds(audio)
    if total <= 0:
        return []

    best: tuple[float, float, list] | None = None
    for offset in (-9.0, -6.0, -3.0, 0.0, 3.0, 6.0):
        threshold = max(-50.0, min(-12.0, average - offset))
        spans = await _detect(audio, threshold, min_silence, total)
        ratio = sum(b - a for a, b in spans) / total
        log.info("סף %.1fdB: %d קטעים, %.0f%% דיבור", threshold, len(spans), ratio * 100)
        if not spans or not 0.25 <= ratio <= 0.92:
            continue
        distance = abs(ratio - TARGET_SPEECH_RATIO)
        if best is None or distance < best[0]:
            best = (distance, threshold, spans)

    if best is None:
        log.info("אף סף לא הפריד בין דיבור לרקע — מדלגים על ההצמדה")
        return []

    _, threshold, spans = best
    log.info("נבחר סף %.1fdB עם %d קטעי דיבור", threshold, len(spans))
    return spans


async def _detect(audio: Path, threshold: float, min_silence: float,
                  total: float) -> list[tuple[float, float]]:
    cmd = ["ffmpeg", "-nostdin", "-i", str(audio), "-af",
           f"highpass=f=180,lowpass=f=3600,"
           f"silencedetect=noise={threshold}dB:d={min_silence}", "-f", "null", "-"]
    proc = await asyncio.create_subprocess_exec(
        *(_nice_prefix() + cmd),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    text = err.decode("utf-8", "replace")

    silences: list[tuple[float, float]] = []
    start: float | None = None
    for match in re.finditer(r"silence_(start|end): *(-?[\d.]+)", text):
        kind, value = match.group(1), float(match.group(2))
        if kind == "start":
            start = value
        elif start is not None:
            silences.append((start, value))
            start = None

    if start is not None:
        silences.append((start, total))

    spans, cursor = [], 0.0
    for begin, finish in silences:
        if begin - cursor > 0.05:
            spans.append((cursor, begin))
        cursor = max(cursor, finish)
    if total - cursor > 0.05:
        spans.append((cursor, total))
    return spans


CREDIT_ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: credit,Noto Sans Hebrew,{size},&H00FFFFFF,&H00000000,&H64000000,-1,0,1,2.4,1.2,8,20,20,{margin},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.20,{end},credit,,0,0,0,,{{\\fad(400,600)\\fscx{wide}}}{text}
"""


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}.{int(seconds % 1 * 100):02d}"


async def letterbox_top(video: Path, duration: float = 0.0) -> float:
    """איזה חלק מגובה המסגרת הוא פס שחור עליון (0 כשאין).

    הקרדיט יושב בראש התמונה האמיתית, ולא בראש המסגרת: בסרט עם פסים
    שחורים הוא היה נוחת על הפס עצמו או מחוץ לתמונה. cropdetect בשלוש
    נקודות לאורך הסרט, וה-y השכיח הוא גבול התמונה
    """
    import collections
    if duration <= 0:
        try:
            duration = await duration_seconds(video)
        except Exception:  # noqa: BLE001
            duration = 0.0
    found: list[tuple[int, int]] = []
    for share in (0.25, 0.5, 0.75):
        at = duration * share if duration > 30 else 0.0
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-hide_banner", "-ss", f"{at:.1f}",
            "-i", str(video), "-t", "3", "-an", "-sn",
            "-vf", "cropdetect=24:2:0", "-f", "null", "-",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), timeout=60)
        except asyncio.TimeoutError:
            proc.kill()
            continue
        for h, y in re.findall(r"crop=\d+:(\d+):\d+:(\d+)",
                               err.decode("utf-8", "replace")):
            found.append((int(h), int(y)))
    if not found:
        return 0.0
    height, top = collections.Counter(found).most_common(1)[0][0]
    full = height + 2 * top
    share = top / full if full else 0.0
    # מעבר לשליש זה כבר לא פס שחור אלא סצנה חשוכה
    return share if 0.0 < share < 0.33 else 0.0


def credit_file(work: Path, top: float = 0.0,
                text: str | None = None) -> Path | None:
    """קרדיט פתיחה כקובץ ASS נפרד.

    נכתב כ-ASS ולא כטקסט על הווידאו כי libass מטפל נכון בכיווניות של
    העברית, בעוד ש-drawtext היה מציג את האותיות הפוכות.
    """
    if text is None:
        # [CREDITS] הקרדיט שבעל העבודה בחר ב-/credit
        from . import credits
        text = credits.current()
    if not text.strip():
        return None
    # חלק שאין בו אות או ספרה אינו קרדיט אלא תו שנשאר מעריכה — נקודה
    # בודדת, מקף, קו מפריד. הוא הופיע על המסך בפתיחה בלי שאיש התכוון
    lines = [part.strip() for part in text.split("|")
             if any(ch.isalnum() for ch in part)]
    if not lines:
        return None

    body = "\\N".join(RLE + line + PDF for line in lines)
    dst = work / "credit.ass"
    # בראש התמונה, מתחת לפס השחור אם יש. PlayResY הוא 720, ולכן החלק
    # היחסי מומר לאותה סקאלה
    margin = int(config.CREDIT_MARGIN + top * 720)
    dst.write_text(
        CREDIT_ASS.format(size=config.CREDIT_SIZE, margin=margin,
                          wide=config.CREDIT_WIDTH,
                          end=_ass_time(config.CREDIT_SECONDS), text=body),
        encoding="utf-8",
    )
    return dst


# שלושה גדלי כתוביות. המתאר והשוליים גדלים יחד עם הגופן, אחרת כתובית
# גדולה נראית דקה ונדבקת לתחתית המסך. "גדול" הוא גדול וקריא, לא ענק —
# כתובית שתופסת רבע מסך מסתירה את הסרט
# נמדד מול כתוביות של מקודד מקצועי, בצילום מסך של נגן אמיתי. שיטת
# המדידה: גובה אזור הווידאו, ובתוכו המרחק בין ראש שורה לראש השורה
# הבאה — מדד יציב, שאינו תלוי בהחלקת קצוות או בדחיסת התמונה.
#
#   מקצועי           מרווח שורות 8.40%   מרחק מהתחתית 7.11%
#   FontSize 20      7.04%               10.00%   ← מה שהיה
#   FontSize 22      8.70%
#   FontSize 23      9.17%
#
# אינטרפולציה נותנת 21.6, ולכן 22. ‏MarginV ירד מ-28 ל-20 כי 28 הרחיק
# את הכתוביות לעשרה אחוזים מהתחתית — הן ישבו גבוה מדי על המסך
SUB_SIZES = {
    # עודכן אחרי השוואה של המשתמש מול ערוץ אחר (נובמבר 2026): אצלנו
    # האותיות היו דקות וקטנות. ‏22 → 26 בקטן, והקו התעבה ל-2.8.
    #
    # דצמבר 2026: מול מקודדים מקצועיים (1720x720). כל כתובית שלהם בודדה
    # מהרקע לפי כל הפריימים שבהם היא מופיעה, ואז הותאמה דרך libass:
    # גודל 24 בדיוק, קו 0.8 (2 פיקסלים ב-720), צל 1 (2.5 פיקסלים ימינה
    # ולמטה), שחור אטום, בלי שום טשטוש. קו עבה יותר — 2.2 ו-2.8 שהיו
    # כאן — ממלא את הרווחים בין האותיות והופך את השורה לגוש
    "קטן": {"font": 24, "outline": 0.8, "shadow": 1.0, "margin": 15},
    "בינוני": {"font": 27, "outline": 0.9, "shadow": 1.1, "margin": 15},
    "גדול": {"font": 31, "outline": 1.0, "shadow": 1.3, "margin": 15},
}

# גופנים שאפשר לבחור. הערך הריק פירושו "מה שמוגדר ב-SUB_FONT"
SUB_FONTS = {
    "dejavu": "DejaVu Sans",
    "free": "FreeSans",
    "ברירת מחדל": "",
}

# מראה הכתוביות. ASS מגדיר את זה דרך BorderStyle: 1 הוא קו מתאר וצל,
# 3 הוא קופסה אטומה מאחורי הטקסט
SUB_LOOKS = ("קופסה", "לבן", "קו")


@dataclass
class Style:
    """שלוש הבחירות של המשתמש, נוסעות יחד.

    עדיף אובייקט אחד על שרשור שלושה פרמטרים דרך ארבע חתימות: כל תוספת
    עתידית (צבע, מיקום) נכנסת כאן בלבד
    """
    size: str = ""
    font: str = ""
    look: str = ""


# הגופן של המקודדים המקצועיים, זוהה בחישוב: צורות האותיות שלהם הושוו
# לכ-190 קובצי גופן עבריים חינמיים. Suez One קיבל חפיפה של 0.87, והבא
# אחריו 0.58. רישיון OFL, והקובץ בתיקייה fonts שבמאגר ונטען דרך fontsdir,
# כך שאין תלות בחבילה מותקנת. יש לו משקל אחד, ו-Bold=1 מעבה אותו מעט —
# כך גם אצלם
PRO_FONT = "Suez One"
FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"
PRO_FONT_FILE = FONTS_DIR / "SuezOne-Regular.ttf"


def sub_style(size: str = "", font: str = "", look: str = "") -> str:
    values = SUB_SIZES.get(size or config.SUB_SIZE, SUB_SIZES["קטן"])
    name = SUB_FONTS.get(font, "") or config.SUB_FONT
    look = look or config.SUB_LOOK
    # ברירת המחדל היא גופן המקצוענים. בלי הקובץ נשאר Noto, אחרת libass
    # היה מחליף לגופן אקראי. גופן שנבחר במפורש אינו מוחלף
    if name == "Noto Sans Hebrew":
        if PRO_FONT_FILE.is_file():
            name = PRO_FONT
        else:
            log.warning("הקובץ %s חסר — צורב ב-%s", PRO_FONT_FILE, name)

    if look == "קופסה":
        # רקע שחור אטום עם מרווח נדיב סביב המילים —
        # לא פס צר שנצמד לאותיות. ב-BorderStyle=3 ה-Outline הוא המרווח
        pad = round(values["font"] * 0.22, 1)
        shape = ("OutlineColour=&H00000000,BackColour=&H00000000,"
                 f"BorderStyle=3,Outline={pad},Shadow=0")
    elif look == "לבן":
        # אותיות בלבן בלבד. בלי קו ובלי צל — נקי, אבל על רקע בהיר
        # הכתובית עלולה להיעלם, וזו בחירה של המשתמש
        shape = "OutlineColour=&H00000000,BorderStyle=1,Outline=0,Shadow=0"
    else:
        # קו שחור דק וצל חד ואטום ימינה ולמטה — זה המראה "המשורטט"
        shape = ("OutlineColour=&H00000000,BackColour=&H00000000,"
                 f"BorderStyle=1,Outline={values['outline']},"
                 f"Shadow={values['shadow']}")

    return (f"FontName={name},FontSize={values['font']},Bold=1,"
            f"PrimaryColour=&H00FFFFFF,{shape},"
            f"Alignment=2,MarginV={values['margin']}")


def burn_threads() -> int:
    """כמה ליבות לתת לצריבה עכשיו, לפי העומס בפועל.

    השרת מריץ דברים נוספים. בשעה שקטה אין סיבה להשאיר ליבות בטלות,
    ובשעת עומס אין סיבה להילחם על מעבד. nice ו-ionice ממשיכים לדאוג
    שגם המספר שנבחר כאן נדחק מיד כשתהליך אחר צריך את המעבד.
    """
    total = os.cpu_count() or 2
    setting = str(config.BURN_THREADS)
    if setting.isdigit():
        return max(1, min(int(setting), total))

    try:
        load = os.getloadavg()[0]
    except (OSError, AttributeError):
        load = 0.0

    free = total - load - config.RESERVE_CORES
    threads = int(max(1, min(total, round(free))))
    if config.BURN_THREADS_MAX:
        threads = min(threads, config.BURN_THREADS_MAX)
    log.info("עומס נוכחי %.1f מתוך %d ליבות — הצריבה תקבל %d",
             load, total, threads)
    return threads


RLE = "\u202b"  # Right-to-Left Embedding — פותח קטע שכיוונו מימין לשמאל
PDF = "\u202c"  # Pop Directional Formatting — סוגר אותו
_MARKS = "\u200e\u200f\u202a\u202b\u202c"


# פיסוק שבעברית תמיד חותם משפט. כשהוא מופיע בתחילת השורה בסדר הלוגי
# זו כמעט תמיד שגיאה של המתרגם, והוא מוצג בצד הלא נכון של השורה
# המקף נשאר בחוץ בכוונה: שורה שמתחילה במקף היא סימון של דובר חדש
# בכתוביות, לא פיסוק שהתגלגל להתחלה
_LEADING_PUNCTUATION = re.compile(r"^[!?,.:;…]+\s*")


def _move_leading_punctuation(text: str) -> str:
    """מעביר פיסוק פותח לסוף השורה.

    המודל פולט לפעמים "?מה שלומך" במקום "מה שלומך?" — הסימן נמצא ראשון
    בסדר הלוגי, ואז הוא מרונדר בצד השמאלי של שורה עברית. העטיפה
    הדו-כיוונית לבדה לא מתקנת את זה, כי מבחינתה הסימן באמת שייך להתחלה.
    """
    if not HEBREW_LETTER.search(text):
        return text
    match = _LEADING_PUNCTUATION.match(text)
    if not match:
        return text
    rest = text[match.end():].strip()
    return f"{rest}{match.group().strip()}" if rest else text


HEBREW_LETTER = re.compile(r"[\u0590-\u05FF]")


def rtl_copy(srt: Path) -> Path:
    """עותק לצריבה שבו כל שורת טקסט עטופה בהטבעה דו-כיוונית.

    libass קובע את כיוון השורה לפי התו הראשון שלה. שורה שמתחילה בספרה,
    באות לטינית או בסימן פיסוק נקראת כאילו היא משמאל לימין, והפיסוק
    הסופי קופץ לצד הלא נכון. העטיפה הזו היא הפתרון המקובל לעברית,
    ערבית ופרסית — היא קובעת את הכיוון במפורש במקום לנחש אותו.

    הקובץ שנשלח למשתמש נשאר נקי — העטיפה רק בעותק הזה.
    """
    out = []
    from . import srt as srt_tools

    for line in srt_tools.read_subtitle(srt).splitlines():
        stripped = line.strip()
        is_meta = (not stripped) or stripped.isdigit() or "-->" in stripped
        if is_meta:
            out.append(line)
        else:
            out.append(RLE + _move_leading_punctuation(line.strip(_MARKS)) + PDF)
    dst = srt.with_name(srt.stem + ".rtl.srt")
    dst.write_text("\n".join(out) + "\n", encoding="utf-8")
    return dst


# קודקי שמע שנגנים ניידים ולקוחות טלגרם מנגנים בלי יוצא מן הכלל.
# EAC3, DTS ו-TrueHD אינם ביניהם: הם עוברים בסרטון, הווידאו מתנגן,
# והשמע שותק ברוב המכשירים — תקלה שקשה לאתר כי במחשב היא לא קיימת
PORTABLE_AUDIO = {"aac", "mp3"}


async def _audio_args(video: Path, track: int = 0) -> list[str]:
    """שומר שמע תואם כמו שהוא, וממיר כל השאר ל-AAC.

    העתקה עיוורת הייתה הבאג: מקור EAC3 הועתק פנימה, ואצל רוב הצופים
    הסרטון יצא אילם. היא גם הסבירה למה רצועת השמע שקלה יותר מהווידאו —
    640kbps של EAC3 מול וידאו דחוס.

    המרה רק כשצריך: קידוד מחדש של שמע תקין רק מאבד איכות.
    """
    try:
        info = await probe(video)
    except Exception as exc:  # noqa: BLE001 — בלי מידע ממירים, זה הבטוח
        log.warning("לא ניתן לקרוא את רצועת השמע (%s) — ממירים ל-AAC", exc)
        info = {}
    tracks = [s for s in info.get("streams", [])
              if s.get("codec_type") == "audio"]
    if not tracks:
        return ["-an"]
    # הרצועה שנבחרה, ולא תמיד הראשונה. בלי זה נבדק הקודק של רצועה
    # אחת ונצרבה אחרת — ומקור EAC3 שהועתק כמו שהוא יוצא אילם
    chosen = tracks[min(max(0, track), len(tracks) - 1)]
    codec = (chosen.get("codec_name") or "").lower()
    channels = int(chosen.get("channels") or 2)
    if codec in PORTABLE_AUDIO:
        log.info("שמע %s נשאר כמו שהוא", codec)
        return ["-c:a", "copy"]
    # ערבול ל-stereo: רצועת 5.1 שמומרת כמו שהיא יוצאת חלשה בדיבור
    # בנגן שמנגן רק שני ערוצים, וזה בדיוק מה שחשוב בכתוביות
    log.info("שמע %s (%d ערוצים) מומר ל-AAC — אחרת אין קול ברוב המכשירים",
             codec or "לא ידוע", channels)
    return ["-c:a", "aac", "-b:a", str(config.AUDIO_BITRATE),
            "-ac", "2" if channels > 2 else str(max(1, channels)),
            "-ar", "48000"]


def _escape(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


# [KEEP_4K] הצריבה הזאת בלי הקטנה. ההקשר עובר לכל הקטעים שלה, ולא לצריבות
# אחרות שרצות לידה
KEEP_SIZE: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "burn_keep_size", default=False)
_full_size_burns = 0


@contextlib.contextmanager
def full_size(on: bool = True):
    """צריבות שמתחילות בתוך ההקשר הזה אינן מוקטנות."""
    global _full_size_burns
    if not on:
        yield
        return
    mark = KEEP_SIZE.set(True)
    _full_size_burns += 1
    log.info("צריבה ברזולוציה המקורית, בלי הקטנה")
    try:
        yield
    finally:
        _full_size_burns -= 1
        KEEP_SIZE.reset(mark)


def max_height() -> int:
    """תקרת הגובה של הצריבה הנוכחית. 0 = בלי הקטנה."""
    return 0 if KEEP_SIZE.get() else config.BURN_MAX_HEIGHT


def _video_filters(srt: Path, credit: Path | None,
                   style: Style | None = None) -> str:
    filters = []
    if max_height():
        # min() מבטיח שמקור נמוך מהתקרה נשאר כמו שהוא ולא מוגדל
        filters.append(f"scale=-2:'min({max_height()},ih)':flags=lanczos")
    style = style or Style()
    look = sub_style(style.size, style.font, style.look)
    # fontsdir מוסיף את הגופנים שבמאגר לאלה של המערכת, לא מחליף אותם
    fonts = (f":fontsdir='{_escape(FONTS_DIR)}'"
             if FONTS_DIR.is_dir() else "")
    filters.append(f"subtitles='{_escape(srt)}'{fonts}:force_style='{look}'")
    if credit:
        filters.append(f"subtitles='{_escape(credit)}'")
    return ",".join(filters)


# צבעים של המקור, לפי נתיב: עומק (8/10 ביט) ותגי צבע. נמדד פעם אחת לפני
# הצריבה (_settings_for) ונקרא בכל קטע
_COLORS: dict[str, dict] = {}


async def _remember_colors(video: Path) -> dict:
    """עומק הצבע ותגי הצבע של המקור — כדי שהפלט לא ידהה ולא יקבל פסים.

    מקור 10 ביט (HDR או סרט WEB/BluRay מודרני) שנצרב ל-8 ביט מקבל פסים
    בשמיים ובחושך, וסרט HDR שמאבד את תגי הצבע נראה דהוי ואפור. לכן
    מקור 10 ביט יוצא 10 ביט (HEVC Main10 — כל טלפון מהשנים האחרונות),
    ותגי הצבע עוברים כמו שהם. מקור 8 ביט (H.264 רגיל) נשאר 8 ביט
    """
    key = str(video)
    if key in _COLORS:
        return _COLORS[key]
    found: dict = {}
    try:
        info = await probe(video)
        stream = next((s for s in info.get("streams", [])
                       if s.get("codec_type") == "video"), {})
        pix = str(stream.get("pix_fmt") or "")
        found["deep"] = bool(re.search(r"p1[02]", pix))
        for tag, flag in (("color_primaries", "-color_primaries"),
                          ("color_transfer", "-color_trc"),
                          ("color_space", "-colorspace")):
            value = str(stream.get(tag) or "")
            if value and value not in ("unknown", "reserved", "unspecified"):
                found[flag] = value
    except Exception as exc:  # noqa: BLE001 — בלי מידע: ברירת המחדל
        log.warning("לא ניתן לקרוא את הצבעים של המקור (%s)", exc)
    if found.get("deep") or len(found) > 1:
        log.info("צבעי המקור: %s", found)
    _COLORS[key] = found
    return found


def _encoder_args(settings: dict, threads: int, duration: float,
                  video: Path | None = None) -> list[str]:
    codec = config.BURN_CODEC or settings["codec"]
    preset = config.BURN_PRESET or settings["preset"]
    crf = config.BURN_CRF or str(settings["crf"])
    pix_fmt = config.BURN_PIX_FMT or settings["pix_fmt"]
    colors = _COLORS.get(str(video), {}) if video is not None else {}
    if colors.get("deep") and codec == "libx265" and not config.BURN_PIX_FMT:
        pix_fmt = "yuv420p10le"
    tune = config.BURN_TUNE or settings["tune"]

    # בלי זה ffmpeg נופל על "Too many packets buffered" בקבצים שבהם
    # הווידאו והאודיו רחוקים זה מזה בזמן
    args = ["-max_muxing_queue_size", "1024",
            "-c:v", codec, "-preset", preset]
    kbps = settings.get("video_kbps")
    if kbps:
        # קצב המקור: ממוצע כמו במקור, ו-maxrate גמיש לסצנות הקשות
        args += ["-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.6)}k",
                 "-bufsize", f"{kbps * 3}k"]
    else:
        args += ["-crf", str(crf)]
    args += ["-pix_fmt", pix_fmt]
    if tune:
        args += ["-tune", tune]
    for flag in ("-color_primaries", "-color_trc", "-colorspace"):
        if colors.get(flag):
            args += [flag, colors[flag]]
    if codec == "libx265":
        # hvc1 מאפשר ניגון בנגנים של אפל ובטלגרם; pools מגביל את הליבות
        # hvc1 מאפשר ניגון באפל ובטלגרם. frame-threads=2 מגדיל throughput
        # בלי להעלות את מספר הליבות, ו-log-level משתיק את הפלט הרועש של
        # x265 שמילא את צינור ה-stderr בצריבה ארוכה
        args += ["-tag:v", "hvc1", "-x265-params",
                 f"pools={threads}:frame-threads=2:log-level=error"]
    elif codec == "libx264":
        args += ["-x264-params", f"threads={threads}"]

    # CRF בלבד לא מבטיח גודל. תקרת bitrate עם חוצץ ("capped CRF") שומרת
    # על האיכות המשתנה ובכל זאת מבטיחה שהקובץ ייכנס במגבלת ההעלאה.
    # פרופיל שמסומן cap=False הוא CRF טהור, ואין עליו תקרה. ‏CRF הוא
    # יעד איכות, ו-maxrate על גביו מרעיב את סצנות התנועה — כלומר
    # האיכות צונחת היכן שזה נראה הכי רע
    allow_cap = settings.get("cap", True)
    cap = (_bitrate_cap(duration)
           if config.UPLOAD_LIMIT_MB and allow_cap else 0)
    if settings.get("target_mb"):
        wanted = target_cap(duration, settings["target_mb"])
        cap = min(cap, wanted) if cap else wanted
    if not allow_cap and not settings.get("video_kbps"):
        log.info("פרופיל CRF טהור — בלי תקרת ביטרייט")
    if cap:
        args += ["-maxrate", f"{cap}k", "-bufsize", f"{cap * 2}k"]
        log.info("תקרת bitrate: %dkbps כדי להישאר מתחת ל-%dMB",
                 cap, config.UPLOAD_LIMIT_MB)
    return args


def _describe_profile(settings: dict, video: Path, duration: float) -> None:
    log.info("פרופיל צריבה: %s (%s %s CRF%s) למקור של %.0fMB באורך %.0f דקות",
             config.profile_name(settings),
             config.BURN_CODEC or settings["codec"],
             config.BURN_PRESET or settings["preset"],
             config.BURN_CRF or settings["crf"],
             video.stat().st_size / 1024 ** 2, duration / 60)


# הקטעים תופסים את רוב פס ההתקדמות, וההרכבה הסופית את השאר. בלי זה
# הצריבה הגיעה ל-100% ואז עמדה שם בשקט לאורך כל ההרכבה
ASSEMBLE_FROM = 0.95


# תקרת מקומות לעבודה "קלה" שנכנסת לבריכה מתוך ההקשר הזה. 0 = עבודה
# רגילה. מוגדר בעזרת light_burn() סביב קריאה ל-burn
LIGHT_CAP: contextvars.ContextVar[int] = contextvars.ContextVar(
    "burn_light_cap", default=0)


class CorePool:
    """מחלק את ליבות הצריבה בין העבודות שרצות על המכונה.

    סמפור לא מספיק כאן: הוא FIFO, וצריבה שנרשמה ראשונה מכניסה את כל
    הקטעים שלה לתור לפני שהשנייה בכלל מגיעה — כלומר השנייה ממתינה
    לראשונה במלואה במקום להתחלק איתה.

    כאן לכל עבודה יש מכסה שמחושבת מחדש לפי כמה עבודות רצות ברגע זה:
    עבודה לבדה מקבלת את כל המכונה, ושתיים מתחלקות בשווה. המכסה לא
    מבוזבזת — אם אף עבודה שממתינה לא מתחת למכסה שלה, מי שממתין יכול
    לקחת בכל זאת, כדי שלא יישאר מקום פנוי סתם.
    """

    def __init__(self, slots: int):
        self.slots = slots
        self.free = slots
        self.held: dict[int, int] = {}
        # עבודות "קלות" (נתיב מהיר, H.264) שמוגבלות לכמה מקומות בלבד
        # כשיש לידן צריבה אחרת, כדי לא לחנוק את הסרט הגדול
        self.caps: dict[int, int] = {}
        # ספירה ולא קבוצה: לעבודה אחת יש הרבה קטעים ממתינים, וכשאחד
        # מהם תופס מקום השאר עדיין ממתינים. קבוצה הייתה מוחקת את העבודה
        # מהרשימה ואז השנייה הייתה נראית כאילו אף אחד לא מחכה לה
        self.waiting: dict[int, int] = {}
        self.cond = asyncio.Condition()
        self._next = 0

    async def resize(self, slots: int) -> None:
        """משנה את מספר המקומות תוך כדי ריצה.

        B9: תקרת הזיכרון חושבה פעם אחת, בפעם הראשונה שנוצרה הבריכה.
        מאז השרת מריץ דברים אחרים, הזיכרון הפנוי משתנה, והמספר שנקבע
        בהפעלה כבר לא מתאר את המכונה. free עשוי לרדת מתחת לאפס כשמצמצמים
        בזמן שקטעים רצים — וזה בסדר: ready כבר ממתין בכל מצב כזה, והמקום
        יוחזר כשהם יסתיימו
        """
        async with self.cond:
            if slots == self.slots:
                return
            self.free += slots - self.slots
            log.info("מקומות הצריבה עודכנו מ-%d ל-%d", self.slots, slots)
            self.slots = slots
            self.cond.notify_all()

    def share(self) -> int:
        return max(1, self.slots // max(1, len(self.held)))

    def limit_for(self, token: int) -> int:
        """המכסה של עבודה אחת. עבודה מוגבלת מקבלת עד התקרה שלה, ושאר
        המקומות מתחלקים בשווה בין העבודות הרגילות. עבודה לבדה מקבלת
        את כל המכונה, גם אם היא מוגבלת — אין סיבה להשאיר ליבות ריקות"""
        if len(self.held) <= 1:
            return max(1, self.slots)
        equal = self.share()
        capped = {t: max(1, min(self.caps[t], equal))
                  for t in self.held if self.caps.get(t)}
        if token in capped:
            return capped[token]
        rest = self.slots - sum(capped.values())
        plain = max(1, len(self.held) - len(capped))
        return max(1, rest // plain)

    @asynccontextmanager
    async def job(self):
        """נרשם כעבודה, וכך משנה את המכסה של כל השאר."""
        cap = LIGHT_CAP.get()
        async with self.cond:
            self._next += 1
            token = self._next
            self.held[token] = 0
            if cap > 0:
                self.caps[token] = cap
            self.cond.notify_all()
        log.info("צריבה %d נכנסה%s: %d עבודות, מכסה %d קטעים (%d חוטים)",
                 token, " (נתיב מהיר)" if cap > 0 else "", len(self.held),
                 self.limit_for(token),
                 self.limit_for(token) * config.BURN_SEGMENT_THREADS)
        try:
            yield token
        finally:
            async with self.cond:
                self.held.pop(token, None)
                self.caps.pop(token, None)
                self.waiting.pop(token, None)
                self.cond.notify_all()

    @asynccontextmanager
    async def slot(self, token: int):
        """תופס מקום אחד, וממתין אם העבודה כבר מיצתה את המכסה שלה."""
        def ready() -> bool:
            if self.free <= 0 or token not in self.held:
                return self.free > 0
            return (self.held[token] < self.limit_for(token)
                    or not any(self.held.get(other, 0)
                               < self.limit_for(other)
                               for other, pending in self.waiting.items()
                               if pending and other != token))

        async with self.cond:
            self.waiting[token] = self.waiting.get(token, 0) + 1
            try:
                await self.cond.wait_for(ready)
            finally:
                self.waiting[token] = max(0, self.waiting.get(token, 1) - 1)
            self.free -= 1
            self.held[token] = self.held.get(token, 0) + 1
        try:
            yield
        finally:
            async with self.cond:
                self.free += 1
                if token in self.held:
                    self.held[token] -= 1
                self.cond.notify_all()


# בריכת הליבות של המכונה, משותפת לכל הצריבות. נוצרת בפעם הראשונה שצריך
# אותה, כדי שתהיה שייכת ללולאת האירועים הרצה
_pool: CorePool | None = None



def _memory_cap(slots: int) -> int:
    """מוריד מקומות אם אין מספיק זיכרון לכולם.

    הקצאת־יתר מכפילה את מספר תהליכי ffmpeg שרצים יחד, וכל מקודד 1080p
    מחזיק חוצצים משלו. בלי התקרה הזאת מכונה עם הרבה ליבות ומעט זיכרון
    הייתה מגיעה ל-OOM, וה-OOM killer היה הורג תהליך אקראי — כלומר גם
    את הבוט עצמו, לא רק קטע צריבה אחד.
    """
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            fields = dict(
                (parts[0].rstrip(":"), int(parts[1]))
                for parts in (line.split() for line in handle) if len(parts) >= 2
            )
        available = fields["MemAvailable"] * 1024
    except (OSError, KeyError, ValueError):
        return slots

    # כל עוד רצה צריבת 4K הבריכה כולה נמדדת לפיה: המקומות משותפים, ואין
    # לדעת מי יתפוס את הבא
    each = (max(config.BURN_SEGMENT_MEMORY, config.BURN_SEGMENT_MEMORY_4K)
            if _full_size_burns else config.BURN_SEGMENT_MEMORY)
    room = int(available * 0.75) // each
    if room >= slots:
        return slots
    capped = max(1, room)
    log.warning("זיכרון פנוי %.1fGB מאפשר רק %d מקומות צריבה במקום %d",
                available / 1024 ** 3, capped, slots)
    return capped


def core_pool() -> CorePool:
    global _pool
    if _pool is None:
        count = config.burn_slots(os.cpu_count() or 2)
        count = _memory_cap(count)
        _pool = CorePool(count)
        cores = os.cpu_count() or 2
        log.info("מקומות צריבה במכונה: %d קטעים ×%d חוטים = %d חוטים "
                 "על %d ליבות (הקצאת־יתר ×%.1f)",
                 count, config.BURN_SEGMENT_THREADS,
                 count * config.BURN_SEGMENT_THREADS, cores,
                 count * config.BURN_SEGMENT_THREADS / cores)
    return _pool


async def burn(video: Path, srt: Path, dst: Path, on_progress=None,
         style: Style | None = None, profile: str = "",
         track: int = 0) -> Path:
    """צריבה. במכונה עם הרבה ליבות מפוצלת לקטעים מקבילים.

    ‏track היא רצועת השמע שתיכנס לפלט, במספור של ffmpeg. ברירת
    המחדל 0 היא מה שהיה קשיח כאן קודם
    """
    duration = await duration_seconds(video)
    segments = config.burn_chunks(duration)
    # מחשבים מחדש לפי הזיכרון שפנוי עכשיו, ולא לפי זה שהיה בהפעלה
    await core_pool().resize(
        _memory_cap(config.burn_slots(os.cpu_count() or 2)))

    if segments > 1 and duration >= config.BURN_PARALLEL_MIN_MINUTES * 60:
        # שני ניסיונות ולא אחד. הכשלון הנפוץ אינו בצריבת הקטעים אלא
        # בהרכבה שאחריה, והקטעים הצרובים נשארים שלמים על הדיסק —
        # הניסיון השני מדלג עליהם וחוזר ישר להרכבה. זה ההבדל בין
        # שניות לבין צריבה שנייה של כל הסרט, שזה מה שנראה למשתמש
        # כמו 100 אחוז שחוזר לאפס
        exc: Exception | None = None
        for attempt in (1, 2):
            try:
                return await _burn_parallel(video, srt, dst, duration,
                                            segments, on_progress, style,
                                            profile, reuse=attempt > 1,
                                            track=track)
            except FrozenPicture:
                raise
            except Exception as failure:  # noqa: BLE001
                exc = failure
                if attempt == 1:
                    log.warning("המסלול המקבילי נכשל (%s: %s) — ניסיון שני "
                                "על הקטעים שכבר נצרבו",
                                type(failure).__name__, failure)
                    if on_progress:
                        # קודם נדחף כאן 95%, והניסיון השני רץ מאפס
                        # מתחת לפס שתקוע על 95. אפס הוא האמת
                        await on_progress(0.0, "מתחיל ניסיון שני")
        if exc is not None:
            # B10: קודם נרשמה כאן שורה אחת בלי עקבות, והמסלול המקבילי
            # נזנח בשקט. צריבה שלמה רצה אז פי שלושה לאט בלי שאיש ידע
            # למה — exception מלא הוא ההבדל בין "קרה משהו" לבין סיבה
            log.exception("הצריבה המקבילית נכשלה (%s: %s) — עוברים לתהליך יחיד",
                          type(exc).__name__, exc)
            if on_progress:
                # שם המחלקה לבדו חסר ערך: "FFmpegError" אינו אומר אם
                # זו אופציה לא מוכרת, קובץ חסר או דיסק מלא. הסיבה
                # עצמה היא ההבדל בין אבחון מיידי לסיבוב שלם של ניחושים
                why = str(exc).strip().splitlines()
                tail = why[-1][:120] if why else type(exc).__name__
                await on_progress(0.0, f"נפל למסלול יחיד: {tail}")

    return await _burn_single(video, srt, dst, duration, on_progress, style,
                              profile, track=track)


async def _settings_for(video: Path, duration: float, height: int,
                        profile: str = "", on_progress=None) -> dict:
    """הגדרות הצריבה: הקצב של המקור עצמו, עד תקרת הגודל אם נבחרה.

    בלי שום מדידה מראש. גרסה קודמת קודדה דגימות כדי לכוון CRF, ועל מקור
    1080p x265 זה עמד אצל המשתמש 10 דקות על 0% ("משווה לאיכות המקור").
    עכשיו פשוט קוראים את קצב הווידאו של המקור ומקודדים אליו ישירות
    (-b:v), עם maxrate גמיש כדי שסצנות קשות יקבלו יותר.

    [FILL_CAP] תקרה היא "עד": קצב המקור, ורק העודף נחתך. קודם היא החליפה
    את קצב המקור ב-CRF 20, שעוצר הרבה לפניה — מקור של 13GB עם "עד 4GB"
    יצא 2 עד 2.5GB
    """
    if not config.MATCH_SOURCE or duration < 60:
        return await _choose_settings(video, duration, height, profile,
                                      on_progress)
    source = 0.0
    try:
        source = await source_video_kbps(video, duration)
    except Exception as exc:  # noqa: BLE001 — בלי קצב ידוע: כמו קודם
        log.warning("קריאת קצב המקור נכשלה (%s)", exc)
    if source <= 0:
        log.info("קצב המקור לא ידוע — פרופיל רגיל")
        return await _choose_settings(video, duration, height, profile,
                                      on_progress)
    await _remember_colors(video)
    limit_mb = 0
    if profile.startswith("cap:"):
        _, megabytes, base = (profile.split(":") + ["", ""])[:3]
        limit_mb = int(megabytes or 0)
        profile = base if base in config.PROFILES else "quality"
    if profile in config.PROFILES:
        # מהיר/איכותי קובע רק את המקודד והמהירות — הקצב נשאר של המקור
        settings = dict(config.PROFILES[profile])
    else:
        settings = dict(config.profile_for(video.stat().st_size, duration, height))
    if max_height() and height > max_height() and not limit_mb:
        # המקור מוקטן בצריבה — פחות פיקסלים, פחות ביטים נדרשים. כשנבחרה
        # תקרה היא שקובעת את הגודל, ואין סיבה לרדת עוד מתחתיה
        source *= (max_height() / height) ** 2
    kbps = await _enough_kbps(video, source, height, settings["codec"])
    if config.UPLOAD_LIMIT_MB and not limit_mb:
        # תקרה שנבחרה לסרט הזה גוברת על התקרה הכללית שב-.env
        ceiling = target_cap(duration, config.UPLOAD_CEILING_MB)
        if ceiling and kbps > ceiling:
            log.info("קצב המקור %dkbps עובר את תקרת ההעלאה — %dkbps", kbps, ceiling)
            kbps = ceiling
    if limit_mb:
        ceiling = target_cap(duration, limit_mb)
        log.info("[FILL_CAP] עד %dMB: המקור %dkbps, התקרה %dkbps",
                 limit_mb, kbps, ceiling)
        kbps = min(kbps, ceiling)
    settings["video_kbps"] = max(300, kbps)
    settings["cap"] = False
    log.info("צריבה בקצב המקור: וידאו %dkbps", settings["video_kbps"])
    return settings


async def _enough_kbps(video: Path, source: float, height: int,
                       codec: str) -> int:
    """[THIN] קצב המקור, אלא אם הוא נמוך מכדי שהמקודד שלנו ישמור על התמונה.

    קצב זהה אינו איכות זהה: המקור קודד לאט או בקודק יעיל יותר. מקור רגיל
    (NOW, 2.4Mbps ב-H.264) נשאר בקצב שלו כמעט בדיוק"""
    codec = config.BURN_CODEC or codec
    floor = config.MATCH_FLOOR.get(codec)
    if not floor:
        return int(source)
    was, width = "", 0
    try:
        main = next((x for x in (await probe(video)).get("streams", [])
                     if x.get("codec_type") == "video"), {})
        was, width = main.get("codec_name") or "", int(main.get("width") or 0)
        height = int(main.get("height") or 0) or height
    except Exception as exc:  # noqa: BLE001 — בלי פרטים: רצפה לפי הגובה
        log.warning("קריאת פרטי המקור נכשלה (%s)", exc)
    height = height or 1080
    width = width or height * 16 // 9
    if max_height() and height > max_height():
        width, height = width * max_height() // height, max_height()
    # תמונה קטנה צריכה פחות, אבל לא ביחס ישר לשטח
    scale = min(1.0, (width * height / (1920 * 1080)) ** 0.75)
    need = max(source, floor * scale)
    if codec == "libx264" and was in ("hevc", "vp9", "av1"):
        need = max(need, min(source * config.MATCH_GAIN,
                             config.MATCH_GAIN_UNTIL * scale))
    if need > source * 1.02:
        log.info("[THIN] המקור %s ב-%dkbps — צורבים ב-%dkbps כדי שלא ייצא "
                 "מטושטש", was or "?", source, need)
    return int(need)


async def source_video_kbps(video: Path, duration: float = 0.0) -> float:
    """קצב הווידאו של המקור ב-kbps, או 0 כשאי אפשר לדעת.

    ב-MKV אין bit_rate לרצועה, אבל יש תגית BPS. בלעדיה: הקובץ כולו פחות
    השמע (או 192kbps לכל רצועת שמע שלא ידוע הקצב שלה)
    """
    info = await probe(video)
    streams = info.get("streams", [])
    main = next((x for x in streams if x.get("codec_type") == "video"), {})
    tags = {k.upper(): v for k, v in (main.get("tags") or {}).items()}
    for raw in (main.get("bit_rate"), tags.get("BPS"), tags.get("BPS-ENG")):
        try:
            if raw and float(raw) > 0:
                return float(raw) / 1000
        except ValueError:
            continue
    fmt = info.get("format", {})
    seconds = duration or float(fmt.get("duration") or 0)
    size = float(fmt.get("size") or 0) or (video.stat().st_size if video.exists() else 0)
    if seconds <= 0 or size <= 0:
        return 0.0
    sound = 0.0
    for x in streams:
        if x.get("codec_type") == "audio":
            t = {k.upper(): v for k, v in (x.get("tags") or {}).items()}
            raw = x.get("bit_rate") or t.get("BPS") or t.get("BPS-ENG")
            try:
                sound += float(raw) / 1000 if raw else 192.0
            except ValueError:
                sound += 192.0
    return max(0.0, size * 8 / seconds / 1000 - sound)


async def _choose_settings(video: Path, duration: float, height: int,
                           profile: str = "", on_progress=None) -> dict:
    """הגדרות הצריבה: בחירה מפורשת של המשתמש גוברת על הסולם האוטומטי.

    בסולם האוטומטי הגודל נמדד ולא מנוחש. הטבלה הקבועה של mbps נמדדה על
    מקור אחד, ועל סרט גרעיני היא טועה פי שניים: נמדד אצל המשתמש סרט
    שההערכה נתנה לו 1.8GB ויצא 3.8GB. לכן מקודדים כמה דגימות קצרות
    מפוזרות לאורך הסרט, ומזה מחשבים את גודל הפלט האמיתי
    """
    await _remember_colors(video)
    if profile.startswith("cap:"):
        # תקרת גודל מפורשת: CRF של פרופיל הבסיס, ועליו maxrate שמחושב
        # מהתקרה. סצנה פשוטה נשארת מתחת לתקרה ממילא; רק כבדה נחסמת
        _, megabytes, base = (profile.split(":") + ["", ""])[:3]
        settings = dict(config.PROFILES.get(base) or config.PROFILES["quality"])
        settings["target_mb"] = int(megabytes or 0)
        settings["cap"] = True
        log.info("תקרת גודל שנבחרה: %sMB על בסיס %s", megabytes, base)
        return settings
    if profile and profile in config.PROFILES:
        log.info("פרופיל נבחר ידנית: %s", profile)
        return config.PROFILES[profile]
    first = config.profile_for(video.stat().st_size, duration, height)
    if (config.BURN_PROFILE != "auto" or not config.BURN_PROBE
            or duration < config.BURN_PROBE_MIN_MINUTES * 60):
        return first
    names = list(config.LADDER)
    start = names.index(config.profile_name(first)) \
        if config.profile_name(first) in names else 0
    limit = config.UPLOAD_CEILING_MB * config.BURN_PROBE_MARGIN
    for name in names[start:]:
        settings = config.PROFILES[name]
        if on_progress:
            # בלי הודעה השלב נראה תקוע: "צורב…" בלי שום תזוזה
            await on_progress(0.0, f"📏 מודד גודל צפוי ({name})…")
        try:
            projected = await asyncio.wait_for(
                _probe_size(video, settings, duration), timeout=300)
        except Exception as exc:  # noqa: BLE001 — בלי מדידה, לפי הטבלה
            log.warning("מדידת הגודל נכשלה (%s) — לפי ההערכה", exc)
            return first
        log.info("מדידת גודל: %s צפוי לצאת %.0fMB (תקרה %dMB)",
                 name, projected, config.UPLOAD_CEILING_MB)
        if projected <= limit:
            return settings
    log.warning("גם הפרופיל הדחוס ביותר צפוי לעבור את התקרה")
    return config.PROFILES[names[-1]]


async def _probe_size(video: Path, settings: dict, duration: float) -> float:
    """כמה MB ייצא הפלט, לפי קידוד דגימות קצרות מפוזרות לאורך הסרט."""
    count = max(1, config.BURN_PROBE_SAMPLES)
    length = config.BURN_PROBE_SECONDS
    scale = (f"scale=-2:'min({max_height()},ih)':flags=lanczos"
             if max_height() else "null")
    folder = Path(tempfile.mkdtemp(prefix="probe-"))
    try:
        async def one(index: int) -> int:
            at = duration * (index + 0.5) / count
            out = folder / f"p{index}.mkv"
            cmd = (["ffmpeg", "-nostdin", "-v", "error", "-y",
                    "-ss", f"{max(0.0, at - length / 2):.2f}", "-i", str(video),
                    "-t", f"{length:.2f}", "-an", "-sn", "-vf", scale]
                   + _encoder_args(settings, config.BURN_SEGMENT_THREADS, duration,
                                    video)
                   + ["-f", "matroska", str(out)])
            await _run(cmd, timeout=240)
            return out.stat().st_size
        sizes = await asyncio.gather(*(one(i) for i in range(count)))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    video_bytes = sum(sizes) / (count * length) * duration
    audio_bytes = 192_000 / 8 * duration
    return (video_bytes + audio_bytes) / 1024 ** 2


class FrozenPicture(FFmpegError):
    """[FROZEN] רוב התמונה קפואה. ניסיון נוסף על אותו מקור ייצא אותו דבר."""


def _zero_share(video: Path, points: int = 400) -> float:
    """איזה חלק מהקובץ הוא אפסים, כלומר מקום שהוקצה ומעולם לא נכתב."""
    block = 65536
    size = video.stat().st_size
    if size < block * 4:
        return 0.0
    empty = 0
    with video.open("rb") as fh:
        for index in range(points):
            fh.seek(int((size - block) * index / (points - 1)))
            empty += not any(fh.read(block))
    return empty / points


class Frozen:
    """[FROZEN] סופר כמה מהפלט הוא תמונה משוכפלת, ועוצר כשזה הרבה.

    נמדד אצל המשתמש: סרט של שעתיים וחצי יצא תקוע על תמונה אחת ונשלח.
    כשפריימים חסרים במקור, ffmpeg משכפל את האחרון כדי לשמור על קצב
    אחיד — ולכן האורך, הקצב ומספר הפריימים יוצאים מושלמים, ו-_verify
    עובר. הסימן היחיד הוא dup_frames
    """

    def __init__(self, video: Path, duration: float, fps: float):
        self.video, self.fps = video, fps
        self.total = duration
        self.limit = max(10.0, duration * config.BURN_FROZEN_MAX / 100)
        self.seconds = 0.0
        self.places: list[tuple[float, float]] = []

    async def add(self, begin: float, length: float,
                  counts: dict | None) -> None:
        if self.fps <= 0 or not counts or config.BURN_FROZEN_MAX <= 0:
            return
        # תמונות שלא יצאו בכלל נספרות יחד עם אלה ששוכפלו
        short = max(0.0, length - counts["frame"] / self.fps)
        extra = counts["dup_frames"] / self.fps + short
        # חצי שנייה לקטע היא עיגול רגיל, לא תקלה
        if extra <= 0.5:
            return
        # שכפול לבדו אינו תקלה: מקור עם פחות תמונות בשנייה משוכפל תמיד,
        # באופן אחיד. קפוא הוא רווח שאין בו תמונות, או תמונות שלא פוענחו
        times = await _picture_times(self.video, begin, length)
        if times is not None:
            edges = [begin, *times, begin + length]
            gaps = sum(b - a for a, b in zip(edges, edges[1:]) if b - a > 1.0)
            decoded = (counts["frame"] - counts["dup_frames"]
                       + counts["drop_frames"])
            lost = max(0, len(times) - decoded) / max(1, len(times))
            extra = min(extra, gaps + lost * (length - gaps))
            if extra <= 0.5:
                return
        self.seconds += extra
        self.places.append((begin, extra))
        log.warning("[FROZEN] מ-%s: %.0f שניות של תמונה קפואה "
                    "(שוכפלו %d, נזרקו %d, מתוך %d)", _clock(begin), extra,
                    counts["dup_frames"], counts["drop_frames"], counts["frame"])
        if self.seconds <= self.limit:
            return
        try:
            empty = await asyncio.to_thread(_zero_share, self.video)
        except OSError:
            empty = 0.0
        first = _clock(min(at for at, _ in self.places))
        why = (f"חלק מקובץ המקור ריק ({empty * 100:.0f}%), כלומר הוא ירד חסר. "
               "כדאי לשלוח אותו שוב" if empty > 0.005 else
               "חלק מהתמונות בקובץ המקור חסרות או פגומות. כדאי לשלוח אותו "
               "שוב, ואם זה חוזר, לנסות עותק אחר")
        log.error("[FROZEN] נעצר: %.0f שניות קפואות עד עכשיו, %.1f%% מהקובץ "
                  "אפסים", self.seconds, empty * 100)
        raise FrozenPicture(
            f"עצרתי את הצריבה: התמונה קפואה סביב {first}. {why}.")


def _clock(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


async def _picture_times(video: Path, begin: float,
                         length: float) -> list[float] | None:
    """מתי מוצגת כל תמונה שיש במקור בקטע הזה, בלי לפענח. None כשלא ידוע."""
    try:
        head = await _run(["ffprobe", "-v", "error", "-show_entries",
                           "format=start_time", "-of", "default=nw=1:nk=1",
                           str(video)], timeout=60)
        start = float(head.strip() or 0)
        out = await _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-read_intervals",
                          f"{begin + start:.3f}%{begin + start + length + 1:.3f}",
                          "-show_entries", "packet=pts_time", "-of",
                          "default=nw=1:nk=1", str(video)], timeout=300)
        times = sorted(float(x) - start for x in out.split())
    except (FFmpegError, OSError, ValueError):
        return None
    return [t for t in times if begin <= t < begin + length]


async def _burn_single(video: Path, srt: Path, dst: Path, duration: float,
                       on_progress=None, style: Style | None = None,
                       profile: str = "", track: int = 0) -> Path:
    marked = rtl_copy(srt)
    credit = credit_file(dst.parent, await letterbox_top(video, duration))
    settings = await _settings_for(video, duration, await video_height(video),
                                   profile, on_progress)
    _describe_profile(settings, video, duration)
    threads = burn_threads()
    if LIGHT_CAP.get() > 0:
        # נתיב מהיר בתהליך יחיד: לא לקחת יותר חוטים ממה שהמכסה מרשה
        threads = max(1, min(threads,
                             LIGHT_CAP.get() * config.BURN_SEGMENT_THREADS))

    cmd = [
        "ffmpeg", "-nostdin", "-y", "-max_error_rate", "1",
        "-threads", str(threads),
        # פענוח בחומרה כשיש. הפריימים חוזרים לזיכרון המערכת מאליהם, ולכן
        # מסנן הכתוביות ממשיך לעבוד כרגיל, וכשאין חומרה ffmpeg נופל חזרה
        # לתוכנה בלי להיכשל
        "-hwaccel", "auto",
        "-i", str(video), "-vf", _video_filters(marked, credit, style),
    ] + _encoder_args(settings, threads, duration, video)
    fps = await video_fps(video)
    frozen = Frozen(video, duration, fps)
    cmd += await _audio_args(video, track)
    cmd += ["-map_chapters", "-1", "-movflags", "+faststart", str(dst)]

    limit = config.burn_timeout(duration)
    log.info("צריבה בתהליך אחד, %d חוטים, תקרת זמן %.0f דקות", threads, limit / 60)
    # גם תהליך יחיד נרשם כעבודה, כדי שלא יתחרה בצריבה שרצה לידו
    pool = core_pool()
    async with pool.job() as token, pool.slot(token):
        async def quiet(fraction: float, speed: str) -> None:
            return None

        counts = await _run_progress(cmd, duration, on_progress or quiet,
                                     timeout=limit)
    await frozen.add(0.0, duration, counts)

    await _check_codec(dst, config.BURN_CODEC or settings["codec"])
    log.info("הצריבה הסתיימה: %.0fMB", dst.stat().st_size / 1024 ** 2)
    return dst


async def _burn_parallel(video: Path, srt: Path, dst: Path, duration: float,
                         segments: int, on_progress=None,
                         style: Style | None = None,
                         profile: str = "", reuse: bool = False,
                         track: int = 0) -> Path:
    """חותך את הווידאו לקטעים, צורב כל אחד בתהליך משלו, ומרכיב בחזרה.

    מסנן הכתוביות של ffmpeg רץ בחוט אחד, ולכן תהליך יחיד לא מצליח להעסיק
    מכונה עם הרבה ליבות — המקודד ממתין לפריימים. תהליך לכל קטע נותן
    צינור רינדור נפרד לכל אחד, וזה מה שמנצל את הליבות בפועל.

    האודיו אינו נוגע בקידוד: הקטעים נצרבים ללא קול, ובסוף מוזג האודיו
    המקורי כמו שהוא. כך אין סיכון להיסט קול בין הקטעים.
    """
    from . import pcfarm
    from . import srt as srt_tools

    work = dst.parent / "parallel"
    work.mkdir(parents=True, exist_ok=True)
    marked = rtl_copy(srt)
    top_bar = await letterbox_top(video, duration)
    credit = credit_file(work, top_bar)
    settings = await _settings_for(video, duration, await video_height(video),
                                   profile, on_progress)
    _describe_profile(settings, video, duration)
    # מכולת MP4 אינה תומכת בקצב פריימים משתנה, ולכן ffmpeg מנחש קצב
    # לכל קטע בנפרד. במקור VFR הניחושים נבדלים, ציר הזמן של הקטעים
    # אינו תואם, וה-concat מפיק חותמות זמן שבורות — כך נוצר פלט של
    # 0.374 פריימים לשנייה במקום 23.976, עם אובדן כמעט כל הפריימים.
    # קצב מפורש וזהה לכל הקטעים מסיר את הניחוש מהתמונה
    fps = await video_fps(video)
    # נשמר לדיווח בלבד: הכפייה עצמה חלה על כל מקור
    vfr = await is_vfr(video)
    if vfr:
        log.info("המקור בקצב פריימים משתנה")
    if fps <= 0:
        log.warning("קצב הפריימים של המקור לא נקרא — ההרכבה עלולה להישבר")
    else:
        log.info("קצב פריימים אחיד לכל הקטעים: %.3f", fps)
    frozen = Frozen(video, duration, fps)

    threads = config.BURN_SEGMENT_THREADS
    # חיתוך על גבולות פריימים מלאים, ולא על זמן עגול. ב-23.976 פריימים
    # לשנייה אורך כמו 7.500 אינו מספר שלם של פריימים, ו-ffmpeg מעגל
    # כלפי מעלה: נמדד 7.5075 במקום 7.500, כלומר 180 פריימים במקום
    # 179.82. כל קטע גדל, השגיאה מצטברת על פני כל הקטעים, והאודיו
    # נלקח מהמקור שלם — ולכן הווידאו נגרר אחרי הקול, וזה מחמיר ככל
    # שמתקדמים בסרט. זה בדיוק מה שדווח: שומעים, ורק אחר כך השפתיים
    # זזות. כשכל קטע הוא מספר שלם של פריימים אין מה לעגל
    step = 1.0 / fps if fps > 0 else 0.0
    frames = round(duration * fps) if fps > 0 else 0
    per_segment = frames // segments if frames else 0
    span = (per_segment * step) if per_segment else (duration / segments)
    # התקרה מתחשבת במקביליות. קטע בודד שרץ לבדו מקבל מכונה שלמה,
    # אבל תשעה קטעים שרצים יחד חולקים אותה — וכל אחד מתקדם בתשיעית
    # מהקצב. התקרה חושבה לקטע בודד ולכן נחתכה באמצע עבודה תקינה.
    #
    # נמדד אצל המשתמש: "הצריבה עברה את תקרת הזמן (30 דקות) ונעצרה",
    # ואחריה 89 ניסיונות חוזרים בלוג. זה היה השורש של כל הלולאה —
    # לא הקטעים הפגומים ולא האימות, אלא שעון שלא ידע שיש תשעה
    busy = max(1, config.burn_slots(os.cpu_count() or 2))
    limit = config.burn_timeout(span * busy)
    pool = core_pool()
    log.info("צריבה מקבילית: %d קטעים של %.1f דקות, %d חוטים לקטע, "
             "עד %d קטעים בו-זמנית",
             segments, span / 60, threads, config.burn_slots(os.cpu_count() or 2))

    # תוכנית החיתוך נשמרת לצד הקטעים, ונבדקת לפני שמשתמשים בהם.
    # הדילוג על קטע קיים הניח שהקטעים על הדיסק שייכים לאותה תוכנית,
    # ומעולם לא בדק זאת. בשרת נמדדו קטעים של 239.9 שניות מול תוכנית
    # שמחפשת 119.9: אף אחד לא התאים, 48 מתוך 49 נצרבו מחדש, והמשתמש
    # ראה צריבה שלמה מתחילה מאפס אחרי שהגיעה למאה אחוז.
    #
    # כשהתוכנית שונה אין מה להציל: מוחקים פעם אחת ומתחילים נקי
    # הטביעה כוללת את הכתוביות ואת הסגנון, ולא רק את גיאומטריית
    # החיתוך. הקטעים הם וידאו עם כתוביות **כבר צרובות בתוכו**: קטע
    # משיוט קודם נושא את התזמונים והסגנון של אותו שיוט. המסלול
    # המיידי משתמש באותה תיקיית עבודה של יצירת הכתוביות (bot.py,
    # work=offer.work), בעוד צריבה נפרדת מקבלת תיקייה חדשה —
    # ולכן רק במסלול המיידי אפשר לפגוש קטעים ישנים. זה בדיוק ההבדל
    # שבגללו "מיידי יוצא עקום ונפרד יוצא תקין"
    try:
        stamp = srt.stat()
        subtitles = f"{stamp.st_size}:{int(stamp.st_mtime)}"
    except OSError:
        subtitles = "?"
    plan = {"duration": round(duration, 3), "fps": round(fps, 3),
            "segments": segments, "span": round(span, 3),
            "srt": subtitles,
            "style": repr(style), "profile": profile or ""}
    card = work / "plan.json"
    if not reuse:
        # ניסיון ראשון בעבודה הזאת: מתחילים נקי תמיד, בלי קשר לתוכנית.
        # הקטעים הם וידאו שהכתוביות כבר צרובות בתוכו, והמסלול המיידי
        # רץ בתיקיית העבודה של יצירת הכתוביות — כלומר קטע משיוט קודם
        # יכול לשבת שם עם תזמונים ישנים. שיתוף קטעים נועד לחסוך ניסיון
        # שני באותה צריבה, ולא להעביר חומר בין עבודות
        if any(work.glob("seg*.mp4")):
            log.info("מנקה קטעים משיוט קודם לפני צריבה חדשה")
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        marked = rtl_copy(srt)
        credit = credit_file(work, top_bar)
    elif card.exists():
        try:
            old_plan = json.loads(card.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            old_plan = None
        if old_plan != plan:
            log.warning("תוכנית החיתוך השתנתה (%s ⇐ %s) — מתחילים נקי",
                        plan, old_plan)
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True, exist_ok=True)
            marked = rtl_copy(srt)
            credit = credit_file(work, top_bar)
    card.write_text(json.dumps(plan), encoding="utf-8")

    # [BIG_SUB_GUARD] הכתוביות נקראות פעם אחת, ומחוץ ללולאת האירועים.
    # קודם כל קטע קרא ופענח את כל הקובץ מחדש בתוך הלולאה, וקובץ גדול
    # הקפיא את הבוט כולו — הוא לא ענה לשום הודעה
    all_cues = await asyncio.to_thread(
        lambda: srt_tools.parse(srt_tools.read_subtitle(marked)))
    done = [0.0] * segments
    # מונה הקטעים הגמורים, ברשימה כדי שהסגור יוכל לעדכן אותו
    finished = [0]
    lock = asyncio.Lock()
    started = time.monotonic()
    farm = pcfarm.begin(video)      # [PC] None כשהמחשב הביתי לא בשימוש

    async def one(index: int) -> Path:
        begin = index * span
        # הקטע האחרון לוקח את השארית, כדי שסכום הקטעים יהיה בדיוק
        # אורך המקור ולא ייפול ממנו בכמה פריימים
        length = (duration - begin if index == segments - 1
                  else min(span, duration - begin))
        # ומספר הפריימים המדויק שהקטע הזה חייב להוציא. ‎-t לבדו נותן
        # לffmpeg להוציא פריים אחד יותר או פחות בכל קטע, והשגיאה
        # מצטברת לאורך הסרט: הכתוביות של כל קטע נחתכות לפי הגבול
        # התיאורטי ‎index*span, אבל הקטע שלפניו כבר הזיז את ציר הזמן.
        # נמדד על קליפ של שלוש דקות, אותו מקור ואותן כתוביות:
        #   תהליך יחיד   0.041 שניות
        #   3 קטעים      0.082
        #   5 קטעים      0.122
        #   10 קטעים     0.164
        #   16 קטעים     0.259
        # כלומר כ-15 אלפיות לכל קטע, וסרט של שעתיים נחתך ל-56 קטעים
        piece_frames = (frames - per_segment * (segments - 1)
                        if index == segments - 1 else per_segment)
        piece_srt = srt_tools.slice_cues(all_cues, begin, begin + length,
                                         work / f"seg{index:02d}.srt")
        # הקרדיט מופיע רק בפתיחת הסרט, כלומר רק בקטע הראשון
        filters = _video_filters(piece_srt, credit if index == 0 else None, style)
        piece = work / f"seg{index:02d}.mp4"
        # קטע שנצרב בניסיון קודם נשאר על הדיסק, ולצרוב אותו שוב זה
        # לחזור על עבודה של שעה. נבדק לפי אורך בפועל, כי קובץ שנקטע
        # באמצע קיים אבל אינו שלם
        if piece.exists() and piece.stat().st_size:
            try:
                have = await duration_seconds(piece)
            except Exception:  # noqa: BLE001 — קובץ פגום נצרב מחדש
                have = 0.0
            if abs(have - length) <= 1.0:
                log.info("קטע %d/%d כבר קיים (%.1f שניות) — מדלגים",
                         index + 1, segments, have)
                async with lock:
                    done[index] = length
                    # גם קטע שדולג הוא קטע גמור. בלי זה המונה סופר רק
                    # את מה שנצרב בריצה הזאת, והמשתמש רואה "25/87"
                    # לצד "95%" — שני מספרים נכונים שמודדים דברים
                    # שונים, ונראים כסתירה
                    finished[0] += 1
                return piece
            # הקובץ הפגום נמחק לפני הצריבה מחדש, ולא רק נדרס.
            #
            # נמדד אצל המשתמש אחרי שהצריבה נהרגה באמצע: קטעים שנשארו
            # על הדיסק דיווחו אורך של כל מה שנשאר בסרט מנקודתם והלאה
            # (8332.8, 8213.8, 8094.8 — כל אחד פחות 119.0 בדיוק
            # מקודמו), ואחרים דיווחו 0.0. שמונים ושבעה קטעים נפסלו
            # ונצרבו מחדש בכל סבב, והצריבה הגיעה ל-82/87 ואז חזרה
            # לאפס.
            #
            # ‏ffmpeg רץ עם -y ודורס ממילא, אבל קובץ שנשאר על הדיסק
            # אחרי צריבה שנפלה באמצע נבדק שוב בסבב הבא ונפסל שוב.
            # מחיקה מפורשת שוברת את המעגל הזה
            log.warning("קטע %d/%d קיים אבל אורכו %.1f במקום %.1f — "
                        "נמחק ונצרב מחדש",
                        index + 1, segments, have, length)
            try:
                piece.unlink()
            except OSError as exc:
                log.warning("מחיקת הקטע הפגום נכשלה: %s", exc)

        encoder = _encoder_args(settings, threads, duration, video)
        cmd = [
            # בלי התקרה של ffmpeg על תמונות פגומות (שני שלישים): קטע אחד
            # פגום הפיל את כל הצריבה המקבילית. ‏Frozen מחליט על הסרט כולו
            "ffmpeg", "-nostdin", "-y", "-max_error_rate", "1",
            "-ss", f"{begin:.3f}", "-t", f"{length + 2 * step:.3f}",
            "-threads", str(threads), "-hwaccel", "auto", "-i", str(video),
            "-vf", filters,
        ] + encoder
        # בלי faststart: הקטע הוא קובץ ביניים שאיש לא מנגן, והדגל מכריח
        # סיבוב נוסף על כל הקובץ. נמדד כ-1.9 שניות מבוזבזות לכל קטע
        # קצב קבוע לכל קטע, תמיד — לא רק למקור VFR. ההנחה הקודמת
        # הייתה שגויה: concat אינו דורש קצב קבוע מ-VFR בלבד, הוא
        # דורש אותו מכל קטע. כל קטע נחתך מאמצע הסרט ומקבל חותמות
        # זמן יחסיות למקור, ובלי קצב מפורש הוא יוצא עם אורך מלא
        # ומספר פריימים זעום. נמדד בשרת על מקור 23.976 CFR לגמרי:
        # הפלט יצא 0.381 פריימים לשנייה, פחות מ-2% מהפריימים.
        #
        # החשש שבגללו נוסף הגייט — ש--fps_mode יפיל את ffmpeg 4.x —
        # כבר נפתר בתוך cfr_args, שבודק את הגרסה ונופל ל--vsync
        steady = await cfr_args(fps)
        cmd += steady
        # התקרה המדויקת. ‎-t שלמעלה נשאר כגבול פענוח בלבד
        if piece_frames > 0:
            cmd += ["-frames:v", str(piece_frames)]
        # השם הסופי ניתן רק לקטע שהצליח. קטע שנכשל נשאר באורך מלא וקפוא,
        # והניסיון השני דילג עליו כאילו הוא גמור והכניס אותו לסרט
        draft = work / f"draft{index:02d}.mp4"
        # [CHAPTERS] בלי הפרקים של המקור. כל קטע ירש אותם, והצהיר שהוא
        # נמשך עד סוף הסרט: ההרכבה שמה את הקטע השני אחרי הסוף, ותיקון
        # האורך חתך משם. יצא סרט של 2:38 עם שתי דקות של תמונה
        cmd += ["-an", "-map_chapters", "-1", str(draft)]
        moved, files = pcfarm.relative(
            filters, piece_srt, credit if index == 0 else None, _escape)
        offer = pcfarm.offer(
            farm, index, begin=begin, length=length, reach=length + 2 * step,
            threads=threads, filters=moved, files=files,
            encoder=encoder + steady,
            frames=piece_frames, fps=fps, heavy=not max_height(), draft=draft)

        async def progress(fraction: float, speed: str) -> None:
            if offer:
                offer.local = max(offer.local, fraction)
                fraction = max(fraction, offer.away)
            async with lock:
                # חסימה ל-1.0 לכל קטע בנפרד. ‎-t הוא גבול פענוח בלבד
                # ו--frames:v הוא התקרה האמיתית, ולכן ffmpeg מדווח
                # לפעמים מעט מעבר לאורך הקטע. חמישים ושלושה קטעים
                # שכל אחד חורג במעט ניפחו את הסכום מעל אורך הסרט,
                # האחוז ננעל על 95 ולא זז יותר — וזה מה שנראה
                # כ"תקוע על 95 אחוז" בזמן ששנים־עשר מקודדים עבדו
                done[index] = min(1.0, max(0.0, fraction)) * length
                if not on_progress:
                    return
                # הקצב שffmpeg מדווח הוא של תהליך בודד. בצריבה מקבילית
                # מעניין הקצב המצרפי, ולכן הוא נמדד מול שעון הקיר: כמה
                # שניות וידאו נצרבו בסך הכל חלקי הזמן שעבר באמת.
                elapsed = time.monotonic() - started
                rate = sum(done) / elapsed if elapsed > 1 else 0.0
                # מספר הקטעים הגמורים נאמר במפורש. גם כשהאחוז כמעט
                # עומד, המונה הזה זז — וזו ההוכחה היחידה שהמשתמש
                # צריך כדי לדעת שהעבודה חיה ולא לעצור אותה בטעות
                await on_progress(
                    min(1.0, sum(done) / duration) * ASSEMBLE_FROM,
                    f"{finished[0]}/{segments} קטעים"
                    + (f" · {rate:.1f}x" if rate else f" · {speed}")
                    + (f" · 💻 {farm.holding()}"
                       if farm and farm.holding() else ""))

        # ממתין למקום פנוי במכונה. זה מה שמחלק את הליבות בין צריבות
        # מקבילות: קטע שמחכה לא צורך כלום
        async def encode() -> dict:
            return await _run_progress(cmd, length, progress, timeout=limit)

        # [PC] המחשב הביתי מתחרה על אותו קטע, והראשון שמסיים קובע
        beat = asyncio.create_task(follow(offer, progress)) if offer else None
        try:
            counts, came = await pcfarm.race(
                offer, lambda: pool.slot(token), encode)
        finally:
            if beat:
                beat.cancel()
        await frozen.add(begin, length, counts)
        (came or draft).replace(piece)
        # כאן היה אימות אורך שהוספתי, והוא הוסר.
        #
        # הוא מדד קטעים מיד אחרי הצריבה וזרק שגיאה כשהאורך לא תאם.
        # בפועל הוא מדד גם קבצים שעדיין נכתבו — ‏ffprobe מחזיר עליהם
        # "moov atom not found" או את אורך המקור שנותר — ומחק קטעים
        # תקינים לגמרי. ההרכבה כבר מאמתת את מספר הפריימים בסוף, וזה
        # המקום הנכון לבדוק: אחרי שכל הקבצים נסגרו
        async with lock:
            finished[0] += 1
            done[index] = length
        log.info("קטע %d/%d הסתיים (%d גמורים)",
                 index + 1, segments, finished[0])
        return piece

    async def follow(offer, progress) -> None:
        """מזיז את הפס גם כשהקטע נצרב רק במחשב."""
        while True:
            await asyncio.sleep(5)
            if offer.held and not offer.here:
                await progress(offer.away, "")

    async with pool.job() as token:
        # קטע שנופל מבטל את האחרים. ‏gather לבדו משאיר אותם רצים, והם
        # תפסו ליבות וכתבו לאותם קבצים בזמן שהניסיון הבא כבר עבד עליהם
        jobs = [asyncio.create_task(one(i)) for i in range(segments)]
        try:
            pieces = await asyncio.gather(*jobs)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            pcfarm.finish(farm)
    # מכאן והלאה כשלון משאיר את הקטעים על הדיסק בכוונה: הם תקינים,
    # והניסיון הבא מדלג עליהם במקום לצרוב את כל הסרט מחדש

    listing = work / "concat.txt"
    listing.write_text(
        "".join(f"file '{piece.name}'\n" for piece in pieces), encoding="utf-8"
    )

    # הרכבה, מיזוג האודיו המקורי ו-faststart במעבר אחד. קודם זה היו שני
    # מעברים: קובץ מחובר ללא קול, ואז קריאה שלו וכתיבת עותק נוסף. על קובץ
    # של גיגה־בייטים זה היה סיבוב שלם מיותר — נמדד כפול זמן, פלט זהה
    # בייט־בייט. וזה גם מה שנראה כמו תקיעה על 99%, כי אף אחד לא דיווח
    async def assembling(fraction: float, speed: str) -> None:
        if on_progress:
            await on_progress(ASSEMBLE_FROM + (1.0 - ASSEMBLE_FROM) * fraction,
                              "מרכיב")

    if on_progress:
        await on_progress(ASSEMBLE_FROM, "מרכיב")

    audio = await _audio_args(video, track)

    async def demuxer() -> None:
        """החיבור המהיר: concat demuxer והעתקה בלי קידוד מחדש."""
        await _run_progress([
            "ffmpeg", "-nostdin", "-y", "-f", "concat", "-safe", "0",
            "-i", str(listing), "-i", str(video),
            "-map", "0:v:0", "-map", f"1:a:{max(0, track)}?", "-c:v", "copy",
            "-map_chapters", "-1",
        ] + audio + [
            "-movflags", "+faststart", "-shortest", str(dst),
        ], duration, assembling, timeout=limit)

    async def through_ts() -> None:
        """החיבור העמיד: דרך MPEG-TS, שסובל הבדלי פרמטרים בין קטעים.

        ‏concat demuxer דורש שכל הקטעים יהיו זהים בפרמטרים עד הרמה
        הנמוכה ביותר, ונכשל כשמשהו זז — גם כשהקטעים עצמם תקינים
        לגמרי. ‏MPEG-TS הוא פורמט שידור: הוא נושא פרמטרים בכל חבילה,
        ולכן חיבור שלו הוא שרשור בייטים פשוט שעובד גם כשהדמוקסר
        מוותר.

        זה עדיין בלי קידוד מחדש — דקות, לא שעה. וזה ההבדל בין
        "ההרכבה נפלה, צורבים הכל מחדש" לבין "ההרכבה נפלה, מרכיבים
        אחרת"
        """
        codec = (config.BURN_CODEC or settings.get("codec") or "").lower()
        bridge = ("hevc_mp4toannexb" if "265" in codec or "hevc" in codec
                  else "h264_mp4toannexb")
        parts = []
        for piece in pieces:
            lane = piece.with_suffix(".ts")
            await _run(["ffmpeg", "-nostdin", "-y", "-i", str(piece),
                        "-c", "copy", "-bsf:v", bridge,
                        "-f", "mpegts", str(lane)], timeout=limit)
            parts.append(str(lane))
        joined = "concat:" + "|".join(parts)
        await _run_progress([
            "ffmpeg", "-nostdin", "-y", "-i", joined, "-i", str(video),
            "-map", "0:v:0", "-map", f"1:a:{max(0, track)}?", "-c:v", "copy",
            "-map_chapters", "-1",
        ] + audio + [
            "-movflags", "+faststart", "-shortest", str(dst),
        ], duration, assembling, timeout=limit)

    async def assemble_and_check(route) -> None:
        """מרכיב ומוודא יחד, כי הכישלון הנפוץ אינו ב-ffmpeg אלא אחריו.

        ‏ffmpeg מסיים בקוד יציאה אפס ומפיק קובץ שאיבד כמעט את כל
        הפריימים — נמדד בשרת כ"קצב הפריימים בפלט 0.490 במקום 24.000".
        כלומר ההרכבה נכשלת בלי להיכשל, ורק הבדיקה שאחריה תופסת את זה.

        כשהבדיקה הייתה מחוץ ל-try, דרך החיבור השנייה לא רצה אף פעם
        בדיוק במקרה שבשבילו היא נבנתה
        """
        await route()
        if on_progress:
            await on_progress(1.0, "בודק")
        await _verify(dst, duration, fps)

    async def repaired() -> None:
        """קודם כל תיקון אורך בלי קידוד — דקות, לא צריבה של שעה."""
        fixed = dst.with_name(dst.stem + ".fixed.mp4")
        if not await repair_length(dst, fixed, duration):
            fixed.unlink(missing_ok=True)
            raise FFmpegError("תיקון האורך לא עזר")
        fixed.replace(dst)
        await _verify(dst, duration, fps)

    try:
        await assemble_and_check(demuxer)
    except (FFmpegError, OSError) as exc:
        log.warning("ההרכבה לא עברה בדיקה (%s) — מתקן אורך בלי קידוד", exc)
        try:
            await repaired()
        except (FFmpegError, OSError) as again:
            log.warning("תיקון האורך נכשל (%s)", again)
        else:
            await _check_codec(dst, config.BURN_CODEC or settings["codec"])
            shutil.rmtree(work, ignore_errors=True)
            log.info("הצריבה המקבילית הסתיימה אחרי תיקון אורך: %.0fMB",
                     dst.stat().st_size / 1024 ** 2)
            return dst
        # הקטעים נצרבו ותקינים. ליפול מכאן לתהליך יחיד פירושו לצרוב
        # את כל הסרט מחדש — ארבעים דקות — בגלל שלב חיבור שנמשך דקות.
        # לכן מנסים דרך חיבור שנייה לפני שמוותרים
        log.warning("החיבור המהיר נכשל (%s) — מנסה דרך MPEG-TS", exc)
        if on_progress:
            await on_progress(ASSEMBLE_FROM, "מרכיב בדרך אחרת")
        await assemble_and_check(through_ts)
    await _check_codec(dst, config.BURN_CODEC or settings["codec"])
    shutil.rmtree(work, ignore_errors=True)
    log.info("הצריבה המקבילית הסתיימה: %.0fMB", dst.stat().st_size / 1024 ** 2)
    return dst


async def real_length(video: Path) -> float:
    """האורך האמיתי של הווידאו: מספר הפריימים חלקי הקצב.

    לא format.duration — זה בדיוק הנתון שמשתבש. נמדד אצל המשתמש: קובץ
    של שעה ו-46 דקות שהכותרת שלו אמרה 30000 שניות (8:20 בגלריה), בזמן
    שהנגן, שסופר פריימים, הראה 1:46:16
    """
    info = await probe(video)
    stream = next((s for s in info.get("streams", [])
                   if s.get("codec_type") == "video"), {})
    frames = int(stream.get("nb_frames") or 0)
    rate = str(stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/1")
    top, _, bottom = rate.partition("/")
    try:
        fps = float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    if frames > 0 and fps > 0:
        return frames / fps
    return float(stream.get("duration") or 0)


async def repair_length(src: Path, dst: Path, expected: float = 0.0) -> bool:
    """מתקן אורך משובש בלי קידוד: העתקה (‎-c copy‎) עד הסוף האמיתי.

    מה שאחרי הסוף האמיתי הוא חבילה בודדת עם חותמת זמן שגויה, לא תמונה
    או קול. מחזיר True כשהאורך אחרי התיקון תואם
    """
    expected = expected or await real_length(src)
    if expected <= 0:
        return False
    await _run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src),
                "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                "-map_chapters", "-1", "-t", f"{expected:.3f}", "-movflags", "+faststart", str(dst)],
               timeout=3600)
    info = await probe(dst)
    got = float(info.get("format", {}).get("duration", 0) or 0)
    ok = abs(got - expected) <= max(2.0, expected * 0.01)
    log.info("תיקון אורך: %.1f ← צפוי %.1f (%s)", got, expected,
             "תקין" if ok else "עדיין שגוי")
    return ok


async def poster(video: Path, work: Path) -> Path | None:
    """תמונה ממוזערת לסרטון.

    בלי תמונה טלגרם מציג ריבוע שחור ולפעמים "0 מתוך 0" עד שנכנסים
    להודעה. נלקחת שנייה 20 כדי לדלג על הקרדיט שבפתיחה.
    """
    thumb = work / "poster.jpg"
    try:
        await _run([
            "ffmpeg", "-nostdin", "-y", "-ss", "20", "-i", str(video),
            "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(thumb),
        ], timeout=120)
    except (FFmpegError, OSError) as exc:
        log.warning("יצירת התמונה הממוזערת נכשלה: %s", exc)
        return None
    return thumb if thumb.exists() and thumb.stat().st_size else None


async def thumb_from_image(image: Path, work: Path) -> Path | None:
    """מכין תמונה שהמשתמש שלח לשמש כתצוגה מקדימה.

    טלגרם חוסמת תצוגה מקדימה ב-320 פיקסל וב-200KB בפורמט JPEG. זו
    מגבלה שלה ואי אפשר לעקוף אותה — תמונת 4K תוקטן תמיד, בכל בוט.

    מה שכן בידינו הוא לא לבזבז את התקרה: הקטנה בלנצוש ואיכות JPEG
    גבוהה נראית הרבה יותר טוב מאותם 320 פיקסל שנחתכו מפריים וידאו.
    אם התוצאה עדיין כבדה מדי, האיכות יורדת בהדרגה עד שהיא נכנסת
    """
    out = work / "cover.jpg"
    for quality in range(config.THUMB_QUALITY, 12):
        try:
            await _run([
                "ffmpeg", "-nostdin", "-y", "-i", str(image),
                "-vf", f"scale='min({config.THUMB_MAX},iw)':-2:flags=lanczos",
                "-frames:v", "1", "-q:v", str(quality), str(out),
            ], timeout=120)
        except (FFmpegError, OSError) as exc:
            log.warning("הכנת התצוגה המקדימה נכשלה: %s", exc)
            return None
        if not out.exists() or not out.stat().st_size:
            return None
        if out.stat().st_size <= config.THUMB_BYTES:
            log.info("תצוגה מקדימה מותאמת: %dKB באיכות %d",
                     out.stat().st_size // 1024, quality)
            return out
        log.info("התצוגה המקדימה %dKB — מעל התקרה, מנסה איכות %d",
                 out.stat().st_size // 1024, quality + 1)
    log.warning("לא הצלחנו להכניס את התצוגה המקדימה לתקרה של טלגרם")
    return None


async def _check_codec(result: Path, expected: str = "") -> None:
    """מוודא שהפלט באמת HEVC כשזה מה שביקשנו.

    בלי זה נפילה שקטה לפרופיל x264 — או דריסה ידנית שנשכחה ב-.env —
    הייתה מגיעה לאתר כקובץ בקודק אחר, ומתגלה רק אצל צופה שלא מצליח
    לנגן. ALLOW_X264=1 מכבה את הבדיקה במפורש.
    """
    # B7: BURN_CODEC מאפשר לדרוס את הקודק, והאימות בדק hevc קשיח. מי
    # שדרס במפורש קיבל כישלון רק בסוף הצריבה כולה, אחרי שכל העבודה
    # כבר נעשתה. בדיקה מול מה שבאמת ביקשנו לקודד מסירה את הסתירה
    wanted = {"libx265": "hevc", "libx264": "h264"}.get(expected or "", "")
    if config.ALLOW_X264 and not wanted:
        return
    try:
        out = await _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,codec_tag_string",
            "-of", "default=nw=1:nk=1", str(result),
        ], timeout=60)
    except (FFmpegError, OSError) as exc:
        log.warning("בדיקת הקודק לא רצה: %s", exc)
        return
    fields = [line.strip() for line in out.splitlines() if line.strip()]
    codec = fields[0] if fields else ""
    tag = fields[1] if len(fields) > 1 else ""
    target = wanted or "hevc"
    if codec != target:
        raise FFmpegError(
            f"הפלט יצא בקודק {codec or 'לא ידוע'} במקום {target}. "
            f"אם זו הייתה הכוונה: ALLOW_X264=1 ב-.env")
    if target == "hevc" and tag != "hvc1":
        log.warning("תגית הווידאו היא %s ולא hvc1 — ניגון באפל עלול להיכשל", tag)
    log.info("אימות קודק: %s/%s", codec, tag)


async def _verify(result: Path, expected: float,
                  source_fps: float = 0.0) -> None:
    """בלי אימות, הרכבה שבורה מגיעה למשתמש בשקט."""
    if not result.exists() or result.stat().st_size < 1024:
        raise FFmpegError("קובץ הפלט ריק")
    info = await probe(result)
    kinds = {stream.get("codec_type") for stream in info.get("streams", [])}
    if "video" not in kinds:
        raise FFmpegError("אין זרם וידאו בפלט")
    actual = float(info.get("format", {}).get("duration", 0) or 0)
    if abs(actual - expected) > max(2.0, expected * 0.01):
        raise FFmpegError(
            f"אורך הפלט {actual:.1f} שניות במקום {expected:.1f} — ההרכבה לא תקינה"
        )

    # אורך לבדו אינו מספיק. הקובץ השבור נמשך 02:06:15 מול 02:06:07 —
    # סטייה של עשירית האחוז — ובכל זאת הכיל 2,800 פריימים במקום
    # 181,000. בדיקת האורך עברה והפלט ההרוס נשלח למשתמש בשקט
    stream = next((x for x in info.get("streams", [])
                   if x.get("codec_type") == "video"), {})
    rate = stream.get("avg_frame_rate") or "0/1"
    try:
        top, _, bottom = rate.partition("/")
        got_fps = float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        got_fps = 0.0
    # [CHAPTERS] אורך הקובץ הוא של הרצועה הארוכה ביותר, כלומר של הקול.
    # סרט עם שתי דקות תמונה ושעתיים וחצי קול עבר כאן ונשלח
    seen = float(stream.get("duration") or 0)
    if seen > 0 and seen < expected - max(2.0, expected * 0.01):
        raise FFmpegError(
            f"התמונה נגמרת אחרי {seen:.1f} שניות מתוך {expected:.1f} — "
            "ההרכבה לא תקינה")
    if source_fps > 0 and got_fps > 0 and got_fps < source_fps * 0.9:
        raise FFmpegError(
            f"קצב הפריימים בפלט {got_fps:.3f} במקום {source_fps:.3f} — "
            "ההרכבה איבדה פריימים"
        )

    # הפרש בין אורך הווידאו לאורך האודיו בפלט. זה הסימן המבחין של
    # היסט קול: היסט קבוע הוא בעיית מיקס, והיסט שגדל לאורך הסרט הוא
    # קצב פריימים — כל קטע יוצא קצר בכמה פריימים בעוד האודיו נשאר
    # שלם, והשגיאה מצטברת בכל חיבור. נמדד ולא מתוקן בשלב הזה, כי
    # התיקון תלוי בכיוון ובגודל ואין טעם לנחש אותו
    def _field(kind: str, name: str) -> float:
        for item in info.get("streams", []):
            if item.get("codec_type") == kind:
                return float(item.get(name) or 0)
        return 0.0

    def _span(kind: str) -> float:
        return _field(kind, "duration")

    video_span, audio_span = _span("video"), _span("audio")
    if video_span > 0 and audio_span > 0:
        drift = audio_span - video_span
        # נקודת ההתחלה, ולא רק האורך. שני זרמים יכולים להיות באותו
        # אורך בדיוק ועדיין להתחיל בזמנים שונים — וזה הסימן של היסט
        # קבוע לאורך כל הסרט, להבדיל מהיסט שמצטבר. בלי המספר הזה
        # אי אפשר להבחין בין השניים, ושניהם נראים למשתמש אותו דבר
        video_from, audio_from = _field("video", "start_time"), \
            _field("audio", "start_time")
        offset = audio_from - video_from
        line = (f"אורך וידאו {video_span:.3f} · אודיו {audio_span:.3f} · "
                f"הפרש {drift:+.3f} · התחלה {video_from:.3f}/"
                f"{audio_from:.3f} · פער התחלה {offset:+.3f} שניות")
        if abs(offset) > 0.05:
            log.warning("הזרמים מתחילים בזמנים שונים — %s", line)
        if abs(drift) > 0.2:
            log.warning("היסט בין הקול לתמונה — %s", line)
        else:
            log.info("סנכרון קול-תמונה תקין — %s", line)
    log.info("אימות ההרכבה עבר: %.1f שניות, %.3f פריימים לשנייה, זרמים %s",
             actual, got_fps, ", ".join(sorted(kinds)))


def target_cap(duration: float, megabytes: int) -> int:
    """kbps לווידאו כדי שכל הקובץ — וידאו, שמע ומכולה — לא יעבור megabytes.

    השמע נספר לפי הגבוה מבין קצב ההמרה לבין 320k: שמע AAC במקור
    מועתק כמו שהוא, ויכול להיות בקצב גבוה יותר מזה שאנחנו ממירים אליו.
    5% שוליים למכולה ולחוצץ של ה-maxrate"""
    if duration <= 0 or megabytes <= 0:
        return 0
    audio = max(320, int(re.sub(r"\D", "", config.AUDIO_BITRATE) or 256))
    budget = megabytes * 1024 ** 2 * 8 * 0.95
    want = int(budget / duration / 1000) - audio
    return max(300, min(want, 500_000))


def _bitrate_cap(duration: float) -> int:
    """כמה kbps מותר לווידאו כדי שהקובץ כולו ייכנס במגבלת ההעלאה.

    התקרה חסומה מלמעלה, וזה לא קוסמטי: ffmpeg מקבל את bufsize כמספר
    שלם 32 ביט, ו-bufsize הוא פי שתיים מהתקרה. סרטון קצר מקבל תקציב
    עצום לכל שנייה — על 26 שניות יצא cap של 1,146,135kbps, כלומר
    bufsize של 2,292,270k, ו-ffmpeg דחה אותו:
    "Value 2292270000.000000 for parameter 'bufsize' out of range".
    הצריבה נפלה על סרטון תקין לגמרי, רק קצר.

    ומעבר לכך התקרה הזאת ממילא חסרת משמעות: שום מקור אינו מתקרב
    למאה מגהביט לשנייה, ותקרה שגבוהה מהמקור אינה מגבילה כלום
    """
    if duration <= 0:
        return 0
    budget_bits = config.UPLOAD_LIMIT_MB * 1024 ** 2 * 8 * 0.90  # שוליים לאודיו ולמכולה
    want = int(budget_bits / duration / 1000)
    return max(300, min(want, config.BITRATE_CAP_MAX))


async def scene_cuts(video: Path, threshold: float = 0.35) -> list[float]:
    """זמני חיתוכי הצילום בסרטון, בשניות.

    נטפליקס אוסרת על כתובית לחצות חיתוך צילום, ואם אין ברירה — לשמור
    12 פריימים ממנו. הנימוק מתועד בפטנט של גוגל על איתור שגיאות תזמון:
    כתובית שמופיעה רגע לפני חיתוך נקראת פעמיים על ידי הצופה, כי החיתוך
    מושך את העין בחזרה אל הטקסט.

    ffmpeg מזהה את זה לבדו דרך מסנן scene, בלי שום קריאת AI ובלי מודל
    """
    # בעדיפות נמוכה: זה רץ עכשיו ברקע במקביל לתמלול, ואסור לו לגזול
    # ליבות מצריבה של משתמש אחר
    cmd = _nice_prefix() + [
           "ffmpeg", "-hide_banner", "-nostdin", "-i", str(video),
           "-vf", f"select='gt(scene,{threshold})',metadata=print:file=-",
           "-an", "-sn", "-f", "null", "-"]
    started = time.monotonic()
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
    except OSError as exc:
        log.warning("זיהוי חיתוכי צילום נכשל (%s)", exc)
        return []
    except asyncio.CancelledError:
        # עבודה שבוטלה: ffmpeg לא נשאר לפענח סרט שלם לשום מטרה
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        raise
    cuts = []
    for line in (out or b"").decode("utf-8", "replace").splitlines():
        found = re.search(r"pts_time:([0-9.]+)", line)
        if found:
            try:
                cuts.append(float(found.group(1)))
            except ValueError:
                continue
    cuts.sort()
    log.info("זוהו %d חיתוכי צילום (%.0f שניות)", len(cuts),
             time.monotonic() - started)
    return cuts


# ── החלפת שמע בלי צריבה ────────────────────────────────────────
_encoders: dict[str, bool] = {}


async def _has_encoder(name: str) -> bool:
    """האם ה-ffmpeg בשרת כולל את המקודד הזה."""
    if name not in _encoders:
        try:
            out = await _run(["ffmpeg", "-hide_banner", "-encoders"], nice=False)
            _encoders[name] = f" {name} " in out
        except Exception:  # noqa: BLE001
            _encoders[name] = False
    return _encoders[name]


async def _noise_drop_tool() -> str:
    """איזה ffmpeg יודע ‎noise=drop‎: זה של המערכת, או החדש שהותקן לצדו
    (FFMPEG_NEW). ריק = אף אחד מהם."""
    # תשובה ריקה אינה נשמרת: מי שמריץ ffmpeg_setup.sh באמצע לא צריך
    # להפעיל את הבוט מחדש כדי שהקרדיט יחזור
    if not _encoders.get("noise-drop-tool"):
        tool = ""
        if await _has_noise_drop():
            tool = "ffmpeg"
        elif Path(config.FFMPEG_NEW).exists():
            try:
                out = await _run([config.FFMPEG_NEW, "-hide_banner", "-h",
                                  "bsf=noise"], nice=False)
                if re.search(r"^\s+-?drop\s", out, re.MULTILINE):
                    tool = config.FFMPEG_NEW
            except Exception:  # noqa: BLE001
                pass
        _encoders["noise-drop-tool"] = tool
    return str(_encoders["noise-drop-tool"])


async def _has_noise_drop() -> bool:
    """האם ‎noise=drop‎ קיים (ffmpeg 5.1 ומעלה)."""
    if "noise-drop" not in _encoders:
        try:
            out = await _run(["ffmpeg", "-hide_banner", "-h", "bsf=noise"],
                             nice=False)
            # האופציה עצמה, ולא כל מופע של המילה: ב-ffmpeg 4.4 יש לפילטר
            # ‎dropamount‎ בלבד, ו-"drop" in out זיהה אותה כ-drop. נמדד
            # בשרת: "Option 'drop' not found" באמצע החלפת שמע של HEVC
            _encoders["noise-drop"] = bool(
                re.search(r"^\s+-?drop\s", out, re.MULTILINE))
        except Exception:  # noqa: BLE001
            _encoders["noise-drop"] = False
    return _encoders["noise-drop"]


async def _first_keyframe_after(video: Path, seconds: float) -> float:
    """זמן פריים המפתח הראשון שאחרי seconds. 0 אם לא נמצא."""
    raw = await _run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-skip_frame", "nokey", "-read_intervals", f"%+{seconds + 30:.0f}",
         "-show_entries", "frame=pts_time,best_effort_timestamp_time",
         "-of", "csv=p=0", str(video)], nice=False)
    for row in raw.splitlines():
        for cell in row.split(","):
            try:
                value = float(cell)
            except ValueError:
                continue
            if value >= seconds:
                return value
    return 0.0


async def credit_supported(video: Path) -> tuple[bool, str]:
    """האם אפשר להוסיף קרדיט בלי לקודד את כל הסרטון. מחזיר (כן/לא, קודק).

    אותם תנאים כמו ב-replace_audio: H.264 תמיד, HEVC רק עם ffmpeg שיודע
    ‎noise=drop‎, ו-AV1 רק כשיש מקודד AV1 בשרת
    """
    info = await probe(video)
    codec = next((s.get("codec_name", "") for s in info.get("streams", [])
                  if s.get("codec_type") == "video"), "")
    if codec == "h264":
        return True, codec
    if codec == "hevc":
        return bool(await _noise_drop_tool()), codec
    if codec == "av1":
        return (await _has_encoder("libsvtav1")
                or await _has_encoder("libaom-av1")), codec
    return False, codec


async def _avg_fps(path: Path) -> float:
    """avg_frame_rate — הקצב הממוצע בפועל, או 0."""
    try:
        out = await _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=avg_frame_rate",
                          "-of", "default=nw=1:nk=1", str(path)], timeout=60)
        top, _, bottom = (out.strip().splitlines() or ["0/0"])[0].partition("/")
        return float(top) / float(bottom or 1) if float(bottom or 1) else 0.0
    except (FFmpegError, OSError, ValueError, ZeroDivisionError):
        return 0.0


async def _frames_before(path: Path, edge: float, cut: float) -> int:
    """כמה פריימים מוצגים לפני edge — נספר מהחבילות, לא מחושב מהקצב."""
    try:
        out = await _run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-read_intervals", f"%+{cut + 5:.3f}",
                          "-show_entries", "packet=pts_time",
                          "-of", "csv=p=0", str(path)], timeout=300)
    except (FFmpegError, OSError):
        return 0
    count = 0
    for line in out.split():
        try:
            if float(line.strip(",")) < edge:
                count += 1
        except ValueError:
            continue
    return count


class CreditError(RuntimeError):
    """הקרדיט לא נוסף נקי — עדיף לשלוח בלי קרדיט מאשר סרטון שבור."""


async def replace_audio(video: Path, audio: Path | None, dst: Path,
                        on_progress=None,
                        credit_text: str | None = None) -> Path:
    """מחליף את השמע ומוסיף קרדיט — בלי לקודד את הסרטון מחדש.

    רק הפתיחה, עד פריים המפתח שאחרי הקרדיט, מקודדת מחדש עם הקרדיט עליה.
    כל השאר מועתק כמו שהוא, ולכן זה לוקח שניות ולא שעות. כל רצועות
    הכתוביות והשמע המקוריות נמחקות; נשאר רק השמע שהמשתמש שלח.

    הקטעים מחוברים כ-MPEG-TS ולא כ-MP4: ב-TS כל קטע נושא את פרמטרי
    המקודד שלו בתוך הזרם, ולכן נגן עובר בין הפתיחה המקודדת לשאר בלי
    שבירה, גם כשההגדרות שלהם שונות. רק אחרי החיבור הכול נארז ל-MP4
    """
    info = await probe(video)
    stream = next((s for s in info.get("streams", [])
                   if s.get("codec_type") == "video"), {})
    codec = stream.get("codec_name", "")
    work = dst.parent / "dub"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    async def say(text: str) -> None:
        if on_progress:
            await on_progress(text)

    credit = None
    cut = 0.0
    # AV1 רק כשיש מקודד AV1 בשרת: הפתיחה חייבת להיות באותו קודק כמו
    # שאר הסרט — רצועת וידאו אחת אינה יכולה לעבור באמצע בין קודקים
    # SVT-AV1 מהיר; libaom איטי יותר אבל קיים ב-ffmpeg של אובונטו, וזה
    # מה שיש בשרת (נבדק: אין libsvtav1). לעשר שניות פתיחה האיטיות זניחה
    av1_encoder = ("libsvtav1" if await _has_encoder("libsvtav1") else
                   "libaom-av1" if await _has_encoder("libaom-av1") else "")
    # HEVC צריך לזרוק את הפריימים המובילים של open GOP, וזה דורש את
    # ‎noise=drop‎ — קיים רק מ-ffmpeg 5.1. ב-ffmpeg 4.4 של אובונטו 22.04
    # (השרת) אין אותו, ובלעדיו התוצאה שבורה; עדיף בלי קרדיט מאשר כך
    #
    # ‏ffmpeg חדש שהותקן לצד הישן (FFMPEG_NEW, ראו ffmpeg_setup.sh) יודע
    # את זה, ואז הוא שעושה את הזריקה. ‎filter_units‎ של 4.4 אינו תחליף:
    # נמדד ב-x265 — פריימים מובילים שמסומנים TRAIL ולא RASL, ולכן הוא לא
    # מזהה אותם, והחיבור יוצא עם פריים כפול ותזמון מוזז
    drop_tool = await _noise_drop_tool() if codec == "hevc" else ""
    hevc_ok = bool(drop_tool)
    smart = ("h264",) + (("hevc",) if hevc_ok else ()) + (("av1",) if av1_encoder else ())
    if codec == "hevc" and not hevc_ok:
        log.warning("HEVC בלי ffmpeg שיודע noise=drop — מחליפים שמע בלי "
                    "קרדיט, כדי לא לשבור את הסרטון. להתקנה: "
                    "bash ffmpeg_setup.sh")
    if credit_text is None:
        from . import credits
        text = credits.current()
    else:
        text = credit_text
    if text.strip() and codec in smart:
        duration = await duration_seconds(video)
        credit = credit_file(work, await letterbox_top(video, duration), text)
        cut = await _first_keyframe_after(video, config.CREDIT_SECONDS + 0.3)
        if cut <= 0 or cut > duration - 1:
            cut = 0.0
    # AV1 אינו נשמר ב-TS כווידאו, ולכן הוא עובר דרך MKV. ב-H.264 וב-HEVC
    # נשאר TS, שבו כל קטע נושא את פרמטרי המקודד שלו בתוך הזרם
    is_av1 = codec == "av1"
    ext, box = (".mkv", "matroska") if is_av1 else (".ts", "mpegts")
    video_part = work / f"video{ext}"
    annexb = "h264_mp4toannexb" if codec == "h264" else "hevc_mp4toannexb"
    bsf = [] if is_av1 else ["-bsf:v", annexb]

    if credit is not None and cut > 0:
        await say(f"✍️ מוסיף קרדיט לפתיחה ({cut:.0f} שניות)…")
        fps = await video_fps(video)
        # שם הפרופיל כמו ש-ffprobe מדווח אותו אינו תמיד שם ש-libx264 מקבל:
        # "Constrained Baseline" נדחה (נמדד בשידור חי — "invalid profile"),
        # ו-"High 4:2:2" צריך להיות high422
        x264_profile = {
            "constrained baseline": "baseline", "baseline": "baseline",
            "main": "main", "high": "high", "high 10": "high10",
            "high 4:2:2": "high422", "high 4:4:4 predictive": "high444",
        }.get((stream.get("profile") or "").lower(), "high")
        encoder = (["-c:v", "libx264", "-preset", "medium", "-crf", "16",
                    "-profile:v", x264_profile]
                   if codec == "h264" else
                   (["-c:v", "libsvtav1", "-preset", "6", "-crf", "20"]
                    if av1_encoder == "libsvtav1" else
                    ["-c:v", "libaom-av1", "-cpu-used", "6", "-row-mt", "1",
                     "-crf", "20", "-b:v", "0"])
                   if is_av1 else
                   ["-c:v", "libx265", "-preset", "medium", "-crf", "16",
                    "-x265-params", "log-level=error:repeat-headers=1"])
        if stream.get("pix_fmt"):
            encoder += ["-pix_fmt", stream["pix_fmt"]]
        # r_frame_rate אינו תמיד הקצב האמיתי. נמדד אצל המשתמש (קובץ מדרייב):
        # fps 150, הפתיחה חושבה כ-16.4×150=2456 פריימים — 83 שניות של
        # סרט אמיתי — וקטע של יותר מדקה הופיע פעמיים. לכן: הקצב הממוצע
        # כשהשניים לא מסכימים, ומספר הפריימים נספר ולא מחושב
        average = await _avg_fps(video)
        if average > 0 and (fps <= 0 or abs(fps - average) > 0.02 * average):
            log.info("קרדיט: r_frame_rate %.3f מול ממוצע %.3f — לפי הממוצע",
                     fps, average)
            fps = average
        else:
            encoder += ["-r", f"{fps:.6f}"]
        # הפתיחה מקודדת מהמקור עם מספר פריימים מדויק, והשאר מועתק בלי
        # חיפוש בכלל. נמדד: חיפוש עם העתקה ב-MKV נוחת על פריים מפתח לא
        # נכון (שתי שניות כפולות או חסרות). ובמקום חיפוש — כל חבילה שזמן
        # התצוגה שלה לפני נקודת החיתוך נזרקת. זה מטפל גם ב-"open GOP"
        # של HEVC: הפריימים שמיד אחרי פריים המפתח תלויים בפריימים שלפניו,
        # ומוצגים לפניו — בדיוק אלה שהפתיחה המקודדת כבר מכילה. בלי זריקתם
        # נמדדו 47 פריימים חסרים ותמונה מוזזת בכל שאר הסרט
        start = float(stream.get("start_time") or 0.0)
        edge = cut - (0.5 / fps if fps > 0 else 0.01)
        frames = await _frames_before(video, edge, cut)
        head = work / f"head{ext}"
        await _run(["ffmpeg", "-nostdin", "-y", "-i", str(video),
                    "-map", "0:v:0", "-an", "-sn"]
                   + (["-frames:v", str(frames)] if frames
                      else ["-t", f"{cut - start:.3f}"])
                   + ["-vf", f"subtitles='{_escape(credit)}'"] + encoder
                   + bsf + ["-f", box, str(head)])
        await say("📼 מעתיק את שאר הסרטון כמו שהוא…")
        tail = work / f"tail{ext}"
        if is_av1:
            # מפצל הקטעים, כמו ב-H.264: ב-AV1 אין פריימים מובילים שתלויים
            # בקודמים, ולכן החיתוך על פריים המפתח נקי. עובד גם ב-ffmpeg 4.4
            # (נבדק: 959/959, זהה למקור). ‎noise=drop‎ נכשל בשרת: "Option
            # 'drop' not found"
            await _run(["ffmpeg", "-nostdin", "-y", "-i", str(video),
                        "-map", "0:v:0", "-an", "-sn", "-c:v", "copy",
                        "-f", "segment", "-segment_format", "matroska",
                        "-segment_times", f"{edge:.4f}",
                        "-reset_timestamps", "0", str(work / "seg%d.mkv")])
            (work / "seg1.mkv").replace(tail)
        elif codec == "hevc" and drop_tool:
            # זריקה לפי זמן תצוגה — הדרך היחידה שעבדה ב-open GOP
            await _run([drop_tool, "-nostdin", "-y", "-i", str(video),
                        "-map", "0:v:0", "-an", "-sn", "-c:v", "copy",
                        "-bsf:v",
                        f"{annexb},noise=drop='lt(pts*tb\\,{edge:.4f})'",
                        "-f", "mpegts", str(tail)])
        else:
            # ב-H.264 הזריקה לפי זמן השאירה פריים שבור (נמדד: 960 פריימים
            # ושגיאת פענוח), ואילו מפצל הקטעים חתך בדיוק — 959, זהה למקור
            await _run(["ffmpeg", "-nostdin", "-y", "-i", str(video),
                        "-map", "0:v:0", "-an", "-sn", "-c:v", "copy",
                        "-bsf:v", annexb, "-f", "segment",
                        "-segment_times", f"{edge:.4f}",
                        "-reset_timestamps", "0", str(work / "seg%d.ts")])
            (work / "seg1.ts").replace(tail)
        listing = work / "parts.txt"
        listing.write_text(f"file '{head.name}'\nfile '{tail.name}'\n",
                           encoding="utf-8")
        await _run(["ffmpeg", "-nostdin", "-y", "-f", "concat", "-safe", "0",
                    "-i", str(listing), "-c", "copy", "-f", box,
                    str(video_part)])
        # בדיקה אחרי החיבור. נמדד אצל המשתמש (קרדיט אישי, קובץ מדרייב):
        # הפתיחה הופיעה פעמיים — עם הקרדיט, ואז שוב בלעדיו. כלומר השאר
        # לא נחתך בנקודת החיבור. לא שוחזר כאן (ffmpeg 6), ולכן: מודדים,
        # כותבים ללוג את כל הנתונים, ולא שולחים סרטון שבור
        whole = await duration_seconds(video)
        got = await duration_seconds(video_part)
        head_len = await duration_seconds(head)
        tail_len = await duration_seconds(tail)
        log.info("קרדיט: קודק %s, חיתוך %.3f (edge %.3f, start %.3f, fps %.3f), "
                 "פתיחה %.2fש + שאר %.2fש = %.2fש, מקור %.2fש",
                 codec, cut, edge, start, fps, head_len, tail_len, got, whole)
        if whole > 0 and got > whole + max(1.0, 0.5 * (cut - start)):
            raise CreditError(
                f"החיבור יצא ארוך מהמקור ({got:.1f}ש מול {whole:.1f}ש) — "
                "הפתיחה הוכפלה")
    else:
        # בלי קרדיט אין מה לחבר, ולכן אין קובץ ביניים בכלל: הווידאו נארז
        # ישר מהמקור. נמדד אצל המשתמש: סרטון מקישור (AV1/VP9 של יוטיוב)
        # הועתק ל-TS, ו-TS אינו שומר את הקודקים האלה כווידאו — הרצועה
        # "נעלמה" ("Stream map '0:v:0' matches no streams")
        await say("📼 מעתיק את הסרטון כמו שהוא…")
        video_part = video

    await say("🎵 מצמיד את השמע ואורז ל-MP4…")
    cmd = ["ffmpeg", "-nostdin", "-y", "-i", str(video_part)]
    if audio is not None:
        # שמע שאפשר לשים ב-MP4 כמו שהוא — מועתק, בלי פענוח. נמדד אצל
        # המשתמש: קובץ xHE-AAC ("Audio object type 42") שה-ffmpeg בשרת
        # אינו יודע לפענח, וההמרה נכשלה. העתקה אינה צריכה פענוח, כמו
        # שעבד לו בטרמוקס עם ‎-c copy. ממירים רק כשאין ברירה
        # גם הבדיקה עצמה יכולה להיכשל על פורמט כזה — ffprobe יצא שם בקוד
        # 1 בלי שום הסבר. כשאי אפשר לבדוק, מעתיקים: העתקה אינה צריכה
        # לקרוא את השמע, וזה מה שעבד בטרמוקס
        try:
            sound = await probe(audio)
            kind = next((x.get("codec_name", "") for x in sound.get("streams", [])
                         if x.get("codec_type") == "audio"), "")
        except Exception as exc:  # noqa: BLE001
            log.warning("בדיקת קובץ השמע נכשלה (%s) — מעתיקים כמו שהוא", exc)
            kind = "?"
        # ריק = הבדיקה לא מצאה רצועת שמע. זה בדיוק מה שקורה עם xHE-AAC:
        # הבדיקה החלופית של probe בודקת רק וידאו, וקובץ שמע יוצא ממנה בלי
        # רצועות — ואז הבוט המיר במקום להעתיק, וההמרה נכשלה. נמדד אצל המשתמש
        # מועתק רק מה שכל מכשיר מנגן מתוך MP4: AAC ו-MP3. EAC3/AC3 שהועתקו
        # יצאו אילמים ברוב המכשירים (נמדד בעבר), ו-Opus/FLAC ב-MP4 נתמכים
        # רק חלקית. ריק/"?" = לא ניתן לבדוק — מעתיקים, כי גם המרה תיכשל
        keeps = kind in ("aac", "mp3", "?", "")
        # שמע שה-ffmpeg בשרת אינו מזהה (xHE-AAC) — רוב המכשירים לא יזהו
        # אותו גם הם. אם מותקן ffmpeg חדש, ממירים אותו קודם ל-AAC רגיל,
        # שכל מכשיר מנגן
        if kind in ("?", "") and Path(config.FFMPEG_NEW).exists():
            plain = work / "audio.m4a"
            try:
                await say("🎵 ממיר את השמע לפורמט שכל מכשיר מכיר…")
                await _run([config.FFMPEG_NEW, "-nostdin", "-y", "-i",
                            str(audio), "-vn", "-c:a", "aac", "-b:a",
                            config.AUDIO_BITRATE, str(plain)])
                audio = plain
                kind = "aac"
                log.info("השמע הומר ל-AAC רגיל עם %s", config.FFMPEG_NEW)
            except Exception as exc:  # noqa: BLE001 — נשארים עם העתקה
                log.warning("המרת השמע ב-ffmpeg החדש נכשלה (%s) — מעתיקים", exc)
        cmd += ["-i", str(audio), "-map", "0:v:0", "-map", "1:a:0"]
        cmd += (["-c:a", "copy"] if keeps
                else ["-c:a", "aac", "-b:a", config.AUDIO_BITRATE])
        log.info("שמע להחלפה: %s — %s", kind or "?",
                 "מועתק כמו שהוא" if keeps else "מומר ל-AAC")
    else:
        cmd += ["-map", "0:v:0", "-an"]
    cmd += ["-c:v", "copy", "-sn", "-dn", "-map_metadata", "-1",
            "-map_chapters", "-1"]
    if codec == "hevc":
        cmd += ["-tag:v", "hvc1"]
    cmd += ["-movflags", "+faststart", str(dst)]
    await _run(cmd)
    shutil.rmtree(work, ignore_errors=True)
    log.info("החלפת שמע הסתיימה: %s (%.0fMB), קרדיט עד %.1f שניות",
             dst.name, dst.stat().st_size / 1024 ** 2, cut)
    return dst


async def shrink(src: Path, dst: Path, ceiling_mb: float,
                 on_progress=None) -> Path:
    """דוחס ב-x265 לגודל שנכנס בתקרה. השמע מועתק כמו שהוא.

    CRF אינו מבטיח גודל, ולכן כאן קצב סיביות מחושב: התקרה (עם שוליים)
    חלקי האורך, פחות השמע. נמדד אצל המשתמש: 10 דקות שידור יצאו 447MB,
    כלומר 100 דקות כ-4.4GB — מעל תקרת טלגרם גם בפרימיום
    """
    info = await probe(src)
    duration = float(info.get("format", {}).get("duration") or 0) \
        or await duration_seconds(src)
    audio_kbps = sum(int(s.get("bit_rate") or 192000)
                     for s in info.get("streams", [])
                     if s.get("codec_type") == "audio") / 1000 or 192
    budget_kbps = ceiling_mb * config.SHRINK_MARGIN * 8 * 1024 / max(1.0, duration)
    video_kbps = int(max(800, budget_kbps - audio_kbps))
    log.info("דחיסה ל-%.0fMB: %d דקות, וידאו %dkbps, שמע %.0fkbps",
             ceiling_mb, duration / 60, video_kbps, audio_kbps)
    cmd = ["ffmpeg", "-nostdin", "-y", "-i", str(src),
           "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx265",
           "-preset", config.SHRINK_PRESET, "-b:v", f"{video_kbps}k",
           "-maxrate", f"{int(video_kbps * 1.5)}k",
           "-bufsize", f"{video_kbps * 3}k", "-pix_fmt", "yuv420p",
           "-tag:v", "hvc1", "-x265-params", "log-level=error",
           # שמע ל-AAC ולא העתקה: EAC3 שהועתק ל-MP4 יצא אילם ברוב
           # המכשירים (ראו _audio_args)
           "-c:a", "aac", "-b:a", config.AUDIO_BITRATE,
           "-movflags", "+faststart", str(dst)]

    async def tick(fraction: float, speed: str) -> None:
        if on_progress:
            await on_progress(f"🗜️ דוחס ל-{ceiling_mb / 1024:.1f}GB · "
                              f"{fraction * 100:.0f}% · {speed}")

    await _run_progress(cmd, duration, tick,
                        timeout=max(3600.0, duration * 6))
    log.info("אחרי דחיסה: %.0fMB", dst.stat().st_size / 1024 ** 2)
    return dst
