"""[PC] המחשב של המשתמש צורב חלק מהקטעים, במקביל לשרת.

המחשב מתחבר אלינו (pc.sh) ולא להפך: מנהרת SSH עם מפתח שיודע רק להגיע לפורט
הזה. הוא מבקש קטע, קורא מהסרט רק את החלק שלו, ומזרים את התוצאה תוך כדי
הצריבה. הוא מקבל מאיתנו את ffmpeg ואת הגופנים, כי קטעים מגרסאות שונות של
x265 אינם מתחברים (נמדד: כותרת שונה בין 4.4 ל-6.1).

שום דבר כאן אינו תנאי לצריבה: קטע שהמחשב לא החזיר נצרב בשרת, וקטע שנשאר
לסוף נצרב בשני הצדדים, והראשון שמסיים קובע.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from . import config

log = logging.getLogger("zovexsub.pcfarm")

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "pc_worker.py"
FONTS = ROOT / "fonts"
BUNDLES = Path(tempfile.gettempdir()) / f"zovex-pc-{os.getuid()}"
ASK_WAIT = 20.0             # כמה זמן בקשת עבודה ממתינה לפני "אין כלום"
MAX_TEXT = 4 * 1024 * 1024
FAILS = 3                   # אחרי כל כך הרבה כישלונות הסרט הזה נשאר בשרת
NEARLY = 0.6                # קטע שעבר את זה אצל צד אחד לא מתחיל אצל השני
STUCK = 150.0               # אלא אם לא זז כל כך הרבה שניות
SILENT = 300.0              # חיבור ששתק כל כך הרבה נסגר
STREAM = ["-movflags", "+frag_keyframe+delay_moov+default_base_moof",
          "-f", "mp4", "pipe:1"]


class Offer:
    """קטע אחד שאפשר לצרוב במחשב."""

    def __init__(self, burn: "Burn", index: int, job: dict, files: dict,
                 draft: Path):
        self.burn, self.index, self.job, self.files = burn, index, job, files
        self.draft = draft
        self.id = secrets.token_hex(8)
        self.result: asyncio.Future = asyncio.get_running_loop().create_future()
        self.held = self.here = self.over = self.refused = False
        self.away = 0.0         # כמה התקדם במחשב
        self.local = 0.0        # וכמה בשרת
        self.moved = time.monotonic()
        self.missing = 0        # כמה דיווחים ברצף המחשב לא הזכיר אותו
        self.arrived = False    # הגיע, ונבדק עכשיו

    def take(self) -> None:
        """המחשב לוקח. שם חדש בכל פעם: חיבור ישן שעוד מזרים אותו קטע
        אחרי נתק לא ייכתב לתוך הניסיון החדש."""
        _offers.pop(self.id, None)
        self.id = secrets.token_hex(8)
        _offers[self.id] = self
        self.held, self.away, self.moved = True, 0.0, time.monotonic()
        self.missing, self.arrived = 0, False

    def back(self) -> None:
        """חוזר לתור בלי להיחשב כישלון: החיבור נקטע, לא הצריבה."""
        self.held, self.away = False, 0.0

    def far(self) -> bool:
        """המחשב עוד רחוק מהסוף, או שהוא נתקע."""
        return (self.away < NEARLY
                or time.monotonic() - self.moved > STUCK)

    def fresh(self) -> bool:
        return not (self.held or self.here or self.over)


class Burn:
    """צריבה אחת שהקטעים שלה מוצעים למחשב."""

    def __init__(self, video: Path):
        self.video = video
        self.id = secrets.token_hex(8)
        self.offers: list[Offer] = []
        self.checked = ""       # "" עוד לא, "asked" נשלח, "ok" / "bad"
        self.expected: dict = {}
        self.asked = ""         # מספר הבדיקה. תשובה לבדיקה ישנה לא נחשבת
        self.tries = 0
        self.fails = 0
        self.by_pc = 0

    def waiting(self) -> bool:
        return any(o.fresh() for o in self.offers)

    def holding(self) -> int:
        return sum(o.held and not o.over for o in self.offers)


_burns: dict[str, Burn] = {}
_offers: dict[str, Offer] = {}
_seen = 0.0
_lost_said = True
_server: asyncio.AbstractServer | None = None
_token = ""
_bundle: tuple[str, Path] | None = None


def connected() -> bool:
    return bool(_seen) and time.monotonic() - _seen < config.PC_LOST


def token() -> str:
    """הסיסמה של הפורט. הפורט פתוח לכל מי שרץ בשרת, והקובץ רק ל-root."""
    global _token
    if _token:
        return _token
    path = Path(config.PC_TOKEN_FILE)
    try:
        _token = path.read_text().strip()
    except OSError:
        _token = ""
    if len(_token) < 32:
        _token = secrets.token_hex(24)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(_token)
    os.chmod(path, 0o600)
    return _token


# --- מה שהצריבה קוראת לו ------------------------------------------------

def begin(video: Path) -> Burn | None:
    """צריבה חדשה. None כשהתכונה כבויה."""
    if _server is None:
        return None
    burn = Burn(video)
    _burns[burn.id] = burn
    return burn


def finish(burn: Burn | None) -> None:
    if burn is None:
        return
    _burns.pop(burn.id, None)
    for offer in burn.offers:
        _close(offer)
    if burn.by_pc:
        log.info("[PC] המחשב צרב %d מתוך %d קטעים", burn.by_pc,
                 len(burn.offers))


def _close(offer: Offer) -> None:
    offer.over = True
    offer.held = False
    _offers.pop(offer.id, None)
    if not offer.result.done():
        offer.result.cancel()


def relative(filters: str, srt: Path, credit: Path | None,
             escape) -> tuple[str, dict]:
    """(המסנן עם שמות יחסיים, הקבצים שהוא צריך), כדי שירוץ בכל מחשב."""
    files = {"piece.srt": srt}
    filters = filters.replace(f"'{escape(srt)}'", "'piece.srt'")
    filters = filters.replace(f"'{escape(FONTS)}'", "'fonts'")
    if credit:
        name = "credit" + credit.suffix
        files[name] = credit
        filters = filters.replace(f"'{escape(credit)}'", f"'{name}'")
    return filters, files


def offer(burn: Burn | None, index: int, *, begin: float, length: float,
          reach: float, threads: int, filters: str, files: dict,
          encoder: list[str], frames: int, fps: float, heavy: bool,
          draft: Path) -> Offer | None:
    if burn is None or "/" in filters:      # נתיב שלא הוחלף: לא יעבוד שם
        return None
    job = {"args": ["-max_error_rate", "1", "-ss", f"{begin:.3f}",
                    "-t", f"{reach:.3f}", "-threads", str(threads)],
           "out": ["-vf", filters, *encoder]
           + (["-frames:v", str(frames)] if frames > 0 else [])
           + ["-an", "-map_chapters", "-1", *STREAM],
           "length": length, "heavy": heavy}
    made = Offer(burn, index, job, files, draft)
    made.encoder, made.frames, made.fps = encoder, frames, fps
    burn.offers.append(made)
    _offers[made.id] = made
    return made


async def race(offer: Offer | None, slot, encode):
    """(המונים של ffmpeg, הקובץ או None כשנצרב כאן). מי שמסיים ראשון קובע."""
    if offer is None:
        async with slot():
            return await encode(), None

    async def here():
        while True:
            async with slot():
                if not offer.held:
                    offer.here = True
                    return await encode()
                # המחשב מחזיק בו. כל עוד יש קטעים שאיש לא התחיל, המקום
                # הזה שלהם. בסוף, ליבה פנויה עדיפה על המתנה
                if not offer.burn.waiting() and offer.far():
                    offer.here = True
                    return await encode()
            await asyncio.sleep(1)

    mine = asyncio.ensure_future(here())
    try:
        await asyncio.wait({mine, offer.result},
                           return_when=asyncio.FIRST_COMPLETED)
        if offer.result.done() and not offer.result.cancelled():
            offer.burn.by_pc += 1
            return offer.result.result()
        return await mine, None
    finally:
        _close(offer)
        if not mine.done():
            mine.cancel()
        await asyncio.gather(mine, return_exceptions=True)


# --- חלוקת העבודה -------------------------------------------------------

def _pick(heavy_ok: bool) -> Offer | Burn | None:
    for burn in list(_burns.values()):
        if burn.checked == "bad" or burn.fails >= FAILS or not burn.offers:
            continue
        able = [o for o in burn.offers if not o.over and not o.held
                and not o.refused and (heavy_ok or not o.job["heavy"])]
        if not able:
            continue
        if burn.checked != "ok":
            if burn.checked == "":
                return burn
            continue
        new = [o for o in able if not o.here]
        if new:
            return new[-1]      # השרת מתחיל מההתחלה, המחשב מהסוף
        late = [o for o in able if o.local < NEARLY]
        if late:
            return min(late, key=lambda o: o.local)
    return None


def _describe(offer: Offer) -> dict:
    video = offer.burn.video
    return {"id": offer.id, "kind": "piece", "name": f"קטע {offer.index + 1}",
            "video": f"/v/{offer.burn.id}/video{video.suffix}",
            "files": {n: p.read_text(encoding="utf-8")
                      for n, p in offer.files.items()}, **offer.job}


def _fonts_used(said: bytes) -> list[str]:
    """מה libass בחר לכל תו, בלי הנתיבים, כדי שאפשר יהיה להשוות בין מחשבים."""
    return [re.sub(r"/\S*/", "", row.split("fontselect: ", 1)[1]).strip()
            for row in said.decode("utf-8", "replace").splitlines()
            if "fontselect: " in row]


def _pictures(said: bytes) -> list[str]:
    return [r.split(b",")[-1].strip().decode("ascii", "replace")
            for r in said.splitlines() if r[:1] not in (b"#", b"")]


def _difference(mine: dict, theirs: dict) -> str:
    """"" כשהכול זהה, אחרת מה שונה, במילים."""
    if theirs.get("lines") != mine["lines"]:
        got = theirs.get("lines") or []
        rows = [str(i + 1) for i, one in enumerate(mine["lines"])
                if i >= len(got) or got[i] != one]
        here, there = mine["fonts"], theirs.get("fonts") or []
        text = f"הכתב שונה בשורות {','.join(rows)} מתוך {len(mine['lines'])}"
        only = [x for x in here if x not in there][:3]
        other = [str(x) for x in there if x not in here][:3]
        if only or other:
            return (f"{text}. בשרת: {' | '.join(only) or '-'}. "
                    f"במחשב: {' | '.join(other) or '-'}")[:600]
        return text + ", באותם גופנים"
    return "" if theirs.get("head") == mine["head"] else "המקודד שונה"


async def _make_probe(texts: list[str], filters: str, encoder: list[str],
                      files: dict) -> tuple[dict, dict] | None:
    """(העבודה שנשלחת למחשב, התוצאה של השרת). None כשהשרת עצמו נכשל.

    שורות על רקע שחור, פעם כתמונה ופעם דרך המקודד. התמונה חייבת לצאת זהה:
    גופן אחר היה מחליף את הכתב באמצע הסרט. וגם כותרות המקודד: קטע עם כותרת
    אחרת מתחבר בלי שגיאה ומתנגן שבור, כי הסרט נושא רק את הכותרת הראשונה
    """
    count = len(texts)
    files = {**files, "piece.srt": "\n\n".join(
        f"{i + 1}\n00:00:{i:02d},000 --> 00:00:{i + 1:02d},000\n{text}"
        for i, text in enumerate(texts)) + "\n"}
    source = ["-f", "lavfi", "-i", f"color=black:s=1280x720:r=1:d={count}",
              "-vf", filters]
    codec = encoder[encoder.index("-c:v") + 1]
    kinds, form = (("32-34", "hevc") if codec == "libx265" else ("7-8", "h264"))
    runs = [[*source, "-frames:v", str(count), "-f", "framemd5", "pipe:1"],
            [*source, *encoder, "-frames:v", "8", "-bsf:v",
             f"filter_units=pass_types={kinds}", "-f", form, "pipe:1"]]
    box = Path(tempfile.mkdtemp(prefix="pc-probe-"))
    said = []
    try:
        for name, text in files.items():
            (box / name).write_text(text, encoding="utf-8")
        (box / "fonts").symlink_to(FONTS)
        for args in runs:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-v", "verbose", *args, cwd=box,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            said.append(await asyncio.wait_for(proc.communicate(), 120))
    except (OSError, asyncio.TimeoutError) as exc:
        log.warning("[PC] בדיקת הכתב לא רצה בשרת: %s", exc)
        return None
    finally:
        shutil.rmtree(box, ignore_errors=True)
    if len(said) < 2 or not all(out for out, _ in said):
        log.warning("[PC] אין למה להשוות את המחשב")
        return None
    mine = {"lines": _pictures(said[0][0]), "fonts": _fonts_used(said[0][1]),
            "head": hashlib.sha256(said[1][0]).hexdigest()}
    return {"id": secrets.token_hex(8), "kind": "probe", "name": "בדיקת כתב",
            "runs": runs, "files": files}, mine


async def _probe_job(burn: Burn) -> dict | None:
    """בדיקה לפני כל סרט, על שמונה שורות מתוכו ובסגנון שלו."""
    from . import srt as srt_tools
    cues = []
    for one in burn.offers:
        try:
            cues += srt_tools.parse(one.files["piece.srt"].read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            continue
    if not cues:
        burn.checked = "ok"
        return None
    rich = max(burn.offers, key=lambda o: len(o.files))
    out = rich.job["out"]
    try:
        files = {n: p.read_text(encoding="utf-8")
                 for n, p in rich.files.items() if n != "piece.srt"}
    except OSError:             # הצריבה הסתיימה בינתיים
        burn.checked = "bad"
        return None
    made = await _make_probe([cues[len(cues) * i // 8].text for i in range(8)],
                             out[out.index("-vf") + 1], rich.encoder, files)
    if made is None:
        burn.checked = "bad"
        return None
    job, burn.expected = made
    burn.asked = job["id"]
    return job


SAMPLE = ["שלום, מה שלומך היום?", "אני לא יודע... אולי מחר!", "- בוא הנה. - לא",
          "השעה 20:15, קומה 3", '"תגיד לי את האמת", הוא אמר', "Hello, OK?",
          "♪ ♪ …", "עשינו את זה – סוף סוף"]
_greeting: dict[str, dict] = {}


async def _greet() -> dict | None:
    """בדיקה מיד כשהמחשב מתחבר, כדי לדעת אם הוא יעזור בלי לחכות לסרט."""
    from . import media
    box = Path(tempfile.mkdtemp(prefix="pc-greet-"))
    try:
        srt = box / "piece.srt"
        credit = media.credit_file(box)
        filters, files = relative(media._video_filters(srt, credit), srt,
                                  credit, media._escape)
        made = await _make_probe(
            SAMPLE, filters,
            ["-c:v", "libx265", "-preset", "medium", "-crf", "20", "-pix_fmt",
             "yuv420p", "-x265-params", "pools=2:frame-threads=2"],
            {n: p.read_text(encoding="utf-8") for n, p in files.items()
             if n != "piece.srt"})
    finally:
        shutil.rmtree(box, ignore_errors=True)
    if made is None:
        return None
    _greeting.clear()
    _greeting[made[0]["id"]] = made[1]
    return made[0]


async def _next_job(heavy_ok: bool, bundle: str = "") -> dict | None:
    until = time.monotonic() + ASK_WAIT
    while time.monotonic() < until:
        got = _pick(heavy_ok)
        if isinstance(got, Burn):
            # ffmpeg או גופן שהתעדכנו בשרת מאז שהמחשב הוריד אותם
            got.checked = "asked"
            name, _ = await asyncio.to_thread(_bundle_plan)
            if name != bundle:
                got.checked = ""
                return {"id": "", "kind": "stale"}
            job = await _probe_job(got)
            if job:
                return job
            continue
        if got is not None:
            got.take()
            try:
                return _describe(got)
            except OSError:
                got.refused, got.held = True, False
                continue
        await asyncio.sleep(0.5)
    return None


async def _finished(offer: Offer, raw: Path, said: dict) -> None:
    """הקטע הגיע. בודקים אותו לפני שהוא נכנס לסרט."""
    counts = {k: int((said.get("counts") or {}).get(k) or 0)
              for k in ("frame", "dup_frames", "drop_frames")}
    if not said.get("ok") or raw.stat().st_size != said.get("size"):
        raise ValueError(str(said.get("why") or "הקובץ הגיע חלקי")[:200])
    codec = offer.job["out"][offer.job["out"].index("-c:v") + 1]
    tag = ["-tag:v", "hvc1"] if codec == "libx265" else []
    whole = offer.draft.with_name(f"pc-{offer.draft.name}")
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(raw), "-map",
        "0:v:0", "-c", "copy", *tag, "-map_chapters", "-1",
        "-video_track_timescale", "90000", "-f", "mp4", str(whole),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode:
        raise ValueError(err.decode("utf-8", "replace")[-200:])
    ask = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=nb_frames", "-of", "default=nw=1:nk=1", str(whole),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await ask.communicate()
    have = int(out.strip() or 0) if out.strip().isdigit() else 0
    # תמונות שחסרות או שוכפלו: אולי הסרט פגום ואולי רק הקריאה דרך הרשת
    # נקטעה. השרת קורא מהדיסק ולכן הוא זה שמחליט
    odd = counts["dup_frames"] + max(0, offer.frames - have)
    if not have or have != counts["frame"] or odd > offer.fps / 2:
        whole.unlink(missing_ok=True)
        raise ValueError(f"הגיעו {have} תמונות במקום "
                         f"{offer.frames or counts['frame']}, מתוכן "
                         f"{counts['dup_frames']} משוכפלות")
    if offer.over or offer.result.done():
        whole.unlink(missing_ok=True)
        return
    offer.result.set_result((counts, whole))


def _give_up(offer: Offer, why: str) -> None:
    offer.held, offer.refused, offer.away = False, True, 0.0
    offer.burn.fails += 1
    log.warning("[PC] קטע %d חוזר לשרת: %s", offer.index + 1, why)
    if offer.burn.fails == FAILS:
        log.warning("[PC] %d קטעים נכשלו במחשב, שאר הסרט נצרב בשרת", FAILS)


async def _watch() -> None:
    """מחשב שנעלם מחזיר את הקטעים שלו לשרת."""
    global _lost_said
    while True:
        await asyncio.sleep(min(5.0, config.PC_LOST / 3))
        if connected():
            _lost_said = False
            continue
        for offer in list(_offers.values()):
            offer.back()
        for burn in _burns.values():
            if burn.checked == "asked":
                burn.checked = ""       # המחשב נעלם באמצע הבדיקה
        if not _lost_said:
            _lost_said = True
            log.info("[PC] המחשב התנתק, הקטעים שלו חוזרים לשרת")


# --- החבילה: ffmpeg והגופנים של השרת -------------------------------------

def _run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True,
                          timeout=60).stdout


def _bundle_plan() -> tuple[str, dict[str, Path]]:
    """(מזהה, מה נכנס לחבילה). המזהה משתנה כש-ffmpeg או הגופנים משתנים."""
    main = Path(shutil.which("ffmpeg") or "/usr/bin/ffmpeg").resolve()
    inside: dict[str, Path] = {"ff/ffmpeg": main}
    for row in _run("ldd", str(main)).splitlines():
        found = re.search(r"(?:(\S+) => )?(/\S+) \(0x", row)
        if found:
            name = Path(found.group(1) or found.group(2))
            # הטוען עצמו: הנתיב שהתוכנה מבקשת, לא זה ש-ldd השתמש בו
            real = name if name.is_absolute() else Path(found.group(2))
            inside["ff/lib/" + name.name] = real.resolve()
    fonts = sorted({r.strip() for r in _run(
        "fc-list", "--format", "%{file}\n").splitlines() if r.strip()})
    paths = [Path(f) for f in fonts if Path(f).is_file()]
    # כל הגופנים ולא רק העבריים: תו שחסר בגופן הראשי נלקח מהבא בתור, וגופן
    # שלא נשלח היה משנה את הבחירה
    if sum(p.stat().st_size for p in paths) > 800 * 1024 * 1024:
        hebrew = set(_run("fc-list", ":lang=he", "--format",
                          "%{file}\n").split("\n"))
        paths = [p for p in paths if str(p) in hebrew
                 or "DejaVu" in p.name or "Liberation" in p.name]
    for path in paths:
        inside["fonts-system" + str(path)] = path
    for path in FONTS.iterdir():
        inside["fonts-bot/" + path.name] = path
    etc = Path(os.environ.get("FONTCONFIG_PATH") or "/etc/fonts")
    if etc.is_dir():
        for path in etc.rglob("*.conf"):
            inside["etc/" + str(path.relative_to(etc))] = path.resolve()
    # וההגדרות האישיות של מי שמריץ את הבוט, אם יש
    home = os.environ.get("XDG_CONFIG_HOME") or (
        os.environ["HOME"] + "/.config" if os.environ.get("HOME") else "")
    mine = Path(home) / "fontconfig"
    if home and mine.is_dir():
        for path in mine.rglob("*.conf"):
            inside["home/.config/fontconfig/"
                   + str(path.relative_to(mine))] = path.resolve()
    stamp = hashlib.sha256(b"3")
    for name, path in sorted(inside.items()):
        try:
            info = path.stat()
        except OSError:
            continue
        stamp.update(f"{name}:{info.st_size}:{int(info.st_mtime)}\n".encode())
    return stamp.hexdigest()[:16], inside


def _make_bundle() -> tuple[str, Path]:
    """ה-tar נבנה פעם אחת, ונבנה מחדש רק כשמשהו בו השתנה."""
    global _bundle
    name, inside = _bundle_plan()
    if _bundle and _bundle[0] == name and _bundle[1].is_file():
        return _bundle
    place = BUNDLES
    place.mkdir(mode=0o700, exist_ok=True)
    if place.is_symlink() or place.stat().st_uid != os.getuid():
        raise OSError("תיקיית החבילה אינה שלנו")
    target = place / f"{name}.tgz"
    if not target.is_file():
        for old in place.glob("*.tgz"):
            old.unlink(missing_ok=True)
        half = place / f"{name}.{os.getpid()}.part"
        with tarfile.open(half, "w:gz", compresslevel=1) as tar:
            for inner, path in sorted(inside.items()):
                if not path.is_file():
                    continue
                data = path.read_bytes()
                info = tarfile.TarInfo(inner)
                info.size = len(data)
                info.mode = 0o755 if inner.startswith("ff/") else 0o644
                tar.addfile(info, io.BytesIO(data))
        half.replace(target)
        log.info("[PC] חבילת ffmpeg והגופנים מוכנה: %.0fMB",
                 target.stat().st_size / 1024 ** 2)
    _bundle = (name, target)
    return _bundle


# --- הפורט --------------------------------------------------------------

async def _body(reader, headers: dict, sink) -> int:
    """קורא גוף רגיל או chunked אל תוך sink. מחזיר כמה בתים הגיעו."""
    total = 0
    if "chunked" in headers.get("transfer-encoding", ""):
        while True:
            row = await asyncio.wait_for(reader.readline(), SILENT)
            size = int(row.split(b";")[0].strip(), 16)
            left = size
            while left:
                part = await asyncio.wait_for(
                    reader.read(min(left, 1 << 18)), SILENT)
                if not part:
                    raise ConnectionError("נקטע")
                sink(part)
                left -= len(part)
            await reader.readexactly(2)
            if not size:
                return total
            total += size
    left = int(headers.get("content-length") or 0)
    while left:
        part = await asyncio.wait_for(
            reader.read(min(left, 1 << 18)), SILENT)
        if not part:
            raise ConnectionError("נקטע")
        sink(part)
        total += len(part)
        left -= len(part)
    return total


async def _text(reader, headers: dict) -> dict:
    kept = bytearray()

    def add(part: bytes) -> None:
        if len(kept) + len(part) > MAX_TEXT:
            raise ValueError("גדול מדי")
        kept.extend(part)
    await _body(reader, headers, add)
    said = json.loads(kept.decode("utf-8") or "{}")
    return said if isinstance(said, dict) else {}


async def _send(writer, code: int, body: bytes = b"") -> None:
    word = {200: "OK", 204: "No Content", 403: "Forbidden",
            404: "Not Found"}.get(code, "Error")
    writer.write(f"HTTP/1.1 {code} {word}\r\nContent-Length: {len(body)}\r\n"
                 "Connection: close\r\n\r\n".encode() + body)
    await writer.drain()


async def _send_file(writer, path: Path, wanted: str, head_only: bool) -> None:
    size = path.stat().st_size
    found = re.match(r"bytes=(\d+)-(\d*)$", wanted or "")
    first = int(found.group(1)) if found else 0
    last = min(int(found.group(2)), size - 1) if found and found.group(2) \
        else size - 1
    if first >= size:
        writer.write(f"HTTP/1.1 416 Range\r\nContent-Range: bytes */{size}\r\n"
                     "Content-Length: 0\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        return
    head = (f"HTTP/1.1 {'206 Partial Content' if found else '200 OK'}\r\n"
            "Accept-Ranges: bytes\r\nContent-Type: application/octet-stream\r\n"
            f"Content-Length: {last - first + 1}\r\n")
    if found:
        head += f"Content-Range: bytes {first}-{last}/{size}\r\n"
    writer.write((head + "Connection: close\r\n\r\n").encode())
    await writer.drain()
    if head_only:
        return
    with path.open("rb") as source:
        source.seek(first)
        left = last - first + 1
        while left > 0:
            part = await asyncio.to_thread(source.read, min(left, 1 << 18))
            if not part:
                return
            writer.write(part)
            await asyncio.wait_for(writer.drain(), SILENT)
            left -= len(part)


async def _take_piece(reader, headers: dict, writer, offer: Offer) -> None:
    """כותב את הקטע לדיסק. המונים והגודל באים אחריו, ב-/done."""
    name = offer.id
    raw = offer.draft.with_name(f"pc-{name}.part")
    try:
        with raw.open("wb") as out:
            await _body(reader, headers, out.write)
        await _send(writer, 200)
    except (OSError, EOFError, ValueError, asyncio.TimeoutError):
        raw.unlink(missing_ok=True)
        if offer.id == name:
            offer.back()
        raise


async def _handle(reader, writer) -> None:
    global _seen
    try:
        first = (await asyncio.wait_for(reader.readline(), 20)).decode("latin-1")
        method, _, rest = first.strip().partition(" ")
        path = rest.rpartition(" ")[0]
        headers: dict[str, str] = {}
        while len(headers) < 60:
            row = (await asyncio.wait_for(reader.readline(), 20)).decode("latin-1")
            if not row.strip():
                break
            name, _, value = row.partition(":")
            headers[name.strip().lower()] = value.strip()
        if not hmac.compare_digest(headers.get("x-token", "").encode(),
                                   token().encode()):
            await _send(writer, 403)
            return
        _seen = time.monotonic()
        parts = path.strip("/").split("/")
        kind = parts[0]
        if method in ("GET", "HEAD") and kind == "v" and len(parts) == 3:
            burn = _burns.get(parts[1])
            if burn is None:
                await _send(writer, 404)
                return
            await _send_file(writer, burn.video, headers.get("range", ""),
                             method == "HEAD")
        elif method == "GET" and kind == "hello":
            try:
                name, _ = await asyncio.to_thread(_make_bundle)
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("[PC] החבילה למחשב לא נבנתה: %s", exc)
                await _send(writer, 500)
                return
            # השפה משתתפת בבחירת גופן לתו חסר
            speech = {k: os.environ[k] for k in
                      ("LANG", "LC_ALL", "LC_CTYPE", "LANGUAGE", "FC_LANG")
                      if k in os.environ}
            await _send(writer, 200, json.dumps(
                {"bundle": name, "env": speech}).encode())
        elif method == "GET" and kind == "bundle":
            _, target = await asyncio.to_thread(_make_bundle)
            await _send_file(writer, target, "", False)
        elif method == "GET" and kind == "worker":
            await _send_file(writer, WORKER, "", False)
        elif method == "POST" and kind == "take":
            said = await _text(reader, headers)
            job = await _greet() if said.get("new") else None
            job = job or await _next_job(bool(said.get("heavy")),
                                         str(said.get("bundle") or ""))
            if job is None:
                await _send(writer, 204)
                return
            try:
                await _send(writer, 200, json.dumps(job).encode())
            except (ConnectionError, OSError):
                offer = _offers.get(job["id"])
                if offer:
                    offer.held = False
                for burn in _burns.values():
                    if burn.asked == job["id"] and burn.checked == "asked":
                        burn.checked = ""
        elif method == "POST" and kind == "beat":
            said = await _text(reader, headers)
            drop, jobs = [], said.get("jobs") or {}
            for name, offer in list(_offers.items()):
                if offer.held and not offer.arrived:
                    offer.missing = 0 if name in jobs else offer.missing + 1
                    if offer.missing > 2:   # המחשב כבר לא עובד עליו
                        offer.back()
            for name, share in jobs.items():
                offer = _offers.get(name)
                if offer is not None and offer.held:
                    share = min(1.0, max(0.0, float(share or 0)))
                    if share > offer.away:
                        offer.away, offer.moved = share, time.monotonic()
                else:
                    drop.append(name)
            await _send(writer, 200, json.dumps({"drop": drop}).encode())
        elif method == "POST" and kind == "give" and len(parts) == 2:
            offer = _offers.get(parts[1])
            if offer is None or not offer.held:
                await _send(writer, 404)
                return
            await _take_piece(reader, headers, writer, offer)
        elif method == "POST" and kind == "done" and len(parts) == 2:
            said = await _text(reader, headers)
            expected = _greeting.get(parts[1]) or next(
                (b.expected for b in _burns.values() if b.asked == parts[1]), {})
            why = (_difference(expected, said)
                   if expected and said.get("lines") else "")
            await _send(writer, 200, json.dumps({"why": why}).encode())
            await _done(parts[1], said)
        else:
            await _send(writer, 404)
    except (ConnectionError, OSError, ValueError, asyncio.TimeoutError,
            asyncio.IncompleteReadError) as exc:
        log.debug("[PC] חיבור נקטע: %s", exc)
    except Exception:  # noqa: BLE001 — בקשה אחת לא מפילה את הפורט
        log.exception("[PC] תקלה בבקשה")
    finally:
        writer.close()


async def _done(name: str, said: dict) -> None:
    if name in _greeting:
        why = (_difference(_greeting.pop(name), said) if said.get("lines")
               else str(said.get("why") or "הבדיקה לא רצה")[:200])
        if why:
            log.warning("[PC] המחשב התחבר, אבל התוצאה שלו שונה: %s", why)
        else:
            log.info("[PC] המחשב התחבר, והכתב יוצא זהה")
        return
    burn = next((b for b in _burns.values() if name and b.asked == name), None)
    if burn is not None:
        if burn.checked != "asked":
            return
        got = said.get("lines")
        why = _difference(burn.expected, said) if got else ""
        burn.tries += 1
        if got and not why:
            burn.checked = "ok"
            log.info("[PC] המחשב מצטרף לצריבה: הכתב והמקודד יוצאים זהים")
        elif not got and burn.tries < 2:
            burn.checked = ""       # הבדיקה עצמה נפלה, עוד ניסיון אחד
        else:
            burn.checked = "bad"
            log.warning("[PC] המחשב מוציא תוצאה אחרת, הסרט נצרב רק בשרת (%s)",
                        why or str(said.get("why") or "")[:200])
        return
    offer = _offers.get(name)
    if offer is None or not offer.held:
        return
    raw = offer.draft.with_name(f"pc-{offer.id}.part")
    offer.arrived = True
    try:
        await _finished(offer, raw, said)
    except (ValueError, OSError) as exc:
        _give_up(offer, str(exc))
    finally:
        raw.unlink(missing_ok=True)


async def start() -> None:
    """פותח את הפורט, רק ל-127.0.0.1. כישלון אינו מפריע לבוט."""
    global _server, _watcher
    if not config.PC_PORT or _server is not None:
        return
    try:
        token()
        _server = await asyncio.start_server(_handle, "127.0.0.1",
                                             config.PC_PORT, limit=1 << 18)
    except OSError as exc:
        log.warning("[PC] הפורט %d לא נפתח (%s), צורבים רק בשרת",
                    config.PC_PORT, exc)
        return
    _watcher = asyncio.create_task(_watch())
    log.info("[PC] ממתין למחשב על פורט %d", config.PC_PORT)


_watcher: asyncio.Task | None = None


async def stop() -> None:
    global _server, _watcher, _seen
    if _watcher:
        _watcher.cancel()
    if _server:
        _server.close()
    _server = _watcher = None
    _seen = 0.0
    _burns.clear()
    _offers.clear()
    _greeting.clear()
