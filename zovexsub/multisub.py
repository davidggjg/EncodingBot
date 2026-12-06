"""כתוביות במכמה שפות לאותו סרטון — כדי לתרגם טוב יותר, בעיקר זכר ונקבה.

המשתמש שולח ZIP עם כתוביות מתוזמנות של אותו סרטון: אנגלית, צרפתית,
ספרדית, ערבית. אחת מהן היא המקור שמתורגם (התזמונים שלה נשמרים כמו
שהם), והשאר מוצמדות לכל שורה לפי זמן — כגרסאות נוספות של אותו משפט.

למה זה עוזר: באנגלית "you are ready" אינו אומר אם מדברים אל גבר או אל
אישה. בצרפתית "tu es prête", בספרדית "estás lista" ובערבית "أنتِ" —
כן. מתרגם שרואה את כולן יודע. זה תרגום רב-מקורי (multi-source): כל שפה
מבהירה את מה שהאחרות משאירות פתוח.
"""
from __future__ import annotations

import logging
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from . import srt

log = logging.getLogger(__name__)

SUBS = (".srt", ".vtt", ".ass", ".ssa")

# קודי שפה בשם הקובץ: Movie.en.srt, Movie.French.srt, Movie_ara.srt
_TAGS = {
    "en": ("en", "eng", "english"), "fr": ("fr", "fre", "fra", "french"),
    "es": ("es", "spa", "spanish", "esp", "latino"),
    "ar": ("ar", "ara", "arabic"), "he": ("he", "heb", "hebrew", "iw"),
    "tr": ("tr", "tur", "turkish"), "de": ("de", "ger", "deu", "german"),
    "it": ("it", "ita", "italian"), "pt": ("pt", "por", "portuguese", "br"),
    "ru": ("ru", "rus", "russian"), "pl": ("pl", "pol", "polish"),
    "nl": ("nl", "dut", "nld", "dutch"), "da": ("da", "dan", "danish"),
    "sv": ("sv", "swe", "swedish"), "no": ("no", "nob", "nor", "norwegian"),
    "fi": ("fi", "fin", "finnish"), "ja": ("ja", "jpn", "japanese"),
}
# מילים נפוצות, לשפה שלא סומנה בשם הקובץ
_COMMON = {
    "en": {"the", "you", "and", "is", "what", "this", "that", "it", "to"},
    "fr": {"le", "la", "les", "vous", "est", "pas", "je", "tu", "et", "que"},
    "es": {"el", "los", "que", "es", "no", "por", "qué", "estás", "usted", "y"},
    "tr": {"ve", "bir", "bu", "ne", "değil", "mı", "ben", "sen", "için"},
    "de": {"der", "die", "und", "ist", "nicht", "ich", "du", "das", "sie"},
    "it": {"il", "che", "non", "sono", "di", "è", "per", "una", "lei"},
    "pt": {"o", "que", "não", "é", "você", "um", "uma", "está", "de"},
}
NAMES = {"en": "אנגלית", "fr": "צרפתית", "es": "ספרדית", "ar": "ערבית",
         "he": "עברית", "tr": "טורקית", "de": "גרמנית", "it": "איטלקית",
         "pt": "פורטוגזית", "ru": "רוסית", "pl": "פולנית", "nl": "הולנדית",
         "da": "דנית", "sv": "שוודית", "no": "נורווגית", "fi": "פינית",
         "ja": "יפנית"}
# הגרסאות שהכי עוזרות למגדר: שפות שבהן התואר והפועל מסמנים זכר/נקבה. יותר
# מ-REFS_MAX מנפח כל בקשה למודל בלי תועלת — 15 שפות ב-ZIP אמיתי
# פולנית ראשונה: צורת העבר שלה מסמנת מגדר גם של הדובר וגם של מי שפונים
# אליו ("zrobiłeś" לגבר, "zrobiłaś" לאישה, "zrobiłem"/"zrobiłam" על עצמו),
# ולא רק תארים. נמדד ב-Whalefall: בכל 900+ השורות הפולנית לא טעתה, וגם
# הכריעה מקרה שבו הצרפתית, הספרדית והאיטלקית נגררו אחרי המין הדקדוקי של
# המילה "מדוזה" ופנו לחבר של הגיבור בנקבה
GENDER_ORDER = ("pl", "fr", "es", "pt", "it", "ru", "ar", "de")
REFS_MAX = 5
# סדר העדפה למקור שמתורגם: אנגלית קודם, כי התרגום הכי מכויל אליה
PRIMARY_ORDER = ("en", "fr", "es", "tr", "de", "it", "pt", "ru", "ar")


def code_of(tag: str) -> str:
    """קוד שפה בן שתי אותיות מתג של רצועה ("fre", "pol", "pt-BR")."""
    tag = re.split(r"[^a-z]", (tag or "").lower())[0]
    for code, tags in _TAGS.items():
        if tag == code or tag in tags:
            return code
    return tag[:2] or "xx"


# ---------- שמות דוברים מכתוביות SDH ----------
# "[mom] He had just slipped" / "[sister 1] Yes" / "MITT: Come on" — כתוביות
# לכבדי שמיעה כותבות מי מדבר. זה המידע הכי ישיר שיש על מגדר הדובר, והוא
# נמחק כשמנקים את ה-SDH. לכן שומרים אותו לפני הניקוי.
_ROLES = {
    "mom", "mother", "mum", "dad", "father", "sister", "brother", "man",
    "woman", "boy", "girl", "son", "daughter", "wife", "husband", "grandma",
    "grandpa", "grandmother", "grandfather", "aunt", "uncle", "doctor",
    "nurse", "officer", "guard", "teacher", "kid", "child", "lady", "guy",
    "captain", "driver", "narrator", "announcer", "reporter", "pilot",
    "operator", "voice", "old", "young", "both", "all", "and", "on", "radio",
    "phone", "tv", "pa", "over", "mr", "mrs", "ms", "miss", "dr", "the",
}
_NOT_NAMES = {"spanish", "french", "english", "hebrew", "arabic", "german",
              "italian", "russian", "japanese", "chinese", "korean",
              "portuguese", "turkish", "latin", "music", "song", "in",
              "speaking", "continues", "indistinct", "distant", "muffled"}
_BRACKET = re.compile(r"^\s*-?\s*[\[(]([^\])]{1,32})[\])]\s*:?\s*(?=[^\s\[(])")
_DESCRIBED = re.compile(
    r"(?:'s)?\s+(?:(?:over|on|via|through|into)\s+(?:the\s+)?"
    r"(?:device|comms?|radio|phone|intercom|speakers?|screen|tv|pa|video|"
    r"monitor|headset|walkie(?:-talkie)?|loudspeaker|recording)"
    r"|whispers?|whispering|mutters?|muttering|shouts?|shouting|yells?|"
    r"sighs?|chuckles?|laughs?|sobs?|softly|continues|speech indistinct)\b.*$",
    re.IGNORECASE)
_CAPS = re.compile(r"^\s*-?\s*([A-Z][A-Z .'\-]{1,24}):\s+\S")


def speaker_tag(text: str) -> str:
    """שמות הדוברים שכתוביות SDH מציינות בשורה, או מחרוזת ריקה.

    "[exhales] You sure" אינו שם — זה תיאור צליל. שם מתקבל רק כשכל מילה
    בו היא שם פרטי (אות גדולה), תפקיד מוכר (mom, sister) או מספר
    """
    names = []
    for row in (text or "").split("\n"):
        found = _BRACKET.match(row)
        name = found.group(1).strip() if found else ""
        # "[Luna over device]", "[Raven over comms]", "[Raven whispers]" —
        # השם ואחריו תיאור של איך נשמע הקול. בלי הניקוי הזה התווית כולה
        # נפסלה, ולונה מהסרט Omega לא זוהתה אף פעם (פנו אליה בזכר)
        if found:
            name = _DESCRIBED.sub("", name).strip()
        if found:
            words = name.replace("#", " ").split()
            if not words or any(
                    w.lower().strip(".'") in _NOT_NAMES or not (
                        w[0].isupper() or w.isdigit()
                        or w.lower().strip(".'") in _ROLES)
                    for w in words):
                name = ""
        if not name:
            caps = _CAPS.match(row)
            if caps and caps.group(1).strip().lower() not in _NOT_NAMES:
                name = caps.group(1).strip().title()
        if name and name not in names:
            names.append(name)
    return " / ".join(names)


def _write_who(source: Path, target: Path) -> int:
    """מקובץ SDH: קובץ כתוביות שבו הטקסט הוא רק שם הדובר."""
    cues = srt.parse(srt.read_subtitle(source))
    kept = []
    for cue in cues:
        tag = speaker_tag(cue.text or "")
        if tag:
            cue.text = tag
            kept.append(cue)
    if len(kept) < 5:          # כמה שמות בודדים — לא שווה להעמיס
        return 0
    target.write_text(srt.render(kept), encoding="utf-8")
    return len(kept)


# ---------- רמז מגדר ודאי מהפולנית ומהרוסית ----------
_PL_YOU_F = re.compile(r"\w(?:łaś|łabyś)\b|\bjesteś\s+(?:taka\s+|bardzo\s+)?\w{3,}a\b", re.I)
_PL_YOU_M = re.compile(r"\w(?:łeś|łbyś)\b|\bjesteś\s+(?:taki\s+|bardzo\s+)?\w{3,}[yi]\b", re.I)
_PL_ME_F = re.compile(r"\w(?:łam|łabym)\b|\bjestem\s+(?:taka\s+|bardzo\s+)?\w{3,}a\b", re.I)
_PL_ME_M = re.compile(r"\w(?:łem|łbym)\b|\bjestem\s+(?:taki\s+|bardzo\s+)?\w{3,}[yi]\b", re.I)
_RU_YOU_F = re.compile(r"\bты\s+(?:не\s+)?\w+ла(?:сь)?\b", re.I)
_RU_YOU_M = re.compile(r"\bты\s+(?:не\s+)?\w+л(?:ся)?\b", re.I)
_RU_ME_F = re.compile(r"\bя\s+(?:не\s+)?\w+ла(?:сь)?\b", re.I)
_RU_ME_M = re.compile(r"\bя\s+(?:не\s+)?\w+л(?:ся)?\b", re.I)


def gender_hint(refs: dict) -> str:
    """מה שהפולנית/הרוסית אומרות בוודאות על מגדר הדובר והנמען."""
    you, me = set(), set()
    for code, f_you, m_you, f_me, m_me in (
            ("pl", _PL_YOU_F, _PL_YOU_M, _PL_ME_F, _PL_ME_M),
            ("ru", _RU_YOU_F, _RU_YOU_M, _RU_ME_F, _RU_ME_M)):
        text = refs.get(code, "")
        if not text:
            continue
        if f_you.search(text):
            you.add("נקבה")
        if m_you.search(text):
            you.add("זכר")
        if f_me.search(text):
            me.add("נקבה")
        if m_me.search(text):
            me.add("זכר")
    parts = []
    if len(me) == 1:
        parts.append(f"הדובר: {me.pop()}")
    if len(you) == 1:
        parts.append(f"פונים אל: {you.pop()}")
    return "; ".join(parts)


def is_zip(path: Path) -> bool:
    try:
        return zipfile.is_zipfile(path)
    except OSError:
        return False


def refs_dir(srt_path: Path) -> Path:
    return srt_path.with_name(srt_path.name + ".refs")


def language(path: Path, text: str) -> str:
    """שפת הקובץ: קודם לפי השם, אחר כך לפי הכתב והמילים."""
    tokens = re.split(r"[^a-z]+", path.stem.lower())
    for code, tags in _TAGS.items():
        if any(t in tags for t in tokens):
            return code
    if re.search(r"[؀-ۿ]", text):
        return "ar"
    if re.search(r"[א-ת]", text):
        return "he"
    if re.search(r"[Ѐ-ӿ]", text):
        return "ru"
    words = re.findall(r"[a-zà-ÿğışçöü]+", text.lower())
    scores = {code: sum(w in common for w in words)
              for code, common in _COMMON.items()}
    best = max(scores, key=scores.get) if scores else ""
    return best if best and scores[best] > 5 else "xx"


def unpack(bundle: Path, target: Path) -> dict[str, int]:
    """פורק את ה-ZIP: המקור ל-target, והשאר לתיקיית הגרסאות לצדו.

    מחזיר שפה ← מספר כתוביות, והמקור מסומן במפתח "*"
    """
    found: list[tuple[str, Path, int]] = []
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(bundle) as archive:
            for member in archive.infolist():
                name = Path(member.filename).name
                if member.is_dir() or not name.lower().endswith(SUBS):
                    continue
                # שם בטוח: בלי תיקיות מהארכיון (‎../‎) — רק שם הקובץ
                out = Path(tmp) / f"{len(found):02d}_{name}"
                with archive.open(member) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                text = srt.read_subtitle(out)
                cues = srt.parse(text)
                if cues:
                    found.append((language(out, text), out, len(cues)))
        if not found:
            raise ValueError("ב-ZIP אין קובצי כתוביות שאפשר לקרוא")
        # מקור: לפי סדר ההעדפה. בתוך אותה שפה — לא SDH/forced (תיאורי צליל
        # או רק שלטים), ואז הקובץ עם הכי הרבה כתוביות
        rank = {code: n for n, code in enumerate(PRIMARY_ORDER)}

        def special(path: Path) -> int:
            name = path.name.lower()
            return int(any(t in name for t in ("sdh", "_cc", ".cc", "forced", "hi.")))
        found.sort(key=lambda f: (rank.get(f[0], 99), special(f[1]), -f[2]))
        primary = found[0]
        srt.normalize(primary[1], target)
        folder = refs_dir(target)
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        summary = {"*": primary[0]}
        used: set[str] = set()
        gender_rank = {code: n for n, code in enumerate(GENDER_ORDER)}
        rest = sorted(found[1:], key=lambda f: (gender_rank.get(f[0], 99),
                                                special(f[1]), -f[2]))
        for code, path, count in rest:
            if code in used or code == primary[0] or code in ("xx", "he"):
                continue           # שפה אחת לגרסה — הראשונה (הכי מלאה)
            if len(used) >= REFS_MAX:
                break
            used.add(code)
            srt.normalize(path, folder / f"{code}.srt")
            summary[code] = count
        # SDH באותה שפה כמו המקור — לא כגרסה, אלא בשביל שמות הדוברים
        for code, path, count in found:
            if path != primary[1] and code == primary[0] and special(path):
                names = _write_who(path, folder / "who.srt")
                if names:
                    summary["who"] = names
                    break
        summary[primary[0]] = primary[2]
    log.info("ZIP כתוביות: מקור %s, גרסאות %s", primary[0],
             ", ".join(c for c in summary if c not in ("*", primary[0])) or "אין")
    return summary


def move(old_srt: Path, new_srt: Path) -> None:
    """מעביר את תיקיית הגרסאות יחד עם קובץ המקור."""
    old = refs_dir(old_srt)
    if old.is_dir():
        new = refs_dir(new_srt)
        shutil.rmtree(new, ignore_errors=True)
        shutil.move(str(old), str(new))


def attach(segments: list, srt_path: Path) -> int:
    """מצמיד לכל שורה את הגרסאות שלה בשפות האחרות, לפי חפיפה בזמן."""
    folder = refs_dir(srt_path)
    if not folder.is_dir():
        return 0
    attached = 0
    for ref in sorted(folder.glob("*.srt")):
        cues = srt.parse(srt.read_subtitle(ref))
        if not cues:
            continue
        for seg in segments:
            span = max(0.2, seg.end - seg.start)
            texts = []
            for cue in cues:
                if cue.end <= seg.start or cue.start >= seg.end:
                    continue
                overlap = min(cue.end, seg.end) - max(cue.start, seg.start)
                if overlap >= 0.4 * min(span, max(0.2, cue.end - cue.start)):
                    texts.append(" ".join((cue.text or "").split()))
            if texts:
                seg.refs[ref.stem] = " / ".join(dict.fromkeys(texts))[:240]
                attached += 1
    hinted = 0
    for seg in segments:
        hint = gender_hint(seg.refs)
        if hint:
            seg.refs["מגדר"] = hint
            hinted += 1
    log.info("גרסאות בשפות אחרות הוצמדו: %d צמדים, רמזי מגדר ודאיים: %d",
             attached, hinted)
    return attached


async def from_streams(source: Path, streams: list[dict], best: dict,
                       srt_path: Path) -> list[str]:
    """רצועות הכתוביות האחרות שבתוך הקובץ — כגרסאות, בלי שהמשתמש ישלח ZIP.

    MKV של סרט נושא לרוב 10–30 רצועות. שולפים את כולן בהרצה אחת של
    ffmpeg (קריאה אחת של הקובץ), ובוחרים כמו ב-ZIP: שפות שמסמנות מגדר
    קודם, ו-SDH באותה שפה בשביל שמות הדוברים
    """
    main = code_of(best.get("language", ""))
    rank = {code: n for n, code in enumerate(GENDER_ORDER)}
    picked: list[tuple[str, dict]] = []
    seen = {main, "he", "xx", "un"}
    for stream in sorted(
            (s for s in streams if s is not best and not s.get("forced")),
            key=lambda s: (rank.get(code_of(s.get("language", "")), 99),
                           bool(s.get("sdh")))):
        code = code_of(stream.get("language", ""))
        if code in seen or code not in rank or len(picked) >= REFS_MAX:
            continue
        seen.add(code)
        picked.append((code, stream))
    sdh = None
    if not best.get("sdh"):
        sdh = next((s for s in streams if s is not best and s.get("sdh")
                    and code_of(s.get("language", "")) == main), None)
    if not picked and sdh is None:
        return []
    folder = refs_dir(srt_path)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    jobs = [(f"{code}.srt", stream) for code, stream in picked]
    if sdh is not None:
        jobs.append(("sdh.tmp.srt", sdh))
    command = ["ffmpeg", "-nostdin", "-y", "-i", str(source)]
    for name, stream in jobs:
        command += ["-map", f"0:s:{stream['index']}", "-c:s", "srt",
                    str(folder / name)]
    from . import media
    try:
        await media._run(command, nice=False, timeout=600)
    except Exception as exc:  # noqa: BLE001 — בלי גרסאות התרגום עדיין רץ
        log.warning("שליפת רצועות הכתוביות הנוספות נכשלה (%s)", exc)
        shutil.rmtree(folder, ignore_errors=True)
        return []
    got = []
    for name, _ in jobs:
        path = folder / name
        try:
            ok = path.is_file() and len(srt.parse(srt.read_subtitle(path))) >= 30
        except Exception:  # noqa: BLE001
            ok = False
        if name == "sdh.tmp.srt":
            if ok and _write_who(path, folder / "who.srt"):
                got.append("who")
            path.unlink(missing_ok=True)
        elif ok:
            got.append(path.stem)
        else:
            path.unlink(missing_ok=True)
    log.info("רצועות כתוביות נוספות מהקובץ: %s", ", ".join(got) or "אין")
    return got
