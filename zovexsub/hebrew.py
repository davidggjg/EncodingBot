"""הלב של המערכת: הפיכת תמליל גולמי לכתוביות עברית ברמת אולפן.

ארבעה מעברים:
  1. חקר (מחובר לחיפוש Google) — נושא, דוברים, מגדרים, שמות, מונחים, ציטוטים.
  2. תרגום/עריכה בחלונות, עם כל מסקנות החקר כקונטקסט.
  3. בדיקת עקביות על כל הטקסט — זכר/נקבה, יחיד/רבים, מונחים, שמות.
  4. תיקון ממוקד רק של השורות שהבדיקה סימנה.

ההפרדה הזו היא מה שפותר את הבעיה של זכר/נקבה: ההחלטה מי מדבר ואל מי
מתקבלת פעם אחת על כל הסרטון, ולא מחדש בכל שורה.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

from . import (cleanup, cloudllm, config, gemini, genderforms, idiom, media,
               localllm, memory, qa_checks,
               spelling, studio)
from .stt import Segment

log = logging.getLogger(__name__)

# שורות שמתורגמות בקריאה אחת. היה 35, וזה היה חלון צר מדי משתי בחינות:
# פרק של 1700 שורות דרש 49 קריאות לג'מיני — והמכסה, לא המעבד, היא מה
# שמעכב את כל השלב הזה — וגם המגדר נקבע על בסיס צר יותר. 50 מוריד ל-34
# קריאות ונותן למודל יותר שיחה לראות. שורה שחוזרת חסרה עדיין מתוקנת
# בקריאת תיקון נקודתית, כך שחלון גדול יותר אינו מסכן שלמות
WINDOW = 50          # שורות שמתורגמות בקריאה אחת
CONTEXT = 20         # שורות הקשר לפני ואחרי (לא מתורגמות שוב)

# חלוקת טווחי ההתקדמות. כל אחד מהמעברים האחרונים הוא קריאה אחת ארוכה
# על כל הטקסט, ולכן מקבל טווח משלו ולא כמה אחוזים בסוף
RESEARCH_TO = 0.15       # מסמך החקר
TRANSLATE_FROM = 0.15
TRANSLATE_TO = 0.65      # התרגום עצמו
REVIEW_TO = 0.80         # בדיקת משמעות מול המקור
ADDRESSEE_TO = 0.93      # התאמת מגדר הפנייה — אחרונה, על הנוסח הסופי
QUALITY_TO = 0.95        # ניקוי

PEOPLE_SYSTEM = """אתה עורך לשוני ראשי באולפן כתוביות מקצועי בישראל.
לפניך תמליל גולמי של סרטון. תפקידך למפות מי מדבר ואל מי — זה מה שקובע
את כל צורות הזכר והנקבה בתרגום, וזה החלק שמכריע אם הכתוביות נשמעות
נכון או שבורות. אל תחפש באינטרנט, הכל נמצא בתמליל עצמו."""

# שם הסרטון נכנס למיפוי הדמויות, ולא רק לחילוץ המונחים. בלעדיו
# החיפוש ברשת חסר עוגן: אי אפשר לחפש "רשימת שחקנים" בלי לדעת של מה
PEOPLE_TITLE = """שם הסרטון: {title}
לפני שאתה כותב משהו — חפש ברשת את רשימת הדמויות והשחקנים של
הסרטון הזה. זהו הנתון החשוב ביותר כאן, והוא אינו נמצא בתמליל:
רשימה רשמית אומרת מי גבר ומי אישה בוודאות, בעוד התמליל מאפשר רק
לנחש. בסס עליה את שורת @דמויות.
"""

PEOPLE_USER = """{titled}להלן תמליל גולמי (שפת מקור: {language}).
כתוב מסמך הנחיות בעברית, בסעיפים הבאים בדיוק:

1. נושא והקשר: על מה הסרטון, סוג התוכן (שיעור / פודקאסט / חדשות / סרטון שיווקי / שיחה פרטית / הרצאה), ורמת המשלב הנדרשת בעברית.
2. דוברים: רשימת הדוברים שזוהו, ולכל אחד — מגדר (זכר/נקבה/לא ידוע) ועל מה הסתמכת (שם, פנייה אליו, צורות דקדוק במקור, הקשר).
3. נמענים: אל מי כל דובר פונה בכל חלק — יחיד זכר, יחידה נקבה, רבים מעורב, קהל. זה הסעיף הקריטי ביותר: ציין במפורש את מספרי השורות שבהם הפנייה מתחלפת (למשל "משורה 412 ואילך הוא פונה לאישה — צריך לשון נקבה").
4. אזהרות: כל דבר נוסף שמתרגם חייב לדעת.

בסוף המסמך כתוב **שתי שורות** נפרדות, בפורמט הזה בדיוק ובלי שום
טקסט נוסף בשורה. שתיהן יוצמדו לכל קטע תרגום.

@מגדר: 1-A=זכר, 1-B=נקבה, 2-A=לא ידוע
לפי תוויות הדובר שבתמליל. אם אין בתמליל תוויות דובר — כתוב
"@מגדר: אין".

@דמויות: שם=מגדר, שם=מגדר
מגדר של כל דמות **לפי שמה**, ולא לפי אות דובר. זו השורה החשובה
ביותר: היא עובדת גם כשאין זיהוי דוברים, והיא מה שקובע אם פונים
לדמות ב"את" או ב"אתה". אם ידוע לך שם הסרטון — בסס אותה על רשימת
הדמויות והשחקנים שחיפשת ברשת, ולא על ניחוש מהתמליל. כלול כל
דמות שמדברת או שפונים אליה, גם כשהשם נזכר פעם אחת.

התמליל:
{transcript}
כשמופיע "(דובר 3-A)" לפני שורה — זהו זיהוי אוטומטי של מי מדבר, לפי הקול.
המספר הוא החלק בסרט, והאות היא האדם **בתוך אותו חלק**. שורות עם אותה תווית
בדיוק נאמרו בידי אותו אדם. "3-A" ו-"4-A" הם בדרך כלל אנשים שונים — אל תסיק
מהאות לבדה. השתמש בתווית כדי לדעת מי פונה אל מי בחילופי הדברים.
"""

FACTS_SYSTEM = """אתה עורך לשוני באולפן כתוביות. לפניך קטע מתוך תמליל
גולמי. תפקידך לחלץ ממנו שמות, מונחים וציטוטים, ולאמת אותם בחיפוש
באינטרנט. דיוק עובדתי קודם לכל. אתה מקבל קטע אחד מתוך סרטון ארוך —
התייחס רק למה שמופיע בו, ואל תנסה לסכם את הסרטון כולו."""

# שם הסרטון הוא הנתון היחיד שאינו מגיע מהתמלול עצמו, ולכן הוא
# היחיד שיכול לתקן אותו. בלעדיו החקר מחלץ שם מהתמליל, מחפש אותו
# ברשת ומאמת אותו — גם כשהתמלול שגה בו מלכתחילה. נמדד אצל
# המשתמש: הגיבורה Airi יצאה "היידי" בשישה מתוך תשעה אזכורים,
# והאימות ברשת לא יכול היה לעזור כי הוא חיפש "היידי"
FACTS_TITLE = """שם הסרטון: {title}
חפש ברשת את רשימת הדמויות והשחקנים של הסרטון הזה, וקבע לפיה את
איות השמות. שם שנשמע בתמליל אחרת מהשם ברשימה הרשמית — השם הרשמי
גובר, והתמלול שגה בו. ציין במפורש "בתמליל נשמע X, השם הנכון Y".
"""

FACTS_USER = """{titled}להלן קטע {part} מתוך {total} בתמליל (שפת מקור: {language}).
חלץ וכתוב בעברית, בסעיפים האלה בדיוק. סעיף בלי ממצאים — כתוב "אין".

שמות פרטיים: כל שם של אדם/מקום/חברה/מוצר שמופיע בקטע, והאיות הסביר בעברית. סמן ב-(?) שם שאינך בטוח באיותו.
מונחים: מונחים מקצועיים — מונח במקור ⇒ התרגום הקבוע שישמש בכל הסרטון.
ציטוטים ומקורות: פסוק, שיר, חוק, מחקר או נתון שמצוטט — ציין במה מדובר. סמן ב-(?) אם אינך בטוח.
שגיאות תמלול: מילים שנשמע שהתמלול שיבש, ומה הכוונה המקורית הסבירה.

הקטע:
{transcript}"""

# חילוץ ואימות הופרדו. קודם כל קריאת עובדות חיפשה בגוגל תוך כדי שהיא
# מעכלת 30,000 תווים של תמליל, וארבע כאלה במקביל לקחו דקות. אבל מה
# שבאמת צריך אימות הוא רשימת השמות — כמה מאות תווים — ולא התמליל.
# עכשיו החילוץ מהיר ובלי רשת, ואחריו קריאת אימות אחת וקטנה שרצה רק אם
# נשאר בה צורך
FACTS_CHUNK = 30_000     # תווים לקריאה
FACTS_CHUNKS_MAX = 4


VERIFY_SYSTEM = """אתה בודק עובדות באולפן כתוביות. לפניך רשימת שמות
ומונחים שחולצו מתמליל. אמת באינטרנט רק את מה שמסומן ב-(?) — השאר כבר
ודאי. תשובה קצרה: שורה לשם, בלי הסברים."""

VERIFY_USER = """אמת את האיות העברי של הפריטים המסומנים ב-(?).
החזר שורה לכל תיקון בפורמט: מקור ⇒ עברית
פריט שאין לגביו ממצא — דלג עליו.

{items}"""

TRANSLATE_SYSTEM = """אתה מתרגם כתוביות בכיר באולפן ישראלי. אתה מפיק עברית
טבעית, מדויקת ומדוברת — כזו שצופה ישראלי לא מרגיש שתורגמה.

חוקי ברזל:
1. מגדר. זה הדבר החשוב ביותר. עברית מטה פעלים, שמות תואר, כינויים ומספרים
   לפי מגדר. לפני כל שורה החלט: מי הדובר (זכר/נקבה) ואל מי הוא פונה
   (אתה/את/אתם/אתן). השתמש במסמך ההנחיות שקיבלת ולא בניחוש.
   - פנייה ליחידה: "את יודעת", "שלך", "בואי", "תגידי" — לא "אתה יודע".
   - פנייה ליחיד: "אתה יודע", "בוא", "תגיד".
   - דוברת על עצמה: "אני הלכתי ואמרתי לו שאני עייפה" (לא "עייף").
   - קהל מעורב: לשון זכר רבים.
   - אם ההנחיות אומרות "לא ידוע": חפש רמז בשורות שמסביב. אין — נסח בלי
     מגדר **רק אם המשפט נשאר טבעי ומדויק** ("אפשר לשבת?"). משמעות קודמת.
   - פנייה לחיה, ליצור או לחפץ: המגדר לפי הרמזים במקור על הדמות עצמה —
     buddy / handsome / good boy / "he" = זכר; girl / good girl / "she" =
     נקבה — ולא לפי מין המילה. בלי רמז: לפי מין המילה בעברית (כלב, תמנון —
     זכר; מדוזה, חתולה — נקבה), ועקבי לאורך כל הסצנה.
   - רמזים בשורות הסמוכות קובעים: "You're a good mom" — נקבה; "Thank you,
     sir" — זכר; כינוי he/she על אותה דמות בשורה הבאה או הקודמת.
2. משמעות. הבן קודם מה קורה בסצנה, ורק אז תרגם. הטעויות החמורות ביותר:
   - מילה עם כמה מובנים, או ביטוי, שתורגמו לפי המילון ולא לפי הסצנה
     ("deck" הוא חפיסת קלפים אצל שחקני קלפים, ו"spit me out" הוא "לפלוט
     אותי"). אם התרגום לא מתקשר למה שנאמר לפניו ואחריו — הוא שגוי.
   - משפט שנמשך על כמה שורות: קרא את כולו לפני שאתה מתרגם את חלקיו.
   - שלילה שנעלמה או התהפכה, ושאלה שהפכה לקביעה ולהפך.
   - תוספת שאינה במקור, או חלק שנשמט. שני דוברים בשורה אחת ("- ... - ...")
     — שניהם מתורגמים, כל אחד עם המקף שלו.
   - מילה שנראית כטעות תמלול: תרגם את מה שנאמר באמת לפי ההקשר. לא ברור
     בכלל — תרגם פשוט ומילולי. אסור להמציא.
3. עברית נכונה: סמיכות, יחס, מספרים (שלוש בנות / שלושה בנים), ו' החיבור,
   זמנים. בלי תרגום מילולי מאנגלית ובלי תחביר זר.
4. משלב: שמור על הטון של המקור. דיבור יומיומי נשאר יומיומי; הרצאה נשארת
   רשמית. קללה מתורגמת, לא מרוככת, אלא אם זה תוכן חינוכי.
5. כתוביות: שורה קצרה וקריאה. בלי "אמ", "אהה", גמגום וחזרות מיותרות.
   בלי שמות דוברים, בלי סוגריים מרובעים, בלי הערות שלך.
6. התאמה אחד-לאחד: לכל שורת מקור יוצאת שורת עברית אחת, באותו אינדקס.
   אם שורה במקור ריקה מתוכן — החזר מחרוזת ריקה. אסור לאחד או לפצל שורות.
7. אם המקור כבר בעברית: אל תתרגם — ערוך. תקן זכר/נקבה, פיסוק, שיבושי
   תמלול ומילים קטועות, ושמור על הניסוח המקורי.

מחזיר תמיד JSON בלבד.
כשמופיע "(דובר 3-A)" לפני שורה — זהו זיהוי אוטומטי של מי מדבר, לפי הקול.
המספר הוא החלק בסרט, והאות היא האדם **בתוך אותו חלק**. שורות עם אותה תווית
בדיוק נאמרו בידי אותו אדם. "3-A" ו-"4-A" הם בדרך כלל אנשים שונים — אל תסיק
מהאות לבדה. השתמש בתווית כדי לדעת מי פונה אל מי בחילופי הדברים.
"""

CHECK_SYSTEM = """אתה העורך האחרון באולפן כתוביות. אתה משווה כל שורת מקור
לתרגום שלה, בתוך הסצנה, ומוצא תרגומים **שגויים**: משפט שאומר משהו אחר
ממה שנאמר, שאינו קשור למה שקורה בסצנה, או שאיש לא היה אומר בעברית. אתה לא
משפר סגנון של שורה נכונה, ולא נוגע בזכר ובנקבה — לזה יש שלב נפרד שרואה מי
מדבר. מחזיר תמיד JSON בלבד."""


ADDRESSEE_SYSTEM = """אתה עורך כתוביות שתפקידו היחיד הוא התאמת מגדר הפנייה
בעברית. אתה מקבל את המקור ואת התרגום, ועובר שורה-שורה.

לכל שורה אתה קובע שני דברים:
  1. מי הדובר ומה המגדר שלו — משפיע על "אני עייף" מול "אני עייפה".
  2. אל מי הוא פונה — יחיד זכר, יחידה נקבה, רבים, או אף אחד (אמירה כללית).

העיקרון החשוב ביותר: **רצף**. כל עוד אותו דובר מדבר אל אותו אדם, הצורה
חייבת להישאר זהה לאורך כל הרצף. "אתה דורך" ואחריו "תראי" באותו מונולוג
הוא בהכרח שגיאה. החלפת נמען קורית רק כשמשהו במקור מעיד עליה.

דיאלוג מתחלף: בשיחה בין שניים, הנמען של שורה אחת הוא בדרך כלל הדובר של
השורה שלפניה.

רמזים במקור קובעים: sir / man / dude / bro / buddy / handsome / son — פנייה
לזכר; ma'am / lady / girl / sweetheart בפי הורה לבת / daughter — לנקבה; כינוי
he/she על אותה דמות בשורות הסמוכות. פנייה לחיה או ליצור — לפי הרמזים האלה
על הדמות, ובלעדיהם לפי מין המילה בעברית, ועקבי בכל הסצנה.

אתה מתקן רק צורות פנייה ומגדר. אסור לשנות מילים, ניסוח, פיסוק או
משמעות. מחזיר תמיד JSON בלבד.
כשמופיע "(דובר 3-A)" לפני שורה — זהו זיהוי אוטומטי של מי מדבר, לפי הקול.
המספר הוא החלק בסרט, והאות היא האדם **בתוך אותו חלק**. שורות עם אותה תווית
בדיוק נאמרו בידי אותו אדם. "3-A" ו-"4-A" הם בדרך כלל אנשים שונים — אל תסיק
מהאות לבדה. השתמש בתווית כדי לדעת מי פונה אל מי בחילופי הדברים.
"""


ADDRESSEE_WINDOW = 120   # שורות שנבדקות בקריאה אחת
ADDRESSEE_CONTEXT = 15   # שורות הקשר לפני ואחרי
# עם וידאו גם אורך הקטע מוגבל: כמאה אסימונים לשנייה, מול 250K לדקה
ADDRESSEE_SPAN = 720.0

# [WATCH_SCENE]
SCENE_NOTE = """מצורף קטע הווידאו של השורות לבדיקה, תמונה וקול. ליד כל שורה
רשום "בקטע" — הדקה והשנייה בקטע שבהן היא נאמרת. לפני שאתה קובע, הסתכל
ושמע ברגע הזה: מי מדבר (השפתיים והקול), ואל מי הוא פונה (אל מי הוא מביט,
מי עונה לו, עם מי הוא בחדר או בטלפון).
- מה שרואים ושומעים בבירור גובר על ניחוש מהטקסט.
- מי שנמצא בתמונה אינו בהכרח הנמען: מצלמה מראה לעתים קרובות את המקשיב,
  ולעתים מישהו שלישי. קבע רק כשברור מי מול מי.
- לא ברור מהקטע? קבע לפי הטקסט, הדוברים והרצף, ואל תשנה שורה מתוך ספק.

"""


def _addressee_starts(segments: list[Segment], indexed: list[int],
                      watched: bool) -> list[tuple[int, int]]:
    """גבולות החלונות: לפי מספר שורות, ועם וידאו גם לפי אורך הקטע."""
    out, start = [], 0
    while start < len(indexed):
        stop = min(start + ADDRESSEE_WINDOW, len(indexed))
        if watched:
            begin = segments[indexed[start]].start
            while (stop > start + 1
                   and segments[indexed[stop - 1]].end - begin > ADDRESSEE_SPAN):
                stop -= 1
        out.append((start, stop))
        start = stop
    return out


async def _scene(small: Path | None, segments: list[Segment],
                 window: list[int]) -> tuple[bytes, dict[int, str]]:
    """הקטע של החלון, ולכל שורה מתי היא נאמרת בתוכו. נכשל — בלי וידאו."""
    if small is None or not window:
        return b"", {}
    begin = max(0.0, segments[window[0]].start - 4.0) // 2 * 2
    end = segments[window[-1]].end + 4.0
    # כתוביות עם חור ענק (שורה בודדת ארוכה מדי) — לא שווה לשלוח
    if end - begin > ADDRESSEE_SPAN * 1.5:
        return b"", {}
    try:
        clip = await media.cut_copy(small, begin, end,
                                    small.with_name(f"scene{window[0]}.mp4"))
    except Exception as exc:  # noqa: BLE001 — הווידאו הוא תוספת, לא תנאי
        log.warning("גזירת הסצנה נכשלה (%s) — ממשיכים לפי הטקסט", exc)
        return b"", {}
    if not clip or len(clip) > config.ADDRESSEE_VIDEO_MB * 1024 * 1024:
        log.warning("קטע הסצנה בגודל %.1fMB — ממשיכים לפי הטקסט",
                    len(clip) / 1048576)
        return b"", {}
    at = {}
    for i in window:
        second = max(0, int(segments[i].start - begin))
        at[i] = f"{second // 60:02d}:{second % 60:02d}"
    return clip, at


async def _small_ready(footage) -> Path | None:
    """העותק המוקטן, אם הוא מוכן או יהיה מוכן בקרוב."""
    if footage is None:
        return None
    try:
        return await asyncio.wait_for(asyncio.shield(footage),
                                      timeout=config.ADDRESSEE_VIDEO_WAIT)
    except asyncio.TimeoutError:
        log.warning("העותק המוקטן לא הוכן בזמן — מגדר הפנייה לפי הטקסט")
    except Exception as exc:  # noqa: BLE001 — קובץ קול בלבד, למשל
        log.info("אין וידאו לצפייה (%s) — מגדר הפנייה לפי הטקסט",
                 str(exc)[:120])
    return None


async def _hedged(make, after: float, total: float, what: str = ""):
    """מריץ בקשה, ואם היא איטית — שולח עוד אחת זהה ולוקח את הראשונה.

    הטכניקה מוכרת כ-hedged request (Dean & Barroso, "The Tail at
    Scale", 2013): רוב הבקשות מהירות, ומעט איטיות מאוד מחזיקות את כל
    העבודה. בקשה שנייה אחרי סף מסוים מקצרת את הזנב, ועולה קריאה
    נוספת רק לבקשות האיטיות. כל בקשה יוצאת במפתח שהמאגר בוחר, ולכן
    השנייה לרוב מגיעה לשרת אחר.

    ‏make מייצר קורוטינה חדשה בכל קריאה. ‏after=0 מכבה את הגיבוי.
    כשל של בקשה אחת אינו מפיל אם השנייה עוד רצה; נזרק רק אם שתיהן
    נכשלו, או אם עבר total
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + total
    first = asyncio.ensure_future(make())
    tasks = [first]
    try:
        if after and after < total:
            done, _ = await asyncio.wait(tasks, timeout=after)
            if not done:
                log.info("%s: אין תשובה אחרי %.0f שניות — שולח בקשת גיבוי",
                         what or "בקשה", after)
                tasks.append(asyncio.ensure_future(make()))
        error: BaseException | None = None
        while tasks:
            left = deadline - loop.time()
            if left <= 0:
                break
            done, _ = await asyncio.wait(
                tasks, timeout=left, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                break
            for task in done:
                tasks.remove(task)
                if task.exception() is None:
                    if task is not first:
                        log.info("%s: בקשת הגיבוי חזרה ראשונה", what or "בקשה")
                    return task.result()
                error = task.exception()
        if error is not None and not tasks and loop.time() < deadline:
            raise error
        raise asyncio.TimeoutError()
    finally:
        for task in tasks:
            task.cancel()


def _addressee_listing(segments: list[Segment], lines: list[str],
                       numbers: list[int], at: dict[int, str] | None = None) -> str:
    """שורות לתיוג נמען, כשכל שורה נושאת את הדובר שלה.

    הרעיון: בלי תווית דובר המודל רואה משפטים בלי לדעת מי אמר כל אחד,
    ואז צריך לנחש למי פונים. עם התווית, השיחה מתפרשת לפי הדוברים.
    זה עדיין לא נמדד על סרט אמיתי — המדידה תהיה על סצנה מסומנת ידנית.
    התווית ניתנת מהתמלול, כך שאין כאן ניחוש של הבוט.
    """
    rows = []
    for i in numbers:
        who = getattr(segments[i], "speaker", "") or "לא ידוע"
        refs = getattr(segments[i], "refs", None) or {}
        extra = "".join(f"\n[{i}] {code}: {text}" for code, text in refs.items())
        if at and i in at:
            extra = f"\n[{i}] בקטע: {at[i]}" + extra
        rows.append(f"[{i}] דובר: {who}\n"
                    f"[{i}] מקור: {segments[i].text}{extra}\n"
                    f"[{i}] עברית: {lines[i]}")
    return "\n".join(rows)


async def enforce_addressee(segments: list[Segment], lines: list[str], notes: str,
                            on_step=None, footage=None) -> list[str]:
    """קובע לכל שורה אל מי פונים ואוכף את הצורה המתאימה.

    מחולק לחלונות שרצים במקביל. קריאה אחת על פרק שלם הייתה צריכה להחזיר
    את כל השורות בחזרה — אלפי שורות פלט — וזה לקח דקות ארוכות וסיכן
    חריגה ממגבלת הפלט. כאן כל חלון מחזיר רק את מה שהוא שינה.
    """
    indexed = [i for i in range(len(segments)) if lines[i]]
    if not indexed:
        return lines

    # [ADDRESSEE_ALL_LINES] כל השורות, תמיד. קודם נבדקו רק שורות של
    # דוברים שמגדרם לא הוכרע — אבל המעבר הזה קובע **אל מי** פונים, וזה
    # לא תלוי במגדר של מי שמדבר: גבר שמגדרו ודאי ואומר לאישה "אתה"
    # דולג. בנוסף הרשימה נשמרה מסרט לסרט, וצמצמה סרט אחד לפי דוברים
    # של סרט אחר. המחיר הוא זמן, והחלונות רצים במקביל
    schema = {
        "type": "object",
        "properties": {
            "fixes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "i": {"type": "integer"},
                        "addressee": {"type": "string"},
                        "he": {"type": "string"},
                    },
                    "required": ["i", "he"],
                },
            }
        },
        "required": ["fixes"],
    }

    small = await _small_ready(footage)
    starts = _addressee_starts(segments, indexed, small is not None)
    watched = 0
    workers = config.parallel(config.TRANSLATE_PARALLEL, config.GEMINI_API_KEYS)
    gate = asyncio.Semaphore(workers)
    changed = 0
    done = 0
    lock = asyncio.Lock()
    log.info("התאמת מגדר: %d חלונות, עד %d במקביל", len(starts), workers)

    def render(numbers: list[int], at: dict[int, str] | None = None) -> str:
        return _addressee_listing(segments, lines, numbers, at)

    async def one(start: int, stop: int) -> None:
        nonlocal changed, done, watched
        window = indexed[start:stop]
        before = indexed[max(0, start - ADDRESSEE_CONTEXT):start]
        after = indexed[stop:stop + ADDRESSEE_CONTEXT]

        near = [segments[i] for i in before + window + after]
        # שורות אולפן אמיתיות שבהן פונים לאשה ולגבר. ההחלטה למי
        # פונים נעשית מההקשר וזה עובד; מה שחסר היה **איך** צורה
        # כזאת נשמעת כשמקצוען כותב אותה, ולא כמו ספר לימוד
        guide = REFS_NOTE if any(getattr(segments[i], "refs", None)
                                 for i in window) else ""
        def ask(at: dict[int, str] | None = None) -> str:
            return guide + pinned_genders(notes, near) + idiom.gender_guide() + f"""מסמך הנחיות:
---
{_cap(notes, 12_000)}
---

הקשר קודם (לקריאה בלבד):
{render(before) or "(תחילת הסרטון)"}

הקשר הבא (לקריאה בלבד):
{render(after) or "(סוף הסרטון)"}

השורות לבדיקה:
{render(window, at)}

עבור עליהן לפי הסדר וקבע לכל אחת מי הדובר ואל מי הוא פונה. החזר **רק
את השורות שבהן הצורה לא תאמה את הנמען**, מתוקנות. שורה תקינה לא נכללת
בתשובה כלל. אם הכול תקין החזר מערך ריק.

החזר JSON: {{"fixes": [{{"i": <אינדקס>, "addressee": "יחיד/יחידה/רבים/אין",
"he": "<השורה המתוקנת>"}}]}}"""

        async def skip(why: str) -> None:
            """חלון שלא חזר נספר כמו חלון שחזר.

            קודם כשל החזיר return בלי לקדם את המונה, ולכן האחוזים
            נתקעו מתחת ל-100 לנצח — נמדד אצל המשתמש: "99% · בודק
            איכות 14/15 · אין תזוזה 10:26" על שלב שלמעשה הסתיים.
            דיווח שמשקר בדיוק ברגע שצריך אותו גרוע מאין דיווח
            """
            nonlocal done
            log.warning("חלון התאמת מגדר נכשל: %s", why)
            async with lock:
                done += len(window)
                if on_step:
                    await on_step(f"מתאים מגדר פנייה {done}/{len(indexed)}",
                                  REVIEW_TO + (ADDRESSEE_TO - REVIEW_TO)
                                  * done / max(1, len(indexed)))

        async with gate:
            # בתוך השער: קטע אחד לכל עובד בזיכרון, ולא כל הסרט בבת אחת
            clip, at = await _scene(small, segments, window)
            prompt = (SCENE_NOTE if clip else "") + ask(at)
            try:
                # תקרה לחלון בודד. asyncio.gather ממתין לאיטי שבהם,
                # ולכן חלון אחד שנתקע בלופ של נסיונות מחזיק את כל
                # השלב: נמדד אצל המשתמש 23 קריאות ו-1430 שניות המתנה
                # למודל על שלב שארך 1159 שניות — כלומר 1.2 קריאות
                # באוויר בממוצע מתוך שמונה שהגייט מרשה. לא המפתחות
                # היו הצוואר ולא המכסות (429 היה אפס), אלא הגרורים
                result = await _hedged(
                    lambda: gemini.ask_json(
                        ADDRESSEE_SYSTEM, prompt, schema=schema,
                        temperature=0.0,
                        model=config.ADDRESSEE_MODEL or None,
                        thinking=config.ADDRESSEE_THINKING, strong=True,
                        **({"clip": clip} if clip else {})),
                    config.ADDRESSEE_HEDGE_AFTER, config.ADDRESSEE_TIMEOUT,
                    f"מגדר {window[0]}-{window[-1]}")
                watched += bool(clip)
            except (gemini.GeminiError, asyncio.TimeoutError) as first:
                # מעבר המגדר הוא התיקון הנראה ביותר בעברית, ולכן הוא
                # מקבל ניסיון שני ותקרה משלו. נמדד על אותו סרט לפני
                # ואחרי שהוספתי כאן תקרה אחידה: צורות זכר קפצו מ-14
                # ל-51 בעוד שתי הדמויות נשים — חלונות שדולגו פשוט
                # נשארו בלי תיקון מגדר
                # הניסיון השני בלי הווידאו: אם הוא היה הסיבה, הוא לא יכשיל שוב
                log.warning("חלון התאמת מגדר נכשל (%s: %s) — ניסיון שני%s",
                            type(first).__name__, str(first)[:120],
                            " בלי הווידאו" if clip else "")
                prompt = ask()
                try:
                    result = await asyncio.wait_for(
                        gemini.ask_json(ADDRESSEE_SYSTEM, prompt,
                                        schema=schema, temperature=0.0,
                                        model=config.ADDRESSEE_MODEL or None,
                                        thinking=config.ADDRESSEE_THINKING,
                                        strong=True),
                        timeout=config.ADDRESSEE_TIMEOUT)
                except (gemini.GeminiError, asyncio.TimeoutError) as again:
                    await skip(f"{type(again).__name__} פעמיים")
                    return

        items = result.get("fixes") if isinstance(result, dict) else result
        async with lock:
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                try:
                    index = int(item["i"])
                    text = str(item.get("he", "")).strip()
                except (KeyError, TypeError, ValueError):
                    continue
                if not 0 <= index < len(lines) or not text:
                    continue
                # הצורות נכנסות, ניסוח חדש לא: השלב הזה אינו מתרגם
                text = genderforms.take(lines[index], text)
                if text != lines[index]:
                    log.info("מגדר [%d] (%s): %s ⇐ %s", index,
                             item.get("addressee", "?"), text[:45], lines[index][:45])
                    lines[index] = text
                    changed += 1
            done += len(window)
            if on_step:
                await on_step(f"מתאים מגדר פנייה {done}/{len(indexed)}",
                              REVIEW_TO + (ADDRESSEE_TO - REVIEW_TO)
                              * done / max(1, len(indexed)))

    await asyncio.gather(*(one(start, stop) for start, stop in starts))
    log.info("מעבר הנמענים תיקן %d שורות · צפה בסצנה ב-%d מתוך %d חלונות",
             changed, watched, len(starts))
    return lines


REPAIR_SYSTEM = """אתה מתקן שגיאות כתיב בכתוביות בעברית. בשורות שאתה
מקבל השתרבבו אותיות של שפה אחרת, בדרך כלל ערבית, לתוך מילים עבריות —
למשל "פתח" שנכתב "פתح", או "לאחיך" שנכתב "לאחيك".

תפקידך: לכתוב כל שורה מחדש בעברית תקנית בלבד, תוך שמירה מוחלטת על
המשמעות, הניסוח והפיסוק. אל תתרגם מחדש, אל תשפר סגנון, אל תשנה מילים
שאינן פגומות. רק תקן את האותיות הזרות למה שהיה אמור להיכתב בעברית.

אם בתוך השורה העברית נשארה **מילה שלמה** בשפה אחרת — למשל "بدقة" או
"نحو" — תרגם את המילה הזאת לעברית לפי המקור, והשאר את שאר השורה כמו
שהיא. שם מקום שנכתב באותיות זרות נכתב בעברית ("ולנסיה").

מחזיר תמיד JSON בלבד."""


# שורה באנגלית שלמה לא "פגומה" — היא לא תורגמה. הפרומפט של האותיות
# הערביות אומר "אל תתרגם", וזה נכון שם, אבל כאן זה בדיוק ההפך
REPAIR_EN_SYSTEM = """אתה מתרגם כתוביות לעברית. השורות שאתה מקבל לא
תורגמו ונשארו בשפת המקור. תרגם כל אחת לעברית טבעית, קצרה, כמו שמתרגם
אולפן מקצועי.

תיאורי צליל בסוגריים מרובעים — כמו [laughing] או [door creaks] — תרגם
גם הם, ושמור על הסוגריים: [צוחקת], [דלת נחרקת]. שמות של אנשים נשארים
כמו שהם. מחזיר תמיד JSON בלבד."""


async def repair_foreign(segments: list[Segment], lines: list[str],
                         indices: list[int], on_step=None) -> list[str]:
    """מתקן שורות בעייתיות: אותיות ערביות שנדבקו, או שורה באנגלית שלמה.

    שני סוגים שדורשים פרומפטים הפוכים: אותיות ערביות שנדבקו למילה
    עברית — לתקן בלי לתרגם. שורה באנגלית שלמה — לתרגם. לכן מפצלים
    ומריצים כל קבוצה בפעם אחת, בפרומפט שלה.
    """
    if not indices:
        return lines
    # כל שורה שלא תורגמה בכלל — אנגלית, ערבית או כל שפה — הולכת לתרגום
    in_english = [i for i in indices
                  if cleanup.english_line(lines[i])
                  or cleanup.untranslated(lines[i])]
    in_arabic = [i for i in indices if i not in in_english]
    if in_arabic:
        lines = await _repair_batch(segments, lines, in_arabic, on_step)
    if in_english:
        lines = await _repair_batch(segments, lines, in_english, on_step,
                                    english=True)
    return lines


async def _repair_batch(segments: list[Segment], lines: list[str],
                        indices: list[int], on_step=None,
                        english: bool = False) -> list[str]:
    """מתקן קבוצה אחת של שורות, באותו פרומפט. ראו repair_foreign.

    מתקן שורות שבהן השתרבבו אותיות משפה אחרת.

    עם תקרת זמן, ובכוונה. פסק הזמן הפנימי של ג'ימיני הוא 300 שניות
    לניסיון והוא מנסה על פני כמה מפתחות, כך שהשלב הזה יכול לרוץ רבע
    שעה בלי אף שורת לוג ובלי שהמסך יזוז — נמדד בשרת כעשר דקות על
    "מתקן אותיות זרות". וזה לא שווה את זה: הכתוביות כבר מוכנות, ומה
    שעומד על הפרק הוא כמה שורות בודדות עם אותיות לטיניות. עדיף סרט
    עם שלוש שורות פגומות מאשר עוד רבע שעה המתנה
    """
    if not indices:
        return lines
    # תקרה אפסית אינה "בלי הגבלה" אלא ביטול מוחלט: wait_for נכשל
    # מיד, והשלב נרשם בלוג כאילו ניסה. נמדד אצל המשתמש, שב-.env
    # שלו REPAIR_TIMEOUT=0 — ולכן אותיות ערביות שרדו לקובץ הסופי
    # בעוד הלוג אמר "עבר 0 שניות, ממשיכים בלעדיו"
    if config.REPAIR_TIMEOUT <= 0:
        log.warning("תיקון האותיות הזרות מבוטל (REPAIR_TIMEOUT=0) — "
                    "%d שורות נשארות כמו שהן", len(indices))
        return lines

    log.warning("נמצאו %d שורות עם אותיות זרות — שולח לתיקון", len(indices))
    if english:
        listing = "\n".join(f"[{i}] {segments[i].text}" for i in indices)
        system = REPAIR_EN_SYSTEM
        ask = ("תרגם כל שורה. החזר JSON: {\"lines\": [{\"i\": <אינדקס>, "
               "\"he\": \"<התרגום בעברית>\"}]}")
    else:
        listing = "\n".join(
            f'[{i}] מקור: {segments[i].text}\n[{i}] פגום: {lines[i]}' for i in indices
        )
        system = REPAIR_SYSTEM
        ask = ("החזר JSON: {\"lines\": [{\"i\": <אינדקס>, "
               "\"he\": \"<השורה בעברית תקנית>\"}]}")
    schema = {
        "type": "object",
        "properties": {
            "lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"i": {"type": "integer"}, "he": {"type": "string"}},
                    "required": ["i", "he"],
                },
            }
        },
        "required": ["lines"],
    }

    began = time.monotonic()

    async def tick() -> None:
        """שהמסך יזוז. בלי זה השלב נראה מת בדיוק כשהוא עובד."""
        while on_step:
            await asyncio.sleep(5)
            waited = int(time.monotonic() - began)
            await on_step(f"מתקן {len(indices)} שורות · {waited}ש "
                          f"מתוך {config.REPAIR_TIMEOUT:.0f}", QUALITY_TO)

    pulse = asyncio.create_task(tick())
    try:
        result = await asyncio.wait_for(gemini.ask_json(
            system,
            f"{listing}\n\n{ask}",
            schema=schema, temperature=0.0, model=config.LIGHT_MODEL,
        ), timeout=config.REPAIR_TIMEOUT)
    except asyncio.TimeoutError:
        log.warning("תיקון האותיות הזרות עבר %.0f שניות — ממשיכים בלעדיו "
                    "(%d שורות נשארות כמו שהן)",
                    config.REPAIR_TIMEOUT, len(indices))
        return lines
    except gemini.GeminiError as exc:
        log.warning("תיקון האותיות הזרות נכשל: %s", exc)
        return lines
    finally:
        pulse.cancel()

    fixed = 0
    for item in (_collect(result) or {}).items():
        index, text = item
        # ‫בשורה באנגלית התרגום העברי הוא התשובה, גם אם המודל החזיר
        # משהו עם לטינית. בשורה ערבית הבדיקה הישנה נשארת
        if english and 0 <= index < len(lines) and text.strip() \
                and index in indices and not cleanup.english_line(text) \
                and not cleanup.untranslated(text) \
                and not cleanup.FOREIGN.search(text):
            lines[index] = text.strip()
            fixed += 1
            continue
        if 0 <= index < len(lines) and text.strip() and not cleanup.has_foreign(text):
            log.info("תוקן [%d]: %s ⇐ %s", index, text[:40], lines[index][:40])
            lines[index] = text.strip()
            fixed += 1
    log.info("תוקנו %d שורות מתוך %d", fixed, len(indices))
    return lines


SPELL_SYSTEM = """אתה מגיה כתוביות בעברית. בכל שורה שאתה מקבל סומנה מילה
שבודק האיות אינו מכיר. לכל שורה מצורף המקור שממנו תורגמה.

אם המילה המסומנת היא שגיאת כתיב — תקן אותה, ורק אותה. אם היא שם של
אדם או מקום, מילה לועזית מקובלת או סלנג תקין — החזר את השורה בדיוק
כמו שהיא. אל תנסח מחדש, אל תשנה מילים אחרות ואל תשנה פיסוק.

מחזיר תמיד JSON בלבד."""


def _small_fix(before: str, after: str, marked: list[str]) -> bool:
    """האם השינוי הוא תיקון של מילה, ולא ניסוח מחדש.

    המודל התבקש לגעת במילה אחת. תשובה שמשנה יותר מזה נדחית, כי שלב
    שנועד לתקן אות אינו רשאי להחליף תרגום
    """
    old, new = before.split(), after.split()
    if abs(len(old) - len(new)) > 1:
        return False
    changed = [w for w in old if w not in new]
    if not changed or len(changed) > len(marked) + 1:
        return False
    # ורק אם לפחות אחת מהמילים המסומנות אכן נעלמה
    return any(not re.search(rf"(?<![א-ת]){re.escape(m)}(?![א-ת])", after)
               for m in marked)


async def repair_spelling(segments: list[Segment], lines: list[str],
                          known: str = "", on_step=None) -> list[str]:
    """מתקן שגיאות כתיב שבודק האיות סימן. ראו spelling.py."""
    marked = await spelling.suspects(lines, known)
    if not marked:
        return lines
    if len(marked) > config.SPELL_MAX_LINES:
        log.warning("בודק האיות סימן %d שורות — יותר מדי, מדלג",
                    len(marked))
        return lines
    log.info("בודק האיות סימן %d שורות", len(marked))
    if on_step:
        await on_step(f"מגיה {len(marked)} מילים חשודות", QUALITY_TO)
    listing = "\n".join(
        f"[{i}] מקור: {segments[i].text}\n[{i}] עברית: {lines[i]}\n"
        f"[{i}] מסומן: {', '.join(words)}"
        for i, words in sorted(marked.items()))
    schema = {
        "type": "object",
        "properties": {"lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"i": {"type": "integer"},
                           "he": {"type": "string"}},
            "required": ["i", "he"]}}},
        "required": ["lines"],
    }
    try:
        result = await asyncio.wait_for(gemini.ask_json(
            SPELL_SYSTEM,
            f"{listing}\n\nהחזר JSON: {{\"lines\": [{{\"i\": <אינדקס>, "
            f"\"he\": \"<השורה>\"}}]}}",
            schema=schema, temperature=0.0, model=config.LIGHT_MODEL),
            timeout=max(30.0, config.REPAIR_TIMEOUT))
    except (asyncio.TimeoutError, gemini.GeminiError) as exc:
        log.warning("הגהת האיות נכשלה (%s) — ממשיכים בלעדיה", exc)
        return lines
    fixed = 0
    for index, text in _collect(result).items():
        text = (text or "").strip()
        if index not in marked or not text or text == lines[index]:
            continue
        if cleanup.has_foreign(text) or not _small_fix(
                lines[index], text, marked[index]) or genderforms.flips(
                lines[index], text):
            continue
        log.info("איות [%d]: %s ⇐ %s", index, text[:40], lines[index][:40])
        lines[index] = text
        fixed += 1
    log.info("הגהת איות: תוקנו %d מתוך %d שורות מסומנות", fixed, len(marked))
    return lines


CONDENSE_SYSTEM = (
    "אתה עורך כתוביות עברית מקצועי. השורות שתקבל מהירות מדי לקריאה בזמן "
    "שהן על המסך, וצריך לקצר כל אחת עד אורך היעד שלה — כמו שעורך כתוביות "
    "מקצועי עושה. מותר: להשמיט מילות מילוי (טוב, אז, נו, אתה יודע), חזרות "
    "וכפילויות ('בתי, ילדתי' ← 'ילדתי'), פנייה שחוזרת על עצמה, ולנסח קצר "
    "יותר באותה משמעות. אסור: לשנות את המשמעות, את מגדר הדובר או הנמען, "
    "שמות, מספרים או את הטון; אסור להוסיף מידע. מקף דו-שיח בתחילת שורה "
    "נשאר. אם אי אפשר לקצר בלי לאבד משמעות — החזר את השורה כמו שהיא."
)


def too_fast(segments: list[Segment], lines: list[str]) -> dict[int, int]:
    """שורה ← אורך היעד בתווים, לשורות שאי אפשר לקרוא בזמן שלהן.

    הזמן שנמדד: מתחילת השורה עד תחילת הבאה (לא יותר מ-7 שניות) — כי
    כתובית יכולה להישאר על המסך גם בשקט שאחרי הדיבור. רק מה שמהיר מדי
    גם בזמן הזה מקוצר; השאר נשאר מילה במילה"""
    out: dict[int, int] = {}
    for index, segment in enumerate(segments):
        text = (lines[index] if index < len(lines) else "") or ""
        letters = len(" ".join(text.split()))
        if letters < 12:
            continue
        end = segment.end
        if index + 1 < len(segments):
            end = max(end, min(segments[index + 1].start, segment.start + 7.0))
        span = max(0.3, end - segment.start)
        if letters / span > config.CONDENSE_CPS:
            out[index] = max(8, int(span * config.CONDENSE_TARGET_CPS))
    return out


async def condense(segments: list[Segment], lines: list[str],
                   notes: str = "", on_step=None) -> list[str]:
    """מקצר שורות שמהירות מדי לקריאה, בלי לגעת במשמעות ובמגדר."""
    if not config.CONDENSE:
        return lines
    marked = too_fast(segments, lines)
    if not marked:
        return lines
    if len(marked) > config.CONDENSE_MAX_LINES:
        # המון שורות מהירות — כנראה תזמון שבור ולא ניסוח. הקיצור לא יציל
        log.warning("%d שורות מהירות מדי — יותר מדי לקיצור, מקצר רק את "
                    "%d המהירות ביותר", len(marked), config.CONDENSE_MAX_LINES)
        fastest = sorted(marked, key=lambda i: marked[i] / max(1, len(lines[i])))
        marked = {i: marked[i] for i in fastest[:config.CONDENSE_MAX_LINES]}
    if on_step:
        await on_step(f"מקצר {len(marked)} שורות מהירות לקריאה", QUALITY_TO)
    listing = "\n".join(
        f"[{i}] מקור: {segments[i].text}\n[{i}] עברית ({len(lines[i])} תווים, "
        f"יעד עד {target}): {lines[i]}"
        for i, target in sorted(marked.items()))
    schema = {
        "type": "object",
        "properties": {"lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"i": {"type": "integer"},
                           "he": {"type": "string"}},
            "required": ["i", "he"]}}},
        "required": ["lines"],
    }
    try:
        result = await asyncio.wait_for(gemini.ask_json(
            CONDENSE_SYSTEM + "\n\nמגדר הדמויות והנמענים לפי מסמך ההנחיות:\n"
            + _cap(gender_table(notes) or "", 1500),
            f"{listing}\n\nהחזר JSON: {{\"lines\": [{{\"i\": <אינדקס>, "
            f"\"he\": \"<השורה המקוצרת>\"}}]}}",
            schema=schema, temperature=0.0, model=config.LIGHT_MODEL),
            timeout=max(30.0, config.REPAIR_TIMEOUT))
    except (asyncio.TimeoutError, gemini.GeminiError) as exc:
        log.warning("קיצור השורות המהירות נכשל (%s) — ממשיכים בלעדיו", exc)
        return lines
    done = 0
    for index, text in _collect(result).items():
        text = " ".join((text or "").split())
        old = lines[index] if 0 <= index < len(lines) else ""
        if index not in marked or not text or text == old:
            continue
        # שומרים רק קיצור אמיתי, בעברית, בלי מספר שאבד ובלי אות זרה
        if (len(text) >= len(old) * 0.95 or not cleanup.HEBREW.search(text)
                or cleanup.has_foreign(text)
                or sorted(_digits(old)) != sorted(_digits(text))
                or len(text) < len(old) * 0.4
                or genderforms.flips(old, text)):
            continue
        log.info("קיצור [%d]: %s ⇐ %s", index, text[:50], old[:50])
        lines[index] = text
        done += 1
    log.info("קיצור לקריאה: %d מתוך %d שורות מהירות", done, len(marked))
    return lines


async def research_notes(numbered: str, language: str, on_step=None,
                         title: str = "", budget: float = 0.0) -> str:
    """בונה את מסמך ההנחיות בכמה קריאות מקבילות במקום אחת סדרתית.

    קודם זו הייתה קריאה אחת על כל הפרק, עם חיפוש גוגל, ובלי שום דיווח
    התקדמות — החלק הסדרתי היחיד בצינור שכולו מקבילי, ובמקרה הרע שש
    דקות של שקט מוחלט לפני שהתרגום בכלל התחיל.

    עכשיו מיפוי הדוברים רץ בלי חיפוש (הוא לא צריך אותו, והחיפוש הוא מה
    שמאט), ובמקביל אליו חילוץ השמות והמונחים רץ מחולק לקטעים — כל קטע
    על מפתח אחר. הזמן הוא של הקריאה האיטית ביותר, לא של הסכום.
    """
    # חילוץ השמות והמונחים קיים כדי לשמור עקביות לאורך פרק ארוך: שאותו
    # שם ייכתב אותו דבר בדקה 3 ובדקה 50. הוא עושה לשם כך חיפוש באינטרנט,
    # וזה החלק האיטי — נמדד 69 שניות על סרטון של 30 שניות. בתמליל קצר
    # אין מה לשמור עליו עקבי, והמחיר הוא כל זמן ההמתנה של המשתמש.
    # מיפוי הדוברים נשאר תמיד: מגדר חשוב גם בחמש שורות
    if len(numbered) < config.RESEARCH_FACTS_MIN:
        log.info("תמליל קצר (%d תווים) — מדלגים על חילוץ המונחים", len(numbered))
        chunks = []
    else:
        chunks = [numbered[i:i + FACTS_CHUNK]
                  for i in range(0, min(len(numbered),
                                        FACTS_CHUNK * FACTS_CHUNKS_MAX),
                                 FACTS_CHUNK)] or [numbered]

    done = 0
    total = len(chunks) + 1
    gate = asyncio.Lock()
    # מה רץ ברגע זה ומתי התחיל. בלי זה ההתקדמות דיווחה רק בסיום כל
    # קריאה, והמסך נראה תקוע על אותו אחוז כל עוד שלוש הקריאות באוויר —
    # בדיוק התחושה של "נתקע בהתחלה"
    live: dict[str, float] = {}

    async def refresh() -> None:
        if not on_step:
            return
        now = time.monotonic()
        running = " · ".join(f"{name} {int(now - t)}ש"
                             for name, t in sorted(live.items()))
        label = running or "מסכם"
        await on_step(f"חוקר את התוכן {done}/{total} · {label}",
                      RESEARCH_TO * done / total)

    async def ticker() -> None:
        """מזיז את המסך בזמן שהקריאות הארוכות רצות."""
        while True:
            await asyncio.sleep(3)
            async with gate:
                await refresh()

    async def call(name: str, coro) -> str:
        nonlocal done
        started = time.monotonic()
        async with gate:
            live[name] = started
            await refresh()
        try:
            return await coro
        finally:
            spent = time.monotonic() - started
            # המספר שחסר לנו: כמה כל קריאת חקר באמת לוקחת
            log.info("חקר — %s הסתיים ב-%.0f שניות", name, spent)
            async with gate:
                live.pop(name, None)
                done += 1
                await refresh()

    async def people() -> str:
        # החיפוש היה כבוי תמיד, בעוד הפרומפט מורה למודל לבסס את
        # טבלת הדמויות על "רשימת השחקנים שחיפשת ברשת". ביקשנו ממנו
        # להסתמך על חיפוש שמעולם לא הרשינו לו לעשות, והתוצאה הייתה
        # שהשורה נשמטה — "אין שורת @דמויות במסמך החקר" — והמגדר
        # נפל חזרה לניחוש מהטקסט.
        #
        # עם שם הסרטון יש מה לחפש, ורשימה רשמית אומרת מי גבר ומי
        # אישה בוודאות. בלי שם אין עוגן לחיפוש, והוא רק מאט
        return await gemini.research(
            PEOPLE_SYSTEM,
            PEOPLE_USER.format(
                titled=(PEOPLE_TITLE.format(title=title) if title else ""),
                language=language,
                transcript=_cap(numbered, config.PEOPLE_CHARS, "מיפוי דמויות")),
            grounded=bool(title),
        )

    async def facts(index: int, chunk: str) -> str:
        # בלי רשת: זו קריאה וחילוץ בלבד, והחיפוש הוא מה שהאט אותה
        return await gemini.research(
            FACTS_SYSTEM,
            FACTS_USER.format(
                titled=(FACTS_TITLE.format(title=title) if title else ""),
                part=index + 1, total=len(chunks),
                language=language, transcript=chunk),
            # עם רשת כשיש שם סרט: רק אז יש מה לחפש שאינו מגיע
            # מהתמליל עצמו. בלי שם, חיפוש כאן רק מאט
            grounded=bool(title),
        )

    async def verify(items: str) -> str:
        """אימות אינטרנט אחד וקצר, רק על מה שסומן כלא ודאי."""
        return await gemini.research(VERIFY_SYSTEM,
                                     VERIFY_USER.format(items=items))

    if on_step:
        await on_step(f"חוקר את התוכן 0/{total}", 0.0)

    # budget: חקר שרץ ברקע, במקביל ליישור התזמונים, אינו מעכב איש — ולכן
    # מקבל תקרה רחבה יותר, ואימות ברשת שהיה נחתך מספיק לרוץ עד הסוף
    budget = budget or config.RESEARCH_BUDGET
    deadline = time.monotonic() + budget
    pulse = asyncio.create_task(ticker())
    jobs = [asyncio.ensure_future(call("דוברים", people()))]
    jobs += [asyncio.ensure_future(call(f"עובדות {i + 1}", facts(i, chunk)))
             for i, chunk in enumerate(chunks)]
    try:
        # תקרת זמן לכל השלב. החקר הוא שיפור ולא תנאי, וחיפוש אחד איטי
        # החזיק עד כה את המשתמש בלי שקיבל דבר. מה שהספיק נכנס, מה שלא
        # נזנח — ותרגום עם מסמך חלקי טוב מתרגום שמתחיל שלוש דקות מאוחר
        await asyncio.wait(jobs, timeout=max(1.0, deadline - time.monotonic()))
    finally:
        pulse.cancel()

    late = [job for job in jobs if not job.done()]
    for job in late:
        job.cancel()
    if late:
        log.warning("חרגו מתקרת החקר (%.0fש) ונזנחו %d קריאות מתוך %d",
                    budget, len(late), len(jobs))

    parts = []
    for job in jobs:
        try:
            parts.append(job.result() if job.done() and not job.cancelled()
                         else "")
        except Exception as exc:        # noqa: BLE001 — קריאה שנפלה מדולגת
            log.debug("קריאת חקר נכשלה: %s", exc)
            parts.append("")

    who, *found = parts
    sections = [who.strip()] if who.strip() else []
    merged = "\n\n".join(part.strip() for part in found if part.strip())
    if merged:
        sections.append("שמות, מונחים וציטוטים שאותרו:\n" + merged)

    # אימות ברשת רק אם יש מה לאמת. שורות שסומנו ב-(?) הן בדיוק אלה
    # שהמודל אינו בטוח בהן; כשאין אף אחת, אין סיבה לצאת לרשת בכלל
    unsure = [line for line in merged.splitlines() if "(?)" in line]
    if unsure:
        trimmed = "\n".join(unsure[:config.VERIFY_MAX_ITEMS])
        log.info("אימות ברשת: %d פריטים לא ודאיים (מתוך %d שורות)",
                 len(unsure), len(merged.splitlines()))
        # האימות היה מחוץ לתקרה, ולכן שלב שתוקצב ל-150 שניות נמדד
        # ב-510: שש דקות של חיפוש ברשת בלי שום גבול. הוא חולק את אותה
        # תקרה עם השאר ומקבל את מה שנשאר ממנה
        spare = deadline - time.monotonic()
        if spare < config.VERIFY_MIN_SECONDS:
            log.info("לא נותר זמן בתקרת החקר (%.0fש) — מדלגים על האימות",
                     spare)
            checked = ""
        else:
            try:
                checked = await asyncio.wait_for(
                    call("אימות ברשת", verify(trimmed)), timeout=spare)
            except (Exception, asyncio.TimeoutError) as exc:   # noqa: BLE001
                log.warning("האימות נכשל או חרג ומדולג: %s", exc)
                checked = ""
        if checked.strip():
            sections.append("איותים שאומתו:\n" + checked.strip())
    else:
        log.info("אין פריטים לא ודאיים — מדלגים על חיפוש ברשת")
    notes = "\n\n".join(sections)
    log.info("מסמך הנחיות נוצר: %d תווים מתוך %d קריאות", len(notes), total)
    return notes


def numbered_text(segments: list[Segment]) -> str:
    """התמליל הממוספר שהחקר קורא — אותו פורמט בכל מקום שמתחיל חקר."""
    # עם תווית הדובר: החקר מתבקש למפות אותה למגדר, ולא ראה אותה
    return "\n".join(
        f"[{s.index}] " + (f"(דובר {s.speaker}) " if getattr(s, "speaker", "")
                           else "") + s.text for s in segments)


_LINE_REF = re.compile(r"((?:מ|ב|ל|ו|עד )?שור(?:ה|ות)\s+|\[)(\d+)"
                       r"(?:(\s*[-–]\s*|\s+עד\s+|\s*,\s*)(\d+))?")


def renumber(notes: str, moved: dict[int, int]) -> str:
    """מתקן מספרי שורות במסמך החקר אחרי שהשורות זזו.

    החקר מתחיל מוקדם, לפני היישור ולפני השלמת הדיבור החסר — וההשלמה
    מכניסה שורות חדשות באמצע ומספרת הכול מחדש. "משורה 412 הוא פונה
    לאישה" חייב להצביע על אותה שורה גם אחרי המספור החדש. moved: מספר
    ישן ← מספר חדש. שורה שנמחקה (הזיה) ממופה לשורה שאחריה"""
    if not moved or not notes:
        return notes
    known = sorted(moved)

    def to_new(old: int) -> int:
        if old in moved:
            return moved[old]
        later = [k for k in known if k > old]
        return moved[later[0]] if later else moved[known[-1]]

    def swap(match: re.Match) -> str:
        text = match.group(1) + str(to_new(int(match.group(2))))
        if match.group(4):
            text += match.group(3) + str(to_new(int(match.group(4))))
        return text

    return _LINE_REF.sub(swap, notes)


class PartialTranslation(RuntimeError):
    """רוב הסרט לא תורגם. הקובץ לא נשלח כתוצאה — אבל מה שכן תורגם נשמר
    כאן (lines: עברית איפה שהצליח, המקור בשאר), כדי שיישלח כטיוטה.

    נמדד אצל המשתמש: 1661 שורות, 450 תורגמו, ואז המכסה נגמרה — וכל
    העבודה נזרקה, כי התרגום החלקי חי רק בזיכרון"""

    def __init__(self, lines: list[str], untranslated: list[int], message: str):
        super().__init__(message)
        self.lines = list(lines)
        self.untranslated = list(untranslated)
        self.draft = None


async def build_hebrew(segments: list[Segment], language: str,
                       on_step=None, title: str = "",
                       measured: dict[str, str] | None = None,
                       research: "asyncio.Future | None" = None,
                       footage: "asyncio.Future | None" = None
                       ) -> tuple[list[str], str]:
    """מחזיר את שורות העברית (באורך ובסדר של הסגמנטים) ואת מסמך ההנחיות.

    research: חקר שכבר התחיל ברקע (pipeline מתחיל אותו מוקדם, במקביל
    לשלבים שאינם צריכים אותו). נכשל או חסר — רץ כאן כרגיל"""
    numbered = numbered_text(segments)

    async def staged(label: str, coro):
        """מריץ שלב ומדווח כמה מהזמן שלו עבר בהמתנה למכסה.

        השאלה "המפתחות מגבילים אותנו או שהקריאות פשוט איטיות" חזרה שוב
        ושוב ואי אפשר היה להכריע בה מהצד. כאן היא נענית במספרים: המתנה
        למפתח פנוי מול המתנה לתשובת המודל, ומספר ה-429 בפועל
        """
        gemini.tally.reset()
        started = time.monotonic()
        result = await coro
        log.info("%s · סה״כ %.0fש | %s", label,
                 time.monotonic() - started, gemini.tally.report(label))
        return result

    notes = ""
    if research is not None:
        try:
            if on_step and not research.done():
                await on_step("מסיים את החקר שרץ ברקע", 0.0)
            notes = await staged("חקר (ברקע)", research)
        except Exception as exc:  # noqa: BLE001 — חוקרים מחדש כאן
            log.warning("החקר ברקע נכשל (%s) — חוקר מחדש", exc)
            notes = ""
    if not notes:
        notes = await staged("חקר",
                             research_notes(numbered, language, on_step, title))
    if not notes:
        notes = "לא התקבל מסמך הנחיות. הסק מגדרים ונמענים מתוך הקונטקסט עצמו, בזהירות."
    # שמות שנקבעו בפרקים קודמים של אותה סדרה: חובה, לא הצעה
    notes += qa_checks.series_note(title)

    # טורקית — רוב השימוש בבוט. אין בה מין דקדוקי, אבל יש סימנים ודאיים:
    # Bey/Hanım אחרי שם, ופנייה ישירה (kızım, oğlum, abla, abi). הם
    # מוצמדים לשורות כ-↳ מגדר ונכנסים למסמך ההנחיות, יחד עם מדריך תעתיק
    from . import turkish
    sources = [s.text for s in segments] + [
        (getattr(s, "refs", None) or {}).get("tr", "") for s in segments]
    if language.lower().startswith(("tr", "turk")) or turkish.looks_turkish(sources):
        tagged, names = turkish.attach(segments)
        notes += turkish.notes_for(names)
        log.info("טורקית: %d שורות עם פנייה ודאית, %d דמויות עם מגדר מתואר",
                 tagged, len(names))

    # מגדר לכל דמות בשם: תווית SDH ("[Luna over device]") + הקול שנמדד
    from . import voicegender
    cast = voicegender.cast_genders(segments)
    if cast:
        notes += voicegender.cast_note(cast)
        log.info("מגדר דמויות (SDH + קול): %s",
                 ", ".join(f"{k}={v}" for k, v in sorted(cast.items())))

    # המגדר נקבע פעם אחת, מזיהוי הדוברים, ונעוץ בכל חלון תרגום. קריאה
    # אחת קטנה שמייתרת סריקה שלמה אחריה
    if on_step:
        await on_step("מזהה את מגדר הדוברים", RESEARCH_TO)
    genders, sure = await staged("מגדר דוברים",
                                 speaker_genders(segments, language, notes))
    # המדידה האקוסטית גוברת על ההסקה מהטקסט. זה לא עניין של
    # אמון במודל: הקול הוא נתון שנמדד, וההסקה מהטקסט היא ניחוש מתוך
    # מה שנאמר. היכן שהמדידה שתקה — מוזיקה, רעש, או התחום שבו גברים
    # ונשים חופפים — ההסקה ממשיכה להכריע לבדה
    kept = dict(speaker_rows(genders))
    for who, gender in sorted((measured or {}).items()):
        if kept.get(who, gender) != gender:
            log.warning("דובר %s: הטקסט אמר %s, הקול נמדד כ-%s — "
                        "הולכים אחרי הקול", who, kept[who], gender)
        kept[who] = gender
    if kept:
        # [GENDERS_REACH_PROMPTS] הטבלה נכנסת למסמך עצמו, במקום השורה
        # שהחקר ניחש. קודם היא חושבה, נרשמה בלוג — ולא הגיעה לשום
        # פרומפט: התרגום קרא את הניחוש של החקר, גם כשהקול סתר אותו
        genders = " · ".join(f"{who}={gender}" for who, gender in kept.items())
        notes = f"@מגדר: {genders}\n" + _GENDER_LINE.sub("", notes)
        log.info("מגדר נעוץ: %d דוברים, מהם %d מהקול",
                 len(kept), len(measured or {}))

    lines = await staged("תרגום",
                         _translate_all(segments, language, notes, on_step))
    # המשמעות לפני המגדר: שורה שתורגמה מחדש צריכה לעבור גם היא את
    # מעבר הפנייה, ולא לצאת אחריו עם צורה שאיש לא בדק
    if on_step:
        await on_step("בודק משמעות מול המקור", TRANSLATE_TO)
    lines = await staged("בדיקת משמעות",
                         _quality_pass(segments, lines, notes, on_step))
    if sure and not config.ADDRESSEE_ALWAYS:
        log.info("מדלגים על מעבר מגדר הפנייה — הטבלה הכריעה את כל הדוברים")
    else:
        if on_step:
            await on_step("מתאים מגדר פנייה", REVIEW_TO)
        lines = await staged("מגדר פנייה",
                             enforce_addressee(segments, lines, notes, on_step,
                                               footage))

    # ניקוי ארטיפקטים: ניקוד מוסר ישירות, אותיות זרות נשלחות לתיקון ממוקד
    lines, foreign = cleanup.clean(lines)
    if on_step:
        await on_step("מסיים", QUALITY_TO)
    if foreign:
        if on_step:
            await on_step("מתקן אותיות זרות", QUALITY_TO)
        lines = await repair_foreign(segments, lines, foreign, on_step)
        lines, left = cleanup.clean(lines)
        # סבב שני על מה שנשאר. נמדד אצל המשתמש: שבע שורות עם ערבית שרדו
        # לקובץ הסופי, בתרגום מכתוביות ערביות. תשובה אחת של המודל לא
        # תמיד מתקנת הכול — ניסיון נוסף, במפתח אחר, תופס את רובן
        if left:
            # המתנה לפני הסבב השני. נמדד אצל המשתמש: הסבב הראשון נכשל
            # תוך שנייה כי כל תשעת המפתחות היו בקירור בסוף העבודה —
            # התרגום והמגדר כבר מיצו את המכסה לדקה. הקירור הוא 15 שניות,
            # ולכן המתנה קצרה מספיקה כדי שהתיקון יקבל מפתח פנוי
            log.warning("אחרי התיקון נשארו %d שורות עם אותיות זרות — "
                        "ממתין %.0f שניות למפתח פנוי וסבב נוסף",
                        len(left), config.REPAIR_RETRY_REST)
            if on_step:
                await on_step("ממתין למפתח פנוי ומתקן שוב", QUALITY_TO)
            await asyncio.sleep(config.REPAIR_RETRY_REST)
            lines = await repair_foreign(segments, lines, left, on_step)
            lines, left = cleanup.clean(lines)
            if left:
                log.warning("%d שורות עם אותיות זרות נשארו גם אחרי שני "
                            "סבבים: %s", len(left),
                            " · ".join(lines[i][:40] for i in left[:8]))

    # הגהה מלאה ב-Groq: כל השורות, במנות במקביל. תופס מה שבדיקה לפי
    # אותיות אינה רואה — מילים שבורות ושגיאות כתיב בעברית עצמה ("מטאטן",
    # "שתגעת", "תפקר" — מקובץ אמיתי של המשתמש)
    from . import groqfix
    if groqfix.available() and config.GROQ_PROOFREAD:
        if on_step:
            await on_step("הגהה: Groq עובר שורה-שורה", QUALITY_TO)
        try:
            proof = await asyncio.wait_for(
                groqfix.proofread(lines, [s.text for s in segments]),
                timeout=config.GROQ_PROOF_TIMEOUT + 10)   # המועד בפנים
            _take_edits(lines, proof)
        except asyncio.TimeoutError:
            log.warning("הגהת Groq עברה %.0f שניות — ממשיכים בלעדיה",
                        config.GROQ_PROOF_TIMEOUT)

    # מעבר עריכה: מה שההגהה אינה תופסת כי כל המילים בו תקינות — משמעות
    # שגויה, תרגום מילולי של ביטוי, עברית שאיש לא היה אומר
    if groqfix.available() and config.GROQ_EDIT:
        if on_step:
            await on_step("עריכה: Groq בודק משמעות וטבעיות", QUALITY_TO)
        try:
            edits = await asyncio.wait_for(
                groqfix.edit(lines, [s.text for s in segments]),
                timeout=config.GROQ_EDIT_TIMEOUT + 10)
            _take_edits(lines, edits)
        except asyncio.TimeoutError:
            log.warning("עריכת Groq עברה %.0f שניות — ממשיכים בלעדיה",
                        config.GROQ_EDIT_TIMEOUT)

    # בדיקה אחרונה לפני כל קובץ: כל שורה שעדיין יש בה אות זרה — ערבית,
    # סינית, יפנית, רוסית — נשלחת ל-Groq. שירות נפרד עם מכסה משלו, ולכן
    # הוא מתקן גם כשהמכסה של ג'ימיני נגמרה, וזה בדיוק מה שהשאיר ערבית בקבצים
    lines, left = cleanup.clean(lines)
    if left:
        if on_step:
            await on_step("בדיקה אחרונה: מתקן שורות שבורות", QUALITY_TO)
        mended = await groqfix.fix([(i, segments[i].text, lines[i]) for i in left])
        for index, text in mended.items():
            lines[index] = text
        lines, left = cleanup.clean(lines)
        if left:
            log.warning("אחרי Groq נשארו %d שורות עם אותיות זרות: %s",
                        len(left), " · ".join(lines[i][:40] for i in left[:8]))

    # אחרון: שגיאות כתיב. אחרי כל מה שמשנה טקסט, כדי שלא ייווצרו חדשות
    lines = await repair_spelling(segments, lines, notes, on_step)

    # שורות מהירות מדי לקריאה מקוצרות — אחרי כל מה שמשנה ניסוח, ולפני
    # איחוד השמות (שרק מחליף צורה ואינו משנה אורך באופן ממשי)
    lines = await condense(segments, lines, notes, on_step)

    # בדיקות בקוד: שם אחד בצורה אחת לכל הסרט (ולכל הסדרה), ופיסוק נקי
    lines = consistent_names(segments, lines, title)
    lines, same = qa_checks.same_lyrics([s.text for s in segments], lines)
    if same:
        log.info("שירים: %d שורות חוזרות יושרו לאותו תרגום", same)
    return lines, notes


def _take_edits(lines: list[str], edits: dict[int, str]) -> None:
    """תיקוני הגהה ועריכה, בלי אלה שהופכים זכר ונקבה.

    ההגהה רואה משפט ולא שיחה. כשהיא "מתקנת" את "תביאי" ל"תביא" היא
    מנחשת, אחרי שמעבר הפנייה כבר קבע לפי הדובר והקול
    """
    refused = 0
    for index, text in edits.items():
        if genderforms.flips(lines[index], text):
            refused += 1
            continue
        lines[index] = text
    if refused:
        log.info("נדחו %d תיקונים שהפכו זכר ונקבה", refused)


def consistent_names(segments: list[Segment], lines: list[str],
                     title: str = "") -> list[str]:
    """שם שתורגם בכמה צורות מאוחד לצורה אחת; הצורות נשמרות לסדרה."""
    try:
        pinned = qa_checks.series_names(title)
        forms, fixes = qa_checks.name_forms([s.text for s in segments],
                                            lines, pinned)
        lines, changed = qa_checks.apply_fixes(lines, fixes)
        if changed:
            log.info("אוחדו שמות ב-%d שורות: %s", len(changed),
                     ", ".join(f"{a}→{b}" for a, b in list(fixes.items())[:8]))
        lines = [qa_checks.tidy_punctuation(line) for line in lines]
        qa_checks.remember_series(title, forms)
    except Exception:  # noqa: BLE001 — בדיקה, לא שלב שמותר לו להפיל עבודה
        log.exception("בדיקת השמות נכשלה — ממשיכים בלעדיה")
    return lines


def _windows(segments: list[Segment]) -> list[tuple[int, int]]:
    """חלונות תרגום שנחתכים בשתיקה, ולא באמצע שיחה.

    חיתוך כל 50 שורות נפל באמצע משפט: חצי ראשון תורגם בקריאה אחת וחצי
    שני באחרת, בלי שאחת ראתה את התרגום של השנייה. בשליש האחרון של כל
    חלון בוחרים את הרווח הארוך ביותר בין שורות — שם מתחלפת הסצנה
    """
    out, start, total = [], 0, len(segments)
    while start < total:
        stop = min(start + WINDOW, total)
        if stop < total:
            first = start + max(1, WINDOW * 2 // 3)
            stop = max(range(first, stop + 1), key=lambda i: (
                segments[i].start - segments[i - 1].end, i))
        out.append((start, stop))
        start = stop
    return out


async def _translate_all(segments: list[Segment], language: str, notes: str,
                         on_step=None) -> list[str]:
    """מתרגם את כל החלונות במקביל.

    כל חלון עומד בפני עצמו: ההקשר שלו נלקח משורות המקור שלפניו ואחריו,
    ולא מתרגום של חלון קודם. לכן אין סיבה להריץ אותם בזה אחר זה, ומפתח
    לכל חלון מנצל את כל המפתחות במקום אחד.
    """
    # שורות שלא תורגמו אחרי כל הניסיונות. נאספות כאן כדי להיאמר
    # למשתמש בסוף, במקום לצאת אליו כאנגלית בלי הסבר
    failed: list[int] = []
    out: list[str] = [""] * len(segments)
    schema = {
        "type": "object",
        "properties": {
            "lines": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"i": {"type": "integer"}, "he": {"type": "string"}},
                    "required": ["i", "he"],
                },
            }
        },
        "required": ["lines"],
    }

    ends = dict(_windows(segments))
    starts = list(ends)
    # חלונות שהמודל החלש תרגם, כי המכסה של הטובים נגמרה באותו רגע
    weak: set[int] = set()
    workers = config.parallel(config.TRANSLATE_PARALLEL, config.GEMINI_API_KEYS)
    gate = asyncio.Semaphore(workers)
    finished = 0
    # אותו תיקון שנעשה בשלב החקר: בלי דיווח בזמן אמת, חלון שרץ דקה
    # משאיר על המסך את ההודעה של השלב הקודם — ונראה כאילו שום דבר לא
    # קורה. בקליפ קצר יש חלון אחד בלבד, ואז זה כל משך התרגום
    live: dict[int, float] = {}
    report_lock = asyncio.Lock()
    log.info("מתרגם %d חלונות, עד %d במקביל", len(starts), workers)

    async def refresh() -> None:
        if not on_step:
            return
        now = time.monotonic()
        if live:
            oldest = int(now - min(live.values()))
            # למה זה לוקח זמן, ולא רק כמה. חלון בודד שרץ דקה נראה
            # זהה בשני המקרים, והמשתמש אינו יכול לדעת אם אנחנו חנוקים
            # במכסת המפתחות או שהמודל עצמו איטי
            stuck = gemini.waiting_for_key()
            why = " · ממתין למפתח" if stuck else " · ממתין למודל"
            note = (f"מתרגם {finished}/{len(segments)} שורות · "
                    f"{len(live)} חלונות בעבודה · {oldest}ש{why}")
        else:
            note = f"מתרגם {finished}/{len(segments)} שורות"
        await on_step(note, TRANSLATE_FROM + (TRANSLATE_TO - TRANSLATE_FROM)
                      * finished / max(1, len(segments)))

    async def ticker() -> None:
        while True:
            await asyncio.sleep(3)
            async with report_lock:
                await refresh()

    async def translate_window(start: int) -> None:
        nonlocal finished
        async with report_lock:
            live[start] = time.monotonic()
            await refresh()
        stop = ends[start]
        window = segments[start:stop]
        before = segments[max(0, start - CONTEXT):start]
        after = segments[stop:stop + CONTEXT]
        trace: dict = {}

        pinned = pinned_genders(notes, before + window + after)
        # זיכרון התרגום: ההתאמות הקרובות לשורות של החלון הזה בלבד.
        # חיפוש פר-חלון ולא פעם אחת לכל הסרט, כי התאמה רלוונטית לקטע
        # אחד היא דוגמה רחוקה לקטע אחר — ודוגמה רחוקה מזיקה
        examples = memory.as_prompt(memory.find([s.text for s in window]))
        # ‫ובנק הסגנון — קבצים עבריים של אולפן שאין להם צד מקור.
        # משבצת נפרדת ומסומנת בכוונה: מדידות מראות שדוגמאות בשפת
        # המטרה לבד מועילות לסגנון ולהתפלגות הפלט, אבל אינן מלמדות
        # מיפוי מקור→מטרה. לערבב אותן עם זוגות אמיתיים היה שולח את
        # המודל לקחת מהן תוכן. ‏start מחליף את הקטע בין חלונות, כדי
        # שהוא לא יראה את אותן שורות שוב ושוב ויתחיל להחזיר אותן
        manner = studio.style_prompt(seed=start + 1)
        # ‫ומדריך העברית: לקסיקון קולנועי, העדפות כתיב וסימני פיסוק
        # עבריים. הכל נמדד מהספרייה האולפנית **בעת קליטת הקבצים**
        # ונשמר כטקסט מוכן, ולכן כאן זו קריאת קובץ ולא חישוב — הוא
        # ביקש במפורש שזה לא יוסיף זמן לתרגום
        rules = idiom.guide()

        guide = REFS_NOTE if any(getattr(s, "refs", None) for s in window) else ""
        prompt = f"""{guide}{pinned}{examples}{manner}{rules}מסמך הנחיות לסרטון הזה:
---
{_cap(notes, 20_000)}
---

שפת המקור: {language}

הקשר קודם (לקריאה בלבד, אל תתרגם):
{_numbered(before) or "(תחילת הסרטון)"}

הקשר הבא (לקריאה בלבד, אל תתרגם):
{_numbered(after) or "(סוף הסרטון)"}

תרגם לעברית את השורות הבאות בלבד, לפי האינדקסים שלהן:
{_numbered(window)}

החזר JSON: {{"lines": [{{"i": <אינדקס>, "he": "<עברית>"}}, ...]}}
חובה להחזיר בדיוק {len(window)} פריטים, אינדקס לכל שורה שביקשתי."""

        async with gate:
            try:
                # התקרה חסרה כאן והייתה רק בהתאמת המגדר ובבקרת האיכות.
                # נמדד אצל המשתמש: "מתרגם 609/659 · 1 חלונות בעבודה ·
                # ממתין למודל · אין תזוזה 6:25". חלון אחד תקוע מחזיק
                # את כל התרגום, ושבע מכסות ג'מיני אינן עוזרות לו —
                # בקשה בודדת רצה על מפתח אחד
                result = await asyncio.wait_for(
                    gemini.ask_json(TRANSLATE_SYSTEM, prompt, schema=schema,
                                    thinking=config.TRANSLATE_THINKING,
                                    strong=True, trace=trace),
                    timeout=config.GEMINI_WINDOW_TIMEOUT)
            except asyncio.TimeoutError:
                # ההודעה אמרה "יטופלו אחת-אחת", וזה כבר לא מה שקורה:
                # חלון שחזר ריק מקבל ניסיון שני על החלון כולו. שורה
                # שמתארת התנהגות שאינה קיימת שולחת לחפש במקום הלא נכון
                log.warning("חלון תרגום %d-%d עבר %.0f שניות — ינוסה שוב",
                            window[0].index, window[-1].index,
                            config.GEMINI_WINDOW_TIMEOUT)
                result = {}
        got = _collect(result)
        for seg in window:
            out[seg.index] = (got.get(seg.index) or "").strip()

        missing = [s.index for s in window if not out[s.index]]
        # חלון שנפל כולו אינו מטופל שורה-שורה. המסלול הזה נבנה
        # לכמה שורות שהמודל השמיט, והוא רץ בטור: חלון של חמישים
        # שורות שנחתך בתקרה הפך לחמישים קריאות רצופות, כל אחת עד
        # GEMINI_WINDOW_TIMEOUT, בעוד הן מחזיקות מקום בגייט.
        # נמדד אצל המשתמש: "2 חלונות בעבודה · אין תזוזה 13:35".
        #
        # במקום זה ניסיון שני אחד על החלון כולו, ואם גם הוא נפל —
        # טקסט המקור. שורה באנגלית גרועה פחות משעה של המתנה
        if missing and len(missing) == len(window):
            # קודם היה כאן ניסיון שני אחד, ואחריו טקסט המקור. בנימוק
            # ש"שורה באנגלית גרועה פחות משעה של המתנה". נמדד בקובץ
            # של סרט שלם: 189 כתוביות מתוך 840 — 22.5% — יצאו בשפת
            # המקור, בשני רצפים רצופים של 137 ו-52 כתוביות. כלומר
            # שני חלונות שנפלו הפכו לשש דקות וחצי של אנגלית על המסך,
            # והמשתמש לא ידע למה.
            #
            # חלון שנפל הוא כמעט תמיד מכסה רגעית, והמכסה לדקה
            # מתאפסת תוך דקה. לכן כמה ניסיונות עם המתנה ביניהם, ולא
            # אחד — וכשזה בכל זאת נכשל, זה נאמר למשתמש ולא נקבר בלוג
            for turn in range(2, config.TRANSLATE_WINDOW_TRIES + 1):
                log.warning("חלון %d-%d חזר ריק — ניסיון %d מתוך %d",
                            window[0].index, window[-1].index, turn,
                            config.TRANSLATE_WINDOW_TRIES)
                async with gate:
                    again = await _bounded(gemini.ask_json(
                        TRANSLATE_SYSTEM, prompt, schema=schema,
                        thinking=config.TRANSLATE_THINKING,
                        strong=True, trace=trace))
                got = _collect(again)
                for seg in window:
                    out[seg.index] = (got.get(seg.index) or "").strip()
                missing = [s.index for s in window if not out[s.index]]
                if not missing:
                    log.info("חלון %d-%d עבר בניסיון %d",
                             window[0].index, window[-1].index, turn)
                    break
                if turn < config.TRANSLATE_WINDOW_TRIES:
                    await asyncio.sleep(config.TRANSLATE_WINDOW_REST)
            if missing:
                log.error("חלון %d-%d נכשל %d פעמים — %d שורות יישארו "
                          "בשפת המקור", window[0].index, window[-1].index,
                          config.TRANSLATE_WINDOW_TRIES, len(missing))
                failed.extend(missing)
                for idx in missing:
                    out[idx] = segments[idx].text
                missing = []
        elif len(missing) > config.TRANSLATE_RETRY_MAX:
            # גם כשרק חלק חסר, יש גבול. מעבר לו עדיף המקור
            log.warning("%d שורות חסרות בחלון — מתקנים %d ומשאירים "
                        "את השאר במקור", len(missing),
                        config.TRANSLATE_RETRY_MAX)
            for idx in missing[config.TRANSLATE_RETRY_MAX:]:
                out[idx] = segments[idx].text
            missing = missing[:config.TRANSLATE_RETRY_MAX]
        # שורה שאיבדה מספר מטופלת כמו שורה חסרה: אותו מסלול, עם הוראה
        # מפורשת. בלי זה "Not so fast, 511" ממשיך להגיע למשתמש כ"לא כל
        # כך מהר, מטר עשרים" — שגיאת תוכן שהצופה מבחין בה
        damaged = {s.index: lost_numbers(s.text, out[s.index])
                   for s in window if out[s.index]}
        damaged = {i: nums for i, nums in damaged.items() if nums}
        for idx in list(missing) + list(damaged):
            seg = segments[idx]
            nums = damaged.get(idx)
            demand = ""
            if nums:
                demand = ("חובה שהמספרים הבאים יופיעו בתרגום כספרות, "
                          f"בדיוק כפי שהם: {', '.join(nums)}. "
                          "אלה קודים או מספרי זיהוי, לא מידות — אין "
                          "לפרש אותם ואין להמיר אותם למילים.\n")
            async with gate:
                # גם הניסיון החוזר חסום בזמן: בלעדיו חלון שנחתך
                # בתקרה היה חוזר כאן כשורות בודדות בלי שום גבול
                retry = await _bounded(gemini.ask_json(
                    TRANSLATE_SYSTEM,
                    f"מסמך הנחיות:\n{_cap(notes, 8000)}\n\n"
                    f"{demand}"
                    f"תרגם לעברית שורת כתובית אחת (שפת מקור {language}). "
                    f'הקשר: "{_window_text(segments, idx)}"\n'
                    f'השורה לתרגום: "{seg.text}"\n'
                    'החזר JSON: {"lines":[{"i":%d,"he":"..."}]}' % idx,
                    schema=schema, temperature=0.3,
                ))
            fixed = (_collect(retry).get(idx) or "").strip()
            if nums:
                # שומרים את הניסיון החוזר רק אם הוא באמת החזיר את
                # המספרים. אחרת עדיף התרגום הראשון מאשר הימור שני
                if fixed and not lost_numbers(seg.text, fixed):
                    log.info("שורה %d: המספר %s הוחזר לתרגום",
                             idx, ", ".join(nums))
                    out[idx] = fixed
                else:
                    log.warning("שורה %d: המספר %s אבד בתרגום ולא שוחזר",
                                idx, ", ".join(nums))
            else:
                out[idx] = fixed or seg.text

        if gemini.is_weak(trace.get("model", "")):
            weak.add(start)
        elif trace:
            weak.discard(start)
        finished += len(window)
        log.info("תורגמו %d/%d שורות", finished, len(segments))
        async with report_lock:
            live.pop(start, None)
            await refresh()

    pulse = asyncio.create_task(ticker())
    try:
        # חלון אחד שנכשל אינו מפיל את הסרט. קודם כל חריגה עלתה דרך
        # gather והרגה את כל התרגום — נמדד בשרת: "לא התקבל JSON תקין
        # מ-Gemini" על חלון בודד, בזמן שכבר תורגמו 1056 מתוך 1606
        # שורות. כל העבודה הזאת נזרקה בגלל חלון אחד.
        #
        # עכשיו החריגות נאספות, מה שהצליח נשמר, ומה שנשאר ריק יקבל
        # את המקור בתור גיבוי מספר שורות למטה — עדיף סרט עם חלון
        # אחד בשפת המקור מאשר שום סרט
        done = await asyncio.gather(
            *(translate_window(start) for start in starts),
            return_exceptions=True)
    finally:
        pulse.cancel()

    broken = [item for item in done if isinstance(item, BaseException)]
    if broken:
        log.error("%d מתוך %d חלונות תרגום נכשלו (%s) — ממשיכים עם מה שיש",
                  len(broken), len(starts),
                  "; ".join(f"{type(e).__name__}: {e}" for e in broken[:3]))
        if len(broken) == len(starts):
            # אף חלון לא עבר. כאן באמת אין סרט, וכישלון שקט יהיה גרוע
            # יותר מהודעה ברורה
            raise broken[0]

    # סבבי הצלה. חלון שנכשל ארבע פעמים בתוך דקה וחצי נכשל כמעט תמיד
    # בגלל מכסה, והמכסה לדקה חוזרת — רק שעד עכשיו איש לא חזר אליו.
    # נמדד אצל המשתמש: מדקה 64 ועד סוף הסרט, 1669 שורות ברצף, נשארו
    # בטורקית. כל החלונות האלה נכשלו בזה אחר זה באותן דקות, והקובץ
    # נשלח כאילו הסתיים
    def stuck() -> list[int]:
        lost = set(failed) | {i for i, text in enumerate(out)
                              if not (text or "").strip()}
        return [start for start in starts
                if all(seg.index in lost
                       for seg in segments[start:ends[start]])]

    for turn in range(1, config.TRANSLATE_RESCUE_ROUNDS + 1):
        again = stuck()
        if not again:
            break
        if gemini._all_revoked() and (localllm.enabled() or cloudllm.providers()):
            # כל המפתחות נחסמו. לחכות למכסה לא יעזור — ישר לגיבוי
            log.warning("כל מפתחות ג'ימיני חסומים — מדלג על סבבי ההצלה")
            break
        rest = config.TRANSLATE_RESCUE_REST * 2 ** (turn - 1)
        log.warning("סבב הצלה %d: %d חלונות נכשלו — ממתין %.0f שניות "
                    "וחוזר אליהם", turn, len(again), rest)
        if on_step:
            await on_step(f"⏳ {len(again)} חלונות נכשלו — ממתין למכסה "
                          f"וחוזר אליהם (סבב {turn})", TRANSLATE_TO)
        await asyncio.sleep(rest)
        for start in again:
            for seg in segments[start:ends[start]]:
                out[seg.index] = ""
                if seg.index in failed:
                    failed.remove(seg.index)
            finished -= ends[start] - start
        await asyncio.gather(*(translate_window(start) for start in again),
                             return_exceptions=True)

    # חלון שהמודל החלש תרגם מקבל עוד הזדמנות, עכשיו כשהעומס ירד. התרגום
    # הקיים נשמר, ומוחלף רק אם התשובה החדשה באמת הגיעה ממודל טוב
    if weak and gemini.strong_ready():
        log.warning("%d חלונות תורגמו במודל החלש — מנסה אותם שוב", len(weak))
        if on_step:
            await on_step(f"משפר {len(weak)} קטעים שתורגמו במודל חלש",
                          TRANSLATE_TO)
        kept = list(out)
        redo = sorted(weak)
        finished -= sum(ends[start] - start for start in redo)
        lost = set(failed)
        await asyncio.gather(*(translate_window(start) for start in redo),
                             return_exceptions=True)
        for start in redo:
            span = range(start, ends[start])
            if start in weak or any(i in failed for i in span):
                for i in span:
                    out[i] = kept[i]
        failed[:] = sorted(lost)
    if weak:
        count = sum(ends[start] - start for start in weak)
        log.warning("%d שורות נשארו בתרגום של המודל החלש", count)
        if on_step:
            await on_step(f"⚠️ המכסה של המודלים הטובים נגמרה: {count} "
                          "שורות תורגמו במודל חלש", TRANSLATE_TO)

    await _local_rescue(segments, language, notes, out, failed, on_step)

    empty = [index for index, text in enumerate(out) if not (text or "").strip()]
    if empty:
        log.warning("%d שורות נשארו בלי תרגום — נשמר המקור שלהן",
                    len(empty))
        for index in empty:
            out[index] = segments[index].text

    # הדיווח למשתמש. קודם אובדן התרגום היה שקט לגמרי: הקובץ יצא עם
    # רצפים ארוכים בשפת המקור, ורק הלוג על השרת ידע על זה. שורה
    # באנגלית על המסך היא פגם שהצופה רואה, ולכן המשתמש צריך לדעת
    # עליו מיד — ובאיזו דקה בסרט הוא נמצא
    untranslated = sorted(set(failed) | set(empty))
    if untranslated:
        share = len(untranslated) / max(1, len(segments)) * 100
        spots = ", ".join(
            f"{int(segments[i].start // 60):02d}:{int(segments[i].start % 60):02d}"
            for i in untranslated[:1]
            + ([untranslated[len(untranslated) // 2]]
               if len(untranslated) > 2 else [])
            + (untranslated[-1:] if len(untranslated) > 1 else []))
        log.error("⚠️ %d שורות (%.0f%%) נשארו בשפת המקור, סביב %s",
                  len(untranslated), share, spots)
        if share > config.TRANSLATE_FAIL_SHARE:
            # לא שולחים חצי סרט. קובץ שרובו בשפת המקור נראה כמו תקלה
            # מוזרה; הודעה ברורה אומרת מה קרה ומה לעשות
            raise PartialTranslation(
                out, untranslated,
                f"{share:.0f}% מהשורות ({len(untranslated)}) לא תורגמו, גם "
                f"אחרי {config.TRANSLATE_RESCUE_ROUNDS} סבבי המתנה. כמעט "
                "תמיד זו המכסה היומית של מפתחות ג'מיני שנגמרה — היא "
                "מתאפסת בסביבות 10:00 בבוקר שעון ישראל. הקובץ לא נשלח "
                "כדי שלא תקבל חצי סרט. נסה שוב אחרי האיפוס, או הוסף מפתח.")
        if on_step:
            await on_step(f"⚠️ {len(untranslated)} שורות לא תורגמו "
                          f"({share:.0f}%) סביב {spots}", 1.0)
    return out


def _lost(out: list[str], failed: list[int]) -> list[int]:
    return sorted(set(failed) | {i for i, t in enumerate(out)
                                 if not (t or "").strip()})


def _fallback_guide(notes: str) -> str:
    guide = pinned_genders(notes)
    voiced = re.search(r"^מגדר הדמויות \(.*$", notes or "", re.M)
    if voiced:
        guide += voiced.group(0)[:600]
    return guide


def _runs(lost: list[int], size: int) -> list[list[int]]:
    """רצפים רציפים, כדי שכל בקשה תקבל הקשר אמיתי מסביב."""
    runs: list[list[int]] = []
    for idx in lost:
        if runs and idx == runs[-1][-1] + 1 and len(runs[-1]) < size:
            runs[-1].append(idx)
        else:
            runs.append([idx])
    return runs


def _accept(out: list[str], failed: list[int], run: list[int],
            got: list[str]) -> int:
    done = 0
    for idx, text in zip(run, got):
        # ‫שורה שחזרה באנגלית אינה תרגום — נשארת כנכשלת
        if text and not cleanup.untranslated(text):
            out[idx] = text
            if idx in failed:
                failed.remove(idx)
            done += 1
    return done


async def _local_rescue(segments: list[Segment], language: str, notes: str,
                        out: list[str], failed: list[int], on_step=None) -> int:
    """מתרגם בגיבוי את השורות שג'ימיני לא הצליח לתרגם.

    הסדר: ספקי הענן (OpenRouter ← Groq), מהירים ועם סימון מגדר לכל שורה;
    ומה שנשאר — המודל המקומי בשרת, איטי אבל בלי מכסה. מחזיר כמה תורגמו.
    """
    if not _lost(out, failed):
        return 0
    guide = _fallback_guide(notes)
    done = await _cloud_run(segments, language, guide, out, failed, on_step)
    lost = _lost(out, failed)
    if not lost or not localllm.enabled():
        return done
    if on_step:
        await on_step(f"🖥️ נשארו {len(lost)} שורות בלי תרגום — מפעיל את "
                      "המודל בשרת", TRANSLATE_TO)
    if not await localllm.ensure():
        return done
    try:
        return done + await _local_run(segments, language, guide, out, failed,
                                       on_step, lost)
    finally:
        await localllm.release()


async def _cloud_run(segments, language, guide, out, failed, on_step) -> int:
    done = 0
    for provider in cloudllm.providers():
        lost = _lost(out, failed)
        if not lost:
            break
        runs = _runs(lost, max(1, config.CLOUD_CHUNK))
        log.warning("גיבוי %s: מתרגם %d שורות (%d בקשות)",
                    provider.name, len(lost), len(runs))
        started, mine = time.monotonic(), 0
        for n, run in enumerate(runs, 1):
            if on_step:
                await on_step(f"☁️ ג'ימיני לא תרגם הכל — גיבוי {provider.name}: "
                              f"{mine}/{len(lost)} שורות", TRANSLATE_TO)
            first, last = run[0], run[-1]
            try:
                got = await cloudllm.translate(
                    provider, [segments[i].text for i in run],
                    [cloudllm.mark(segments[i]) for i in run], language, guide,
                    before=[s.text for s in segments[max(0, first - 4):first]],
                    after=[s.text for s in segments[last + 1:last + 4]])
            except cloudllm.Quota as exc:
                log.warning("גיבוי נעצר בבקשה %d/%d: %s — עובר לספק הבא",
                            n, len(runs), exc)
                break
            mine += _accept(out, failed, run, got)
        log.info("גיבוי %s: תורגמו %d/%d שורות ב-%.0f שניות",
                 provider.name, mine, len(lost), time.monotonic() - started)
        done += mine
    return done


async def _local_run(segments, language, guide, out, failed, on_step,
                     lost) -> int:
    runs = _runs(lost, max(1, config.LOCAL_LLM_CHUNK))
    log.warning("מודל מקומי: מתרגם %d שורות שג'ימיני לא תרגם (%d בקשות)",
                len(lost), len(runs))
    done = 0
    started = time.monotonic()
    for n, run in enumerate(runs, 1):
        if on_step:
            await on_step(f"🖥️ מתרגם בשרת (גיבוי): {done}/{len(lost)} שורות · "
                          f"{int(time.monotonic() - started)}ש", TRANSLATE_TO)
        first, last = run[0], run[-1]
        try:
            got = await localllm.translate(
                [segments[i].text for i in run], language, guide,
                before=[s.text for s in segments[max(0, first - 4):first]],
                after=[s.text for s in segments[last + 1:last + 4]])
        except Exception as exc:  # noqa: BLE001
            log.error("מודל מקומי נכשל בבקשה %d/%d: %s — עוצר", n, len(runs), exc)
            break
        done += _accept(out, failed, run, got)
    log.info("מודל מקומי: תורגמו %d/%d שורות ב-%.0f שניות",
             done, len(lost), time.monotonic() - started)
    return done


# שורות בכל קריאת בקרת איכות. קודם זו הייתה קריאה אחת על כל הכתוביות
# (עד 200,000 תווים): מפתח אחד עבד בזמן שכל השאר עמדו פנויים, והשלב כולו
# היה חסום על הקריאה האיטית הזאת. חלונות מקביליים מנצלים את כל המפתחות,
# ובונוס: חלון קצר מקבל תשומת לב טובה יותר מהמודל מאשר ערימה ענקית
def _digits(text: str) -> list[str]:
    """רצפי ספרות באורך שלוש ומעלה, בלי מפרידי אלפים.

    שלוש ומעלה בכוונה: מספרים קטנים נכתבים בעברית במילים ("תשעה מייל"
    עבור nine miles) וזו כתיבה תקינה. אבל 511, 1969 ו-2,000 הם קודים,
    שנים וכמויות — הם חייבים לשרוד את התרגום כספרות.
    """
    # הנקודה של סוף המשפט נבלעה ברצף ויצרה "511." — ואז המספר נחשב
    # אבוד גם כשהתרגום הכיל אותו. מסירים פיסוק נגרר
    found = re.findall(r"\d[\d.]*", text.replace(",", ""))
    return [d for d in (f.rstrip(".") for f in found) if len(d) >= 3]


def lost_numbers(source: str, hebrew: str) -> list[str]:
    """מספרים שהיו במקור ונעלמו בתרגום.

    תפס את "Not so fast, 511" שהפך ל"לא כל כך מהר, מטר עשרים": המודל
    פירש מספר טיסה כמידת גובה. זו מחלקה שלמה של שגיאות — קודים, מספרי
    טיסה, שנים ודגמים שמתורגמים במקום להיות מועתקים — והיא היחידה
    מבין פגמי התרגום שניתן לזהות בוודאות בלי לקרוא את התוכן
    """
    if not source or not hebrew:
        return []
    flat = hebrew.replace(",", "")
    return [d for d in _digits(source) if d not in flat]


QUALITY_WINDOW = 80
QUALITY_CONTEXT = 10

_QUALITY_SCHEMA = {
    "type": "object",
    "properties": {
        "fixes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "he": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["i", "he"],
            },
        }
    },
    "required": ["fixes"],
}


def _quality_prompt(notes: str, paired: str, around: str = "",
                    segs: list[Segment] | None = None) -> str:
    if not paired.strip():
        return ""
    context = (f"""
ההקשר שלפני ואחרי (לקריאה בלבד, אין לתקן):
{around}
""" if around.strip() else "")
    return pinned_genders(notes, segs) + f"""מסמך הנחיות:
---
{_cap(notes, 20_000)}
---
{context}
השורות לבדיקה (מקור מול עברית):
{_cap(paired, 200_000)}

קרא קודם את הסצנה כולה והבן מה קורה בה. אחר כך השווה כל שורה למקור שלה:

א. **משמעות שגויה**: התרגום אומר משהו אחר מהמקור, או שאינו קשור למה שנאמר
   לפניו ואחריו. בדוק במיוחד מילה עם כמה מובנים, ביטוי שתורגם מילולית,
   שלילה שנעלמה או התהפכה, ומי עשה מה למי.
ב. **חסר או מיותר**: חלק מהמשפט נשמט, דובר שני בשורה נעלם, או נוסף משהו
   שלא נאמר.
ג. **מילים שגויות**: מילה שאינה קיימת בעברית, או קיימת אך לא מתאימה
   להקשר ונראית כמו בחירה שגויה של שורש דומה. דוגמה אמיתית: "נותרה נכה"
   תורגם בטעות ל"נכתשה".
ד. **עברית שאיש לא היה אומר**: תרגום מילולי שנשמע זר. "מעדיף את הצד של
   הפלילים" במקום "נוטה לגנבה". תקן בלי לשנות משמעות.
ה. שמות, מונחים ומספרים שאינם עקביים (שלוש בנות / שלושה בנים).

שורה שמסומנת ב-⚠ נמצאה חשודה בבדיקה אוטומטית. בדוק אותה בתשומת לב, אבל
אם היא נכונה — אל תיגע בה.

אל תשנה זכר/נקבה: השאר את צורת הפנייה שבשורה גם כשאתה מנסח אותה מחדש.
אל תשנה שורות תקינות ואל תשפר סגנון. כל תיקון הוא של שורה אחת, בלי להעביר
תוכן לשורה שכנה, ובאורך של כתובית.

לכל שגיאה החזר את השורה המתוקנת במלואה. אם אין שגיאות החזר מערך ריק.
החזר JSON: {{"fixes": [{{"i": <אינדקס>, "he": "<עברית מתוקנת>", "why": "<הסיבה>"}}]}}"""


def _doubt(segment: Segment, line: str) -> list[str]:
    """למה השורה חשודה — מול המקור, ואם יש כתוביות באנגלית אז גם מולן."""
    found = qa_checks.doubts(segment.text, line)
    english = (getattr(segment, "refs", None) or {}).get("en", "")
    if english:
        found += [why for why in qa_checks.doubts(english, line)
                  if why not in found]
    return found


def _sound_fix(segment: Segment, old: str, new: str) -> bool:
    """תיקון שמותר לקבל: עברית נקייה, באורך של כתובית, בלי מספר שאבד."""
    return (bool(cleanup.HEBREW.search(new)) and not cleanup.has_foreign(new)
            and "**" not in new and "\n[" not in new
            and len(new) <= max(len(old) * 2, len(segment.text) * 1.6, 24)
            and not (lost_numbers(segment.text, new)
                     and not lost_numbers(segment.text, old)))


async def _bounded(coro, default: dict | None = None) -> dict:
    """מריץ קריאה עם תקרת זמן, ומחזיר ריק כשהיא עברה.

    שורה בודדת שנתקעת אינה שווה את העבודה כולה: בלי התקרה היא
    מחזיקה את הגייט, ואחריה את כל שאר השורות שממתינות לו
    """
    try:
        return await asyncio.wait_for(coro,
                                      timeout=config.GEMINI_WINDOW_TIMEOUT)
    except asyncio.TimeoutError:
        log.warning("קריאה בודדת עברה %.0f שניות ונזנחה",
                    config.GEMINI_WINDOW_TIMEOUT)
        return default if default is not None else {}
    except gemini.GeminiError as exc:
        log.warning("קריאה בודדת נכשלה: %s", exc)
        return default if default is not None else {}


async def _quality_pass(segments: list[Segment], lines: list[str], notes: str,
                        on_step=None) -> list[str]:
    """סריקת איכות בחלונות מקביליים, ואחריה תיקון ממוקד."""
    starts = list(range(0, len(segments), QUALITY_WINDOW))
    suspicious = sum(bool(_doubt(segment, line))
                     for segment, line in zip(segments, lines))
    done = 0
    lock = asyncio.Lock()

    async def one(start: int) -> list:
        stop = min(start + QUALITY_WINDOW, len(segments))
        rows = []
        for i in range(start, stop):
            if not lines[i]:
                continue
            rows.append(_addressee_listing(segments, lines, [i]))
            why = _doubt(segments[i], lines[i])
            if why:
                rows.append(f"[{i}] ⚠ {'; '.join(why)}")
        def plain(numbers) -> str:
            return "\n".join(f"[{i}] {segments[i].text} ⇒ {lines[i]}"
                             for i in numbers if lines[i])

        around = "\n".join(part for part in (
            plain(range(max(0, start - QUALITY_CONTEXT), start)),
            plain(range(stop, min(len(segments), stop + QUALITY_CONTEXT)))) if part)
        prompt = _quality_prompt(notes, "\n".join(rows), around,
                                 segments[start:stop])
        if not prompt:
            return []
        async def step() -> None:
            nonlocal done
            async with lock:
                done += 1
                if on_step:
                    await on_step(f"בודק איכות {done}/{len(starts)}",
                                  TRANSLATE_TO + (REVIEW_TO - TRANSLATE_TO)
                                  * done / max(1, len(starts)))

        try:
            # אותה תקרה כמו בהתאמת המגדר, ומאותה סיבה
            result = await asyncio.wait_for(
                gemini.ask_json(CHECK_SYSTEM, prompt,
                                schema=_QUALITY_SCHEMA, temperature=0.0,
                                model=config.REVIEW_MODEL,
                                thinking=config.REVIEW_THINKING, strong=True),
                timeout=config.GEMINI_WINDOW_TIMEOUT)
        except (gemini.GeminiError, asyncio.TimeoutError) as exc:
            # חלון שנכשל לא מפיל את השאר. קודם כשל יחיד החזיר את כל
            # התרגום בלי שום בדיקת איכות.
            # והוא גם נספר: בלי זה המונה נתקע על 14/15 לנצח
            log.warning("חלון בקרת איכות נכשל ומדולג: %s",
                        exc or type(exc).__name__)
            await step()
            return []
        await step()
        return (result.get("fixes") or []) if isinstance(result, dict) else []

    batches = await asyncio.gather(*(one(s) for s in starts))
    applied = refused = 0
    for fix in (f for batch in batches for f in batch):
        try:
            idx = int(fix["i"])
            text = str(fix["he"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= idx < len(lines) or not text or text == lines[idx]:
            continue
        if not _sound_fix(segments[idx], lines[idx], text):
            refused += 1
            continue
        log.info("תיקון [%d] (%s): %s ⇐ %s", idx, str(fix.get("why", ""))[:80],
                 text[:45], lines[idx][:45])
        lines[idx] = text
        applied += 1
    log.info("בדיקת המשמעות רצה ב-%d חלונות: %d שורות חשודות, תוקנו %d, "
             "נדחו %d", len(starts), suspicious, applied, refused)
    return lines


def _collect(result: object) -> dict[int, str]:
    items = result.get("lines") if isinstance(result, dict) else result
    got: dict[int, str] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        try:
            got[int(item["i"])] = str(item.get("he", ""))
        except (KeyError, TypeError, ValueError):
            continue
    return got


def _numbered(segs: list[Segment]) -> str:
    """ממספר את השורות, ומסמן מי דיבר כשהתמלול יודע.

    זה הנתון היקר ביותר למגדר. בלעדיו המודל מנחש מי מדבר אל מי מתוך
    הטקסט בלבד, וזו בדיוק הנקודה שבה הזכר והנקבה נשברים. עם תווית דובר
    הוא יודע ששורה 12 ושורה 40 יצאו מאותו אדם.
    """
    rows = []
    for segment in segs:
        speaker = getattr(segment, "speaker", "")
        label = f" (דובר {speaker})" if speaker else ""
        rows.append(f"[{segment.index}]{label} {segment.text}")
        for code, text in (getattr(segment, "refs", None) or {}).items():
            rows.append(f"    ↳ {code}: {text}")
    return "\n".join(rows)


REFS_NOTE = """מתחת לחלק מהשורות מופיעים (↳) נתונים נוספים על **אותה שורה**.

- "↳ קול: גבר" / "↳ קול: אישה" — מגדר מי שאמר את השורה, **נמדד מהקול
  עצמו** במודל זיהוי קולי (דיוק של כ-98%). זה נתון ולא ניחוש: הוא קובע את
  מגדר הדובר — "אני מוכנה", "הלכתי ונפלתי" בגוף ראשון, תארים שהדובר אומר
  על עצמו. גובר על כל הסקה מהטקסט ועל תווית הדובר. רק כשהשורה היא ציטוט
  של מישהו אחר, קריאה מטלפון או שיר — הדובר האמיתי אינו בעל הקול.
- "↳ נמען משוער: אישה" — מי שדיבר רגע לפני או עונה רגע אחרי, מהמגדר
  השני. בשיחה בין שניים זה בדרך כלל מי שפונים אליו ("את/אתה", ציווי,
  "שלך/שלכם"). זה רמז חזק, לא ודאות: אם ההקשר מראה במפורש שהפנייה למישהו
  אחר (שם של דמות אחרת, פנייה לקבוצה, he/she על צד שלישי) — ההקשר גובר.

אצל חלק מהשורות מופיעות גם גרסאות של אותה שורה בשפות אחרות,
מכתוביות מקצועיות של אותו סרטון. תרגם מהמקור, אבל השתמש בהן כדי להבין
את המשמעות, ובעיקר את המגדר: בצרפתית, בספרדית ובערבית צורות הפנייה, התארים
והפעלים מסמנים אם מדברים אל גבר או אל אישה, ומי מדבר — "tu es prête",
"estás lista" ו-"أنتِ" הם פנייה לאישה. כשהגרסאות מסכימות על מגדר — זה המגדר.

- "↳ מגדר:" הוא חישוב ודאי — מצורת הפועל בפולנית/רוסית ("zrobiłeś" = פנייה
  לגבר, "zrobiłam" = דוברת), או מפנייה ישירה בטורקית ("Kızım," = בתי — פונים
  לאישה; "..., oğlum" = בני — פונים לגבר; "Fikret Bey," — לגבר). זה הנתון
  החזק ביותר — עדיף על כל ניחוש.
- "↳ who:" הוא שם הדובר מכתוביות לכבדי שמיעה (mom, sister 1, Mitt). אמא,
  אחות, אישה — דוברת; אבא, אח, גבר — דובר. בשיחה בין שניים, הדובר של שורה
  אחת הוא בדרך כלל הנמען של הבאה.
- זהירות — מין דקדוקי: כשפונים לחיה, לחפץ או ליצור, צרפתית/ספרדית/איטלקית
  מטות לפי מין **המילה** ("méduse", "medusa" נקביות) ולא לפי הדמות. גרסה
  שסוטה מהמין הדקדוקי של המילה בשפה שלה (פולנית "kolego" לגבר אף ש-meduza
  נקבה) מעידה על כוונת היוצרים. במקור באנגלית: buddy, handsome, good boy,
  sir, he — זכר; girl, good girl, ma'am, she — נקבה.

"""


def _window_text(segments: list[Segment], idx: int) -> str:
    lo, hi = max(0, idx - 3), min(len(segments), idx + 4)
    return " ".join(s.text for s in segments[lo:hi])


_GENDER_LINE = re.compile(r"^@מגדר:\s*(.+)$", re.MULTILINE)
_CAST_LINE = re.compile(r"^@דמויות:\s*(.+)$", re.MULTILINE)


SPEAKER_SYSTEM = (
    "אתה מנתח דוברים בתסריט, ומזהה לכל דובר את מגדרו הדקדוקי בעברית לפי "
    "מה שהוא אומר על עצמו. כשאין די ראיות החזר \"לא ידוע\" ולא ניחוש."
)

# כמה שורות לדגום מכל דובר. די בהן כדי להכריע מגדר, והן קטנות מספיק
# כדי שכל הדוברים ייכנסו לקריאה אחת
SPEAKER_SAMPLE = 12


async def speaker_genders(segments: list[Segment], language: str,
                          notes: str = "") -> tuple[str, bool]:
    """טבלת דובר→מגדר מתוך זיהוי הדוברים. מחזיר (שורה לנעיצה, ודאי?).

    עד כה המגדר נשרף ממסמך החקר בביטוי רגולרי שחיפש "@מגדר:". כשהמסמך
    ניסח אחרת — וזה קורה — לא ננעץ דבר, והתרגום חזר לנחש מגדר מתוך
    הטקסט. זו בדיוק הנקודה שבה הזכר והנקבה מתהפכים באמצע שיחה.

    כאן המגדר נקבע מהנתון שכבר יש לנו ולא מניסוח: התמלול מחזיר מי אמר
    כל מילה, ולכן אפשר לשאול פעם אחת, בשאלה ממוקדת, מה המגדר של כל
    דובר — ולנעוץ את התשובה בכל חלון תרגום כעובדה ולא כהשערה.

    קריאה אחת קטנה לכל הסרטון, והיא חוסכת מעבר תיקון שלם
    """
    speakers: dict[str, list[str]] = {}
    for segment in segments:
        who = getattr(segment, "speaker", "")
        if who and len(speakers.setdefault(who, [])) < SPEAKER_SAMPLE:
            speakers[who].append(segment.text)
    if not speakers:
        # אין זיהוי דוברים — נשארים עם מה שמסמך החקר הצליח לומר
        return gender_table(notes), False

    sample = "\n\n".join(
        f"דובר {who}:\n" + "\n".join(f"- {line}" for line in lines)
        for who, lines in speakers.items())
    schema = {
        "type": "object",
        "properties": {"speakers": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "gender": {"type": "string",
                           "enum": ["זכר", "נקבה", "לא ידוע"]},
            },
            "required": ["id", "gender"]}}},
        "required": ["speakers"],
    }
    try:
        answer = await gemini.ask_json(
            SPEAKER_SYSTEM,
            f"שפת המקור: {language}\n\n{_cap(sample, 60_000, 'מגדר דוברים')}\n\n"
            "לכל דובר: מה מגדרו? התווית היא חלק-אות, וכל תווית היא אדם אחר.",
            schema=schema, strong=True, model=config.ADDRESSEE_MODEL)
    except Exception as exc:  # noqa: BLE001 — נופלים למסמך החקר
        log.warning("זיהוי מגדר הדוברים נכשל (%s) — נשארים על מסמך החקר", exc)
        return gender_table(notes), False

    rows, sure = [], True
    unresolved: set[str] = set()
    for item in (answer or {}).get("speakers", []) if isinstance(answer, dict) else []:
        # המודל מחזיר לפעמים רשימת מחרוזות במקום אובייקטים. נמדד אצל
        # המשתמש: "'str' object has no attribute 'get'" הפיל תרגום שלם
        if not isinstance(item, dict):
            continue
        who = str(item.get("id", "")).strip().removeprefix("דובר").strip()
        mine = str(item.get("gender", "")).strip()
        if who not in speakers or not mine:
            continue
        if mine == "לא ידוע":
            # לא נועצים "לא ידוע": השורה האישית והקול עדיין יכולים להכריע
            unresolved.add(who)
            sure = False
            continue
        rows.append(f"{who}={mine}")
    if not rows:
        return "", False
    log.info("מגדר הדוברים נקבע מזיהוי הדוברים: %d דוברים, %s%s",
             len(rows), "ודאי" if sure else "חלקי",
             f" (לא הוכרעו: {', '.join(sorted(unresolved))})"
             if unresolved else "")
    return " · ".join(rows), sure


def speaker_rows(row: str) -> list[tuple[str, str]]:
    """"1-A=זכר · 1-B=נקבה" ← זוגות. מה שאינו בצורה הזאת נזרק."""
    out = []
    for part in re.split(r"\s*[·,]\s*", row or ""):
        who, eq, gender = part.partition("=")
        if eq and who.strip() and gender.strip() in ("זכר", "נקבה"):
            out.append((who.strip(), gender.strip()))
    return out


def gender_table(notes: str) -> str:
    """מחלץ את שורת המגדר ממסמך החקר.

    סעיף 6: המסמך כבר נשאל על מגדר הדוברים, אבל ענה בפרוזה בתוך 20,000
    תווים. בכל חלון תרגום המודל נדרש לחלץ אותה מחדש מתוך ההקשר הארוך,
    וזה בדיוק המקום שבו המגדר מתהפך באמצע שיחה. שורה אחת קצרה שנעוצה
    בראש כל חלון עולה אפס קריאות ואינה משאירה מקום לפרשנות.
    """
    found = _GENDER_LINE.search(notes or "")
    if not found:
        log.warning("אין שורת @מגדר במסמך החקר — התרגום ירוץ בלי "
                    "טבלת מגדר דוברים")
        return ""
    row = " ".join(found.group(1).split())[:4000]
    if row.strip() in ("אין", "-", "—"):
        return ""
    return row


def pinned_genders(notes: str, segs: list[Segment] | None = None) -> str:
    """שתי שורות המגדר שנעוצות בראש כל קטע תרגום.

    segs: שורות הקטע. נועצים רק את הדוברים שמדברים בו — טבלה של כל
    הסרט היא עשרות שמות שרובם לא שם

    טבלת הדמויות קודמת בכוונה: היא לפי שם, ולכן עובדת גם בלי זיהוי
    דוברים, והיא זו שעונה על "אל מי פונים"
    """
    rows = []
    cast = cast_table(notes)
    if cast:
        rows.append("מגדר הדמויות (מחייב, לפי שם): " + cast)
    speakers = gender_table(notes)
    here = {getattr(s, "speaker", "") for s in segs or []} - {""}
    if here and speaker_rows(speakers):
        speakers = ", ".join(f"{who}={gender}"
                             for who, gender in speaker_rows(speakers)
                             if who in here)
    if speakers:
        rows.append("מגדר הדוברים (מחייב): " + speakers)
    if not rows:
        return ""
    rows.append("אל תסיק מגדר מצורת הפנייה בתמליל המקור — באנגלית "
                "אין הבחנה, ובעברית זו בדיוק השגיאה.")
    return "\n".join(rows) + "\n\n"


def cast_table(notes: str) -> str:
    """מגדר לכל דמות, לפי שמה.

    זו הטבלה העמידה מבין השתיים. טבלת הדוברים ממופתחת לאותיות
    שמגיעות מזיהוי דוברים, וכשהוא חסר היא חסרת ערך לגמרי. שם של
    דמות מופיע בדיאלוג עצמו, ולכן הטבלה הזאת עובדת תמיד.

    והיא גם עונה על השאלה הנכונה. טבלת הדוברים אומרת מי **מדבר**,
    ו-12 השגיאות שנמדדו מול תרגום אולפן היו כולן על מי שפונים
    **אליו**: "את משוגעת?", "את הבעלים החדשה?" — לדעת מי מדבר אינו
    מספיק כדי לדעת למי
    """
    found = _CAST_LINE.search(notes or "")
    if not found:
        log.warning("אין שורת @דמויות במסמך החקר — המגדר יישען על "
                    "הקשר בלבד, וזו הנקודה שבה הוא נשבר")
        return ""
    return " ".join(found.group(1).split())[:1500]


def _cap(text: str, limit: int, what: str = "") -> str:
    """חותך טקסט ארוך מדי — ואומר זאת.

    החיתוך היה שקט לגמרי. בסרט ארוך זה אומר שמיפוי הדמויות אינו
    רואה את הסוף, ולכן דמות שמופיעה רק במערכה השלישית אינה מקבלת
    מגדר כלל — בדיוק הסימפטום שדווח: טעויות מגדר בסצנת הסיום
    """
    if len(text) <= limit:
        return text
    if what:
        log.warning("%s: התמליל נחתך ל-%d תווים מתוך %d (%.0f%% ממנו "
                    "לא נראה)", what, limit, len(text),
                    (1 - limit / len(text)) * 100)
    return text[:limit] + "\n…[נחתך]"
