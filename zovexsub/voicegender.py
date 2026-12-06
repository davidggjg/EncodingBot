"""מגדר מהקול לכל שורה — מודל ECAPA קטן, בלי מפתחות ובלי PyTorch.

למה זה כאן, ליד voice.py שמודד תדר יסוד:

1. **הדיוק.** מדידת תדר יסוד שותקת בתחום שבין 138 ל-163 הרץ, ובסרט
   עם מוזיקה היא שותקת כמעט תמיד. המודל הזה (ECAPA-TDNN של Jaesung
   Huh, רישיון MIT) למד את כל צבע הקול ולא רק את הגובה. נמדד: 98%
   בקטע של שנייה וחצי בעברית באיכות טלפון, 99.4% בשלוש שניות.

2. **כל שורה בנפרד.** עד כה המגדר נקבע לדובר — ולכן היה תלוי בכך
   שזיהוי הדוברים של ג'ימיני הצליח. בסרט עם הרבה דמויות הוא מבלבל
   ביניהן, ואז "דובר B" הוא פעם גבר ופעם אישה. כאן לכל שורה יש מגדר
   משלה, שנמדד מהשניות שבהן היא נאמרה, בלי שום תלות בתוויות.

3. **הנמען.** "you" באנגלית לא אומר אם פונים לגבר או לאישה, וזה המקום
   שבו המשתמש מתקן הכי הרבה. כשאישה שואלת וגבר עונה מיד, השאלה הייתה
   כנראה אליו. זה רמז ולא עובדה, והוא מסומן כך למתרגם.

כשהמודל לא בטוח (מוזיקה, צעקה, שתי דמויות מדברות יחד) השורה פשוט לא
מקבלת תווית, והמגדר נקבע כמו קודם מההקשר. שקט עדיף על ניחוש.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import subprocess
import time
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

RATE = 16_000
MALE, FEMALE = "גבר", "אישה"
VOICE_KEY = "קול"
ADDRESSEE_KEY = "נמען משוער"

_session = None
_session_failed = False


def available() -> bool:
    if not config.VOICE_GENDER:
        return False
    path = Path(config.VOICE_GENDER_MODEL)
    if not path.is_file():
        return False
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


def _load():
    global _session, _session_failed
    if _session is not None or _session_failed:
        return _session
    try:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, config.VOICE_GENDER_THREADS)
        options.inter_op_num_threads = 1
        _session = ort.InferenceSession(str(config.VOICE_GENDER_MODEL), options,
                                        providers=["CPUExecutionProvider"])
    except Exception as exc:  # noqa: BLE001
        log.warning("מודל המגדר מהקול לא נטען (%s) — ממשיכים בלעדיו", exc)
        _session_failed = True
    return _session


def female_probability(samples) -> float:
    """הסיכוי שהקול נשי, 0 עד 1. samples: float32 מונו 16kHz."""
    import numpy as np

    session = _load()
    if session is None:
        raise RuntimeError("המודל לא נטען")
    name = session.get_inputs()[0].name
    logits = session.run(None, {name: samples[np.newaxis, :].astype("float32")})[0][0]
    top = float(max(logits))
    male, female = (math.exp(float(v) - top) for v in logits[:2])
    return female / (male + female)


def verdict(prob: float | None) -> str:
    """גבר / אישה כשהמודל בטוח, אחרת ריק."""
    if prob is None:
        return ""
    if prob >= config.VOICE_GENDER_SURE:
        return FEMALE
    if prob <= 1 - config.VOICE_GENDER_SURE:
        return MALE
    return ""


def window(start: float, end: float) -> tuple[float, float] | None:
    """איזה חלק מהשורה להקשיב לו. קצר מדי — לא מקשיבים בכלל.

    מורידים מעט מהקצוות, שם לפעמים נשמע הסוף של הדובר הקודם, ושורה
    ארוכה נחתכת לאמצע שלה: שש שניות מספיקות, ויותר רק מאט"""
    span = end - start
    if span < config.VOICE_GENDER_MIN_SECONDS:
        return None
    trim = min(0.12, span * 0.08)
    start, end = start + trim, end - trim
    longest = config.VOICE_GENDER_MAX_SECONDS
    if end - start > longest:
        middle = (start + end) / 2
        start, end = middle - longest / 2, middle + longest / 2
    return start, end


async def _decode(audio: Path, target: Path) -> bool:
    """האודיו כולו ל-PCM גולמי בדיסק, פעם אחת. נקרא אחר כך דרך memmap
    ולכן לא יושב בזיכרון: סרט של שעתיים וחצי הוא 290MB בדיסק."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(audio),
        "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-acodec", "pcm_s16le",
        str(target), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        log.warning("פענוח האודיו למגדר נכשל: %s",
                    (err or b"").decode(errors="replace")[-200:])
        return False
    return target.is_file() and target.stat().st_size > 0


def _measure_all(raw: Path, spans: list[tuple[float, float] | None]
                 ) -> list[float | None]:
    import numpy as np

    pcm = np.memmap(raw, dtype="<i2", mode="r")
    out: list[float | None] = []
    for span in spans:
        if span is None:
            out.append(None)
            continue
        lo = max(0, int(span[0] * RATE))
        hi = min(len(pcm), int(span[1] * RATE))
        if hi - lo < int(config.VOICE_GENDER_MIN_SECONDS * RATE * 0.8):
            out.append(None)
            continue
        piece = np.asarray(pcm[lo:hi], dtype="float32") / 32768.0
        # שקט מוחלט בלבד. לחישה נשארת: המודל מנרמל את העוצמה בעצמו, ונמדד
        # שקול נשי בעוצמת שיא של 0.006 זוהה נכון ב-99%
        if float(np.sqrt(np.mean(piece * piece))) < 0.0002:
            out.append(None)
            continue
        out.append(female_probability(piece))
    del pcm
    return out


async def measure_lines(audio: Path, segments: list, work: Path
                        ) -> list[float | None]:
    """לכל שורה: הסיכוי שהקול נשי, או None כשאין מה למדוד."""
    if not segments or not available() or _load() is None:
        return [None] * len(segments)
    started = time.monotonic()
    raw = work / "voice16k.raw"
    try:
        if not await _decode(audio, raw):
            return [None] * len(segments)
        spans = [window(s.start, s.end) for s in segments]
        probs = await asyncio.to_thread(_measure_all, raw, spans)
    finally:
        try:
            os.remove(raw)
        except OSError:
            pass
    sure = sum(1 for p in probs if verdict(p))
    log.info("מגדר מהקול: %d מתוך %d שורות הוכרעו (%.0f שניות)",
             sure, len(segments), time.monotonic() - started)
    return probs


def per_speaker(segments: list, probs: list[float | None]) -> dict[str, str]:
    """מגדר לכל תווית דובר, מהצבעה של השורות שלו.

    תווית שהשורות שלה חלוקות — כנראה ג'ימיני איחד שתי דמויות לדובר אחד —
    לא מקבלת מגדר. אז כל שורה שלה נשענת על התווית האישית שלה"""
    votes: dict[str, list[str]] = {}
    for segment, prob in zip(segments, probs):
        who = getattr(segment, "speaker", "")
        said = verdict(prob)
        if who and said:
            votes.setdefault(who, []).append(said)
    out: dict[str, str] = {}
    for who, said in votes.items():
        if len(said) < config.VOICE_GENDER_MIN_LINES:
            continue
        top = max((MALE, FEMALE), key=said.count)
        share = said.count(top) / len(said)
        if share >= config.VOICE_GENDER_AGREE:
            out[who] = "זכר" if top == MALE else "נקבה"
        else:
            log.info("דובר %s: הקול חלוק (%d%% %s מתוך %d שורות) — "
                     "כנראה כמה דמויות תחת תווית אחת", who,
                     round(share * 100), top, len(said))
    return out


def _neighbour(segments: list, probs: list[float | None], index: int,
               step: int) -> str:
    """המגדר של השורה הסמוכה, אם היא באמת המשך של אותה שיחה."""
    other = index + step
    if not 0 <= other < len(segments):
        return ""
    here, there = segments[index], segments[other]
    gap = (here.start - there.end) if step < 0 else (there.start - here.end)
    if gap > config.VOICE_GENDER_TURN_GAP:
        return ""
    return verdict(probs[other])


def addressee_hints(segments: list, probs: list[float | None]) -> dict[int, str]:
    """שורה ← המגדר המשוער של מי שפונים אליו.

    החוק: בשיחה, מי שדיבר רגע לפני ומי שעונה רגע אחרי הם בדרך כלל
    הנמען. נותנים רמז רק כשהשכן מהמגדר השני (אם הוא מאותו מגדר, אין
    דרך לדעת אם זה עוד אדם או אותו דובר שממשיך), וכששני השכנים לא
    סותרים זה את זה."""
    out: dict[int, str] = {}
    for index in range(len(segments)):
        mine = verdict(probs[index])
        if not mine:
            continue
        found = {_neighbour(segments, probs, index, -1),
                 _neighbour(segments, probs, index, +1)} - {"", mine}
        if len(found) == 1:
            out[index] = found.pop()
    return out


def tag(segments: list, probs: list[float | None]) -> tuple[int, int]:
    """מצמיד לכל שורה את התוויות (↳ קול, ↳ נמען משוער). מחזיר כמה."""
    voiced = hinted = 0
    hints = addressee_hints(segments, probs) if config.VOICE_ADDRESSEE else {}
    for index, (segment, prob) in enumerate(zip(segments, probs)):
        refs = getattr(segment, "refs", None)
        if refs is None:
            continue
        said = verdict(prob)
        if said:
            refs[VOICE_KEY] = said
            voiced += 1
        if index in hints:
            refs[ADDRESSEE_KEY] = hints[index]
            hinted += 1
    return voiced, hinted


async def label(audio: Path, segments: list, work: Path) -> dict[str, str]:
    """הכול יחד: מודד, מתייג שורות, ומחזיר מגדר לכל תווית דובר.

    כשל כאן לעולם אינו מפיל עבודה — בלי המודל המגדר חוזר להקשר"""
    if not available():
        return {}
    try:
        probs = await measure_lines(audio, segments, work)
        voiced, hinted = tag(segments, probs)
        speakers = per_speaker(segments, probs)
        log.info("מגדר מהקול: %d שורות תויגו, %d רמזי נמען, %d דוברים "
                 "הוכרעו", voiced, hinted, len(speakers))
        return speakers
    except Exception as exc:  # noqa: BLE001
        log.warning("מגדר מהקול נכשל (%s) — ממשיכים לפי ההקשר", exc)
        return {}


# תוויות SDH שאינן דמות: "man 2", "woman", "narrator". למגדר שלהן אין
# צורך בקול — הן כבר אומרות אותו — ואין להן שם שפונים אליו
_GENERIC = {"man", "woman", "boy", "girl", "guy", "lady", "narrator", "voice",
            "announcer", "reporter", "newscaster", "officer", "guard", "all",
            "both", "crowd", "people", "kid", "child", "operator", "pilot"}


def cast_genders(segments: list) -> dict[str, str]:
    """שם דמות (מתווית SDH) ← זכר/נקבה, לפי הקול שנמדד בשורות שלה.

    ההבדל מ-per_speaker: כאן המפתח הוא **שם** שמופיע בדיאלוג. כשרייבן
    אומרת "לונה, ..." או כשהשיחה כולה היא בין רייבן ללונה, המתרגם צריך
    לדעת שלונה אישה — ובלי זה פנו אליה בזכר לאורך כל הסרט Omega.
    שני מקורות בלתי תלויים מסכימים: תווית ה-SDH אומרת מי מדבר, והקול
    אומר את המגדר. מספיקה שורה אחת בטוחה, כל עוד אין אף שורה סותרת"""
    votes: dict[str, list[str]] = {}
    for segment in segments:
        refs = getattr(segment, "refs", None) or {}
        who, said = refs.get("who", ""), refs.get(VOICE_KEY, "")
        # שורה עם שני דוברים ("Raven / Chloe") — אי אפשר לדעת של מי הקול
        if not who or not said or "/" in who:
            continue
        if who.split()[0].lower() in _GENERIC:
            continue
        votes.setdefault(who, []).append(said)
    out: dict[str, str] = {}
    for who, said in votes.items():
        top = max((MALE, FEMALE), key=said.count)
        share = said.count(top) / len(said)
        if share == 1.0 or (len(said) >= 3 and share >= config.VOICE_GENDER_AGREE):
            out[who] = "זכר" if top == MALE else "נקבה"
    return out


def cast_note(cast: dict[str, str]) -> str:
    if not cast:
        return ""
    rows = ", ".join(f"{who} — {gender}" for who, gender in sorted(cast.items()))
    return ("\n\nמגדר הדמויות (שם מכתוביות לכבדי שמיעה + הקול שנמדד בשורות "
            f"שלהן — נתון, לא ניחוש): {rows}. כשפונים לדמות כזאת, בשמה או "
            "בשיחה שבה היא הנמענת, הפנייה היא במגדר הזה לאורך כל הסרט.\n")
