"""תמלול דרך gemini-transcribe-1 — מודל תמלול ייעודי.

למה זה קיים: התזמונים ש-Whisper מחזיר הם ניחוש של המודל וסוטים בסדר
גודל של שנייה. המודל הזה הוא ASR ייעודי שמחזיר לכל מילה התחלה וסוף
במילישניות, וגם מי אמר אותה. כלומר שתי הבעיות הגדולות — תזמונים ומגדר
הפנייה — נפתרות במקור במקום להיות מתוקנות אחר כך.

מגבלה של המודל: עם זיהוי דוברים הוא מקבל עד רבע שעה לבקשה (הדור הקודם:
חצי שעה), ולכן הקובץ נחתך לחלקים של עשר דקות עם חפיפה.

הדור הקודם (gemini-3.5-transcribe) מקבל בדיוק אותה בקשה, ולכן הוא הגיבוי:
גם כשהחדש אינו בחשבון, וגם כשחלק חזר עם חור במקום דיבור.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from .keypool import AllKeysBusy, KeyPool, shared_budget
from . import config, media, vad
from .stt import Segment, Transcript, Word

log = logging.getLogger(__name__)

MODELS = list(dict.fromkeys(
    m for m in (config.GEMINI_STT_MODEL, config.GEMINI_STT_FALLBACK,
                # .env שנועץ את הדור הקודם: החדש עדיין זמין לחלק שחזר קטוע
                "gemini-transcribe-1") if m))


class ModelMissing(RuntimeError):
    """המודל אינו קיים בחשבון. אין טעם לנסות מפתח אחר או קטע אחר."""


# נמדד אצל המשתמש: 404 "Model not found" על כל המפתחות ובכל 16 הקטעים,
# וכל קטע ניסה את כל המפתחות עם קירור — רבע שעה עד שנפל ל-Groq. שגיאה
# כזו זהה בכל מפתח, ולכן הראשונה עוצרת הכול, וגם העבודות הבאות מדלגות
_missing: list[str] = []


def _models() -> list[str]:
    """המודלים שעוד לא התברר שאינם בחשבון, לפי הסדר."""
    return [m for m in MODELS if m not in _missing]


def available() -> bool:
    if not config.GEMINI_API_KEYS or not config.GEMINI_STT:
        return False
    if not _models():
        return False
    try:
        __import__("google.genai")
    except ImportError:
        log.warning("google-genai לא מותקן — אין תמלול דרך ג'מיני")
        return False
    return True


def _config(diarize: bool) -> dict:
    mode: dict = {"type": "verbatim", "timestamp_granularities": ["word"]}
    if diarize:
        mode["diarization_mode"] = "speaker"
    return {"transcription_config": {"language_codes": [], "mode": mode}}


def _language_of(interaction) -> str:
    """שפת המקור, אם המודל מדווח עליה."""
    for step in getattr(interaction, "steps", None) or []:
        for content in getattr(step, "content", None) or []:
            for field in ("language_code", "language"):
                found = getattr(content, field, None)
                if found:
                    return str(found)
    return ""


def _words_of(interaction) -> list[dict]:
    """שולף את הערות ה-word_info שהמודל מחזיר."""
    found: list[dict] = []
    for step in getattr(interaction, "steps", None) or []:
        for content in getattr(step, "content", None) or []:
            for note in getattr(content, "annotations", None) or []:
                if getattr(note, "type", None) != "word_info":
                    continue
                text = (getattr(note, "text", "") or "").strip()
                start = _seconds(getattr(note, "start_offset", None))
                end = _seconds(getattr(note, "end_offset", None))
                if text and start is not None and end is not None and end > start:
                    found.append({"text": text, "start": start, "end": end,
                                  "speaker": getattr(note, "speaker", None) or ""})
    found.sort(key=lambda w: (w["start"], w["end"]))
    return found


def _seconds(value) -> float | None:
    """ההיסט מגיע כמחרוזת, כמספר או כאובייקט משך — מנרמל לשניות."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    for attribute in ("total_seconds", "seconds"):
        found = getattr(value, attribute, None)
        if callable(found):
            return float(found())
        if found is not None:
            return float(found)
    text = str(value).strip().rstrip("s")
    try:
        return float(text)
    except ValueError:
        return None


def _one_chunk(path: Path, key: str, diarize: bool,
               model: str) -> tuple[list[dict], str]:
    """מעלה קטע, מתמלל אותו ומוחק אותו מהשרת של גוגל."""
    from google import genai

    # v1beta במפורש: המודל קיים ברשימת המודלים של v1beta בכל המפתחות
    # (נבדק אצל המשתמש, 7 מתוך 7), אבל הקריאה נשלחה לגרסה אחרת וחזרה
    # 404 עם ההנחיה "set the API version to 'v1beta'"
    client = genai.Client(api_key=key, http_options={
        "api_version": config.GEMINI_STT_API_VERSION})
    uploaded = None
    try:
        uploaded = client.files.upload(file=str(path))
        interaction = client.interactions.create(
            model=model,
            input=[{"type": "audio", "uri": uploaded.uri,
                    "mime_type": uploaded.mime_type}],
            generation_config=_config(diarize),
        )
        return _words_of(interaction), _language_of(interaction)
    finally:
        if uploaded is not None:
            try:
                client.files.delete(name=uploaded.name)
            except Exception as exc:  # noqa: BLE001 — ניקוי לא מפיל כלום
                log.debug("מחיקת הקובץ שהועלה נכשלה: %s", exc)


# מאגר מפתחות משותף לכל הקטעים, כדי שתמלול מקבילי יתחלק ולא יצטופף
_pool = KeyPool("gemini-stt", config.GEMINI_API_KEYS, cooldown=20.0,
                rpm=config.GEMINI_RPM_PER_KEY,
                shared=shared_budget("gemini", config.GEMINI_RPM_TOTAL))


async def _chunk_words(path: Path, diarize: bool,
                       avoid: str = "") -> tuple[list[dict], bool, str]:
    """מתמלל קטע אחד, מסובב מפתחות, ומוותר על זיהוי דוברים אם הוא נדחה."""
    loop = asyncio.get_running_loop()
    last = None
    # קודם זה רץ על הרשימה מההתחלה בכל קטע. כשהקטעים רצים במקביל כולם
    # פנו לאותו מפתח ראשון בבת אחת, שרפו אותו, ורק אז התקדמו — בזמן
    # שכל השאר עמדו פנויים. המאגר מסובב ומכבד גם את המכסה לדקה
    # ועוד ניסיון אחד לכל מודל: גילוי שמודל חסר אינו כישלון של מפתח
    for _ in range(max(1, len(config.GEMINI_API_KEYS)) + len(MODELS) - 1):
        models = _models()
        if not models:
            raise ModelMissing("אין מודל תמלול בחשבון")
        model = next((m for m in models if m != avoid), models[0])
        try:
            key = await _pool.wait_for_free()
        except AllKeysBusy:
            last = RuntimeError("כל מפתחות ג'מיני בקירור")
            break
        try:
            words, tongue = await loop.run_in_executor(
                None, _one_chunk, path, key, diarize, model)
            if words:
                _pool.report_ok(key)
                return words, diarize, tongue
            last = RuntimeError("התמלול חזר בלי תזמוני מילים")
        except Exception as exc:  # noqa: BLE001 — מנסים את המפתח הבא
            last = exc
            text = str(exc).lower()
            if "not_found" in text or ("404" in text and "model" in text):
                if model not in _missing:
                    _missing.append(model)
                    log.error("מודל התמלול %s אינו קיים בחשבון — %s", model,
                              f"עוברים ל-{_models()[0]}" if _models() else
                              "עוברים ל-Groq. לשינוי: GEMINI_STT_MODEL ב-.env")
                if _models():
                    continue
                raise ModelMissing(str(exc)) from exc
            # התיעוד מראה זיהוי דוברים יחד עם תזמונים, אבל חלק
            # מהשילובים נדחים. במקרה כזה מוותרים על הדוברים ולא על הכל
            if diarize and ("diariz" in text or "invalid" in text
                            or "not supported" in text):
                log.warning("זיהוי דוברים נדחה — ממשיכים בלעדיו")
                diarize = False
                continue
            log.warning("%s נכשל בקטע: %s", _pool.mask(key), str(exc)[:120])
            _pool.penalize(key, 20)
    raise RuntimeError(f"כל המפתחות נכשלו: {last}")


def _segments(words: list[dict]) -> list[Segment]:
    """מקבץ מילים לשורות כתוביות, בלי לגעת בתזמונים עצמם."""
    out: list[Segment] = []
    current: list[dict] = []
    letters = 0

    def flush() -> None:
        nonlocal current, letters
        if not current:
            return
        out.append(Segment(
            index=len(out),
            start=current[0]["start"],
            end=current[-1]["end"],
            text=" ".join(w["text"] for w in current).strip(),
            words=[Word(w["start"], w["end"], w["text"]) for w in current],
            speaker=current[0].get("speaker", ""),
        ))
        current, letters = [], 0

    for word in words:
        if current:
            gap = word["start"] - current[-1]["end"]
            changed = (word.get("speaker") or "") != (current[-1].get("speaker") or "")
            if (gap >= config.GEMINI_STT_PAUSE or changed
                    or len(current) >= config.GEMINI_STT_WORDS
                    or letters + len(word["text"]) > config.GEMINI_STT_CHARS):
                flush()
        current.append(word)
        letters += len(word["text"]) + 1
    flush()
    return out


def link_speakers(words: list[dict],
                  results: dict[int, list[dict]]) -> list[dict]:
    """נותן לכל דובר שם אחד לאורך הסרט, ושם שונה לכל אדם שונה.

    [SPEAKER_PER_PART] האודיו נשלח בחלקים של עשר דקות, והמודל מתחיל את
    אותיות הדובר מחדש בכל חלק: "A" בחלק הראשון ו-"A" בחלק החמישי הם
    אנשים שונים. עד עכשיו האותיות חוברו כמו שהן, והפרומפטים אמרו "זה
    נתון עובדתי, כל השורות של A יצאו מאותו אדם" — ומגדר אחד ננעץ לכמה
    אנשים לאורך כל הסרט.

    עכשיו הדובר הוא "3-A" (חלק 3, אות A). שני חלקים סמוכים חופפים בכמה
    שניות, ושם שניהם שמעו את אותן מילים: אם באותן שניות "A" של חלק 3
    ו-"B" של חלק 4 דיברו יחד, זה אותו אדם, והוא ממשיך עם השם הראשון
    """
    names: dict[tuple[int, str], str] = {}
    for index in sorted(results):
        said = {w["speaker"] for w in results[index] if w.get("speaker")}
        shared: dict[str, dict[str, float]] = {}
        before = results.get(index - 1) or []
        if before and results[index]:
            begin = results[index][0]["start"]
            tail = [w for w in before if w["end"] > begin and w.get("speaker")]
            for old in tail:
                for new in results[index]:
                    if new["start"] >= old["end"]:
                        break
                    both = min(old["end"], new["end"]) - max(old["start"],
                                                             new["start"])
                    if both > 0 and new.get("speaker"):
                        row = shared.setdefault(new["speaker"], {})
                        row[old["speaker"]] = row.get(old["speaker"], 0.0) + both
        taken: set[str] = set()
        for label in sorted(said, key=lambda s: -max(
                shared.get(s, {"": 0.0}).values())):
            row = shared.get(label) or {}
            best = max(row, key=row.get) if row else ""
            # שנייה של דיבור משותף ורוב ברור — אחרת זה דובר חדש. לחבר
            # בטעות שני אנשים גרוע מלספור אדם אחד פעמיים
            if (best and row[best] >= 1.0 and row[best] >= 0.8 * sum(row.values())
                    and names[(index - 1, best)] not in taken):
                names[(index, label)] = names[(index - 1, best)]
            else:
                names[(index, label)] = f"{index + 1}-{label}"
            taken.add(names[(index, label)])
    return [{**w, "speaker": names.get((w.get("part", 0), w["speaker"]), "")}
            if w.get("speaker") else w for w in words]


async def _hedged_chunk(path: Path, diarize: bool,
                        took: list[float]) -> tuple[list[dict], bool, str]:
    """מתמלל חלק, ואם הוא מתעכב הרבה מעבר לאחרים — שולח אותו שוב במקביל.

    נמדד אצל המשתמש: 15 מתוך 16 חלקים הסתיימו, ואחד עמד יותר מעשר
    דקות, וכל העבודה חיכתה לו. בקשה תקועה אצל גוגל לא מתאוששת מעצמה,
    אבל אותה בקשה במפתח אחר חוזרת בזמן רגיל. הראשונה שחוזרת זוכה
    (Dean & Barroso, "The Tail at Scale")
    """
    first = asyncio.ensure_future(_chunk_words(path, diarize))
    typical = sorted(took)[len(took) // 2] if took else 0.0
    wait = max(config.GEMINI_STT_HEDGE_MIN,
               typical * config.GEMINI_STT_HEDGE_FACTOR)
    done, _ = await asyncio.wait({first}, timeout=wait)
    if done:
        return first.result()
    log.warning("חלק תמלול מתעכב %.0f שניות (חציון %.0f) — שולח גיבוי "
                "במפתח אחר", wait, typical)
    second = asyncio.ensure_future(_chunk_words(path, diarize))
    racing = {first, second}
    try:
        while racing:
            done, racing = await asyncio.wait(
                racing, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if not task.exception():
                    return task.result()
        return first.result()   # שתיהן נכשלו: מפיצים את השגיאה
    finally:
        for task in (first, second):
            task.cancel()


def _holes(words: list[dict], length: float) -> list[tuple[float, float]]:
    """קטעים ארוכים בחלק בלי אף מילה, כולל ההתחלה והסוף."""
    out, last = [], 0.0
    for word in sorted(words, key=lambda w: w["start"]):
        if word["start"] - last >= config.GEMINI_STT_HOLE:
            out.append((last, word["start"]))
        last = max(last, word["end"])
    if length - last >= config.GEMINI_STT_HOLE:
        out.append((last, length))
    return out


async def _unheard(piece: Path, words: list[dict], length: float) -> float:
    """כמה שניות של דיבור יש בחורים. שקט ומוזיקה אינם חור."""
    holes = _holes(words, length)
    if not holes:
        return 0.0
    speech = await vad.speech_spans(piece) or []
    return sum(max(0.0, min(b, stop) - max(a, start))
               for a, b in speech for start, stop in holes)


async def _whole(piece: Path, words: list[dict], length: float,
                 diarize: bool) -> list[dict]:
    """[SILENT_CUT] חלק שחזר קטוע מתומלל שוב, במודל השני.

    דווח בפורום של גוגל על gemini-transcribe-1: תשובה תקינה בלי שגיאה,
    ובה רק חלק מההקלטה. בלי הבדיקה הזאת דקות של דיאלוג פשוט נעלמות
    """
    lost = await _unheard(piece, words, length)
    if lost < config.GEMINI_STT_HOLE / 3:
        return words
    log.warning("חלק תמלול חזר קטוע: %.0f שניות דיבור בלי מילים — מתמלל "
                "אותו שוב", lost)
    try:
        # המפתח של המודל הראשון חוזר לתור; avoid בוחר את השני אם יש
        again, _, _ = await asyncio.wait_for(
            _chunk_words(piece, diarize, avoid=_models()[0]),
            timeout=config.GEMINI_STT_TIMEOUT / 2)
    except Exception as exc:  # noqa: BLE001 — נשארים עם מה שיש
        log.warning("התמלול החוזר נכשל (%s) — נשארים עם הקיים", exc)
        return words
    left = await _unheard(piece, again, length)
    log.info("התמלול החוזר: נשארו %.0f שניות בלי מילים (היו %.0f)", left, lost)
    return again if left < lost else words


async def transcribe(audio: Path, on_step=None) -> Transcript | None:
    """מתמלל קובץ שלם. מחזיר None אם הספק אינו זמין או נכשל."""
    if not available():
        # שתיקה כאן עלתה ביוקר: בלי התמלול הזה אין תזמוני מילים ואין
        # זיהוי דוברים, ולכן רצים גם יישור כפוי של מאות חלונות וגם
        # מעבר שלם לתיקון מגדר — ואיש לא ידע למה, כי לא נכתב דבר
        if not config.GEMINI_API_KEYS:
            log.warning("אין תמלול דרך ג'ימיני: חסר GEMINI_API_KEYS")
        elif not config.GEMINI_STT:
            log.warning("אין תמלול דרך ג'ימיני: GEMINI_STT כבוי. "
                        "הפעלתו מבטלת את שלב היישור ונותנת זיהוי דוברים — "
                        "הוסף GEMINI_STT=1 לקובץ .env")
        return None

    total = await media.duration_seconds(audio)
    span = config.GEMINI_STT_CHUNK
    overlap = config.GEMINI_STT_OVERLAP
    starts = [s for s in _range(0.0, total, span - overlap)]
    log.info("תמלול ג'ימיני (%s): %d חלקים של %.0f דקות", _models()[0],
             len(starts), span / 60)

    work = audio.parent / "gstt"
    work.mkdir(parents=True, exist_ok=True)
    collected: list[dict] = []
    diarize = config.GEMINI_STT_SPEAKERS
    tongue = ""
    done = 0

    # החלקים רצים במקביל, מפתח לכל אחד. קודם זו הייתה לולאה סדרתית —
    # חלק אחד מועלה ומתומלל, ורק אז הבא — וסרט של שעתיים לקח שמונה
    # סבבים בטור בזמן שתשעה מפתחות עמדו בטלה
    gate = asyncio.Semaphore(max(1, len(config.GEMINI_API_KEYS)))
    results: dict[int, list[dict]] = {}
    found_any = [""]
    flags = [diarize]

    # מה קורה ברגע זה, לפי חלק. בלי זה השלב מדווח רק בסיום חלק שלם,
    # ובחלקים של 20 דקות פירושו "0%" לאורך דקות ארוכות — שנראה זהה
    # לתהליך מת. זו הייתה התלונה, והיא הייתה מוצדקת
    live: dict[int, tuple[str, float]] = {}
    took: list[float] = []   # כמה זמן לקח כל חלק שהסתיים, לחישוב הגיבוי

    async def refresh() -> None:
        if not on_step:
            return
        if live:
            oldest = int(time.monotonic() - min(s for _, s in live.values()))
            doing = sorted({what for what, _ in live.values()})
            note = (f"{done}/{len(starts)} חלקים · {len(live)} בעבודה · "
                    f"{', '.join(doing)} · {oldest}ש")
        else:
            note = f"{done}/{len(starts)} חלקים"
        await on_step(done, len(starts), note)

    async def ticker() -> None:
        while True:
            await asyncio.sleep(4)
            await refresh()

    async def one(index: int, begin: float) -> None:
        nonlocal done
        length = min(span, total - begin)
        if length <= 0.5:
            return
        async with gate:
            if not _models():
                raise ModelMissing(_missing[0])
            # .flac ולא .wav: cut_audio כותב FLAC, וה-SDK גוזר את
            # mime_type משם הקובץ. סיומת שגויה פירושה שאנחנו מצהירים
            # audio/wav על בייטים של FLAC
            piece = work / f"part{index:03d}.flac"
            live[index] = ("חותך", time.monotonic())
            await refresh()
            await media.cut_audio(audio, begin, begin + length, piece)
            live[index] = ("מתמלל", time.monotonic())
            started = time.monotonic()
            await refresh()
            try:
                # תקרה לחלק בודד: בלעדיה חלק תקוע מחזיק את כל העבודה,
                # כי gather ממתין לאיטי שבהם ואין לו גבול
                words, flags[0], found = await asyncio.wait_for(
                    _hedged_chunk(piece, flags[0], took),
                    timeout=config.GEMINI_STT_TIMEOUT)
                words = await _whole(piece, words, length, flags[0])
            finally:
                piece.unlink(missing_ok=True)
                live.pop(index, None)
        took.append(time.monotonic() - started)
        found_any[0] = found_any[0] or found
        results[index] = [{**w, "start": begin + w["start"],
                           "end": begin + w["end"]} for w in words]
        done += 1
        await refresh()

    pulse = asyncio.ensure_future(ticker())
    try:
        # return_exceptions: חלק אחד שנפל אינו מוחק את השבעה שהצליחו.
        # קודם הוא היה מפיל את כל התמלול ומעיף אותנו ל-Groq מאפס
        outcome = await asyncio.gather(
            *(one(i, b) for i, b in enumerate(starts)),
            return_exceptions=True)
        if any(isinstance(r, ModelMissing) for r in outcome):
            return None
        broke = [r for r in outcome if isinstance(r, BaseException)]
        for problem in broke:
            log.warning("חלק תמלול נכשל (%s: %s)",
                        type(problem).__name__, problem)
        good = len(starts) - len(broke)
        if good < len(starts) * config.GEMINI_STT_MIN_GOOD:
            # תמלול מחורר גרוע מתמלול אחר: חור הוא דקות בלי כתוביות
            log.warning("רק %d מתוך %d חלקים הצליחו — נופלים ל-Groq",
                        good, len(starts))
            return None
        if broke:
            log.warning("%d חלקים חסרים, ממשיכים עם %d שהצליחו",
                        len(broke), good)
        tongue = found_any[0]
        # ההרכבה לפי הסדר, והחפיפה מסוננת כאן ולא תוך כדי
        for index in sorted(results):
            for word in results[index]:
                word["part"] = index
                if collected and word["start"] < collected[-1]["end"] - 0.05:
                    continue
                collected.append(word)
    finally:
        # ב-finally ולא אחרי ה-gather: חלק שנפל היה משאיר את הדופק חי
        pulse.cancel()
        import shutil
        shutil.rmtree(work, ignore_errors=True)

    collected = link_speakers(collected, results)
    if not collected:
        log.warning("תמלול ג'ימיני לא החזיר אף מילה — נופלים ל-Groq")
        return None
    segments = _segments(collected)
    speakers = {s.speaker for s in segments if s.speaker}
    log.info("ג'ימיני תמלל %d מילים ב-%d שורות%s", len(collected), len(segments),
             f", {len(speakers)} דוברים" if speakers else "")
    # בלי שפה מוצהרת, הפרומפטים של החקר והתרגום מקבלים שדה ריק. עדיף
    # לומר למודל לזהות בעצמו מאשר להשאיר אותו ריק
    return Transcript(language=tongue or "לא צוינה — זהה אותה מהתמליל",
                      segments=segments)


def _range(start: float, stop: float, step: float) -> list[float]:
    values = []
    while start < stop:
        values.append(start)
        start += step
    return values
