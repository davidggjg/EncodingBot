"""בדיקות איכות בקוד, בלי מודל: מה שמחשב לא מפספס גם כשמודל עייף.

שלושה דברים:

1. **שם אחד, צורה אחת.** השם "Jake" שמתורגם פעם "ג'ייק" ופעם "ג'ק"
   באותו סרט הוא כישלון שכל צופה רואה. הזיהוי לפי המקור: לכל שם
   באנגלית (אות גדולה באמצע משפט, לפחות פעמיים) מחפשים את המילה
   העברית שחוזרת בשורות שלו — זו הצורה הקבועה. מילה אחרת באותן שורות
   שנראית כמעט אותו דבר (אותו שלד אחרי הורדת אמות קריאה, או אות אחת
   שונה) היא גרסה של אותו שם ומתוקנת. מילה שמופיעה הרבה גם בלי השם
   אינה שם — ולא נוגעים בה.

2. **פיסוק.** רווחים כפולים, רווח לפני פסיק, שתי נקודות, "!!!" — תיקון
   מכני ובטוח.

3. **שורות חשודות.** רשימה קצרה למשתמש של מה ששווה לבדוק בעין, כדי
   לעבור על עשר שורות ולא על חמש מאות.

וגם מילון לכל סדרה: השמות שנקבעו בפרק אחד נשמרים, והפרק הבא משתמש
באותה צורה בדיוק (series_names / remember_series).
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

HEB_WORD = re.compile(r"[א-ת]+(?:['׳][א-ת]+)*['׳]?")
# שם באנגלית: אות גדולה ואחריה קטנות. משפט שמתחיל בשם נספר רק כשהשם
# מופיע גם באמצע משפט — אחרת כל מילה ראשונה במשפט הייתה "שם"
_EN_NAME = re.compile(r"\b[A-Z][a-z]{2,}(?:'s)?\b")
_PREFIXES = "והבלמשכ"
_NOT_NAMES = {
    "The", "This", "That", "What", "When", "Where", "Why", "How", "Who",
    "Yes", "Yeah", "Okay", "Hey", "Well", "Please", "Sorry", "Thank",
    "Thanks", "Mom", "Dad", "Sir", "Mister", "Miss", "Mrs", "Mr", "God",
    "Oh", "And", "But", "You", "Your", "They", "There", "Here", "Now",
    "Come", "Look", "Let", "Don't", "Can", "Just", "All", "Not", "Maybe",
    "Good", "Right", "Wait", "Stop", "Get", "Go", "Are", "Is", "It",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
    "Sunday", "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
    "English", "Hebrew", "Captain", "Doctor", "Professor", "Officer",
}
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")


def _skeleton(word: str) -> str:
    """שלד: בלי אמות קריאה, גרשים ואותיות סופיות. ג'ייק וג'יק — אותו שלד."""
    return re.sub(r"[ויאה'׳]", "", word.translate(_FINALS))


def _close(a: str, b: str) -> bool:
    """אותו שם בכתיב אחר: אותו שלד, או הבדל של אות אחת במילה ארוכה."""
    if a == b:
        return False
    sa, sb = _skeleton(a), _skeleton(b)
    if len(sa) >= 2 and sa == sb:
        return True
    if min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return False
    # מרחק עריכה 1
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _bases(token: str) -> list[str]:
    """המילה, ובלי עד שתי אותיות שימוש בתחילתה (לג'ייק → ג'ייק)."""
    out = [token]
    for cut in (1, 2):
        if len(token) - cut >= 2 and all(ch in _PREFIXES for ch in token[:cut]):
            out.append(token[cut:])
    return out


def english_names(sources: list[str]) -> dict[str, list[int]]:
    """שם באנגלית ← השורות שבהן הוא מופיע. רק שמות שחוזרים פעמיים לפחות."""
    seen: dict[str, set[int]] = {}
    middle: set[str] = set()
    for index, text in enumerate(sources):
        for found in _EN_NAME.finditer(text or ""):
            name = found.group(0).removesuffix("'s")
            if name in _NOT_NAMES:
                continue
            before = text[:found.start()].rstrip()
            if before and before[-1] not in ".!?-–—\"'":
                middle.add(name)
            seen.setdefault(name, set()).add(index)
    return {name: sorted(rows) for name, rows in seen.items()
            if name in middle and len(rows) >= 2}


def _form_for(rows: list[int], lines: list[str]) -> tuple[str, Counter]:
    """הצורה העברית שחוזרת בשורות של השם, ומונה הצורות שם."""
    counts: Counter = Counter()
    for row in rows:
        bases = set()
        for token in HEB_WORD.findall(lines[row] if row < len(lines) else ""):
            bases.update(_bases(token))
        counts.update(bases)
    if not counts:
        return "", counts
    # בתיקו — הצורה הארוכה. "מוצב", "וצב" ו"צב" נספרות אותו מספר פעמים
    # (אותיות "שימוש" שהן בעצם חלק מהמילה), והראשונה ברשימה ניצחה במקרה
    hits = max(counts.values())
    form = max((w for w, n in counts.items() if n == hits), key=len)
    if hits < max(2, 0.4 * len(rows)) or len(form) < 2:
        return "", counts
    return form, counts


def name_forms(sources: list[str], lines: list[str],
               pinned: dict[str, str] | None = None
               ) -> tuple[dict[str, str], dict[str, str]]:
    """(שם באנגלית ← הצורה העברית, גרסה שגויה ← הצורה הנכונה).

    pinned: צורות שנקבעו בפרקים קודמים של אותה סדרה — הן גוברות"""
    pinned = pinned or {}
    everywhere: Counter = Counter()
    for line in lines:
        for token in set(HEB_WORD.findall(line or "")):
            everywhere.update(set(_bases(token)))
    forms: dict[str, str] = {}
    fixes: dict[str, str] = {}
    for name, rows in english_names(sources).items():
        form, counts = _form_for(rows, lines)
        if not form:
            continue
        # מילה שמופיעה הרבה גם בלי השם — "אני", "את" — אינה התרגום שלו
        if everywhere[form] > 2 * counts[form] + 2:
            continue
        canon = pinned.get(name, form)
        forms[name] = canon
        for other, hits in counts.items():
            if other == canon:
                continue
            if not (_close(other, canon) or other == form):
                continue
            # אותיות שימוש אינן כתיב אחר: "למוצב" ו"במוצב" הן "מוצב" עם
            # מילת יחס. נמדד אצל המשתמש — "את הולכת למוצב 9" יצא "את
            # הולכת מוצב 9", בכל הסרט. הבסיס בלי האותיות מתוקן בנפרד,
            # ו-apply_fixes משאירה את האותיות שלפניו
            if any(base == canon or _close(base, canon)
                   for base in _bases(other)[1:]):
                continue
            # והכיוון ההפוך: הצורה הנכונה היא הגרסה עם אות שימוש. בתיקו
            # נבחרה "המפקד" על פני "מפקד", ואז "מפקד" "תוקן" ל"המפקד" —
            # גם בתוך "המפקד" עצמה. נמדד אצל המשתמש: "ההמפקד",
            # "בבפורטלנד", "לורד וווולטר" לאורך כל הסרט
            if other in _bases(canon)[1:]:
                continue
            # הגרסה חייבת להיות קשורה לשם: לא מילה נפוצה שנראית דומה
            if everywhere[other] > 2 * hits + 1:
                continue
            fixes[other] = canon
    return forms, fixes


def apply_fixes(lines: list[str], fixes: dict[str, str]) -> tuple[list[str], list[int]]:
    """מחליף כל גרסה בצורה הנכונה, ושומר את אותיות השימוש (לג'ק → לג'ייק)."""
    if not fixes:
        return lines, []
    changed: list[int] = []

    def swap(match: re.Match) -> str:
        token = match.group(0)
        for base in _bases(token):
            if base in fixes:
                # המילה כבר מכילה את הצורה הנכונה בסופה — אין מה להוסיף
                if token.endswith(fixes[base]):
                    return token
                return token[:len(token) - len(base)] + fixes[base]
        return token

    out = []
    for index, line in enumerate(lines):
        new = HEB_WORD.sub(swap, line or "")
        if new != line:
            changed.append(index)
        out.append(new)
    return out, changed


# ── שירים ──────────────────────────────────────────────────────
def _lyric_key(text: str) -> str:
    """מפתח לשורת שיר שלמה, או ריק אם השורה אינה רק שיר."""
    plain = re.sub(r"<[^>]+>|\[[^\]]*\]", " ", text or "")
    plain = re.sub(r"(^|\s)-\s*", " ", plain).strip()
    if not plain.startswith("♪") or not plain.endswith("♪"):
        return ""
    inner = plain.strip("♪ ")
    if "♪" in inner:              # שני קטעי שיר באותה שורה — לא נוגעים
        return ""
    return re.sub(r"[^\w']+", " ", inner.lower()).strip()


def same_lyrics(sources: list[str], lines: list[str]) -> tuple[list[str], int]:
    """שורת שיר שחוזרת במקור — אותו תרגום בכל פעם.

    נמדד אצל המשתמש: אותו פזמון יצא פעם "איש לא גורם לי" ופעם "אף אחד
    אינו גורם לי", פעם "כשאתה כל כך רחוק" ופעם "כשאת כה רחוקה". התרגום
    הראשון נשמר (מנצח רק אם יש בו עברית)"""
    first: dict[str, str] = {}
    out = list(lines)
    changed = 0
    for index, source in enumerate(sources):
        key = _lyric_key(source)
        if not key or index >= len(out) or not re.search(r"[א-ת]", out[index] or ""):
            continue
        if key not in first:
            first[key] = out[index]
        elif out[index] != first[key]:
            out[index] = first[key]
            changed += 1
    return out, changed


# ── פיסוק ──────────────────────────────────────────────────────
_PUNCT_RULES = [
    (re.compile(r"[ \t]{2,}"), " "),
    # רווח לפני סימן נמחק — אבל לא לפני שלוש נקודות, שבעברית פותחות משפט
    (re.compile(r" +([,!?:;])"), r"\1"),
    (re.compile(r" +\.(?!\.)"), "."),
    (re.compile(r"(?<!\.)\.\.(?!\.)"), "..."),
    (re.compile(r"!{2,}"), "!"),
    (re.compile(r"\?{2,}"), "?"),
    (re.compile(r",{2,}"), ","),
    (re.compile(r"([,;:])(?=[א-ת])"), r"\1 "),
    # שלוש נקודות בסוף שורה נצמדות למילה שלפניהן
    (re.compile(r" +(\.\.\.|…)$"), r"\1"),
]


def tidy_punctuation(text: str) -> str:
    """תיקון מכני בלבד. לא נוגע בגרשיים, במקפי דיאלוג או בשבירת שורות."""
    rows = []
    for row in (text or "").split("\n"):
        for pattern, repl in _PUNCT_RULES:
            row = pattern.sub(repl, row)
        rows.append(row.strip())
    return "\n".join(rows)


# ── שורות חשודות ───────────────────────────────────────────────
_LATIN = re.compile(r"[A-Za-z\u00c0-\u024f]{3,}")


def suspects(cues: list, limit: int = 15) -> list[tuple[float, str, str]]:
    """(זמן, סיבה, טקסט) — מה ששווה לבדוק בעין. מעט ומדויק, לא הכול.

    cues: אובייקטים עם start, end, text"""
    out: list[tuple[float, str, str]] = []
    for cue in cues:
        text = (cue.text or "").replace("\n", " ")
        span = max(0.01, cue.end - cue.start)
        reasons = []
        if _LATIN.search(text):
            reasons.append("נשארה שפה זרה")
        if len(text) / span > config.QA_MAX_CPS:
            reasons.append(f"מהירה לקריאה ({len(text) / span:.0f} תווים לשנייה)")
        if reasons:
            out.append((cue.start, " · ".join(reasons), text))
    # שפה זרה שנשארה קודם — היא הכי בולטת לצופה
    out.sort(key=lambda item: (not item[1].startswith("נשארה"), item[0]))
    return out[:limit]


def format_suspects(items: list[tuple[float, str, str]]) -> str:
    rows = []
    for start, why, text in items:
        clock = f"{int(start // 3600)}:{int(start % 3600 // 60):02d}:{int(start % 60):02d}"
        rows.append(f"• <code>{clock}</code> {why}\n  {text[:90]}")
    return "\n".join(rows)


# ── מילון לכל סדרה ─────────────────────────────────────────────
def series_key(title: str) -> str:
    """'Avatar Seven Havens.' → 'avatar seven havens'. ריק = לא סדרה מזוהה."""
    key = re.sub(r"[^\w\s]", " ", (title or "").lower())
    key = " ".join(key.split())
    return key if len(key) >= 3 else ""


def _series_store() -> Path:
    return Path(config.SERIES_NAMES_FILE)


def series_names(title: str) -> dict[str, str]:
    key = series_key(title)
    if not key:
        return {}
    try:
        data = json.loads(_series_store().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dict(data.get(key) or {})


def remember_series(title: str, forms: dict[str, str]) -> None:
    """שומר את צורות השמות של הפרק. צורה שכבר נקבעה בפרק קודם לא מוחלפת."""
    key = series_key(title)
    if not key or not forms:
        return
    store = _series_store()
    try:
        data = json.loads(store.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    known = data.setdefault(key, {})
    added = {n: f for n, f in forms.items() if n not in known}
    if not added:
        return
    known.update(added)
    store.parent.mkdir(parents=True, exist_ok=True)
    tmp = store.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(store)
    log.info("מילון הסדרה '%s': נוספו %d שמות", key, len(added))


def series_note(title: str) -> str:
    """שורה למסמך ההנחיות: השמות שנקבעו בפרקים קודמים."""
    names = series_names(title)
    if not names:
        return ""
    pairs = ", ".join(f"{en} = {he}" for en, he in sorted(names.items())[:60])
    return ("\n\n## שמות קבועים בסדרה (נקבעו בפרקים קודמים — חובה להשתמש "
            f"בדיוק בכתיב הזה)\n{pairs}")


# ------------------------------------------------ משמעות: מה חשוד מול המקור
_NOT = re.compile(r"\b(?:not|no|never|nothing|nobody|none|without|cannot|"
                  r"neither|nor)\b|n['’]t\b", re.I)
_HE_NOT = re.compile(r"(?<![א-ת])[ושכ]?(?:לא|לאו|אל|אין|אינ[א-ת]*|איני|בלי|ללא|"
                     r"אף|כלום|שום|לעולם|מעולם|טרם|אסור|חוץ|די|מספיק|פחות|"
                     r"נכון|נמאס)(?![א-ת])")
_ENGLISH = re.compile(r"\b(?:the|you|and|is|to|what|it|of|that|do|we|he|she|"
                      r"not|no|never|don['’]t)\b", re.I)
_TURN = re.compile(r"(?:^|\s)[-–]\s*(?=[^\s\d])")


def doubts(source: str, line: str) -> list[str]:
    """למה שורה מתורגמת חשודה, לפי השוואה פשוטה למקור. ריק = לא חשודה.

    נמדד על 8,582 שורות מקור-תרגום משבעה סרטים שתוקנו ביד: 25% מהשורות
    תוקנו בכלל, אבל 50% מאלה שהשלילה נעלמה בהן ו-52% מאלה שנוסף בהן
    סימן שאלה. כל הסימנים יחד: 220 שורות, 38% מהן תוקנו. זה רמז ולא פסק דין — הוא מכוון את הבדיקה ואינו משנה דבר
    """
    source, line = (source or "").strip(), (line or "").strip()
    if not source or not line:
        return []
    out = []
    a = len(re.findall(r"\w+", source))
    b = len(re.findall(r"\w+", line))
    if (a >= 4 and _ENGLISH.search(source) and _NOT.search(source)
            and not _HE_NOT.search(line)):
        out.append("השלילה שבמקור לא מופיעה")
    if "?" in line and not re.search(r"[?？؟]", source):
        out.append("שאלה שאינה במקור")
    if a >= 6 and b < a * 0.38:
        out.append("קצר מדי — אולי נשמט חלק")
    if b >= 6 and b > a * 1.6:
        out.append("ארוך מדי — אולי נוסף משהו")
    if len(_TURN.findall(source)) >= 2 and len(_TURN.findall(line)) < 2:
        out.append("שני דוברים במקור ואחד בתרגום")
    if "**" in line or "```" in line:
        out.append("סימני עיצוב בתוך השורה")
    return out
