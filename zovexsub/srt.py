"""בניית קובץ SRT: תזמונים נקיים ופיצול שורות קריא בעברית."""
from __future__ import annotations

import bisect
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .stt import Segment

log = logging.getLogger(__name__)

# מילים שעדיף לא להשאיר בסוף שורה — הן פותחות את ההמשך
_OPENERS = {
    "של", "עם", "על", "אל", "את", "כי", "אם", "לא", "גם", "או", "כל", "זה",
    "אבל", "כדי", "לפני", "אחרי", "בתוך", "בגלל", "כמו", "יותר", "פחות",
    "אני", "אתה", "את", "הוא", "היא", "אנחנו", "אתם", "אתן", "הם", "הן",
}


@dataclass
class Cue:
    index: int
    start: float
    end: float
    text: str
    # תזמוני המילים של המקור, כפי שהתמלול מסר אותם. הם של שפת
    # המקור ולא של העברית — התרגום משנה את מספר המילים — ולכן אי
    # אפשר למפות מילה עברית לזמן. מה שכן אפשר, וזה העיקר: לדעת
    # היכן **לא** דיברו, ולהפיל כל חיתוך בשקט הזה ולא באמצע מילה
    words: list = field(default_factory=list)


# כמה מותר להזיז כתובית כדי להצמיד אותה לדיבור שזוהה.
#
# היה כאן מספר אחד, 25 שניות, בנימוק ש-Whisper עובד בחלונות של 30 שניות
# וחלון מלא מוזיקה מחזיר כתובית שמתחילה בתחילת החלון. הנימוק נכון לתמלול
# גולמי בלבד — אבל כשהתזמונים כבר מדויקים (יישור כפוי, או חותמות מילים
# מג'מיני) הוא הפך למסוכן: היתר להזיז כתובית נכונה עד 25 שניות הוא היתר
# לזרוק אותה למקום אחר בסרט בגלל טעות זיהוי אחת של ה-VAD.
#
# לכן שני ערכים, לפי מידת הדיוק של המקור
# מקדימים את הכתובית במעט כדי לא לחתוך את ההברה הראשונה
LEAD_IN = 0.12


def build_cues(segments: list[Segment], lines: list[str],
               speech: list[tuple[float, float]] | None = None,
               accurate: bool = False) -> list[Cue]:
    # zip עוצר ברשימה הקצרה, בשקט. אם התרגום חזר קצר ולו בשורה אחת,
    # כל הזנב של הסרט נעלם בלי שגיאה ובלי לוג — וזה נראה למשתמש
    # כמו "חור בכתוביות" שאי אפשר לאבחן. כאן זה נאמר, והרשימה
    # מרופדת כדי שהאובדן יהיה שורה אחת ולא כל מה שאחריה
    if len(lines) != len(segments):
        log.error("התרגום החזיר %d שורות מול %d סגמנטים — מרפדים "
                  "כדי לא לאבד את הזנב", len(lines), len(segments))
        lines = list(lines)[:len(segments)]
        lines += [""] * (len(segments) - len(lines))

    cues: list[Cue] = []
    for seg, hebrew in zip(segments, lines):
        text = (hebrew or "").strip()
        if not text:
            continue
        spoken = [(float(w.start), float(w.end))
                  for w in (getattr(seg, "words", None) or [])
                  if w.end > w.start]
        cues.append(Cue(0, seg.start, max(seg.end, seg.start + 0.3), text,
                        words=spoken))

    if speech:
        # קודם מתקנים שעון מוסט, ורק אחר כך מצמידים נקודתית. הסדר
        # ההפוך היה מצמיד כל כתובית לדיבור הלא נכון
        # סחיפה מתקדמת קודמת להיסט קבוע: כשהיא קיימת, היסט אחד לכל
        # הקובץ הוא ממילא הממוצע שלה ומשאיר את שני הקצוות שגויים
        base, rate, pivot = drift_fit(cues, speech)
        if rate:
            cues = apply_drift(cues, base, rate, pivot)
        else:
            drift = global_offset(cues, speech)
            # שתי מדידות, ומעדיפים את זו שאינה נבלעת ברעש. כשהן
            # חלוקות משמעותית, המדידה מתחילות הדיבור היא האמינה:
            # כל ערך בה הוא זוג אמיתי של אמירה וכתובית
            anchored = onset_offset(cues, speech)
            if abs(anchored - drift) >= config.OFFSET_MIN:
                log.warning("המדידות חלוקות: סריקה %.2fש מול תחילות "
                            "דיבור %.2fש — בוחרים בשנייה", drift, anchored)
                drift = anchored
            if abs(drift) >= config.OFFSET_MIN:
                log.warning("הכתוביות %s ב-%.2f שניות באופן שיטתי — מתוקן",
                            "מאחרות" if drift > 0 else "מקדימות", abs(drift))
                cues = apply_offset(cues, drift)
            else:
                log.info("אין היסט שיטתי בתזמונים (%.2fש)", drift)
        cues = _snap_to_speech(cues, speech, accurate)
    cues = trim_tail(cues)
    # נקודה בודדת או מקף אינם כתובית, והם צצו על המסך
    blank = drop_blank(cues)
    if blank:
        log.info("הוסרו %d כתוביות ריקות מתוכן", blank)
    cues = merge_short(cues)
    cues = _fix_timing(cues)
    # ההקדמה אחרונה, ובכוונה. היא מקטינה כל מרווח בין כתוביות, וקודם
    # לכן היא שינתה גם את החלטות המיזוג — תופעת לוואי שלא ביקשנו.
    # כאן היא נוגעת רק בתזמון הסופי.
    # LEAD_IN שבהצמדה חל על מיעוט הכתוביות בלבד, ולכן רוב הכתוביות
    # נשארו עם האיחור הקבוע של זיהוי הדיבור — וזה הדיליי שנראה בעין
    if config.SRT_LEAD > 0:
        cues = apply_lead(cues, config.SRT_LEAD)

    if speech:
        gaps = missed_speech(cues, speech)
        if gaps:
            lost = sum(end - begin for begin, end in gaps)
            where = " · ".join(f"{int(b) // 60}:{int(b) % 60:02d}"
                               for b, _ in gaps[:6])
            log.warning("%d קטעי דיבור ללא כתובית, %.0f שניות בסך הכל. "
                        "ראשונים: %s", len(gaps), lost, where)
        else:
            log.info("כל קטעי הדיבור שזוהו מכוסים בכתוביות")

    for i, cue in enumerate(cues, 1):
        cue.index = i
        cue.text = wrap(cue.text)
    return cues


def global_offset(cues: list[Cue], speech: list[tuple[float, float]]) -> float:
    """כמה שניות הכתוביות מאחרות או מקדימות באופן שיטתי.

    כתובית בודדת שזזה היא רעש; כולן שזזות יחד הן שעון שיצא מסנכרון —
    בדיוק מה שמשתמש חווה כ"הדובר אומר, ושלוש שניות אחר כך מופיעה
    הכתובית". הצמדה מקומית לא תתקן את זה, כי כולן מוסטות באותו שיעור.

    הגרסה הראשונה חיפשה לכל כתובית את תחילת הדיבור הקרובה אליה ולקחה
    את החציון. זה נשבר: כשההיסט גדול מחצי המרווח בין אמירות, "הקרובה
    ביותר" היא כבר האמירה הבאה, וההיסט יוצא בסימן הפוך. דיליי של שלוש
    שניות זוהה כהקדמה של שתיים, כלומר תיקון שמחמיר פי שניים.

    כאן נסרקים כל ההיסטים האפשריים בטווח, ונבחר זה שמיישר את המספר
    הגדול ביותר של כתוביות אל תחילת דיבור. אין "קרוב ביותר" ואין
    אליאסינג — רק ספירה.
    """
    if not cues or not speech:
        return 0.0
    onsets = sorted(a for a, _ in speech)
    starts = [c.start for c in cues]
    if len(starts) < config.OFFSET_MIN_SAMPLES:
        return 0.0

    def score(shift: float) -> int:
        hits = 0
        for value in starts:
            moved = value - shift
            position = bisect.bisect_left(onsets, moved)
            for near in onsets[max(0, position - 1):position + 1]:
                if abs(near - moved) <= config.OFFSET_TOLERANCE:
                    hits += 1
                    break
        return hits

    step = 0.05
    steps = int(config.OFFSET_SEARCH / step)
    scored = [(index * step, score(index * step))
              for index in range(-steps, steps + 1)]
    best_hits = max(hits for _, hits in scored)

    # כל היסט בתוך טווח הסבילות מיישר את אותן כתוביות ומקבל אותו
    # ניקוד, כך שהמנצחים יוצרים רמה שטוחה. בחירת הראשון שבה נתנה
    # תוצאה נמוכה מהאמת בדיוק ברוחב הסבילות; מרכז הרמה הוא ההיסט
    plateau = [shift for shift, hits in scored if hits == best_hits]
    best = plateau[len(plateau) // 2]

    # התיקון חייב להשתלם בבירור: גם לשפר מול היעדר תיקון, וגם ליישר
    # חלק משמעותי מהכתוביות. אחרת זו התאמה מקרית לרעש
    if best_hits < max(config.OFFSET_MIN_SAMPLES,
                       int(len(starts) * config.OFFSET_MIN_RATIO)):
        return 0.0
    if best_hits <= score(0.0):
        return 0.0
    return best


def missed_speech(cues: list[Cue], speech: list[tuple[float, float]]
                  ) -> list[tuple[float, float]]:
    """קטעי דיבור שזוהו באודיו ולא קיבלו שום כתובית.

    זה הסימפטום של "רעש סופה ברקע ואז אין כתוביות": זיהוי הדיבור שומע
    שמישהו מדבר, אבל התמלול לא הצליח להוציא מילים. בלי המדידה הזאת
    המקרה נראה למשתמש כמו כתובית חסרה אקראית, ואי אפשר לדעת אם מדובר
    בשתיקה אמיתית או בכישלון תמלול.

    המחקר מראה שניקוי רעש דווקא מעלה את שיעור השגיאות של מודלים
    מודרניים, ולכן הצעד הנכון הוא למדוד תחילה כמה באמת אבד.
    """
    if not speech:
        return []
    gaps = []
    for begin, end in speech:
        if end - begin < config.MISSED_MIN:
            continue
        covered = any(c.start < end and c.end > begin for c in cues)
        if not covered:
            gaps.append((begin, end))
    return gaps


def onset_offset(cues: list[Cue], speech: list[tuple[float, float]]
                 ) -> float:
    """ההיסט כפי שהוא נמדד מתחילות הדיבור, ולא מהכתוביות.

    ‏global_offset סורק כל כתובית ושואל אם היא קרובה לתחילת דיבור
    כלשהי. זה נשבר כשיש הרבה יותר כתוביות מתחילות דיבור: ה-VAD
    מוצא כ-200 קטעי דיבור ארוכים, ובתוכם 2000 כתוביות. לרוב
    המוחלט של הכתוביות אין בכלל תחילת־דיבור מתאימה — הן באמצע
    מונולוג — והן נספרות כרעש שמציף את המדד.

    כאן הכיוון הפוך: לכל תחילת דיבור מחפשים את הכתובית הקרובה
    ולוקחים את החציון. כל מדידה היא זוג אמיתי, ואין רעש להציף
    """
    if not cues or not speech:
        return 0.0
    starts = sorted(c.start for c in cues)
    deltas = []
    for begin, _ in speech:
        position = bisect.bisect_left(starts, begin)
        near = [s for s in starts[max(0, position - 1):position + 1]]
        if not near:
            continue
        closest = min(near, key=lambda s: abs(s - begin))
        gap = closest - begin
        # רק התאמות סבירות. כתובית במרחק חמש שניות מתחילת דיבור
        # אינה "הכתובית של אותה אמירה" אלא שכנה מקרית
        if abs(gap) <= config.OFFSET_SEARCH:
            deltas.append(gap)
    if len(deltas) < config.OFFSET_MIN_SAMPLES:
        return 0.0
    deltas.sort()
    middle = deltas[len(deltas) // 2]
    log.info("היסט מתחילות דיבור: חציון %.2fש מתוך %d התאמות",
             middle, len(deltas))
    return middle


def drift_fit(cues: list[Cue], speech: list[tuple[float, float]],
              ) -> tuple[float, float, float]:
    """מודד סחיפה שגדלה עם הזמן. מחזיר (היסט בציר, קצב לשנייה, ציר).

    ‏global_offset מחשב היסט קבוע אחד לכל הקובץ, וזה נכון כשכל
    הכתוביות מוסטות באותו שיעור. אבל כשההיסט **גדל** עם הזמן —
    שעון שרץ מעט מהר מדי — שיפט אחד מיישר את האמצע ומשאיר את שני
    הקצוות שגויים, והפער גדל ככל שהקובץ ארוך יותר.

    זה בדיוק מה שנצפה: פרק של 20 דקות נראה תקין וסרט של שעתיים
    מתפרק. כאן נמדד ההיסט בנפרד בתחילת הקובץ ובסופו, והישר שביניהם
    הוא הסחיפה. התיקון הוא ליניארי ולא קבוע
    """
    if not cues or not speech:
        return 0.0, 0.0, 0.0
    ordered = sorted(cues, key=lambda c: c.start)
    span = ordered[-1].start - ordered[0].start
    if (span < config.DRIFT_MIN_SPAN
            or len(ordered) < config.OFFSET_MIN_SAMPLES * 2):
        return 0.0, 0.0, 0.0

    cut = len(ordered) // 2
    early, late = ordered[:cut], ordered[cut:]
    first = global_offset(early, speech)
    second = global_offset(late, speech)

    def middle(group) -> float:
        return group[len(group) // 2].start

    t_one, t_two = middle(early), middle(late)
    if t_two - t_one < config.DRIFT_MIN_SPAN / 2:
        return 0.0, 0.0, 0.0

    change = second - first
    if abs(change) < config.DRIFT_MIN_CHANGE:
        # הפרש זעיר בין שני החצאים הוא רעש מדידה, לא סחיפה
        return 0.0, 0.0, 0.0
    rate = change / (t_two - t_one)
    if abs(rate) > config.DRIFT_MAX_RATE:
        log.warning("קצב סחיפה חריג (%.4f ש/ש) — מתעלמים", rate)
        return 0.0, 0.0, 0.0
    log.warning("סחיפה מתקדמת: %.2fש בתחילת הקובץ מול %.2fש בסופו "
                "(%.4f ש לכל שנייה) — מתוקן ליניארית", first, second, rate)
    return first, rate, t_one


def apply_drift(cues: list[Cue], base: float, rate: float,
                pivot: float) -> list[Cue]:
    """מזיז כל כתובית לפי ההיסט שלה עצמה, ולא לפי היסט אחד לכולן."""
    for cue in cues:
        shift = base + rate * (cue.start - pivot)
        length = max(0.05, cue.end - cue.start)
        cue.start = max(0.0, cue.start - shift)
        cue.end = cue.start + length
    return cues


def apply_lead(cues: list[Cue], seconds: float) -> list[Cue]:
    """מקדים כל כתובית במעט, בלי לדרוך על זו שלפניה.

    לא אותו דבר כמו תיקון היסט: שם מתקנים שעון שיצא מסנכרון, וכאן
    מפצים על הטיה ידועה וקבועה של זיהוי הדיבור, שמכריז על דיבור רק
    אחרי שהאנרגיה הצטברה. הסוף נשאר במקומו, כדי שהכתובית רק תופיע
    מוקדם יותר ולא תיעלם מוקדם יותר
    """
    # None ולא 0.0: לכתובית הראשונה אין שכנה לפניה, ורצפה של פער
    # הייתה דוחפת אותה קדימה בלי סיבה
    previous_end: float | None = None
    for cue in cues:
        floor = 0.0 if previous_end is None else previous_end + config.SRT_GAP
        cue.start = max(0.0, floor, cue.start - seconds)
        cue.end = max(cue.end, cue.start + config.SRT_MIN_DURATION)
        previous_end = cue.end
    return cues


def apply_offset(cues: list[Cue], seconds: float) -> list[Cue]:
    """מזיז את כל הכתוביות, בלי לחרוג מתחילת הסרטון."""
    for cue in cues:
        cue.start = max(0.0, cue.start - seconds)
        cue.end = max(cue.start + 0.05, cue.end - seconds)
    return cues


def _snap_to_speech(cues: list[Cue], speech: list[tuple[float, float]],
                    accurate: bool = False) -> list[Cue]:
    """מצמיד כל כתובית לדיבור שבאמת נשמע בתוכה.

    כתובית שמתחילה באמצע שקט נדחפת קדימה לרגע שבו הדיבור מתחיל, וסופה
    נמשך אחורה לרגע שבו הדיבור נגמר. בלי זה כתובית שהמודל מתח על פני
    שקט מופיעה שניות לפני שמישהו פותח את הפה.
    """
    limit = config.SNAP_ACCURATE if accurate else config.SNAP_RAW
    moved = 0
    shifts: list[float] = []
    for cue in cues:
        inside = [(a, b) for a, b in speech if b > cue.start + 0.05 and a < cue.end - 0.05]
        if not inside:
            continue
        first = max(0.0, inside[0][0] - LEAD_IN)
        last = inside[-1][1]

        # הכתובית מתחילה בתוך שקט — דוחפים אותה לרגע שהדיבור מתחיל
        if 0.15 < first - cue.start <= limit and first < cue.end - 0.3:
            log.debug("כתובית הוזזה מ-%.2f ל-%.2f", cue.start, first)
            shifts.append(first - cue.start)
            cue.start = first
            moved += 1
        # הכתובית נמשכת לתוך שקט — מושכים את סופה אחורה
        if 0.15 < cue.end - last <= limit and last > cue.start + 0.4:
            cue.end = last + 0.2

    # מדד ולא רק ספירה: הזזה ממוצעת גדולה היא סימן שה-VAD טועה, או
    # שהתזמונים גרועים — ובלי המספר הזה אי אפשר לדעת מי מהם
    if shifts:
        shifts.sort()
        log.info("הוצמדו %d מתוך %d כתוביות · תקרה %.1fש · "
                 "הזזה חציונית %.2fש · מרבית %.2fש",
                 moved, len(cues), limit,
                 shifts[len(shifts) // 2], shifts[-1])
    else:
        log.info("אף כתובית לא נזקקה להצמדה (תקרה %.1fש)", limit)
    return cues


# סימני סוף משפט. כשהחלק הראשון נגמר באחד מהם ושניהם קצרים, סביר
# שמדובר בשני דוברים ולא בהמשך אותו משפט
_ENDS = ".?!״\"'…"


def _two_speakers(first: str, second: str) -> bool:
    """האם שני החלקים נשמעים כמו חילופי דברים ולא כמשפט אחד שנחתך."""
    if not first or not second:
        return False
    return first.rstrip()[-1] in _ENDS and second.lstrip()[0] not in ",.?!…-"


def trim_tail(cues: list["Cue"]) -> list["Cue"]:
    """מסיר הזיות תמלול שנוצרות על הקרדיטים בסוף הסרט.

    מנועי תמלול ממציאים טקסט כשאין דיבור, ועל מוזיקת סיום הם מייצרים
    חתימות של אתרי כתוביות ומילים בודדות. בסרט שנבדק הדיאלוג נגמר
    ב-1:55:57 והקובץ נמשך עד 2:06 עם חמש שורות כאלה.

    הסימן המבחין אינו התוכן אלא הבידוד: בגוף הסרט הפער הגדול ביותר בין
    כתוביות היה 25 שניות, ואילו כל אחת מהשורות האלה ישבה אחרי שתיקה של
    73 עד 187 שניות. לכן הכלל הוא גיאומטרי ולא מילוני — אין רשימת
    ביטויים לתחזק, והוא עובד בכל שפה.
    """
    kept = list(cues)
    removed = []
    while len(kept) >= 2:
        if kept[-1].start - kept[-2].end < config.SRT_TAIL_GAP:
            break
        removed.append(kept.pop())
    if removed:
        log.warning("%d כתוביות בסוף הקובץ הוסרו כהזיות תמלול (מ-%s והלאה): %s",
                    len(removed), stamp(removed[-1].start),
                    " · ".join(r.text.replace("\n", " ")[:30] for r in reversed(removed)))
    return kept


def merge_short(cues: list["Cue"]) -> list["Cue"]:
    """מאחד כתוביות קצרות וצמודות ליחידת קריאה אחת.

    נמדד מול קובץ כתוביות מקצועי של שירות סטרימינג על אותו סרט: שם
    עשר כתוביות בלבד מתוך 1635 קצרות משנייה, ושלוש-עשרה אחוזים מהן
    מחזיקות שני דוברים עם מקף. אצלנו חמישה-עשר אחוזים ירדו מתחת
    לשנייה ואף כתובית לא איחדה דוברים.

    הסיבה היא ש-_fix_timing אינו יכול להאריך כתובית שהבאה אחריה
    מתחילה מיד — התקרה חוסמת אותו. הפתרון אינו לדחוס אלא לאחד, וזה
    בדיוק מה שהמקצוענים עושים בחילופי דברים מהירים.
    """
    if len(cues) < 2:
        return cues
    out: list[Cue] = []
    merged = 0
    for cue in cues:
        if not out:
            out.append(cue)
            continue
        last = out[-1]
        gap = cue.start - last.end
        short = (last.end - last.start) < config.SRT_MERGE_UNDER
        letters = len(last.text) + len(cue.text) + 1
        span = cue.end - last.start
        if (0 <= gap <= config.SRT_MERGE_GAP and short
                and letters <= config.SRT_MERGE_MAX_CHARS
                and span <= config.SRT_MERGE_MAX_SPAN):
            if _two_speakers(last.text, cue.text):
                # מקף לכל דובר, כמו בקובץ המקצועי
                last.text = f"- {last.text}\n- {cue.text}"
            else:
                last.text = f"{last.text}\n{cue.text}"
            last.end = cue.end
            merged += 1
            continue
        out.append(cue)
    if merged:
        log.info("אוחדו %d כתוביות קצרות ליחידות קריאה", merged)
    return out


def _fix_timing(cues: list[Cue]) -> list[Cue]:
    """מונע חפיפות, אוכף אורך מינימלי/מקסימלי ומנצל שקט כדי להאריך קריאה.

    המעבר הזה נכתב מחדש כי סדר הפעולות הקודם לא היה יציב: כל שלב דרס את
    קודמו. השלב האחרון, שתפקידו היה למנוע חפיפה, היה

        cue.end = max(cue.start + 0.3, nxt.start - 0.04)

    וכשהכתובית הבאה התחילה פחות מ-0.34 שנייה אחרי, הביטוי בחר דווקא את
    cue.start + 0.3 — שהוא גדול מ-nxt.start. כלומר השורה שאמורה הייתה
    למנוע חפיפה היא זו שיצרה אותה. בנוסף היא קבעה אורך של 0.3 שניות,
    הרבה מתחת למינימום, ובכך ביטלה את האכיפה שנעשתה שני שלבים קודם.

    עכשיו יש אילוץ קשיח אחד — לא לגעת בכתובית הבאה — ובתוכו נבחר הסוף
    הרצוי פעם אחת, במעבר יחיד ובלי דריסות.
    """
    gap = config.SRT_GAP
    dropped = 0
    out: list[Cue] = []
    for i, cue in enumerate(cues):
        nxt = cues[i + 1] if i + 1 < len(cues) else None
        # התקרה הקשיחה: לעולם לא נוגעים בכתובית הבאה
        ceiling = (nxt.start - gap) if nxt else float("inf")
        if ceiling <= cue.start:
            # הקלט עצמו חופף. אין מה להציל כאן בלי לדרוס את הבאה
            dropped += 1
            continue

        # מהירות קריאה, בתוך גבולות האורך. נמדד על התווים בלבד — שורה
        # שנשברה לשתיים לא נקראת לאט יותר בגלל תו המעבר
        letters = len(cue.text.replace("\n", " "))
        needed = letters / max(1.0, config.SRT_READ_SPEED)
        want = max(cue.end, cue.start + needed)
        want = min(want, cue.start + config.SRT_MAX_DURATION)
        want = max(want, cue.start + config.SRT_MIN_DURATION)

        cue.end = min(want, ceiling)
        out.append(cue)

    if dropped:
        log.warning("%d כתוביות הושמטו כי הן חפפו לחלוטין את הבאה אחריהן", dropped)
    return [c for c in out if c.end > c.start]


def _hard_wrap(words: list[str], limit: int) -> list[str]:
    """שבירה חמדנית שמבטיחה שאף שורה לא תחרוג מהרוחב.

    רשת הביטחון: קודם, כששום חלוקה מאוזנת לא נמצאה, הקוד החזיר את הטקסט
    כשורה אחת ארוכה — עד 84 תווים, פי שניים מהרוחב המותר. על המסך זה
    נחתך או נדחס.
    """
    lines: list[str] = []
    current = ""
    for word in words:
        while len(word) > limit:          # מילה בודדת ארוכה מהשורה
            if current:
                lines.append(current)
                current = ""
            lines.append(word[:limit])
            word = word[limit:]
        candidate = f"{current} {word}".strip()
        if len(candidate) <= limit:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def wrap(text: str) -> str:
    """פיצול לשתי שורות מאוזנות, עם העדפה לשבירה בפיסוק ולא באמצע ביטוי.

    שבירה שכבר קיימת בטקסט נשמרת. merge_short מפריד שני דוברים לשתי
    שורות עם מקפים, ואיחוד עיוור כאן היה מוחק את ההפרדה ומדביק את שני
    הדוברים לשורה אחת — בדיוק ההפך מהכוונה
    """
    if "\n" in text:
        limit = config.SRT_MAX_CHARS_PER_LINE
        kept = [" ".join(part.split()) for part in text.split("\n")]
        kept = [part for part in kept if part]
        # גם מספר השורות, ולא רק רוחבן. שבירה קיימת נשמרה כל עוד כל
        # שורה בנפרד נכנסה ברוחב — ולכן שלוש שורות קצרות עברו בשקט אל
        # הקובץ הסופי. נמדד על קובץ שנמסר למשתמש: שמונה כתוביות בנות
        # שלוש שורות, רובן באורך 30 תווים בלבד, שנכנסות היטב בשתיים
        if (kept and len(kept) <= config.SRT_MAX_LINES
                and all(len(part) <= limit for part in kept)):
            return "\n".join(kept)
        text = " ".join(kept)
    text = " ".join(text.split())
    limit = config.SRT_MAX_CHARS_PER_LINE
    if len(text) <= limit:
        return text

    words = text.split(" ")
    best, best_score = None, float("inf")
    for cut in range(1, len(words)):
        first = " ".join(words[:cut])
        second = " ".join(words[cut:])
        # שתי השורות חייבות להיכנס ברוחב. קודם נבדק כאן
        # limit * SRT_MAX_LINES, כלומר שורה שנייה של עד 84 תווים הוכשרה
        if len(first) > limit or len(second) > limit:
            continue
        score = abs(len(first) - len(second))
        if first.rstrip().endswith((",", ".", "!", "?", ":", "—", "–", ";")):
            score -= 25
        if words[cut - 1] in _OPENERS:
            score += 18
        if second.startswith(("ו", "ש")) and len(words[cut]) <= 3:
            score += 6
        if score < best_score:
            best, best_score = (first, second), score

    if best:
        return best[0] + "\n" + best[1]
    # אין חלוקה מאוזנת לשתי שורות: שוברים חמדנית. עדיף שלוש שורות
    # תקינות מאשר שורה אחת שחורגת מהמסך
    return "\n".join(_hard_wrap(words, limit))


def stamp(seconds: float) -> str:
    seconds = max(0.0, seconds)
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


# קולות שאינם מילים. האולפן אינו מכניס אותם לכתוביות כלל, ואצלנו
# הם הגיעו לקובץ — נמדד מול תרגום אולפן של אותו סרט: "Mm-mm" ו-
# "The" הופיעו אצלנו ובמקצועי אין שם כלום
FILLER = frozenset({
    "mm", "mmm", "hmm", "hmmm", "mhm", "uh", "uhh", "um", "umm",
    "ah", "ahh", "oh", "ohh", "er", "err", "huh", "hm",
    "אה", "אהה", "הא", "הו", "הוו", "ממ", "מממ", "הממ", "ההמ",
    "אהמ", "אמ", "אוו", "הם-הם", "ממ-ממ", "אה-הא",
})


def is_filler(text: str) -> bool:
    """האם כל הכתובית היא קולות בלבד, בלי אף מילה.

    שמרני בכוונה: נדרש שכל האסימונים יהיו ברשימה. "אה, מאיה?" הוא
    דיבור אמיתי ונשאר, ורק "אה." לבדו יורד
    """
    bare = re.sub(r"[.,!?…\-־:;\"'\u201c\u201d()\[\]]+", " ", (text or "").replace("\n", " "))
    words = [w for w in bare.lower().split() if w]
    if not words:
        return True
    return all(w in FILLER for w in words)


# מילות תפקוד אנגליות שנשארו לבדן. "The" לבדו אינו שורת דיאלוג
# אלא שבר שהתמלול תפס — נמדד מול תרגום אולפן, שבאותו רגע ריק
STRAY = frozenset({
    "the", "a", "an", "and", "of", "to", "is", "it", "so", "but",
    "or", "in", "on", "at", "for", "that", "this", "i", "you",
})


def is_stray(text: str) -> bool:
    """מילת תפקוד אנגלית בודדה, בלי שום עברית סביבה."""
    bare = re.sub(r"[.,!?…\-־:;\"'()\[\]]+", " ", (text or "").replace("\n", " "))
    words = [w for w in bare.lower().split() if w]
    if not words or len(words) > 1:
        return False
    if re.search(r"[א-ת]", text or ""):
        return False
    return words[0] in STRAY


def drop_filler(cues: list["Cue"]) -> int:
    """מוחק כתוביות שהן קולות בלבד או שבר מילה. מחזיר כמה נמחקו."""
    gone = 0
    for cue in list(cues):
        if is_filler(cue.text) or is_stray(cue.text):
            gone += 1
            cues.remove(cue)
    return gone


def drop_echoes(cues: list["Cue"], window: float = 3.0) -> int:
    """מוחק כתובית שחוזרת על קודמתה. מחזיר כמה נמחקו.

    אותו דיבור שתומלל פעמיים מגיע לכאן כשתי כתוביות סמוכות עם אותו
    טקסט, בהפרש של כשנייה. נמדד בקובץ שנמסר למשתמש: 26 כאלה מתוך
    648. הוא ראה את זה כ"מילים שחוזרות על עצמן".

    השוואה רק לשכנה הקרובה ובחלון זמן קצר, בכוונה: דיאלוג חוזר על
    מילים לגמרי כדרך שגרה — "כן." של דמות אחת ו"כן." של אחרת,
    דקות זו מזו, הן שתי כתוביות נכונות
    """
    def bare(text: str) -> str:
        return " ".join((text or "").replace("\n", " ").split()).strip(" -—")

    gone = 0
    index = 1
    while index < len(cues):
        before, now = cues[index - 1], cues[index]
        if now.start - before.end > window:
            index += 1
            continue
        first, second = bare(before.text), bare(now.text)
        if not first or not second:
            index += 1
            continue
        same = first == second
        # הכלה נחשבת רק בטקסט ממשי. "כן." בתוך "כן, בסדר" הוא
        # צירוף מקרים נפוץ ולא כפילות
        inside = (len(min(first, second, key=len)) >= 10
                  and (first in second or second in first))
        if not (same or inside):
            index += 1
            continue
        # נשמרת הארוכה מבין השתיים, עם טווח הזמן המאוחד
        keep, drop = ((before, now) if len(first) >= len(second)
                      else (now, before))
        keep.start = min(before.start, now.start)
        keep.end = max(before.end, now.end)
        cues[index - 1] = keep
        cues.pop(index)
        gone += 1
    return gone


# כתובית שמשכה פחות מזה אינה נקראת בכלל. נמדד בקובץ של הבוט: 271
# כתוביות של 10 עד 230 מילישניות, ורובן צמודות לשכנה ולכן לא יכולות
# להתארך. הפתרון אינו להאריך אלא לאחד לשכנה
SLIVER = 0.25


def absorb_slivers(cues: list["Cue"]) -> int:
    """מאחד כתוביות זעירות לשכנה הקרובה, כשזה נכנס בתקרות.

    נכנס לפני השלב שמאריך כתוביות קצרות. זה מה שחסר שם: כתובית שהבאה
    מתחילה מיד אינה יכולה להתארך, ונשארת על המסך 10 מילישניות.
    """
    if len(cues) < 2:
        return 0
    absorbed = 0
    index = 0
    while index < len(cues):
        cue = cues[index]
        if cue.end - cue.start >= SLIVER or not (cue.text or "").strip():
            index += 1
            continue
        target = None
        # קודם הקודמת, כי היא כבר מוצגת ואין מה לחכות לה
        if index > 0:
            before = cues[index - 1]
            gap = cue.start - before.end
            if (0 <= gap <= config.SRT_MERGE_GAP
                    and len(before.text) + len(cue.text) + 1
                    <= config.SRT_MERGE_MAX_CHARS
                    and cue.end - before.start <= config.SRT_MERGE_MAX_SPAN):
                target = index - 1
        if target is None and index + 1 < len(cues):
            after = cues[index + 1]
            gap = after.start - cue.end
            if (0 <= gap <= config.SRT_MERGE_GAP
                    and len(after.text) + len(cue.text) + 1
                    <= config.SRT_MERGE_MAX_CHARS
                    and after.end - cue.start <= config.SRT_MERGE_MAX_SPAN):
                target = index + 1
        if target is None:
            # לא נכנסת בשום שכנה: נשארת, והשלב שמאריך יעשה מה שהוא יכול
            index += 1
            continue
        keep = cues[target]
        keep.text = (f"{keep.text}\n{cue.text}" if target < index
                     else f"{cue.text}\n{keep.text}")
        keep.start = min(keep.start, cue.start)
        keep.end = max(keep.end, cue.end)
        del cues[index]
        absorbed += 1
        index = max(0, target if target < index else target - 1)
    return absorbed


def finalize(cues: list["Cue"], fps: float = 24.0) -> dict:
    """מעבר אחרון לפני הכתיבה לקובץ. מחזיר מה תוקן.

    ‏render כותב את cue.text כמו שהוא, והעטיפה לשתי שורות קורית פעם
    אחת בלבד ב-build_cues. כל מה שרץ אחרי זה — פיצול כתוביות ארוכות,
    סגירת מרווחים, הצמדה לחיתוכים, ריפוד תרגום חסר — משנה טקסט וזמנים
    ואיש לא בדק אותם שוב.

    נמדד על קובץ אמיתי שנמסר למשתמש, 1778 כתוביות: שורה אחת באורך
    שלילי, חמש מתחת למינימום, ארבע-עשרה מעל המקסימום, שמונה בנות שלוש
    שורות ו-31 שורות שחרגו מ-42 תווים. כולן עברו את כל הבדיקות
    שבדרך, כי הבדיקות רצו לפני השלבים ששברו אותן.

    השלב הזה הוא השער האחרון, והוא מניח שכל מה שלפניו עלול להיות שבור
    """
    frame = 1.0 / max(1.0, fps)
    gap = max(config.SRT_GAP, 2 * frame)
    fixed = {"ריקות": 0, "שורות": 0, "קצרות": 0, "ארוכות": 0, "הפוכות": 0,
             "כפולות": 0, "קולות": 0, "מוזגו": 0, "זעירות": 0}

    fixed["כפולות"] = drop_echoes(cues)
    fixed["קולות"] = drop_filler(cues)
    # לפני כל מה שמאריך: כתובית זעירה שאין לה מקום להתארך נכנסת לשכנה
    fixed["זעירות"] = absorb_slivers(cues)

    # כתובית שאינה נכנסת בשתי שורות מפוצלת, ולא נדחסת לשלוש. ‏wrap
    # לבדו נופל כאן ל-_hard_wrap ומייצר שורה שלישית
    split_overlong(cues, fps)
    # ואחריו פיצול לפי זמן: כתובית שנכנסת ברוחב אבל מחזיקה כמה
    # משפטים על פני שניות ארוכות מציגה לצופה דבר שטרם נאמר
    fixed["מוזגו"] = split_long_cues(cues, fps)

    kept: list[Cue] = []
    for cue in cues:
        if not any(ch.isalnum() for ch in (cue.text or "")):
            fixed["ריקות"] += 1
            continue
        if cue.end <= cue.start:
            # סוף לפני התחלה. הכתובית אינה ניתנת להצגה, ונותנים לה
            # את המינימום במקום לזרוק את הטקסט
            fixed["הפוכות"] += 1
            cue.end = cue.start + config.SRT_MIN_DURATION
        wrapped = wrap(cue.text)
        if wrapped != cue.text:
            fixed["שורות"] += 1
            cue.text = wrapped
        kept.append(cue)

    for index, cue in enumerate(kept):
        nxt = kept[index + 1] if index + 1 < len(kept) else None
        roof = (nxt.start - gap) if nxt else float("inf")
        span = cue.end - cue.start
        # התקרה האמיתית היא זמן הקריאה ועוד שהייה, ולא שבע שניות
        # קשיחות. מקטע תמלול ארוך למשפט קצר השאיר מילה אחת על המסך
        # שבע שניות — נמדד מול קובץ רשמי שבו אין אף כתובית כזאת
        letters = len(cue.text.replace("\n", " "))
        needed = min(config.SRT_MAX_DURATION,
                     max(config.SRT_MIN_DURATION,
                         letters / max(1.0, config.SRT_READ_SPEED)
                         + config.SRT_LINGER))
        if span > needed:
            cue.end = cue.start + needed
            fixed["ארוכות"] += 1
        elif span < config.SRT_MIN_DURATION:
            # מאריכים עד המינימום, אבל לעולם לא על חשבון הבאה
            want = min(cue.start + config.SRT_MIN_DURATION, roof)
            if want > cue.end:
                cue.end = want
                fixed["קצרות"] += 1
        # רק חפיפה אמיתית נחתכת. חיתוך לשם שמירת מרווח קיצר כתוביות
        # תקינות אל מתחת למינימום — נמדד כקפיצה מחמש קצרות ל-145
        if nxt and cue.end > nxt.start:
            cue.end = max(cue.start + frame, roof)

    cues[:] = kept
    for position, cue in enumerate(cues, start=1):
        cue.index = position
    return {name: count for name, count in fixed.items() if count}


def render(cues: list[Cue]) -> str:
    blocks = [
        f"{cue.index}\n{stamp(cue.start)} --> {stamp(cue.end)}\n{cue.text}"
        for cue in cues
    ]
    return "\n\n".join(blocks) + "\n"


# סדר הניסיונות לפענוח קובץ כתוביות. BOM קודם, אחר כך UTF-8, ורק
# אז הקידודים הישנים של עברית ומערב אירופה
ENCODINGS = ("utf-8-sig", "utf-8", "cp1255", "iso-8859-8", "cp1252", "latin-1")


def read_subtitle(path: "Path") -> str:
    """קורא קובץ כתוביות בכל קידוד סביר.

    קובצי כתוביות בעברית מופצים לרוב ב-cp1255 ולא ב-UTF-8 — כך הגיע
    גם קובץ מקצועי שנבדק כאן. קריאה עיוורת כ-UTF-8 נכשלת עליהם
    בשגיאה שאינה אומרת דבר למשתמש: "codec can't decode byte 0xbb".

    latin-1 אחרון ברשימה בכוונה: הוא לעולם אינו נכשל, ולכן הוא רשת
    ביטחון שמבטיחה שתמיד יוחזר טקסט כלשהו ולא תיזרק שגיאה
    """
    raw = path.read_bytes()
    for name in ENCODINGS:
        try:
            text = raw.decode(name)
        except (UnicodeDecodeError, LookupError):
            continue
        if name not in ("utf-8-sig", "utf-8"):
            log.info("קובץ הכתוביות פוענח כ-%s ולא כ-UTF-8", name)
        return text
    return raw.decode("latin-1", "replace")


def normalize(source: "Path", target: "Path") -> "Path":
    """כותב עותק ב-UTF-8, כדי שכל מי שקורא אחריו לא יצטרך לנחש."""
    target.write_text(read_subtitle(source), encoding="utf-8")
    return target


_TIMING_LINE = re.compile(
    r"^\s*\d{1,2}:\d{2}:\d{2}(?:[,.]\d{1,3})?\s*-->\s*"
    r"\d{1,2}:\d{2}:\d{2}(?:[,.]\d{1,3})?")


def parse(text: str) -> list[Cue]:
    """קורא קובץ SRT בחזרה לרשימת כתוביות.

    עובר שורה-שורה, וכל שורת זמנים פותחת כתובית חדשה — גם כשאין לפניה
    שורה ריקה. קובץ ערבי (באטמן, 2026) הגיע עם שורה שכל כולה סימן
    כיוון במקום שורה ריקה: היא לא נראית ריקה, ולכן החלוקה לפי שורות
    ריקות הדביקה 11 כתוביות לקודמות להן, והמספר וחותמת הזמן של הבאה
    נכנסו לטקסט ותורגמו ("141 58973 00975"). מספר הכתובית — השורה
    שלפני שורת הזמנים — אינו חלק מהטקסט
    """
    cues: list[Cue] = []
    times: tuple[float, float] | None = None
    body: list[str] = []

    def flush() -> None:
        if times is None:
            return
        rows = [row for row in body if row.translate(_BIDI).strip()]
        joined = "\n".join(rows).strip()
        if joined:
            cues.append(Cue(len(cues) + 1, times[0], times[1], joined))

    for line in text.replace("\r", "").split("\n"):
        bare = line.translate(_BIDI).strip()
        if _TIMING_LINE.match(bare):
            while body and not body[-1].translate(_BIDI).strip():
                body.pop()
            if body and body[-1].translate(_BIDI).strip().isdigit():
                body.pop()
            flush()
            body = []
            try:
                left, right = bare.split("-->")[:2]
                times = (_seconds(left), _seconds(right.split()[0]))
            except (ValueError, IndexError):
                times = None
        elif times is not None:
            body.append(line)
    flush()
    return cues


def _seconds(stamp: str) -> float:
    stamp = stamp.strip().replace(".", ",")
    hours, minutes, rest = stamp.split(":")
    secs, _, millis = rest.partition(",")
    return int(hours) * 3600 + int(minutes) * 60 + int(secs) + int(millis or 0) / 1000


def slice_file(source: Path, start: float, end: float, dst: Path) -> Path:
    """עותק של הכתוביות לקטע אחד, מוזז כך שהקטע מתחיל בזמן אפס."""
    return slice_cues(parse(read_subtitle(source)), start, end, dst)


def slice_cues(cues: list[Cue], start: float, end: float, dst: Path) -> Path:
    """כמו slice_file, מכתוביות שכבר נקראו. הצריבה המקבילית קוראת את
    הקובץ פעם אחת ולא פעם לכל קטע [BIG_SUB_GUARD]"""
    kept: list[Cue] = []
    for cue in cues:
        if cue.end <= start or cue.start >= end:
            continue
        kept.append(Cue(
            index=len(kept) + 1,
            start=max(0.0, cue.start - start),
            end=min(end, cue.end) - start,
            text=cue.text,
        ))
    # קטע בלי שום כתובית הוא מצב רגיל לגמרי — שתי דקות של שקט, מוזיקה או
    # קרדיטים. אבל מסנן הכתוביות של ffmpeg מסרב לפתוח קובץ בגודל אפס
    # ("Unable to open"), והקטע היה מפיל את כל הצריבה המקבילית חזרה
    # לתהליך יחיד. כתובית ריקה בת אלפית שנייה פותרת את זה ולא נראית
    if not kept:
        kept = [Cue(index=1, start=0.0, end=0.001, text=" ")]
    dst.write_text(render(kept), encoding="utf-8")
    return dst


def _fits(text: str) -> bool:
    """האם הטקסט נכנס בשתי שורות ברוחב המותר."""
    return wrap(text).count("\n") < config.SRT_MAX_LINES


def _pieces(words: list[str]) -> list[str]:
    """חותך לקטעים, כשכל אחד הוא הארוך ביותר שנכנס בשתי שורות.

    חמדני ובכוונה: קטע ראשון מלא ככל האפשר משאיר פחות קטעים, וכל קטע
    נוסף הוא עוד הבהוב על המסך. השבירה מועדפת על פיסוק — שם הדובר
    עוצר ממילא, ולכן החיתוך אינו מורגש
    """
    out: list[str] = []
    rest = list(words)
    while rest:
        cut = len(rest)
        while cut > 1 and not _fits(" ".join(rest[:cut])):
            cut -= 1
        # אם יש פיסוק מעט לפני הסוף, עדיף לשבור שם
        for back in range(cut, max(1, cut - 4), -1):
            if rest[back - 1].rstrip().endswith((",", ".", "!", "?", ":", ";")):
                cut = back
                break
        out.append(" ".join(rest[:cut]))
        rest = rest[cut:]
    return out


def drop_blank(cues: list["Cue"]) -> int:
    """מסיר כתוביות שאין בהן אות או ספרה. מחזיר כמה הוסרו.

    כתובית שכל תוכנה נקודה, מקף או סימן בודד אינה טקסט — היא שארית
    של תמלול שלא זיהה דיבור, או של סימן פיסוק שנותר לבדו אחרי ניקוי.
    על המסך היא נראית כמו נקודה שצצה משום מקום, ודווח בדיוק כך
    """
    keep = [cue for cue in cues
            if any(ch.isalnum() for ch in (cue.text or ""))]
    removed = len(cues) - len(keep)
    if removed:
        cues[:] = keep
        for position, cue in enumerate(cues, start=1):
            cue.index = position
    return removed


# סוף משפט. הפיצול נעשה כאן בלבד, ולכן לעולם לא באמצע מילה —
# נמדד אצל המשתמש: "הוא חותך בחצי של מילה בשורה שהייתה תקינה"
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def hush_middle(cue: "Cue") -> tuple[float, float]:
    """רוחב השקט הגדול ביותר בתוך הכתובית, ואמצעו בשניות.

    ‏widest_hush מחזיר רק את הרוחב, ולכן הוא יכול להחליט **אם** לפצל
    אבל לא **איפה**. כשאין סימן פיסוק בטקסט אין גבול משפט לחתוך בו,
    והשקט עצמו הוא הגבול היחיד שקיים — הוא בא מתזמוני המילים של
    המקור ולא מניחוש
    """
    spoken = sorted((float(a), float(b)) for a, b in (cue.words or [])
                    if float(b) > float(a))
    best, mid = 0.0, 0.0
    for (_, left), (right, _) in zip(spoken, spoken[1:]):
        if right - left > best:
            best, mid = right - left, (left + right) / 2
    return best, mid


# תגיות שכתוביות אוטומטיות של יוטיוב נושאות בתוך הטקסט: חותמת זמן
# לכל מילה, ותגיות צבע של WebVTT
_INLINE_TIME = re.compile(r"<\d{2}:\d{2}:\d{2}[.,]\d{3}>")
_VTT_TAG = re.compile(r"</?c[^>]*>|</?v[^>]*>|</?i>|</?b>|</?u>")


def clean_auto_captions(cues: list["Cue"]) -> int:
    """מנקה את מה שכתוביות אוטומטיות של יוטיוב נושאות איתן.

    שתי בעיות, ושתיהן היו נכנסות ישר לתרגום:

    האחת, חותמת זמן לכל מילה בתוך הטקסט עצמו. המודל היה מתרגם אותן
    או נחנק מהן, ובכל מקרה הן מופיעות על המסך.

    השנייה, חזרה מתגלגלת: יוטיוב מציגה כתובית אוטומטית כשתי שורות
    שנעות מלמטה למעלה, ולכן כל כתובית חוזרת על השורה האחרונה של
    קודמתה. בלי ניקוי כל משפט מתורגם פעמיים ומופיע פעמיים.

    מחזיר כמה כתוביות שונו
    """
    touched = 0
    previous = ""
    for cue in cues:
        was = cue.text
        text = _INLINE_TIME.sub("", cue.text)
        text = _VTT_TAG.sub("", text).replace(">>", " ")
        lines = [" ".join(line.split()) for line in text.splitlines()
                 if line.strip()]
        # השורה שכבר הוצגה בכתובית הקודמת אינה מוצגת שוב
        if previous and lines and lines[0] == previous:
            lines = lines[1:]
        if lines:
            previous = lines[-1]
        cue.text = "\n".join(lines)
        if cue.text != was:
            touched += 1
    return touched


_VTT_TIME = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*"
    r"(\d{2}):(\d{2}):(\d{2})[.,](\d{3})")


def unroll_vtt(text: str) -> list["Cue"]:
    """קורא VTT של כתוביות אוטומטיות מיוטיוב, שורה אחת לכל משפט שנאמר.

    יוטיוב מציגה כתובית אוטומטית כשתי שורות מתגלגלות: בכל כתובית
    השורה העליונה היא מה שכבר נאמר, והתחתונה היא מה שנאמר עכשיו.
    ביניהן יש כתובית של 10 מילישניות שרק מקבעת את המסך.

    עד כה ביקשנו מ-yt-dlp להמיר ל-SRT, וזה הרס את התזמון. אחרי שתיקה
    השורה העליונה היא רווח בודד, וב-SRT שורה ריקה מסיימת את הכתובית —
    ולכן הכתובית שבה המשפט באמת נאמר נעלמה, והמשפט שרד רק בכתובית
    של 10 המילישניות שאחריה. נמדד בקובץ של המשתמש: 271 כתוביות כאלה,
    כולן צמודות לבאה, וכל אחת מהן הופיעה אחרי שהמשפט כבר נגמר.

    כאן כל שורה מקבלת את הזמן של הכתובית שבה היא מופיעה **בפעם
    הראשונה**, כלומר הזמן שבו היא נאמרה
    """
    out: list[Cue] = []
    shown: list[str] = []
    # ‫רק שורה ריקה **לגמרי** מפרידה. שורה של רווח בודד היא חלק
    # מהכתובית — זו בדיוק המלכודת שהפילה את ההמרה ל-SRT
    for block in re.split(r"\n\n+", text.replace("\r", "")):
        rows = block.split("\n")
        at = next((i for i, row in enumerate(rows)
                   if _VTT_TIME.search(row)), None)
        if at is None:
            continue
        m = _VTT_TIME.search(rows[at])
        nums = [int(x) for x in m.groups()]
        start = nums[0] * 3600 + nums[1] * 60 + nums[2] + nums[3] / 1000
        end = nums[4] * 3600 + nums[5] * 60 + nums[6] + nums[7] / 1000
        lines = []
        for row in rows[at + 1:]:
            row = _VTT_TAG.sub("", _INLINE_TIME.sub("", row))
            # ">>" הוא הסימן של יוטיוב לחילוף דובר, לא טקסט
            row = row.replace("&gt;&gt;", " ").replace(">>", " ")
            row = " ".join(row.replace("&nbsp;", " ").split())
            if row:
                lines.append(row)
        fresh = [line for line in lines if line not in shown]
        # מה שמוצג עכשיו הוא מה שהכתובית הבאה עלולה לחזור עליו
        shown = lines or shown
        if not fresh:
            continue
        said = " ".join(fresh)
        if out and end - start <= 0.05:
            # כתובית קיבוע שבכל זאת הביאה טקסט חדש: אין לה זמן משלה
            out[-1].text = f"{out[-1].text} {said}"
            continue
        out.append(Cue(index=len(out) + 1, start=start, end=end, text=said))
    return out


def backfill_slivers(cues: list["Cue"]) -> int:
    """מחזיר לכתובית זעירה את הזמן שבו המשפט שלה באמת נאמר.

    רשת ביטחון לקובץ SRT שכבר עבר את ההמרה ההורסת (ראו unroll_vtt):
    המשפט נאמר **לפני** הכתובית הזעירה, ברווח שנפתח לפניה. לכן היא
    נמתחת אחורה אל תוך הרווח, ולא קדימה ולא אל השכנה
    """
    moved = 0
    for index, cue in enumerate(cues):
        if cue.end - cue.start > 0.05 or not (cue.text or "").strip():
            continue
        floor = cues[index - 1].end + 0.05 if index else 0.0
        room = cue.start - floor
        if room < 0.5:
            continue
        letters = len(cue.text.replace("\n", " "))
        want = max(config.SRT_MIN_DURATION,
                   letters / max(1.0, config.SRT_READ_SPEED) + 0.5)
        cue.end = cue.start
        cue.start = max(floor, cue.start - min(room, want))
        moved += 1
    return moved


# הנקודתיים שאחרי התיאור ("[whispers]: ...") הולכות איתו
_SDH_SOUND = re.compile(r"(?:\[[^\]]*\]|\([^)]*\))\s*:?")
# רק אותיות גדולות, כמו שכתוביות SDH כותבות שם דובר. "Note that:"
# הוא חלק מהמשפט ולא שם — נמדד בבדיקה, שם הוא נמחק בטעות
_SDH_LABEL = re.compile(r"(^|(?<=-)\s*)[A-Z][A-Z .'\-]{1,24}:\s+")
_NOTES_ONLY = re.compile(r"^[\s♪♫#\-–—.…]*$")
# בכתוביות בערבית (גם של אמזון ונטפליקס) הסוגריים מסמנים **שם**:
# "(أشرف)", "ابنة (طيفون)". מחיקתם כתיאור צליל העלימה מהתרגום 64 פעמים
# את "אשרף" בפרק אחד, וכתוביות שכל כולן שם יצאו ריקות. סוגריים עם
# אותיות ערביות נפתחים, והשם נשאר
_ARABIC = re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]")
# סימני כיוון (RLE בראש כל שורה בערבית) — בלתי נראים, ולכן כתובית
# שנשאר בה רק סימן כזה נראית ריקה אבל לא נמחקת, ומגיעה לתרגום כ"‫"
_BIDI = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d"
                               "\u202e\u2066\u2067\u2068\u2069"), None)


def _sound(match: re.Match) -> str:
    text = match.group(0)
    if text.startswith("(") and _ARABIC.search(text):
        close = text.index(")")
        return text[1:close] + text[close + 1:]
    return " "


def strip_sdh(cues: list["Cue"]) -> int:
    """מסיר מכתוביות לכבדי שמיעה את מה שכתוביות רגילות אינן נושאות.

    תיאורי צליל בסוגריים, תווים בלי מילים, ושם הדובר לפני השורה.
    נמדד בקובץ של המשתמש, סרט באנגלית: 388 מתוך 1664 כתוביות — 23% —
    היו תיאור צליל בלבד, ועוד 42 נשאו שם דובר. מילות שיר נשארות.

    רץ על המקור, לפני התרגום: מה שהוסר כאן לא נשלח למודל ולא חוזר
    """
    removed = 0
    kept: list[Cue] = []
    for cue in cues:
        rows = []
        for row in (cue.text or "").translate(_BIDI).split("\n"):
            row = _SDH_SOUND.sub(_sound, row)
            row = _SDH_LABEL.sub(r"\1", row)
            # מקף שנשאר בלי דובר אחריו ("-[grunts] -Hello")
            row = re.sub(r"-\s*(?=-)|-\s*$", " ", row)
            row = " ".join(row.split())
            if row and not _NOTES_ONLY.match(row):
                rows.append(row)
        if len(rows) == 1:
            # נשאר דובר אחד: המקף שלו כבר אינו מסמן דו-שיח
            parts = [x.strip() for x in re.split(r"\s+-\s*(?=\S)", rows[0])]
            if len([x for x in parts if x.strip("- ")]) <= 1:
                rows[0] = rows[0].lstrip("- ").strip()
        text = "\n".join(rows)
        if text != cue.text:
            removed += 1
        if text:
            cue.text = text
            kept.append(cue)
    cues[:] = kept
    for position, cue in enumerate(cues, start=1):
        cue.index = position
    return removed


# קרדיט של מתרגם או מסנכרן שבא בתוך קובץ הכתוביות שהמשתמש הביא:
# "تَرْجَمَة وتَعْدِيل مُحمَّد طَالِب" (באטמן, 2026) תורגם ל"תרגום ועריכה:
# מוחמד טאלב" ונצרב על הסרט. הניקוד הערבי מוסר לפני ההתאמה — בלעדיו
# המילה "ترجمة" לא מזוהה. בקצוות הקובץ מספיקה מילת הקרדיט בראש השורה;
# באמצע הסרט רק קרדיט מפורש — "ترجمة: ..." עם נקודתיים, או כינוי ברשת
# ("tik tok: dexter90") — כדי ששורת דיאלוג על "תרגום" לא תימחק. באותו
# קובץ הופיע קרדיט שני בדקה 36, בהפסקה שבין שתי סצנות
_TASHKEEL = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_CREDIT_WORD = (r"(?:ترجمة|ترجمه|تعديل|تنسيق|مزامنة|ضبط\s+التوقيت|تدقيق|"
                r"תרגום|תורגם|סנכרון|סונכרן|עריכה)")
_CREDIT = re.compile(
    r"^[\W_]*(?:" + _CREDIT_WORD + r"|translat\w*\s+by|subtitles?\s+(?:by|from)|"
    r"sync\w*\s+(?:and|&|by)|corrected\s+by|ripped\s+by|הובא\s+על\s+ידי)",
    re.IGNORECASE)
_CREDIT_STRICT = re.compile(
    r"^[\W_]*(?:" + _CREDIT_WORD + r"(?:\s+(?:و|ו)\S+)?\s*:|"
    r"translated\s+by|subtitles?\s+by|sync\w*\s+(?:and|&)\s+correct)",
    re.IGNORECASE)
_HANDLE = re.compile(
    r"https?://|www\.|t\.me/|(?:tik\s?tok|instagram|insta|telegram|"
    r"facebook|twitter|youtube|טיקטוק|אינסטגרם|טלגרם)\s*[:@]",
    re.IGNORECASE)
_AD = re.compile(r"\.(?:com|net|org|to|me|tv)\b", re.IGNORECASE)
CREDIT_EDGE = 4


def strip_credits(cues: list["Cue"]) -> int:
    """מוחק קרדיטים של מתרגמים ופרסומות מקובץ שהובא."""
    edge = set(range(min(CREDIT_EDGE, len(cues))))
    edge |= set(range(max(0, len(cues) - CREDIT_EDGE), len(cues)))
    doomed = set()
    for position, cue in enumerate(cues):
        text = _TASHKEEL.sub("", (cue.text or "").translate(_BIDI))
        flat = " ".join(text.split())
        if len(flat) > 90:
            continue
        if _CREDIT_STRICT.match(flat) or _HANDLE.search(flat):
            doomed.add(position)
        elif position in edge and (_CREDIT.match(flat) or _AD.search(flat)):
            doomed.add(position)
    if doomed:
        cues[:] = [cue for i, cue in enumerate(cues) if i not in doomed]
        for position, cue in enumerate(cues, start=1):
            cue.index = position
    return len(doomed)


def untangle(cues: list["Cue"]) -> int:
    """מסדר לפי זמן וחותך חפיפות בין כתוביות סמוכות בקובץ שהובא.

    באותו קובץ ערבי עשר כתוביות התחילו לפני שהקודמת נגמרה, ושתיהן
    הוצגו יחד, זו מעל זו. נקודת ההתחלה של כל כתובית — הדבר המדויק
    בקובץ — לא זזה; רק סוף הקודמת מתקצר עד תחילת הבאה
    """
    cues.sort(key=lambda cue: cue.start)
    fixed = 0
    for cue, nxt in zip(cues, cues[1:]):
        if cue.end > nxt.start and nxt.start - cue.start >= 0.3:
            cue.end = nxt.start
            fixed += 1
    for position, cue in enumerate(cues, start=1):
        cue.index = position
    return fixed


_TURN = re.compile(r"\s+(?:/\s*|-\s*(?=\S))")


# ── [HOUSE_STYLE] מה שתוקן ידנית בכל קובץ מחדש ─────────────────────────
#
# נמדד על שבעה סרטים שתוקנו ביד מול הטיוטה של הבוט (10,846 כתוביות):
#   166 כתוביות של דובר אחד שהתחילו במקף ("-טוב, את...") — 152 תוקנו
#    86 מקף בלי רווח בתחילת שורה של דיאלוג ("-כן") — 83 תוקנו
#    30 גמגום עם מקף ("אבל - אבל") — 26 הפכו לשלוש נקודות
#    46 "הכל" — כתיב מלא תקני הוא "הכול"
# כל אחד מהם הוא כלל מכני, ולכן הוא כאן ולא בבקשה מהמודל.
_LONE_DASH = re.compile(r"^((?:<[^>]+>)*)-\s*(?=\S)")
_ROW_DASH = re.compile(r"^((?:<[^>]+>)*)-(?=[^\s\-.])")
_STUTTER = re.compile(r"(?<![\u05d0-\u05ea])([\u05d0-\u05ea]+) [-–—] \1(?![\u05d0-\u05ea])")
_HAKOL = re.compile(r"(?<![\u05d0-\u05ea])([ובלשמכ]?ה?)הכל(?![\u05d0-\u05ea])")


def _hakol(m: "re.Match") -> str:
    pre = m.group(1)
    # "בהכל"/"והכל" וכו' — הקידומת נשמרת, ה"ה" של הכול עצמו לא מוכפלת
    return pre + "הכול" if not pre.endswith("ה") else pre[:-1] + "הכול"


def house_style(text: str) -> str:
    """כללי הכתיב והעיצוב הקבועים של הכתוביות. לא נוגע בתוכן."""
    if not text:
        return text
    rows = text.split("\n")
    rows = [_STUTTER.sub(r"\1... \1", r) for r in rows]
    rows = [_HAKOL.sub(_hakol, r) for r in rows]
    dashed = [r for r in rows if _LONE_DASH.match(r)]
    if len(rows) == 1 and dashed:
        # דובר אחד: אין דיאלוג, ולכן אין מקף. "- היי. - שלום" בשורה
        # אחת הם שני דוברים, ואותם tidy_dialogue מפצל — לא נוגעים בהם
        if not _TURN.search(rows[0].lstrip("- ")):
            rows = [_LONE_DASH.sub(r"\1", rows[0])]
    else:
        rows = [_ROW_DASH.sub(r"\1- ", r) for r in rows]
    return "\n".join(rows)


def tidy_dialogue(text: str) -> str:
    """שני דוברים בכתובית אחת: שורה לכל דובר, ומקף לפני כל אחד.

    נמדד באותו קובץ: 142 כתוביות עם שני דוברים דחוסים לשורה אחת
    ("- היי. - הנה אהובה."), 12 עם לוכסן ביניהם, ורק 16 בצורה התקנית.
    שלוש צורות לאותו דבר באותו סרט. מחזיר את הטקסט כמו שהוא כשאין
    בו שני דוברים, או כשהתוצאה אינה נכנסת בשתי שורות
    """
    text = house_style(text)
    flat = " ".join((text or "").split())
    if "\n" in (text or "").strip():
        rows = [r.strip() for r in text.strip().split("\n")]
        if len(rows) == 2 and all(r.startswith("-") for r in rows):
            return "\n".join("- " + r.lstrip("- ").strip() for r in rows)
        return text
    starts = flat.startswith("-")
    if not starts and " / " not in flat:
        return text
    parts = [x.strip() for x in _TURN.split(flat.lstrip("- ").strip())]
    parts = [x for x in parts if x]
    if len(parts) != 2:
        return text
    rows = ["- " + x for x in parts]
    if any(len(r) > config.SRT_MAX_CHARS_PER_LINE for r in rows):
        return text
    return "\n".join(rows)


def speech_end(cue: "Cue") -> float:
    """מתי באמת נגמר הדיבור בכתובית, לפי תזמוני המילים של המקור."""
    ends = [float(end) for start, end in (cue.words or [])
            if float(end) > float(start)]
    return max(ends) if ends else 0.0


def trim_to_speech(cues: list["Cue"]) -> int:
    """מקצר כתובית שנשארת על המסך הרבה אחרי שהדיבור בה נגמר.

    זה הכלל שחסר לנו. ‏finalize חותך לפי זמן קריאה בלבד — אורך
    הטקסט חלקי מהירות הקריאה — ואף שלב לא שואל מתי הדובר הפסיק
    לדבר, אף שתזמוני המילים של המקור יושבים לנו ב-cue.words.
    כתובית שהמילה האחרונה בה נאמרה בשנייה השלישית יכולה להישאר
    עד השמינית, וזה בדיוק "נשאר על המסך בזמן שתיקות".

    ה-BBC קובע שכתובית מופיעה עם תחילת הדיבור, נעלמת בערך עם
    סיומו, ואינה נשארת יותר מכשנייה וחצי אחרי שהדובר הפסיק.

    אבל קריאוּת גוברת: שורה צפופה שנאמרה מהר צריכה להישאר מספיק
    זמן כדי להיקרא, גם אל תוך השקט שאחריה. לכן התקרה היא הגדולה
    מבין שלוש — סוף הדיבור ועוד שהייה, זמן הקריאה הדרוש, והמינימום
    — והפונקציה הזאת רק מקצרת, לעולם לא מאריכה
    """
    trimmed = 0
    for cue in cues:
        spoke = speech_end(cue)
        if not spoke or spoke >= cue.end:
            continue            # אין נתוני מילים, או שהדיבור נמשך עד הסוף
        letters = len(cue.text.replace("\n", " "))
        readable = cue.start + letters / max(1.0, config.SRT_READ_SPEED)
        roof = max(spoke + config.SRT_LINGER, readable,
                   cue.start + config.SRT_MIN_DURATION)
        if cue.end > roof:
            cue.end = roof
            trimmed += 1
    return trimmed


def widest_hush(cue: "Cue") -> float:
    """השקט הארוך ביותר בתוך הכתובית, לפי תזמוני המילים."""
    spoken = getattr(cue, "words", None) or []
    best = 0.0
    for (_, before), (after, _) in zip(spoken, spoken[1:]):
        best = max(best, after - before)
    return best


def snap_to_silence(cue: "Cue", guess: float) -> float:
    """מזיז את נקודת החיתוך אל השקט הקרוב שבין שתי מילים.

    חלוקת הזמן לפי מספר תווים היא קירוב, והיא יכולה ליפול בדיוק
    באמצע מילה — נמדד אצל המשתמש: "הוא חותך בחצי של מילה בשורה
    שהייתה תקינה". תזמוני המילים אומרים היכן באמת לא דיברו, והחיתוך
    נופל שם.

    המילים הן של שפת המקור ולא של העברית, ולכן אי אפשר למפות מילה
    עברית לזמן. אבל "היכן יש שקט" אינו תלוי בשפה כלל, וזה כל מה
    שנדרש כאן
    """
    spoken = getattr(cue, "words", None) or []
    if len(spoken) < 2:
        return guess
    reach = config.SNAP_REACH
    best, found = None, guess
    for (_, before), (after, _) in zip(spoken, spoken[1:]):
        if after <= before:
            continue
        middle = (before + after) / 2
        if abs(middle - guess) > reach:
            continue
        # הפער הגדול ביותר בטווח: שם ההפסקה אמיתית ולא נשימה
        width = after - before
        if best is None or width > best:
            best, found = width, middle
    if best is not None and found != guess:
        log.debug("החיתוך הוזז מ-%.2f ל-%.2f, אל שקט של %.2fש",
                  guess, found, best)
    return found


def _word_bound(text: str, share: float) -> int:
    """מקום הרווח הקרוב ביותר ליחס הנתון מאורך הטקסט.

    חיתוך לפי יחס זמנים נופל באמצע מילה; זה מחזיר אותו לגבול מילה
    """
    target = len(text) * min(max(share, 0.0), 1.0)
    spaces = [i for i, ch in enumerate(text) if ch == " "]
    if not spaces:
        return 0
    return min(spaces, key=lambda i: abs(i - target))


def split_long_cues(cues: list["Cue"], fps: float = 24.0) -> int:
    """מפצל כתובית ארוכה שמחזיקה כמה משפטים. מחזיר כמה פוצלו.

    ‏split_overlong מפצל לפי רוחב בלבד — כתובית שאינה נכנסת בשתי
    שורות. כתובית שנכנסת ברוחב אבל נמתחת על שבע שניות ומכילה שלושה
    משפטים עוברת אותו בשלום, והצופה רואה על המסך דבר שייאמר רק בעוד
    עשרים שניות. נמדד מול תרגום אולפן של אותו סרט: 14 כתוביות כאלה
    אצלנו מול אחת אצלם.

    הזמן מתחלק לפי מספר התווים, שזו קירוב טוב לזמן הדיבור, והפיצול
    נעשה רק בגבול משפט
    """
    least = config.SRT_MIN_DURATION
    gone = 0
    index = 0
    while index < len(cues):
        cue = cues[index]
        span = cue.end - cue.start
        flat = " ".join((cue.text or "").split())
        parts = _SENTENCE_END.split(flat)
        # שתי עילות לפיצול, ולא אחת:
        #   א. הכתובית ארוכה מדי
        #   ב. יש בתוכה שקט ממשי — ואז לא משנה כמה היא ארוכה
        #
        # הכלל השני נלמד מהכללים הפומביים של stable-ts, שמפצלת בכל
        # פער מעל חצי שנייה בלי קשר לאורך. זה בדיוק המקרה שהמשתמש
        # תיאר: "הוא כותב עכשיו משהו שאמור להיות בעוד עשרים שניות"
        hush, hush_at = hush_middle(cue)
        if span < least * 2 or (span < config.SRT_SPLIT_FROM
                                and hush < config.SRT_GAP_SPLIT):
            index += 1
            continue

        if len(parts) >= 2:
            # הגבול הקרוב ביותר לאמצע, לפי תווים
            middle = len(flat) / 2
            best, seen, mark = None, 0, 0
            for part in parts[:-1]:
                seen += len(part) + 1
                if best is None or abs(seen - middle) < abs(mark - middle):
                    best, mark = part, seen
        elif hush >= config.SRT_GAP_SPLIT and hush_at > cue.start:
            # אין שום סימן פיסוק. קודם הפונקציה יצאה כאן, ולכן כתובית
            # שהמודל החזיר כרצף אחד בלי נקודות נשארה שלמה גם כשהיו
            # בתוכה שתי אמירות נפרדות עם שקט ביניהן. התוצאה שהמשתמש
            # ראה: מילה שנאמרה פעמיים נדבקה לאמירה שבאה עשר שניות
            # אחר כך, והטקסט הופיע על המסך שניות לפני שנאמר.
            #
            # השקט הוא גבול לגיטימי לא פחות מנקודה — הוא נמדד מתזמוני
            # המילים של המקור. חותכים בגבול המילה הקרוב אליו
            mark = _word_bound(flat, (hush_at - cue.start) / span)
        else:
            index += 1
            continue

        head, tail = flat[:mark].strip(), flat[mark:].strip()
        if not head or not tail:
            index += 1
            continue

        share = len(head) / max(1, len(head) + len(tail))
        cut = snap_to_silence(cue, cue.start + span * share)
        if cut - cue.start < least or cue.end - cut < least:
            index += 1
            continue

        second = Cue(index=0, start=cut, end=cue.end, text=wrap(tail))
        cue.end = cut
        cue.text = wrap(head)
        cues.insert(index + 1, second)
        gone += 1
        # לא מקדמים: הכתובית הראשונה עשויה להתפצל שוב
    return gone


def split_overlong(cues: list["Cue"], fps: float = 24.0) -> int:
    """מפצל כתובית שאינה נכנסת בשתי שורות לכתוביות עוקבות.

    מחזיר כמה כתוביות פוצלו.

    שתי שורות הן תקרה בכל תקן מקצועי — נטפליקס ו-EBU כאחד — והנימוק
    הוא תפיסתי: שורה שלישית מכריחה את העין לשלוש תנועות סריקה בזמן
    שהפריים ממשיך לזוז, והצופה מפספס את התמונה או את הטקסט.

    עד כה הקוד העדיף שלוש שורות על פני שורה שחורגת מהמסך, וזו הייתה
    בחירה בין שתי רעות. הפתרון הנכון הוא השלישי: אותו טקסט, בכמה
    כתוביות עוקבות, כשהזמן מתחלק לפי אורך הטקסט — כי זו בדיוק
    המשמעות של מהירות קריאה.

    שמרני: פיצול שיקצר חלק כלשהו מתחת למינימום לא נעשה כלל, והכתובית
    נשארת כמו שהיתה. עדיף שלוש שורות מאשר כתוביות שמהבהבות
    """
    frame = 1.0 / max(1.0, fps)
    least = 2 * frame
    changed = 0
    out: list[Cue] = []

    for cue in cues:
        if _fits(cue.text):
            out.append(cue)
            continue

        words = " ".join(cue.text.split()).split(" ")
        parts = _pieces(words)
        span = cue.end - cue.start
        usable = span - least * (len(parts) - 1)
        if len(parts) < 2 or usable < config.SRT_MIN_DURATION * len(parts):
            # אין מספיק זמן לפצל בלי להבהב. נשאר כמו שהוא, וזה מודע
            out.append(cue)
            continue

        letters = sum(len(part) for part in parts) or 1
        at = cue.start
        for number, part in enumerate(parts):
            share = max(config.SRT_MIN_DURATION, usable * len(part) / letters)
            end = cue.end if number == len(parts) - 1 else at + share
            out.append(Cue(index=cue.index, start=at, end=end, text=part))
            at = end + least
        changed += 1

    if changed:
        cues[:] = out
        for position, cue in enumerate(cues, start=1):
            cue.index = position
    return changed


def close_gaps(cues: list["Cue"], fps: float = 24.0) -> int:
    """סוגר מרווחים קטנים בין כתוביות. מחזיר כמה שונו.

    זה חוק התזמון של נטפליקס (Subtitle Timing Guidelines, סעיף 5):
    מרווח בין כתוביות הוא או שני פריימים, או חצי שנייה ומעלה — ואין
    אמצע. מרווח של שלושה עד אחד-עשר פריימים חייב להיסגר לשניים.

    הנימוק אינו אסתטי. מרווח של שליש שנייה בין שתי כתוביות הוא הבהוב:
    העין קולטת היעלמות, חוזרת אל התמונה, ומיד נמשכת בחזרה לטקסט חדש.
    המחיר הוא קריאה כפולה של אותו מידע. או שהטקסט ממשיך רצוף, או
    שנותנים לעין זמן אמיתי לחזור לתמונה

    שמרני: רק הסוף של הכתובית הקודמת מוארך, ורק אם זה אינו חורג
    מהאורך המרבי. ההתחלה של הכתובית הבאה אינה זזה, כי היא מתוזמנת
    לפריים הראשון של האודיו וזה האילוץ החזק יותר
    """
    if len(cues) < 2:
        return 0
    frame = 1.0 / max(1.0, fps)
    least = 2 * frame
    changed = 0
    for cue, nxt in zip(cues, cues[1:]):
        gap = nxt.start - cue.end
        # חצי פריים סבילות, כי המרווח מגיע מחשבון בנקודה צפה: מרווח
        # של שני פריימים בדיוק יצא גדול מהיעד בספרה ה-15, והקוד "סגר"
        # אותו למה שהוא כבר היה
        if gap <= least + 0.5 * frame or gap >= 0.5:
            continue
        want = nxt.start - least
        if want - cue.start > config.SRT_MAX_DURATION:
            # הארכה שתעבור את האורך המרבי אינה שיפור. כאן המרווח
            # נשאר כמו שהוא, וזו החלטה מודעת ולא השמטה
            continue
        cue.end = want
        changed += 1
    return changed


def snap_to_cuts(cues: list["Cue"], cuts: list[float],
                 fps: float = 24.0) -> int:
    """מרחיק כתוביות מחיתוכי צילום. מחזיר כמה שונו.

    נטפליקס אוסרת על כתובית לחצות חיתוך, ואם אין ברירה — לשמור 12
    פריימים ממנו. הנימוק: כתובית שמופיעה רגע לפני חיתוך נקראת פעמיים,
    כי החיתוך מחזיר את העין אל הטקסט.

    שמרני בכוונה: רק קצה שקרוב לחיתוך מוזז, ורק אם ההזזה אינה מקצרת
    את הכתובית מתחת למינימום ואינה דורכת על השכנה. חיתוך שנופל באמצע
    כתובית ארוכה נשאר כמו שהוא — פיצולה היה שובר את הטקסט, וזו החלטת
    עריכה ולא חשבון
    """
    if not cues or not cuts:
        return 0
    guard = 12.0 / max(1.0, fps)
    changed = 0

    for index, cue in enumerate(cues):
        floor = cues[index - 1].end + config.SRT_GAP if index else 0.0
        roof = (cues[index + 1].start - config.SRT_GAP
                if index + 1 < len(cues) else cue.end + guard)

        inside = [c for c in cuts if cue.start < c < cue.end]
        if not inside:
            # קצה שיושב ממש לפני חיתוך — מושכים אותו אל החיתוך עצמו
            near = [c for c in cuts if 0 < c - cue.end <= guard]
            if near and near[0] <= roof:
                cue.end = near[0]
                changed += 1
            continue

        first, last = inside[0], inside[-1]
        if first - cue.start <= guard:
            # החיתוך ממש בהתחלה: הכתובית מתחילה עליו ולא לפניו
            if first >= floor and cue.end - first >= config.SRT_MIN_DURATION:
                cue.start = first
                changed += 1
                continue
        if cue.end - last <= guard:
            # החיתוך ממש בסוף: הכתובית נגמרת עליו
            if last - cue.start >= config.SRT_MIN_DURATION:
                cue.end = last
                changed += 1
    return changed
