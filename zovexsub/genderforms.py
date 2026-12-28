"""צורות זכר ונקבה, בקוד: מי רשאי לשנות אותן ומי לא.

המגדר נקבע במקום אחד — מעבר הפנייה, שרואה את הדובר, את הקול ואת
השיחה. כל שאר השלבים (הגהה, עריכה, קיצור, איות) רואים רק משפט, ולכן
"תיקון" שלהם שהופך "תביאי" ל"תביא" הוא ניחוש. ולהפך: מעבר הפנייה רשאי
לשנות צורה, לא לנסח מחדש.
"""
from __future__ import annotations

import difflib
import re

_WORD = re.compile(r"[א-ת]+(?:[\"'׳״][א-ת]+)*")
_NIQQUD = re.compile(r"[\u0591-\u05c7]")

# זוגות שאינם נגזרים מסיומת
_PAIRS = {frozenset(pair.split("/")) for pair in (
    "אתה/את אתם/אתן הוא/היא הם/הן זה/זאת זה/זו אותו/אותה אותם/אותן "
    "שלו/שלה שלהם/שלהן לו/לה להם/להן בו/בה בהם/בהן ממנו/ממנה עליו/עליה "
    "אליו/אליה אצלו/אצלה איתו/איתה אותך/אותכם שלך/שלכם לך/לכם לך/לכי "
    "בך/בכם איתך/איתכם אתה/אתם את/אתם את/אתן "
    "עליך/עלייך עליך/עליכם עלייך/עליכם אליך/אלייך אליך/אליכם אלייך/אליכם "
    "אחריך/אחרייך לפניך/לפנייך בלעדיך/בלעדייך ממך/מכם אחד/אחת שני/שתי "
    "שניים/שתיים בן/בת אח/אחות אדוני/גברתי אדון/גברת גבר/אישה ילד/ילדה "
    "בעצמו/בעצמה בעצמך/בעצמכם קח/קחי תן/תני צא/צאי שב/שבי רד/רדי בוא/בואי "
    "לך/לכו קח/קחו תן/תנו בוא/בואו").split()}
# אותן צורות עם אות שימוש לפניהן: "ואתה", "שאת", "כשאתה"
_PREFIX = re.compile(r"^(?:וכש|מש|כש|לכש|ש|ו|ה|כ|ב|ל|מ)(?=[א-ת]{2})")
_FINAL = str.maketrans("ךםןףץ", "כמנפצ")
_ENDINGS = ("ייך", "יות", "ים", "ות", "ית", "תי", "ת", "ה", "י", "ו", "ן", "ם")


def words(text: str) -> list[str]:
    return _WORD.findall(_NIQQUD.sub("", text or ""))


def _root(word: str) -> str:
    """המילה בלי סיומת מגדר/מספר ובלי אמות קריאה באמצע."""
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 2:
            word = word[:-len(ending)]
            break
    word = word.translate(_FINAL)
    return word[:1] + re.sub(r"[וי]", "", word[1:])


def variant(a: str, b: str) -> bool:
    """אותה מילה בצורת מגדר או מספר אחרת: עייף/עייפה, תבוא/תבואי."""
    if a == b:
        return False
    if frozenset((a, b)) in _PAIRS:
        return True
    cut_a, cut_b = _PREFIX.sub("", a), _PREFIX.sub("", b)
    if (a[:len(a) - len(cut_a)] == b[:len(b) - len(cut_b)]
            and frozenset((cut_a, cut_b)) in _PAIRS):
        return True
    if min(len(a), len(b)) < 2 or a[0] != b[0]:
        return False
    # אותו שורש, וההבדל בסוף המילה בלבד. "עלי/עליי" הוא כתיב, לא מגדר
    if re.sub(r"[וי]", "", a) == re.sub(r"[וי]", "", b) and a[-1] == b[-1]:
        return False
    return _root(a) == _root(b) and len(_root(a)) >= 2


def _changes(old: str, new: str):
    a, b = words(old), words(new)
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for op, i, j, k, l in matcher.get_opcodes():
        if op != "equal":
            yield a[i:j], b[k:l]


def flips(old: str, new: str) -> bool:
    """האם הניסוח החדש הופך צורת זכר/נקבה/רבים שהייתה בשורה."""
    for gone, came in _changes(old, new):
        if any(variant(x, y) for x in gone for y in came):
            return True
    return False


def only_gender(old: str, new: str) -> bool:
    """האם השינוי הוא צורות מגדר בלבד, בלי לנסח מחדש.

    מותר גם להוסיף או להוריד כינוי ("תראה" ← "את תראי"), כי בעברית
    הוא חלק מהצורה. כל מילה אחרת שהתחלפה — ניסוח מחדש
    """
    pronouns = {"אתה", "את", "אתם", "אתן", "הוא", "היא", "הם", "הן"}
    touched = False
    for gone, came in _changes(old, new):
        left = [w for w in gone if w not in pronouns]
        right = [w for w in came if w not in pronouns]
        if len(left) != len(right):
            return False
        for x, y in zip(left, right):
            if not variant(x, y):
                return False
        touched = True
    return touched


def take(old: str, new: str) -> str:
    """מה מותר לקחת מתיקון מגדר: את הצורות, ולא ניסוח חדש.

    תיקון נקי עובר כמו שהוא. תיקון ששינה גם מילים אחרות — רק צורות
    המגדר שלו נכנסות לשורה הקיימת, והשאר נשאר כמו שהיה
    """
    if only_gender(old, new):
        return new
    swaps = [(x, y) for gone, came in _changes(old, new)
             if len(gone) == len(came)
             for x, y in zip(gone, came) if variant(x, y)]
    text, start = old, 0
    for x, y in swaps:
        found = re.compile(rf"(?<![א-ת]){re.escape(x)}(?![א-ת])").search(text, start)
        if found:
            text = text[:found.start()] + y + text[found.end():]
            start = found.start() + len(y)
    return text
