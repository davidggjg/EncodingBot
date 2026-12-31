"""הגדרות שנטענות מ-.env. מפתחות אמיתיים לא נכנסים לקוד ולא לגיט."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _keys(name: str) -> list[str]:
    raw = os.getenv(name, "") or ""
    return [k.strip() for k in raw.replace("\n", ",").split(",") if k.strip()]


TG_API_ID = _int("TG_API_ID", 0)
TG_API_HASH = os.getenv("TG_API_HASH", "")
TG_SESSION = os.getenv("TG_SESSION", "zovexsub")
# מחרוזת סשן לחשבון הראשי, במקום קובץ. קובץ סשן מתבטל ברגע שמנתקים
# את ההתחברות מהאפליקציה, ואז טלתון מבקש מספר טלפון — אין מסוף,
# נזרק EOFError, והשירות נכנס ללולאת קריסה כל 11 שניות. מחרוזת
# משוחזרת בפקודה אחת בלי התחברות אינטראקטיבית. ראו tests/mksession.py
TG_STRING = os.getenv("TG_STRING", "").strip()

# כותרות דפדפן לקישורים שאינם יוטיוב. רשתות הפצה חוסמות בקשה בלי
# User-Agent מוכר ובלי Referer — נמדד כ-HTTP Error 403 על קישור m3u8
# שעבד בדפדפן. ביוטיוב לא נוגעים: שינוי ה-UA שובר את זרימת ה-PO token
FETCH_UA = os.getenv(
    "FETCH_UA",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36").strip()
# ריק = נגזר מהקישור עצמו (סכימה + דומיין). רוב ה-CDN בודקים דומיין
FETCH_REFERER = os.getenv("FETCH_REFERER", "").strip()

# פרוקסי לקישורים בלבד. רשתות הפצה חוסמות טווחי אחסון (ASN של חברות
# שרתים) בלי קשר למדינה — נמדד: curl חשוף מהשרת בתל אביב מקבל 403,
# ואותו קישור בדיוק עובר מטלפון סלולרי באותה עיר. אין דגל שמתקן את
# זה, כי המסנן פועל לפני שהבקשה נקראת.
#
# ריק = בלי פרוקסי, וההתנהגות זהה לקודם. הערך הוא כתובת מלאה, למשל
# socks5://user:pass@host:1080 או http://host:3128
FETCH_PROXY = os.getenv("FETCH_PROXY", "").strip()
# אם מוגדר: הפרוקסי חל רק על האתרים האלה (סיומות, מופרדות בפסיק),
# וכל השאר יורד ישר. נמדד אצל המשתמש: רשת ההפצה של כאן חוסמת את
# השרת, יוטיוב לא — ואין סיבה להעביר את כל ההורדות דרך שרת אחר
# פרוקסי לסרטונים שחסומים גיאוגרפית בישראל. כשההורדה נכשלת ב"לא זמין
# במדינה שלך", היא מנסה שוב פעם אחת דרכו. כל מדינה שבה הסרטון פתוח
# מתאימה — יוטיוב עצמה מדפיסה את רשימת המדינות. ריק מכבה
FETCH_PROXY_GEO = os.getenv("FETCH_PROXY_GEO", "").strip()
# [HOME] האינטרנט של המשתמש, מהטלפון או מהמחשב שלו: bash phone.sh
# כל עוד החלון פתוח, השרת יכול לצאת דרכו ל-NOW, שחוסם את כתובת השרת.
# בלי החיבור הפורט סגור, והיציאה פשוט אינה נספרת
FETCH_PROXY_HOME = os.getenv("FETCH_PROXY_HOME",
                             "socks5h://127.0.0.1:18090").strip()
# יציאות נוספות לרשת, מופרדות בפסיק, רק לאתרים שהשרת שלהם חוסם או מאט
# אותנו (NOW). exits.sh בודק יציאות חינמיות וכותב כאן את אלה שעבדו
FETCH_PROXY_EXTRA = [p.strip() for p in
                     (os.getenv("FETCH_PROXY_EXTRA") or "").split(",")
                     if p.strip()]
FETCH_PROXY_HOSTS = [h.strip().lower().lstrip(".") for h in
                     (os.getenv("FETCH_PROXY_HOSTS") or "").split(",")
                     if h.strip()]
# טוקן בוט מ-BotFather. ריק = עובדים עם חשבון המשתמש בלבד, כמו קודם.
# הבוט מתחבר דרך MTProto ולא דרך ה-Bot API, ולכן תקרת ההעלאה שלו 2GB
# ולא 50MB. קובץ גדול יותר עובר לחשבון המשתמש, שהוא Premium
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
# שרת Bot API מקומי. ריק = אין, והכל עובר דרך חשבון המשתמש כמו קודם.
# השרת הזה הוא מה שמעלה את תקרת הבוט מ-50MB ל-2GB
BOT_API_URL = os.getenv("BOT_API_URL", "").strip()
# לאן הבוט מוסר את הפלט. בוט אינו יכול לפתוח שיחה, ולכן צריך מזהה של
# מי שכבר לחץ /start אצלו. ריק = מוסרים כמו קודם, מחשבון המשתמש
BOT_CHAT = os.getenv("BOT_CHAT", "").strip()
# כל כמה שניות לעדכן הודעת התקדמות בבוט. טלגרם חוסם עריכות תכופות
BOT_EDIT_EVERY = float(os.getenv("BOT_EDIT_EVERY") or 5)
# [FLOOD] מרווח מינימלי בין שתי הודעות/עריכות לאותו צ'אט, ובין שני עדכוני
# התקדמות בצ'אט (משותף לכל המסכים שבו — סדרה שלמה בתור היא עשרות מסכים)
BOT_SEND_GAP = float(os.getenv("BOT_SEND_GAP") or 1.1)
BOT_CHAT_EDIT_GAP = float(os.getenv("BOT_CHAT_EDIT_GAP") or 3)
# השרת המקומי רץ בדוקר ומדווח נתיבים כפי שהוא רואה אותם בתוכו.
# BOT_API_DATA הוא אותה תיקייה כפי שהמארח רואה אותה, ו-BOT_API_INSIDE
# היא כפי שהקונטיינר רואה אותה. ראו localbot._translate
BOT_API_DATA = os.getenv("BOT_API_DATA", "").strip()
BOT_API_INSIDE = os.getenv("BOT_API_INSIDE", "/var/lib/telegram-bot-api").strip()
# סשן של חשבון משתמש רגיל (לא Premium). ריק = הכל דרך ה-Premium
TG_SESSION_LITE = os.getenv("TG_SESSION_LITE", "").strip()
# מחרוזת סשן של החשבון הרגיל. עדיפה על קובץ — ראו botapi.start.
# זהירות: המחרוזת נותנת גישה מלאה לחשבון. ב-.env בלבד, לעולם לא בגיט
TG_STRING_LITE = os.getenv("TG_STRING_LITE", "").strip()
# תקרת ההעלאה של חשבון רגיל. מעליה נדרש Premium
LITE_UPLOAD_MAX = _int("LITE_UPLOAD_MAX", 2000 * 1024 * 1024)
# כמה העלאות ברצף לכל חשבון לפני שמתחלפים. קודם כל קובץ מתחת
# לתקרה הלך לחשבון הרגיל והוא נשא את כל העומס לבדו
UPLOAD_TURN = _int("UPLOAD_TURN", 2)
# ערוץ אחסון פרטי שבו נמצאים הבוט ושני החשבונות. החשבון מעלה לשם
# והבוט מעביר משם למשתמש — העברה אינה העלאה, ולכן מגבלת הגודל של
# הבוט אינה חלה עליה כלל
STORAGE_CHAT = os.getenv("STORAGE_CHAT", "").strip()

TRIGGER = os.getenv("TRIGGER", ".srt")
# האם חשבון המשתמש מגיב בעצמו למילת ההפעלה, בכל מקום. כבוי: החשבון
# הפרטי אינו קורא הודעות ואינו עונה לאיש — לא בשיחות, לא בקבוצות
# ולא בהודעות השמורות. כל העבודה הזאת עוברת ב-@zooigrmbot.
#
# הסיבה מעשית: החשבון הזה הוא חשבון אישי, והמסלול הזה גרם לו להתפרץ
# לשיחות עם חברים. שאר המסלולים אינם משתנים — החשבון ממשיך לשמש את
# הבוט להורדות ולמסירת קבצים גדולים.
# ‏USERBOT_TRIGGER=1 מחזיר את ההתנהגות. ראו bot.on_message
USERBOT_TRIGGER = _int("USERBOT_TRIGGER", 0)

# רשימת המורשים נשמרת כאן ומנוהלת מתוך טלגרם (.allow / .deny / .users)
# הגדרות הצריבה שנשמרות לכל צ'אט, כדי לא לשאול את אותן שאלות בכל פרק
PREFS_FILE = os.getenv(
    "PREFS_FILE", str(Path(__file__).resolve().parent.parent / "prefs.json"))
ALLOWLIST_FILE = os.getenv(
    "ALLOWLIST_FILE", str(Path(__file__).resolve().parent.parent / "allowlist.json"))
# המנהל הראשי: מקבל התראה על כל ניסיון שימוש לא מורשה, ויכול לאשר
# משתמשים מתוך הצ'אט. בלעדיו אין למי לשלוח, והשער נסגר על כולם
BOT_OWNER = _int("BOT_OWNER", 0)
# מי רשאי לשלוח קישור להודעה בטלגרם (t.me/c/...) ולקבל אותה — ראו
# tglink. מופרד בפסיקים. ברירת המחדל: בעל הבוט בלבד
TGLINK_USERS = tuple(
    int(part) for part in
    (os.getenv("TGLINK_USERS") or "8658294616").replace(" ", "").split(",")
    if part.lstrip("-").isdigit())
# מורשים קבועים מה-.env, בנוסף לקובץ שנערך מתוך טלגרם. רשימה מופרדת
# בפסיקים. זה מה שמאפשר לזרוע את הרשימה בלי להקליד פקודות
ALLOW_IDS = tuple(
    int(part) for part in (os.getenv("ALLOW_IDS") or "").replace(" ", "").split(",")
    if part.lstrip("-").isdigit()
)

GROQ_API_KEYS = _keys("GROQ_API_KEYS")
GEMINI_API_KEYS = _keys("GEMINI_API_KEYS")

GROQ_STT_MODEL = os.getenv("GROQ_STT_MODEL", "whisper-large-v3")
# מודל גיבוי לתמלול. turbo זול ומהיר יותר, מדויק מעט פחות, ולרוב פחות
# עמוס — שווה לנסות אותו כששרתי המודל הראשי מחזירים 502
GROQ_STT_FALLBACK = os.getenv("GROQ_STT_FALLBACK", "whisper-large-v3-turbo")
# בדיקה אחרונה לפני כל קובץ: שורות עם אותיות זרות שנשארו אחרי התיקון של
# ג'ימיני נשלחות ל-Groq — שירות נפרד עם מכסה משלו. המודלים לפי הסדר
GROQ_FIX = os.getenv("GROQ_FIX", "1") != "0"
# הגהה מלאה: Groq עובר על כל השורות ומתקן מילים שבורות ושגיאות כתיב.
# תיקון שמשנה יותר מדי מהשורה נדחה — הגהה, לא ניסוח מחדש
GROQ_PROOFREAD = os.getenv("GROQ_PROOFREAD", "1") != "0"
GROQ_PROOF_BATCH = _int("GROQ_PROOF_BATCH", 100)
GROQ_PROOF_MIN_SIMILARITY = float(os.getenv("GROQ_PROOF_MIN_SIMILARITY") or 0.7)
GROQ_PROOF_TIMEOUT = float(os.getenv("GROQ_PROOF_TIMEOUT") or 180)
# מעבר עריכה: משמעות שגויה, עברית לא טבעית, דקדוק שבור — מותר לנסח מחדש,
# אבל לא יותר מחלק קטן מכל מנה
GROQ_EDIT = os.getenv("GROQ_EDIT", "1") != "0"
GROQ_EDIT_BATCH = _int("GROQ_EDIT_BATCH", 60)
GROQ_EDIT_MAX_SHARE = float(os.getenv("GROQ_EDIT_MAX_SHARE") or 0.25)
GROQ_EDIT_TIMEOUT = float(os.getenv("GROQ_EDIT_TIMEOUT") or 360)
# שני המודלים חינמיים ב-Groq לצמיתות, ולכל אחד מכסה משלו (הטבלה הרשמית,
# דצמבר 2026: 10 בקשות לדקה, 100 ביום, 8K אסימונים לדקה — לכל מודל).
# llama-3.3-70b-versatile נסגר ב-16.8.2026. ה-API הרשמי של OpenAI בתשלום,
# ולכן אינו בשימוש; gpt-oss רץ אצל Groq בלי תשלום
GROQ_FIX_MODELS = [m.strip() for m in (os.getenv("GROQ_FIX_MODELS")
                   or "openai/gpt-oss-120b,qwen/qwen3.8-27b").split(",")
                   if m.strip() and "llama-3.3-70b" not in m
                   ] or ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
# כמה סבלנות לתת לתקלה זמנית אצל הספק לפני שמנסים דרך אחרת
STT_ATTEMPTS = _int("STT_ATTEMPTS", 10)
# כמה קטעים לתמלל במקביל. 0 = לפי מספר המפתחות. כל קטע תופס מפתח אחר,
# ולכן זה מנצל את כולם במקום להשאיר ארבעה בטלים
STT_PARALLEL = _int("STT_PARALLEL", 0)
# כש-Groq נכשל על קטע, לתת ל-Gemini לתמלל אותו. התזמונים שלו פחות
# מדויקים, אבל ההקשבה החוזרת וההצמדה לדיבור מתקנות אותם
GEMINI_FALLBACK_STT = (os.getenv("GEMINI_FALLBACK_STT", "1") or "1") not in ("0", "false", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-pro-latest")
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-flash-latest")
GEMINI_LAST_RESORT_MODEL = os.getenv("GEMINI_LAST_RESORT_MODEL", "gemini-flash-lite-latest")
# [STRONG_CHAIN] המודלים החזקים שגוגל נותנת בחינם. המכסה היא לכל מודל
# בנפרד (שם המכסה: PerDayPerProjectPerModel), ולכן חמישה מודלים הם חמש
# מכסות. קודם הבוט הכיר אחד מהם, וכשהוא נגמר ירד ישר ל-flash-lite.
# הסדר: החזק ביותר ראשון. שם שאינו קיים בחשבון פשוט מדולג
GEMINI_STRONG_MODELS = [m.strip() for m in (
    os.getenv("GEMINI_STRONG_MODELS")
    or "gemini-helium,gemini-4-hydrogen,gemini-3.8-flash,"
       "gemini-3.6-flash,gemini-3-flash-preview").split(",") if m.strip()]
# "flash-latest" הוא כינוי שגוגל מזיזה, ובפעם האחרונה שתועד הצביע לחלש
# שברשימה. .env ישן שמבקש אותו לא ישים אותו לפני כל האחרים
if GEMINI_MODEL == "gemini-flash-latest" and GEMINI_STRONG_MODELS:
    GEMINI_MODEL = GEMINI_STRONG_MODELS[0]
# מי ראשון בכל שלב. הבודק שונה מהמתרגם בכוונה: מודל נוטה לאשר את מה
# שהוא עצמו כתב (Panickssery ואחרים, NeurIPS 2024). וכך גם המכסות מתחלקות
REVIEW_MODEL = os.getenv("REVIEW_MODEL") or "gemini-4-hydrogen"
LIGHT_MODEL = os.getenv("LIGHT_MODEL") or "gemini-3.6-flash"
# כמה חלונות תרגום במקביל. כל חלון עומד בפני עצמו — ההקשר שלו נלקח
# מהמקור ולא מתרגום קודם — ולכן אפשר להריץ אותם במקביל
TRANSLATE_PARALLEL = _int("TRANSLATE_PARALLEL", 0)
# מעבר "מגדר פנייה". 1 (ברירת המחדל) — רץ תמיד; 0 — מדלג כשטבלת
# הדוברים ודאית.
#
# [ADDRESSEE_IS_NOT_SPEAKER] ברירת המחדל הייתה 0, מתוך הנחה שכשטבלת
# הדוברים הכריעה את כל הדוברים "המעבר מתקן מה שכבר נכון". אבל הטבלה
# קובעת מי **מדבר**, לא אל מי. "תראה לאן אתה הולך" שנאמר לאישה נכתב
# בלשון זכר גם כשמגדר הדובר ידוע לגמרי. בשבעה סרטים שתוקנו ביד מול
# הטיוטה, בכל אחד מהם היו תיקוני פנייה (63 לפחות, לפי ספירה שמרנית
# של כינויים וציווי בלבד) — כלומר המעבר דולג בדיוק כשהיה נחוץ.
# הוא כ-23 קריאות לסרט, ולכן העלות במכסה קטנה.
ADDRESSEE_ALWAYS = _int("ADDRESSEE_ALWAYS", 1)
# מעבר החקר לא קריטי — אחריו ממשיכים בלעדיו במקום להחזיק את התור
# B6: שלב החקר הוא ארבע קריאות LLM של כ-46 שניות כל אחת, והן רצות
# במקביל. תקרה של 180 שניות פירושה שקריאה תקועה מחזיקה את כל השלב שלוש
# דקות לפני שמוותרים עליה. 60 נותן מרווח כפול מעל הזמן שנמדד ועדיין
# חותך תקיעה מהר
RESEARCH_TIMEOUT = _int("RESEARCH_TIMEOUT", 60)
# מתחת לכמה תווים בתמליל מדלגים על חילוץ המונחים. הוא נועד לעקביות
# לאורך פרק ארוך ועושה חיפוש באינטרנט; על קליפ קצר הוא רק מוסיף זמן.
# 4000 תווים הם בערך שלוש דקות דיבור
RESEARCH_FACTS_MIN = _int("RESEARCH_FACTS_MIN", 4000)
# כמה פריטים לא ודאיים נשלחים לאימות ברשת. התקרה שומרת על הקריאה קצרה
VERIFY_MAX_ITEMS = _int("VERIFY_MAX_ITEMS", 40)

# תקרת זמן לכל שלב החקר. החקר הוא שיפור ולא תנאי: הוא שומר שאותו שם
# ייכתב אותו דבר בדקה 3 ובדקה 50. חיפוש אחד איטי מחזיק את המשתמש
# בלי שהוא מקבל דבר, ולכן מה שהספיק נכנס ומה שלא — נזנח
RESEARCH_BUDGET = float(os.getenv("RESEARCH_BUDGET") or 150)
# חקר שמתחיל ברקע, במקביל ליישור/לסריקת הדוברים: אינו מעכב את העבודה,
# ולכן מקבל תקרה רחבה יותר — כולל אימות ברשת שהיה נחתך
RESEARCH_EARLY = os.getenv("RESEARCH_EARLY", "1") != "0"
RESEARCH_EARLY_BUDGET = float(os.getenv("RESEARCH_EARLY_BUDGET") or 420)
# מתחת לזה אין טעם לפתוח חיפוש ברשת — הוא לא יספיק לחזור
VERIFY_MIN_SECONDS = float(os.getenv("VERIFY_MIN_SECONDS") or 20)
# לכמה זמן לדלג על חיפוש גוגל אחרי שהוא נכשל. ראו gemini._search_failed
SEARCH_REST = float(os.getenv("SEARCH_REST") or 900)

MAX_INPUT_MINUTES = _int("MAX_INPUT_MINUTES", 300)
BURN_MAX_MINUTES = _int("BURN_MAX_MINUTES", 300)
# פרופילי צריבה. CRF הוא קידוד לפי איכות ולא לפי bitrate — הוא מוציא
# ביטים בסצנות מורכבות וחוסך בפשוטות, כלומר מקטין בדיוק היכן שהעין
# לא שמה לב.
#
# נמדד על מקור גרעיני 1080p לפלט 720p, 60 שניות, ארבע ליבות:
#   H.264 veryfast crf28   24s   7564KB
#   H.265 veryfast crf30   32s   4164KB   (45% פחות)
#   H.265 medium   crf30   63s   3796KB   (עוד 9% פחות, פי שניים זמן)
#   H.265 10bit            38s   4216KB   (לא הקטין כאן)
#   H.265 tune grain       74s   9144KB   (משמר גרעיניות - מגדיל פי 2.4)
#   AV1 svt preset 8       50s  10580KB   (איטי וגדול יותר)
# קצב הסיביות של רצועת השמע אחרי המרה. 192k ב-AAC הוא שקוף כמעט
# לחלוטין לדיבור ולמוזיקה בסטריאו, ושווה בערך לשליש ממה ש-EAC3 תפס
# 256k: גבוה מספיק שגם מוזיקה ואפקטים יישארו מלאים. שמע AAC/MP3 במקור לא
# מומר בכלל — נשאר בקצב המקורי שלו
AUDIO_BITRATE = os.getenv("AUDIO_BITRATE") or "256k"

PROFILES = {
    # קידוד מהיר ככל האפשר, לסרטונים קצרים בלבד. נמדד על מקור גרעיני:
    # 1.53x מול 0.98x של H.265 — חיסכון קטן בזמן — אבל 632MB מול 21MB
    "quick": {"codec": "libx264", "preset": "ultrafast", "crf": 20,
              "pix_fmt": "yuv420p", "tune": "", "mbps": 9.0},
    # H.265 מהיר, לקבצים קטנים. מחליף את quick בסולם האוטומטי כדי
    # שגם קובץ קטן ייצא HEVC ולא יישבר אחידות הפלט של האתר
    "fast265": {"codec": "libx265", "preset": "superfast", "crf": 22,
                "pix_fmt": "yuv420p", "tune": "", "mbps": 4.0},
    # H.264 — נתמך בכל מקום
    "fast": {"codec": "libx264", "preset": "veryfast", "crf": 19,
             "pix_fmt": "yuv420p", "tune": "", "mbps": 6.0},
    # H.265 — כמחצית הגודל, נתמך בטלגרם וברוב המכשירים המודרניים
    "balanced": {"codec": "libx265", "preset": "veryfast", "crf": 23,
                 "pix_fmt": "yuv420p", "tune": "", "mbps": 2.6},
    # H.265 עם preset איטי יותר — אותה איכות, קובץ קטן יותר, פי שניים מעבד
    "small": {"codec": "libx265", "preset": "medium", "crf": 23,
              "pix_fmt": "yuv420p", "tune": "", "mbps": 2.2},
    # הפרופיל שהמשתמש עובד בו, לפי מה שקבע לו מקודד מקצועי:
    # ‏H.265, ‏CRF 20, ‏preset medium — ובלי שום תקרת ביטרייט.
    #
    # ‏cap=False הוא העיקר כאן ולא קוסמטיקה. ‏CRF הוא יעד איכות: הוא
    # נותן לסצנת תנועה את הביטים שהיא דורשת. ‏maxrate על גביו מרעיב
    # בדיוק את הסצנות האלה, כלומר האיכות צונחת היכן שזה נראה הכי רע.
    # נמדד על הסרטים של המשתמש עם UPLOAD_LIMIT_MB=1900: התקרה יצאה
    # 1867 עד 2439 kbps, בעוד 1080p ב-HEVC בתנועה רוצה 4000 ומעלה
    "quality": {"codec": "libx265", "preset": "medium", "crf": 20,
                "pix_fmt": "yuv420p", "tune": "", "mbps": 4.5,
                "cap": False},
}

# auto בוחר פרופיל לפי גודל המקור: קובץ קטן לא צריך דחיסה כבדה, כי גם
# פלט גדול פי כמה נשאר הרחק מתחת למגבלת ההעלאה. קובץ גדול כן צריך.
BURN_PROFILE = (os.getenv("BURN_PROFILE") or "auto").strip().lower()
# הסף נמוך בכוונה. נמדד שקידוד מהיר חוסך רק כשליש מזמן הקידוד אבל מנפח
# את הפלט פי עשרות, וההעלאה של קובץ כזה עולה יותר ממה שנחסך — ובשרת
# סטרימינג גם גוזלת רוחב פס מהמשתמשים
QUICK_UNDER_MB = _int("QUICK_UNDER_MB", 300)
# 0 = כבוי. קודם כל מקור מעל 3GB קפץ ישר ל-preset medium, האיטי פי
# שניים עד שלושה, גם כשהפלט המהיר נכנס בתקרה בשפע. נמדד אצל המשתמש:
# סרט של 6.3GB צרב שעתיים, ואצל חבר על אותו שרת ב-x265 מהיר — 40 דקות
# ופלט של כ-4GB שעלה לטלגרם. הדחיסה הכבדה נשארת רק כשהפלט לא נכנס
SMALL_OVER_MB = _int("SMALL_OVER_MB", 0)
# מדידת גודל לפני צריבה: דגימות קצרות מקודדות בהגדרות המועמדות, ומהן
# נגזר גודל הפלט האמיתי. רק לסרטים ארוכים — בקצרים אין סכנת תקרה
BURN_PROBE = os.getenv("BURN_PROBE", "1") != "0"
BURN_PROBE_SAMPLES = _int("BURN_PROBE_SAMPLES", 8)
BURN_PROBE_SECONDS = float(os.getenv("BURN_PROBE_SECONDS") or 8)
BURN_PROBE_MIN_MINUTES = _int("BURN_PROBE_MIN_MINUTES", 20)
# שוליים: דגימות אינן הסרט כולו, ולכן מכוונים ל-90% מהתקרה
BURN_PROBE_MARGIN = float(os.getenv("BURN_PROBE_MARGIN") or 0.90)


# נמדד על מקור 1080p עם כתוביות, שני חוטים לקטע — בדיוק מה שקטע
# בצריבה המקבילית מריץ:
#   H.264 veryfast  1.75x לקטע  ->  15.8x על תשעה קטעים
#   H.265 veryfast  0.78x לקטע  ->   7.0x על תשעה קטעים
# כלומר H.265 חוסם את הצריבה ב-7x גם על מכונה שלמה, ולא משנה כמה
# ליבות יש. "fast" (H.264) חסר היה מהסולם לגמרי, וכל קובץ מעל 300MB
# קפץ ישר ל-H.265. זה ההבדל בין פרק קטן שרץ 18x לסרט שזוחל.
# סדר יורד של מהירות: הראשון הכי מהיר, האחרון הכי דחוס.
#
# הסולם הוא H.265 בלבד, בכוונה. x264 מהיר פי 2.2 (נמדד: 1.75x לקטע מול
# 0.78x על 1080p בשני חוטים), אבל מוציא קובץ גדול בכ-45%, ו-HEVC הוא מה
# שהאתר והטלגרם מגישים היום באופן אחיד. פלט מעורב משני קודקים הוא מחיר
# גבוה יותר מהזמן שנחסך.
#
# קוד x264 לא נמחק — הוא נשאר בפרופילים quick ו-fast ונגיש דרך
# BURN_PROFILE מפורש או ALLOW_X264=1, כדי שאפשר יהיה לחזור אליו בלי
# לשכתב כלום
LADDER = ("fast265", "balanced", "small")
# סולם אחר מה-.env, למשל BURN_LADDER=quality,balanced,small: מנסים קודם
# איכות גבוהה (CRF 20, בלי תקרה), והמדידה יורדת דרגה רק אם הפלט לא נכנס
# ב-4GB. כך "לא להגביל" ועדיין לא להיתקע עם קובץ שטלגרם לא מקבל
_ladder = [x.strip() for x in os.getenv("BURN_LADDER", "").split(",")
           if x.strip() in PROFILES]
LADDER_CUSTOM = bool(_ladder)
if _ladder:
    LADDER = tuple(_ladder)
# 1 מחזיר את x264 לסולם האוטומטי. 0 = HEVC בלבד, וגם _verify יאכוף זאת
ALLOW_X264 = _int("ALLOW_X264", 0)


def profile_for(source_bytes: int, duration: float = 0.0,
                height: int = 0) -> dict:
    """בוחר הגדרות צריבה: מהירות כשאפשר, דחיסה כשחייבים.

    מקור קטן לא צריך דחיסה כבדה — גם פלט גדול פי כמה נשאר הרחק מתחת
    למגבלת ההעלאה, וחבל לבזבז עליו זמן מעבד. מקור גדול כן צריך.
    אחרי הבחירה נבדק שהפלט הצפוי נכנס במגבלה, ואם לא יורדים דרגה.
    """
    if BURN_PROFILE != "auto":
        return PROFILES.get(BURN_PROFILE, PROFILES["balanced"])

    megabytes = source_bytes / 1024 ** 2
    if LADDER_CUSTOM:
        start = 0
    elif megabytes <= QUICK_UNDER_MB:
        start = 0
    elif SMALL_OVER_MB and megabytes >= SMALL_OVER_MB:
        start = 2
    else:
        start = 1

    ladder = (("quick", "fast") + LADDER) if ALLOW_X264 and not LADDER_CUSTOM \
        else LADDER
    start = min(start, len(ladder) - 1)
    for name in ladder[start:]:
        settings = PROFILES[name]
        if duration <= 0:
            return settings
        # קצב הסיביות גדל בערך עם מספר הפיקסלים. הערכים בטבלה נמדדו
        # על 1080p, ולכן מקור נמוך יותר מוכפל ביחס השטח
        scale = (height / 1080.0) ** 2 if height else 1.0
        scale = max(0.15, min(1.0, scale))
        predicted = settings["mbps"] * scale * 1_000_000 * duration / 8 / 1024 ** 2
        if predicted <= UPLOAD_CEILING_MB:
            return settings
    return PROFILES["small"]


def profile_name(settings: dict) -> str:
    for name, values in PROFILES.items():
        if values is settings:
            return name
    return BURN_PROFILE


_profile = PROFILES.get(BURN_PROFILE, PROFILES["balanced"])

# דריסות נקודתיות. ריק פירושו "לפי הפרופיל שנבחר לקובץ"
BURN_CODEC = os.getenv("BURN_CODEC", "")
BURN_PRESET = os.getenv("BURN_PRESET", "")
BURN_CRF = os.getenv("BURN_CRF", "")
BURN_PIX_FMT = os.getenv("BURN_PIX_FMT", "")
BURN_TUNE = os.getenv("BURN_TUNE", "")

# תקרת bitrate קשיחה מעוותת את האיכות: סצנה מורכבת נחנקת בדיוק כשהיא
# צריכה ביטים. CRF לבדו מחלק את הביטים נכון, ולכן התקרה כבויה כברירת
# מחדל. ערך גדול מאפס מפעיל אותה, למקרה שחייבים להיכנס בגודל מסוים.
UPLOAD_LIMIT_MB = _int("UPLOAD_LIMIT_MB", 0)
# קרדיט שמוצג בפתיחת הסרטון הצרוב. שורות מופרדות בתו |, ריק מבטל
# גודל הכתוביות: קטן / בינוני / גדול. אפשר לבחור גם לכל צריבה בנפרד
SUB_SIZE = (os.getenv("SUB_SIZE") or "קטן").strip()
SUB_FONT = os.getenv("SUB_FONT", "Noto Sans Hebrew")
# שתי שורות בראש התמונה. "|" מפריד בין שורות
# [SHARP_COVER] אחרי מסירה עם תמונה ששלח המשתמש: שליחה חוזרת לפי file_id
# עם התמונה כ-cover (חדה), ומחיקת ההודעה הראשונה. 0 = רק המסירה הרגילה
SHARP_COVER = _int("SHARP_COVER", 1)
CREDIT_TEXT = os.getenv("CREDIT_TEXT", "עלה וקודד ע״י zovex|& עולם הדרמות הטורקיות")
CREDIT_SECONDS = float(os.getenv("CREDIT_SECONDS") or 10)


def _user_credits() -> dict[int, str]:
    """קרדיט אישי למשתמשים מסוימים: ‎USER_CREDITS="id=שורה|שורה;id=..."‎.

    מי שמופיע כאן נשאל אחרי הורדה מקישור אם לשים את הקרדיט שלו
    בפתיחה. ריק (USER_CREDITS=) מבטל את כולם
    """
    raw = os.getenv("USER_CREDITS")
    if raw is None:
        return {8584553163: "הסרט הובא והועלה באופן בלעדי"
                            "|ע״י המלך של הטלגרם"
                            "|עבור ZOVEX ועולם הדרמות הטורקיות"}
    found: dict[int, str] = {}
    for part in raw.split(";"):
        who, _, text = part.partition("=")
        try:
            if text.strip():
                found[int(who.strip())] = text.strip()
        except ValueError:
            continue
    return found


USER_CREDITS = _user_credits()
# כמה זמן לחכות לתשובה על שאלת הקרדיט. בלי תשובה — עולה בלי קרדיט
CREDIT_ASK_WAIT = float(os.getenv("CREDIT_ASK_WAIT") or 1800)
# [NAMING] כמה זמן אחרי ההורדה מחכים לבחירת שם לפני שמעלים בשם המקורי
NAME_ASK_WAIT = float(os.getenv("NAME_ASK_WAIT") or 900)


def credit_for(chat_id) -> str:
    try:
        return USER_CREDITS.get(int(chat_id), "")
    except (TypeError, ValueError):
        return ""
# החלפת שמע: כמה זמן לחכות לקובץ השמע אחרי שהסרטון ירד
DUB_WAIT = float(os.getenv("DUB_WAIT") or 1800)
# הורדת שידור חי בתזמון: קובץ התזמונים (ליד ה-.env, כדי שישרוד
# הפעלות מחדש ואת ניקוי תיקיית העבודה) ותקרת הרזולוציה
RECORD_STORE = os.getenv("RECORD_STORE") or str(
    Path(__file__).resolve().parent.parent / "recordings.json")
RECORD_MAX_HEIGHT = _int("RECORD_MAX_HEIGHT", 1080)
# קובץ שיצא מעל תקרת ההעלאה נדחס מחדש ב-x265. השוליים משאירים מקום
# לסטייה של קצב הסיביות ולמכולה
SHRINK_MARGIN = float(os.getenv("SHRINK_MARGIN") or 0.93)
SHRINK_PRESET = os.getenv("SHRINK_PRESET") or "fast"
# התקרה האמיתית של טלגרם לחשבון פרימיום. מתחתיה הקובץ עולה כמו שהוא
TG_HARD_LIMIT_MB = _int("TG_HARD_LIMIT_MB", 4000)
# קבצי שידור חי נשמרים כאן ואינם נמחקים אוטומטית
RECORD_KEEP_DIR = os.getenv("RECORD_KEEP_DIR") or "/opt/zovexsub/live-saved"
# סרט צרוב מחכה כאן עד שנמסר (unsent.py). מחוץ ל-WORK_DIR, שמתנקה בעלייה
UNSENT_DIR = os.getenv("UNSENT_DIR") or "/opt/zovexsub/unsent"
# הורדה שלא גדלה כל כך הרבה שניות נחשבת תקועה ומופעלת מחדש
RECORD_STALL_SECONDS = _int("RECORD_STALL_SECONDS", 75)
# כמה אחורה מותר למשוך חתיכות כשהבוט התחיל באיחור. בשרתי כאן נמדד
# שחתיכות של שעה אחורה עדיין זמינות; 45 דקות משאירות מרווח
RECORD_BACKFILL = _int("RECORD_BACKFILL", 2700)
# ffmpeg חדש (7.1 ומעלה) לצד הישן, רק להמרת שמע ש-ffmpeg 4.4 לא מכיר —
# xHE-AAC למשל. ריק = מחפשים ב-/opt/zovexsub/ffmpeg/ffmpeg
FFMPEG_NEW = os.getenv("FFMPEG_NEW") or "/opt/zovexsub/ffmpeg/ffmpeg"
CREDIT_SIZE = _int("CREDIT_SIZE", 44)
# ריווח מהקצה העליון של התמונה (בסקאלה של 720), ורוחב האותיות באחוזים.
# בלי ריווח בין אותיות (\fsp): ב-libass הוא שובר את כיוון העברית, ונמדד
# כאן — "עלה" יצא "הלע". הרחבת האותיות (\fscx) לא פוגעת בכיוון
CREDIT_MARGIN = _int("CREDIT_MARGIN", 26)
CREDIT_WIDTH = _int("CREDIT_WIDTH", 115)

# תקרת ההעלאה של טלגרם פרימיום, לבחירת פרופיל בלבד (לא תקרת bitrate)
UPLOAD_CEILING_MB = _int("UPLOAD_CEILING_MB", 3800)
# הצריבה מקודדת ישר בקצב הווידאו של המקור (-b:v), בלי דגימות מראש.
# ‏CRF לבד "חסך" על מקור נקי עד רבע מהביטים (1.5GB יצא 697MB). תקרה או
# פרופיל שנבחרו במפורש גוברים. MATCH_SOURCE=0 מבטל
MATCH_SOURCE = os.getenv("MATCH_SOURCE", "1") != "0"
# [THIN] הרצפה של קצב המקור, ל-1080p. מקור של 400MB לסרט שלם נצרב ב-389kbps
# ויצא מטושטש: מקודד מהיר צריך הרבה יותר ביטים כדי להראות אותה תמונה. נמדד
# על וידאו אמיתי, דמיון למקור: 389kbps 0.930 · 2500kbps 0.989 · 3500kbps 0.992
MATCH_FLOOR = {"libx264": _int("MATCH_FLOOR_X264", 2500),
               "libx265": _int("MATCH_FLOOR_X265", 1200)}
# מקור HEVC/VP9/AV1 שנצרב ל-H.264 צריך יותר ביטים לאותה תמונה, עד התקרה הזאת
MATCH_GAIN = float(os.getenv("MATCH_GAIN") or 1.6)
MATCH_GAIN_UNTIL = _int("MATCH_GAIN_UNTIL", 6000)
# תקרת רזולוציה. המקור אף פעם לא מוגדל — רק 4K וגבוה מזה יורד ל-1080p,
# כדי שהצריבה לא תימשך נצח. 0 מבטל כל שינוי רזולוציה.
BURN_MAX_HEIGHT = _int("BURN_MAX_HEIGHT", 1080)
# [KEEP_4K] כמה זמן מחכים לבחירת רזולוציה לפני שמקטינים כרגיל
KEEP_ASK_WAIT = float(os.getenv("KEEP_ASK_WAIT") or 900)
FFMPEG_THREADS = _int("FFMPEG_THREADS", 1)
# לצריבה כדאי יותר מ-thread אחד: הצוואר הוא פענוח המקור, ושתי ליבות
# מכפילות את המהירות פי 2.4 בלי לשנות את גודל הפלט.
#
# auto קובע את המספר לפי העומס בפועל ברגע שהצריבה מתחילה: בשעה שקטה
# הוא לוקח כמעט את כל הליבות, ובשעת עומס מצטמצם. מעבר לזה, nice ו-ionice
# דואגים שגם כשהצריבה רצה על הרבה ליבות, כל תהליך אחר דוחק אותה מיד.
BURN_THREADS = os.getenv("BURN_THREADS", "auto").strip().lower()
# כמה ליבות להשאיר פנויות לשאר השרת גם כשהוא נראה ריק
RESERVE_CORES = float(os.getenv("RESERVE_CORES") or 1.5)
# תקרה עליונה ל-threads, 0 = עד כל הליבות
BURN_THREADS_MAX = _int("BURN_THREADS_MAX", 0)
# תקרה קשיחה לצריבה. ערך קבוע לא מתאים: חצי שעה מספיקה לסרטון קצר אבל
# הורגת סרט של שעתיים ממש לפני הסוף. auto גוזר אותה מאורך הווידאו לפי
# הקצב האיטי ביותר שנמדד, עם רצפה ושוליים
BURN_TIMEOUT = os.getenv("BURN_TIMEOUT", "auto").strip().lower()
BURN_TIMEOUT_FACTOR = float(os.getenv("BURN_TIMEOUT_FACTOR") or 4.0)
BURN_TIMEOUT_FLOOR = _int("BURN_TIMEOUT_FLOOR", 1800)

# צריבה מקבילית. מסנן הכתוביות של ffmpeg רץ בחוט אחד, ולכן תהליך יחיד
# לא מצליח להעסיק מכונה עם הרבה ליבות. חיתוך הווידאו לקטעים והרצת
# תהליך לכל קטע נותנת צינור רינדור נפרד לכל אחד.
#
# כמה חוטים לתת לכל קטע? נמדד על מקור גרעיני 1080p, תהליך אחד, אותן
# הגדרות קידוד שבפרודקשן:
#   חוט אחד   0.17x   (0.170 לליבה)
#   שני חוטים 0.35x   (0.175 לליבה)  ← היעיל ביותר
#   שלושה     0.47x   (0.157 לליבה)
#   ארבעה     0.58x   (0.145 לליבה)
# התשואה לכל ליבה יורדת כבר מהחוט השלישי, ולכן עדיף יותר תהליכים עם
# פחות חוטים: 9 קטעים של שני חוטים מוציאים כ-12% יותר מ-6 של שלושה.
# אורך הקטע קובע את צפיפות החלוקה מחדש של הליבות. קטע ארוך מחזיק את
# המקום שלו עד שהוא נגמר, ואז צריבה שנייה פשוט ממתינה לראשונה במקום
# להתחלק איתה. קטעים קצרים משחררים מקום כל הזמן, וכך החלוקה אמיתית.
# שתי דקות: פתיחת ffmpeg (כחצי שנייה) זניחה מול הקידוד עצמו
BURN_CHUNK_SECONDS = _int("BURN_CHUNK_SECONDS", 120)
BURN_SEGMENT_THREADS = _int("BURN_SEGMENT_THREADS", 2)
BURN_CHUNKS_MAX = _int("BURN_CHUNKS_MAX", 200)


def burn_chunks(duration: float) -> int:
    """לכמה קטעים לחתוך וידאו באורך הזה."""
    return max(1, min(BURN_CHUNKS_MAX,
                      -(-int(duration) // max(1, BURN_CHUNK_SECONDS))))
# וידאו קצר לא מרוויח מהפיצול, ורק מסבך
BURN_PARALLEL_MIN_MINUTES = _int("BURN_PARALLEL_MIN_MINUTES", 3)
# [FROZEN] כמה אחוזים מהסרט מותר שיהיו תמונה קפואה (פריימים שחסרים
# במקור ושוכפלו) לפני שהצריבה נעצרת. 0 מבטל את הבדיקה
BURN_FROZEN_MAX = float(os.getenv("BURN_FROZEN_MAX") or 3)
# כמה צריבות מותר להריץ בו-זמנית. מעבר לזה נכנסים לתור
BURN_JOBS = _int("BURN_JOBS", 2)
# [PC] הפורט שהמחשב הביתי מגיע אליו דרך pc.sh, כדי לצרוב חלק מהקטעים.
# פתוח רק ל-127.0.0.1. ‏0 מכבה. ‏PC_LOST: כמה שניות שתיקה עד שהקטעים שלו
# חוזרים לשרת
PC_PORT = _int("PC_PORT", 18091)
PC_LOST = float(os.getenv("PC_LOST") or 45)
PC_TOKEN_FILE = os.getenv("PC_TOKEN_FILE") or str(
    Path(__file__).resolve().parent.parent / ".pc-token")
# בוט: כמה צריבות רצות בבת אחת (השאר מחכות בתור לפי הסדר), וכמה עבודות
# אפשר לשלוח לפני שהתור מלא
# [PARALLEL_BURNS] צריבה איכותית — אחת בכל פעם, השאר בתור. צריבות מהירות
# (H.264) נכנסות לצידה בנתיב המהיר, עד FAST_LANE_JOBS — כלומר עד ארבע ביחד
BOT_BURN_JOBS = _int("BOT_BURN_JOBS", 1)
BOT_QUEUE_MAX = _int("BOT_QUEUE_MAX", 10)
# נתיב מהיר: צריבה "מהירה" (H.264) לא מחכה בתור מאחורי צריבה ארוכה.
# היא נכנסת מיד לצידה, מקבלת עד FAST_LANE_SLOTS מקומות (כל מקום = שני
# חוטים), וכשהיא מסתיימת הליבות חוזרות לסרט הגדול מאליהן. כשהיא רצה
# לבד היא מקבלת את כל המכונה. FAST_LANE_JOBS = כמה כאלה בו-זמנית
# (השאר מחכות בתור משלהן), ו-0 מכבה את הנתיב
FAST_LANE_JOBS = _int("FAST_LANE_JOBS", 3)
FAST_LANE_SLOTS = _int("FAST_LANE_SLOTS", 4)
# הקצאת־יתר: פי כמה תהליכים מהחוטים שהמכונה יכולה להריץ.
# לכל תהליך ffmpeg יש שלבים טוריים שבהם החוטים שלו עומדים — libass
# מרנדר בחוט אחד, וכך גם פתיחת הקובץ, החיפוש והמיזוג. ברגעים האלה
# הליבה בטלה, ותהליך נוסף תופס את מקומה.
#
# נמדד על 1080p עם כתוביות, תפוקה מצרפית (שני חוטים לקטע):
#   פי 1 (כמו שהיה)  2.00x
#   פי 2             2.23x   <- הטוב ביותר
#   פי 3             2.09x   הידרדרות: התהליכים נלחמים על מטמון וזיכרון
# כלומר הליבות היו כבר כ-89% רוויות, וזה מוסיף כ-12% ולא יותר.
BURN_OVERSUBSCRIBE = _int("BURN_OVERSUBSCRIBE", 2)
# זיכרון שמוקצה לכל קטע צריבה. התקרה הזאת מחלקת את מספר המקומות
# כש-MemAvailable קטן, ולכן הערכה גבוהה מדי חונקת את הניצולת: על
# מכונה עם ארבעה ג'יגה פנויים היא נתנה שישה מקומות במקום שמונה־עשרה.
#
# נמדד בדגימת VmHWM על 1080p עם כתוביות, שני חוטים לקטע:
#   x265 superfast   321MB
#   x265 veryfast    379MB
#   x264 veryfast    314MB
# 420 הוא המרב שנמדד בתוספת שוליים. הערך הקודם, 640, היה כפול
# מהמציאות וחתך את מספר הקטעים המקבילים לשניים
BURN_SEGMENT_MEMORY = _int("BURN_SEGMENT_MEMORY", 420 * 1024 * 1024)
# [KEEP_4K] אותו קטע בלי הקטנה. נמדד על 3840x2160, שני חוטים: x265 medium
# ב-10 ביט 2639MB, ‏x264 veryfast ‏1008MB. בלי זה הבריכה הייתה פותחת קטעים
# לפי 420MB, והשרת היה נופל מחוסר זיכרון
BURN_SEGMENT_MEMORY_4K = _int("BURN_SEGMENT_MEMORY_4K", 2800 * 1024 * 1024)



def burn_slots(cores: int) -> int:
    """כמה קטעים מותר להריץ בו-זמנית בכל המכונה, על פני כל הצריבות.

    זה מה שמחלק את הליבות בין צריבות מקבילות, ובלי לשנות שום תהליך
    שכבר רץ: הקטעים הם שמתחרים על המקומות. צריבה לבדה תופסת את כולם
    ומקבלת את המכונה כולה; כששנייה מצטרפת הן מתחלקות מאליהן, וכשאחת
    מסיימת השנייה מתרחבת בחזרה בלי שאיש יתערב.
    """
    return max(1, cores * BURN_OVERSUBSCRIBE // max(1, BURN_SEGMENT_THREADS))


def burn_timeout(duration: float) -> float:
    """כמה זמן לתת לצריבה של וידאו באורך הזה."""
    setting = str(BURN_TIMEOUT)
    if setting.isdigit():
        return float(setting)
    return max(float(BURN_TIMEOUT_FLOOR), duration * BURN_TIMEOUT_FACTOR)
# בדיקת מקום בדיסק לפני הורדה וצריבה: פי כמה מגודל המקור, ועוד רזרבה
DISK_FACTOR = float(os.getenv("DISK_FACTOR") or 2.5)
DISK_RESERVE_GB = float(os.getenv("DISK_RESERVE_GB") or 3.0)
# nice 15 נתן למקודד כעשירית ממשקל המעבד של כל תהליך רגיל, כולל
# תהליך הבוט עצמו שמעלה ומדווח התקדמות באותו זמן. 5 עדיין מפנה את
# הדרך בלי לרסק את הצריבה
NICE = _int("NICE", 5)
# עדיפות דיסק: מחלקה 2 (best-effort) ברמה 7 (הנמוכה ביותר). ראה
# ההסבר ב-media._nice_prefix — מחלקה 3 (idle) חנקה צריבה של קובץ גדול
IONICE_CLASS = _int("IONICE_CLASS", 2)
IONICE_LEVEL = _int("IONICE_LEVEL", 7)

WORK_DIR = Path(os.getenv("WORK_DIR") or "/tmp/zovexsub")

# הורדה מקישור. ברירת המחדל מעדיפה 1080p ומטה, כדי לא לגרור 4K מיותר
FETCH_FORMAT = os.getenv(
    "FETCH_FORMAT",
    "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
)
# מקטעים שיורדים במקביל. יוטיוב מגישה DASH מפוצל למקטעים, וזה המנוף
# העיקרי על הקצב. ארבעה היה שמרני מדי לקו של עשרות מגה־בייט לשנייה
# בדרייב לוקחים את הקובץ המקורי (source) ולא את הזרמים שגוגל
# מקודדת לנגן שלה. ראה _format_for ב-fetch.py
# [DRIVE] כשגוגל חוסמת את המקור, "best" היה עותק הנגן שלה: 360p, בלי שום
# הודעה. עכשיו מתקבל במקומו רק עותק ברוחב מלא, ואם אין כזה ההורדה נכשלת
FETCH_FORMAT_DRIVE = os.getenv(
    "FETCH_FORMAT_DRIVE", "source/bestvideo[width>=1800]+bestaudio")
FETCH_CONNECTIONS = _int("FETCH_CONNECTIONS", 8)
# מקטעים במקביל ברשימה שהגיעה מדף (NOW, TvDiziler), לכל יציאה בנפרד.
# נמדד אצל המשתמש: 8 חיבורים ל-NOW נתנו 1.2MB/s בקו של 47MB/s
FETCH_PAGE_CONNECTIONS = _int("FETCH_PAGE_CONNECTIONS", 16)
# [HOME] דרך הסים: מעט מקטעים במקביל, כדי שכל אחד יספיק לרדת, וסבלנות
# לניתוקים. קודם 3 דקות בלי קליטה מחקו את כל מה שכבר ירד
FETCH_HOME_CONNECTIONS = _int("FETCH_HOME_CONNECTIONS", 5)
FETCH_HOME_WAIT = _int("FETCH_HOME_WAIT", 1800)
# יוטיוב חוסם הורדות משרתים ודורש התחברות. קובץ עוגיות בפורמט Netscape
# מחשבון מחובר פותר את זה. ריק = בלי עוגיות
# רכיבים מרוחקים של yt-dlp לפתרון אתגר ה-JavaScript של יוטיוב.
# בלעדיהם יוטיוב מחזירה "No video formats found" גם עם עוגיות תקינות.
# ריק מכבה לגמרי, למי שמעדיף להתקין את הפותר ידנית
YTDLP_COMPONENTS = os.getenv("YTDLP_COMPONENTS", "ejs:github")
FETCH_COOKIES = os.getenv("FETCH_COOKIES", "")
# לאן נשמר קובץ עוגיות שנשלח לבוט בטלגרם. ברירת המחדל יושבת ליד
# ה-.env ולא בתיקיית העבודה, שנמחקת בסוף כל עבודה
COOKIES_PATH = os.getenv("COOKIES_PATH") or str(
    (BASE_DIR if "BASE_DIR" in dir() else Path(__file__).resolve().parent.parent)
    / "cookies.txt")
# cobalt — שרת הורדה קטן שרץ אצלנו בקונטיינר. יוטיוב חוסמים את yt-dlp
# משרתים, ו-cobalt מותקן עצמית עוקף את זה. ריק = משתמשים רק ב-yt-dlp
COBALT_URL = (os.getenv("COBALT_URL") or "").rstrip("/")
COBALT_QUALITY = os.getenv("COBALT_QUALITY", "1080")
# aria2c מוריד בכמה חיבורים מקבילים ומנצל את הקו טוב יותר מההורדה
# הפנימית של yt-dlp. ריק = לא בשימוש
FETCH_ARIA2 = (os.getenv("FETCH_ARIA2") or "auto").strip().lower()
# לקוחות הנגן שיוטיוב מגישה להם. הערכים משתנים מגרסה לגרסה של yt-dlp
# ולכן אינם מוטבעים בקוד. ברירת המחדל מכסה את מה שעובד בלי PO token
FETCH_CLIENTS = os.getenv("FETCH_CLIENTS", "default,tv,web_safari")
# שרת PO token (bgutil-ytdlp-pot-provider). ריק = בלי
# עדכון אוטומטי של yt-dlp לערוץ nightly כשיוטיוב שוברת את הנגן.
# גוגל משנה את הנגן כל כמה ימים, התיקון נכנס ל-nightly תוך שעות,
# ובלי זה כל הורדה נכשלת עד שמישהו מריץ pip ביד
YTDLP_AUTO_UPDATE = _int("YTDLP_AUTO_UPDATE", 1)
# מרווח מינימלי בין ניסיונות עדכון. בלעדיו כל הורדה שנכשלת מריצה pip
YTDLP_UPDATE_EVERY = float(os.getenv("YTDLP_UPDATE_EVERY") or 6 * 3600)

FETCH_POT_URL = os.getenv("FETCH_POT_URL", "")
# מפסק זרם: כמה כשלונות רצופים עד שעוצרים, ולכמה זמן
FETCH_BREAKER_FAILS = _int("FETCH_BREAKER_FAILS", 5)
FETCH_BREAKER_REST = float(os.getenv("FETCH_BREAKER_REST") or 3600)
ARIA2_CONNECTIONS = _int("ARIA2_CONNECTIONS", 16)

# כל כמה שניות לקרוא את גודל הקבצים בדיסק כשהמוריד עצמו שותק
FETCH_WATCH_EVERY = float(os.getenv("FETCH_WATCH_EVERY") or 3)
# כמה שניות בלי גדילה בדיסק נחשבות תקיעה שראוי להציג למשתמש
FETCH_STALL = float(os.getenv("FETCH_STALL") or 45)

# כמה בקשות במקביל מול טלגרם בהורדה ובהעלאה. יותר מדי יגרור הגבלת קצב
# מספר החיבורים: פחות הוא יותר, וזה נמדד בדרך הקשה.
#
# הלקוח הרשמי של טלגרם מגביל את עצמו לארבעה עובדים ל-DC, וכך כתוב
# בקוד המקור שלו. התיעוד של Telethon מוסיף שהעברה מקבילית אינה
# עוזרת לאורך זמן, כי הגורם המגביל הוא FLOOD_WAIT — ומקביליות רק
# מקרבת אותו.
#
# מה שנצפה כאן מאשר את זה בדיוק. עם עשרים חיבורים ההורדה הראשונה
# נתנה 7.5MB/s, ואחרי שימוש ממושך לחיצת יד אחת ארכה שמונה שניות
# (עשרים חיבורים = 2:45 להקמה) והקצב צנח ל-0.5MB/s. זו חניקה, לא
# איטיות: החשבון והכתובת סומנו.
#
# שישה הוא פשרה — מעל הארבעה של הלקוח הרשמי, הרחק מתחת לעשרים
# שהביאו לחניקה. הערך שהיה כאן במקור היה ארבעה, והוא היה נכון
# שש-עשרה. אין לכך בסיס תיאורטי, ואין לאף מספר אחר: המתחזק של
# aria2 נשאל למה התקרה שלו היא 16 וענה שאין תיאוריה מאחורי המספר
# ושהוא "נראה גדול מספיק", וה-20 של FastTelethon הוא ברירת מחדל של
# פרמטר ולא מגבלה מתועדת של טלגרם. בהיעדר מספר נכון נבחר הנמוך
# מבין השניים: פחות לחיצות יד ופחות סיכוי ל-FLOOD_WAIT
TG_CONNECTIONS = _int("TG_CONNECTIONS", 16)
# בקשה אחת לכל חיבור, כמו במימוש המוכר. ערימת בקשות על חיבור יחיד
# מנתקת אותו
TG_PIPELINE = _int("TG_PIPELINE", 1)
# כמה פעמים לפתוח חיבורים מחדש כשכולם מתו באמצע ההורדה. בלי זה
# הורדה שהגיעה ל-69 אחוזים הסתיימה בשגיאה וכל הבייטים נזרקו
TG_REVIVALS = _int("TG_REVIVALS", 4)

# [ACCOUNTS] הורדה מכמה חשבונות יחד (swarm.py). סך החיבורים מתחלק בין
# החשבונות ובין ההורדות שרצות; כל חשבון לעולם לא עובר את TG_CONNECTIONS
TG_SWARM_TOTAL = _int("TG_SWARM_TOTAL", 64)
# קובץ קטן יורד בחשבון אחד: פתיחת חיבורים בכמה חשבונות ארוכה ממנו
TG_SWARM_FROM = _int("TG_SWARM_FROM", 32 * 1024 * 1024)
# אחרי כמה שניות חלק שעוד בדרך מתבקש גם מחשבון אחר, כשהתור כבר ריק
TG_SWARM_STEAL = float(os.getenv("TG_SWARM_STEAL") or 15)
# כמה פעמים חשבון שנפל נפתח מחדש באותה הורדה
TG_SWARM_LIVES = _int("TG_SWARM_LIVES", 3)

TG_FLOOD_MAX = float(os.getenv("TG_FLOOD_MAX") or 120)
# תקרה עליונה לבקשות באוויר, שווה למספר החיבורים
TG_INFLIGHT_MAX = _int("TG_INFLIGHT_MAX", 16)
# כל כמה בייטים לסנכרן לדיסק ולשחרר את מטמון העמודים
# 0 = בלי סנכרון תקופתי כלל
TG_SYNC_EVERY = _int("TG_SYNC_EVERY", 64 * 1024 * 1024)
# מעל הגודל הזה מבקשים חלקים של 1MB — המרב שהתיעוד מתיר — במקום 512KB
# שטלתון בוחר. ראו fastio._parts
TG_BIG_PART_FROM = _int("TG_BIG_PART_FROM", 64 * 1024 * 1024)
# תקרת החלקים בהעלאה. 8000 היא תקרת הפרימיום (4GB בחלקים של 512KB);
# 4000 היא של חשבון רגיל. חריגה גורמת לטלגרם לדחות, והקוד נופל
# להעלאה הרגילה — בדיוק מה שקרה עד כה על כל קובץ מעל 1.95GB
TG_MAX_PARTS = _int("TG_MAX_PARTS", 8000)
TG_PART_MAX = _int("TG_PART_MAX", 1024 * 1024)
# שליחת בקשות הקבצים לכתובת ה-DC שטלגרם ייעד לקבצים (media_only).
# כבוי כברירת מחדל: התיעוד אומר שסשן נוסף על אותו auth_key_id נפתח
# בלי אימות מחדש, אבל הוא אינו אומר זאת על כתובת media_only — זו
# הייתה הנחה, ובשרת זה נמדד כ"לא התחיל להוריד תוך 240 שניות".
# TG_MEDIA_DC=1 מדליק בחזרה, למי שרוצה למדוד
# [MEDIA_DC] עודכן: gotd מדד דרך הכתובות הרגילות כ-5MiB/s לחשבון, גם
# בפרימיום, ובכתובות הקבצים 40-52MiB/s (1211MiB מ-DC 2, חלקים של 1MiB).
# אצלנו נמדד בדיוק 4.9MB/s. מה שחסר בניסיון הקודם: initConnection בכל
# חיבור, רשימת הכתובות של החשבון עצמו, וסינון כתובות tcpo_only. עכשיו
# דולק, עם בדיקה מהירה ונפילה לכתובת הרגילה. TG_MEDIA_DC=0 מכבה
TG_MEDIA_DC = _int("TG_MEDIA_DC", 1)
TG_MEDIA_INIT_TIMEOUT = float(os.getenv("TG_MEDIA_INIT_TIMEOUT") or 15)
# כמה זמן לא לנסות כתובת קבצים שלא ענתה
TG_MEDIA_REST = float(os.getenv("TG_MEDIA_REST") or 3600)

# תקרה עליונה ל-maxrate, ב-kbps. bufsize הוא פי שתיים ממנה, ו-ffmpeg
# מקבל אותו כמספר שלם 32 ביט — ראו media._bitrate_cap
BITRATE_CAP_MAX = _int("BITRATE_CAP_MAX", 100_000)

# מסירת הפלט עוברת בחשבון דרך ערוץ האחסון, ולא בבוט — גם מתחת לתקרת
# הבוט. מסלול אחד לכל הגדלים במקום שניים. 0 מחזיר את הפיצול לפי גודל
UPLOAD_VIA_ACCOUNT = _int("UPLOAD_VIA_ACCOUNT", 1)

# תקרת זמן לתיקון האותיות הזרות. פסק הזמן הפנימי של ג'ימיני הוא 300
# שניות לניסיון, והוא מנסה על פני כמה מפתחות — כלומר רבע שעה חוקית
# לגמרי על כמה שורות פגומות, בלי שהמסך יזוז. ראו hebrew.repair_foreign
REPAIR_TIMEOUT = float(os.getenv("REPAIR_TIMEOUT") or 120)
# המתנה לפני סבב התיקון השני — זמן לקירור המפתחות להסתיים
REPAIR_RETRY_REST = float(os.getenv("REPAIR_RETRY_REST") or 45)
TG_GROW_EVERY = _int("TG_GROW_EVERY", 8)
# תקרות זמן למסלול המהיר. בלעדיהן חיבור שלא עונה תוקע את העבודה לנצח
# במקום ליפול חזרה למסלול הרגיל של טלתון
TG_CONNECT_TIMEOUT = float(os.getenv("TG_CONNECT_TIMEOUT") or 45)
# פיזור בין פתיחת חיבור לחיבור. בלעדיו עשרים לחיצות יד יוצאות באותו
# רגע, טלגרם רואה בכך הצפה וחלקן נדחות — ואז הקצב נמוך בלי הסבר
TG_CONNECT_STAGGER = float(os.getenv("TG_CONNECT_STAGGER") or 0.05)
# פתיחה מקבילית של החיבורים. כבויה כברירת מחדל: היא נראתה נכונה
# אבל נמדדה גרועה. אותו קובץ ירד ב-7.5MB/s כשהחיבורים נפתחו בזה
# אחר זה, וב-0.9MB/s כשנפתחו יחד — פי שמונה הפרש
TG_OPEN_PARALLEL = _int("TG_OPEN_PARALLEL", 0)

# כמה לחכות לבייט הראשון במסלול המקבילי לפני נפילה לגיבוי. בלי תקרה
# כזו כשל בפתיחת החיבורים משאיר את המסך על ההודעה הראשונה לנצח
# הקמה סדרתית של עשרים חיבורים אורכת זמן, ופסק זמן קצר מדי הפיל את
# המסלול כולו לגיבוי בדיוק כשהוא עמד להתחיל. רחב בכוונה: עדיף
# להמתין דקות מלהוריד בקצב של מסלול הגיבוי
FAST_START_TIMEOUT = float(os.getenv("FAST_START_TIMEOUT") or 240)
# תקרת זמן לבקשת חלק בודדת. בלעדיה חיבור שמפסיק לענות באמצע משאיר את
# העובד שלו ממתין לנצח, וההורדה נתקעת באחוז אקראי בלי שגיאה
TG_READ_TIMEOUT = float(os.getenv("TG_READ_TIMEOUT") or 60)
# כמה פעמים לנסות את המסלול המקבילי לפני שעוברים לאיטי. יש יומן
# חלקים, ולכן כל ניסיון ממשיך מאיפה שקודמו נעצר ולא מתחיל מאפס
TG_FAST_ATTEMPTS = _int("TG_FAST_ATTEMPTS", 3)
# כל כמה חלקים לשמור את יומן ההורדה לדיסק
TG_LEDGER_EVERY = _int("TG_LEDGER_EVERY", 16)
TG_READ_RETRIES = _int("TG_READ_RETRIES", 3)
# אם לא ירד אף בייט בפרק הזמן הזה, ההעברה מוכרזת תקועה ונופלת חזרה
# אחרי FLOOD_PREMIUM_WAIT אין טעם לנסות שוב באותו חשבון: טלגרם
# הצמידה לו תקרת מהירות, והניסיון הבא ייכשל באותו אופן אחרי עוד
# רבע שעה. במקום זה נופלים מיד למסלול הבוט לפרק הזמן הזה
# מי מוריד ראשון. התיעוד הרשמי של טלגרם אומר ש-FLOOD_PREMIUM_WAIT
# מתקבל "רק כאשר המשתמש העלה עשרות ג'יגה־בייט או יותר" — כלומר
# ההעלאות של המשתמש מהטלפון הן שממלאות את תקציב החשבון, והשרת
# שמוריד באותו חשבון חוטף את העונש. טוקן הבוט הוא ישות נפרדת ואינו
# כפוף לו. "account" מחזיר את הסדר הקודם
# עודכן: ההורדות עברו ל-Premium בלבד (ראו botapi.downloader), וחשבון
# Premium אינו יכול לקבל FLOOD_PREMIUM_WAIT כלל — כך שהנימוק להעדפת
# הבוט אינו תקף יותר. ובפועל נתיב הבוט נמדד כנתקע לפני הבייט הראשון:
# "פותח 16 חיבורים (בוט) · 0 מתוך 1910MB · 0% · 2:05", כלומר מעבר
# לפסק הזמן לפתיחת החיבורים — הם קמו והבקשות לא החזירו כלום.
# "bot" מחזיר את הסדר הקודם
DOWNLOAD_FIRST = (os.getenv("DOWNLOAD_FIRST") or "account").strip().lower()
PREMIUM_FLOOD_REST = float(os.getenv("PREMIUM_FLOOD_REST") or 3600)
TG_STALL_TIMEOUT = float(os.getenv("TG_STALL_TIMEOUT") or 180)


def _retry_budget() -> float:
    """כמה זמן חלק בודד רשאי לנסות, במקרה הגרוע.

    שלושה ניסיונות של 60 שניות ועוד ההמתנות ביניהם הם 186 שניות —
    יותר מסף התקיעה של 180. כלומר חלק שנזקק למלוא זכות הניסיונות
    שלו לא יכול לסיים לעולם: השומר הורג את ההורדה לפניו. נמדד
    בשרת כ"ההורדה תקועה 184 שניות על 36%", בדיוק בחלון שבין
    180 ל-186.
    """
    waits = sum(min(8, 2 ** step) for step in range(1, TG_READ_RETRIES))
    return TG_READ_TIMEOUT * TG_READ_RETRIES + waits


# הסף חייב להיות גדול מתקציב הניסיונות, אחרת הוא חותך ניסיון תקין
# באמצע. רצפה ולא דריסה: ערך גבוה יותר שנקבע ידנית נשמר
TG_STALL_FLOOR = _retry_budget() + 60
if TG_STALL_TIMEOUT < TG_STALL_FLOOR:
    TG_STALL_TIMEOUT = TG_STALL_FLOOR
TG_FAST_TIMEOUT = float(os.getenv("TG_FAST_TIMEOUT") or 0)   # 0 = בלי תקרה

# מגבלת גודל לקובץ שנשלח ל-Groq (25MB בתוכנית החינמית). נשאיר שולי ביטחון.
STT_CHUNK_BYTES = 20 * 1024 * 1024
# אודיו FLAC 16kHz מונו ~ 100KB לשנייה במקרה הגרוע; נחתוך לפי זמן כגיבוי
STT_CHUNK_SECONDS = _int("STT_CHUNK_SECONDS", 600)
# אורך מינימלי לחלק. חלק קצר מדי פוגע בהקשר שהמודל רואה
STT_CHUNK_MIN_SECONDS = _int("STT_CHUNK_MIN_SECONDS", 150)

# כמה כתוביות חשודות מותר לשמוע שוב בעבודה אחת. כל הקשבה חוזרת היא
# קריאת API נוספת, קצרה וזולה, אבל בסרט ארוך זה מצטבר
REALIGN_MAX = _int("REALIGN_MAX", 60)

# עיצוב כתוביות
# מראה הכתוביות כברירת מחדל: קופסה / לבן / קו
# מעל כמה שניות של FLOOD_WAIT מוותרים על עדכון התקדמות במקום להמתין
EDIT_FLOOD_MAX = float(os.getenv("EDIT_FLOOD_MAX") or 20)
SUB_LOOK = (os.getenv("SUB_LOOK") or "קו").strip()
SRT_MAX_CHARS_PER_LINE = _int("SRT_MAX_CHARS_PER_LINE", 42)
SRT_MAX_LINES = 2
# כמה זמן כתובית נשארת על המסך. המשתמש השווה מול תרגום אולפן
# וראה ששם השורות נשארות ארוך יותר. אלה היו קשיחים בקוד, ולכן
# כל כוונון דרש שינוי קוד ופריסה — עכשיו הם ב-.env
# מאיזה משך כתובית נבדקת לפיצול לפי משפטים. נמדד מול תרגום אולפן:
# שם כמעט אין כתובית מעל 5.5 שניות, ואצלנו היו 14
# כמה מותר להזיז נקודת חיתוך כדי להנחית אותה בשקט שבין מילים
SNAP_REACH = float(os.getenv("SNAP_REACH") or 0.7)
# פער שקט שמצדיק פיצול בפני עצמו, גם בכתובית קצרה. הערך נלמד
# מכללי החלוקה הפומביים של stable-ts, שמפצלת בכל פער כזה
SRT_GAP_SPLIT = float(os.getenv("SRT_GAP_SPLIT") or 0.5)
SRT_SPLIT_FROM = float(os.getenv("SRT_SPLIT_FROM") or 4.5)
SRT_MIN_DURATION = float(os.getenv("SRT_MIN_DURATION") or 1.0)
SRT_MAX_DURATION = float(os.getenv("SRT_MAX_DURATION") or 7.0)
# מהירות קריאה בתווים לשנייה, ורווח מינימלי בין כתוביות. היו מוטבעים
# בקוד כ-17 ו-0.08, ושלב מניעת החפיפה השתמש ב-0.04 — שלושה מספרים
# שונים לאותו רעיון
# נמדד על קובץ כתוביות מקצועי של שירות סטרימינג: 12.3 תווים לשנייה.
# 17 היה מהיר מדי ויצר כתוביות שנעלמות לפני שסיימת לקרוא
# תווים לשנייה — קצב הקריאה שהכתובית נמדדת מולו. שלושה מקורות
# בלתי תלויים: נטפליקס 20 למבוגרים ו-17 לילדים, IWSLT 2024 הגבילו
# ל-21, ומדריכי כתוביות נוקבים ב-17. כאן ישב 13, שהוא מתחת לכולם —
# קצב של ילדים — ולכן כל כתובית נמתחה הרבה מעבר לנדרש, והחציון
# שלנו יצא קצר ב-25% מתרגום אולפן באותו סרט
SRT_READ_SPEED = float(os.getenv("SRT_READ_SPEED") or 17.0)
SRT_GAP = float(os.getenv("SRT_GAP") or 0.08)

# איחוד כתוביות סמוכות. נמדד מול קובץ מקצועי: שם אין כמעט כתוביות
# מתחת לשנייה (10 מתוך 1635), ו-13 אחוזים מהן מכילות שני דוברים עם
# מקף. אצלנו 15 אחוזים ירדו מתחת לשנייה ואף אחת לא איחדה דוברים —
# ולכן חילופי דברים מהירים הבהבו על המסך במקום להיקרא כיחידה אחת
SRT_MERGE_GAP = float(os.getenv("SRT_MERGE_GAP") or 0.35)
# מעל האורך הזה כתובית כבר נקראת בנוחות ואין סיבה לאחד אותה
SRT_MERGE_UNDER = float(os.getenv("SRT_MERGE_UNDER") or 1.0)
# הטקסט המאוחד חייב להיכנס בשתי שורות
SRT_MERGE_MAX_CHARS = _int("SRT_MERGE_MAX_CHARS", 84)
# משך מרבי לכתובית מאוחדת
SRT_MERGE_MAX_SPAN = float(os.getenv("SRT_MERGE_MAX_SPAN") or 5.0)

# גיזום זנב: כתובית מבודדת בסוף הקובץ, שלפניה שתיקה ארוכה מזו, נחשבת
# הזיית תמלול על הקרדיטים ולא תוכן. נמדד על סרט שלם: הפער הגדול ביותר
# בגוף הסרט היה 25 שניות, והזנב ההזוי התחיל אחרי 87 — הפרדה חדה
SRT_TAIL_GAP = float(os.getenv("SRT_TAIL_GAP") or 60.0)

# היצמדות לחיתוכי צילום: כתובית שחוצה חיתוך נקראת פעמיים על ידי
# הצופה. 0 מכבה את הזיהוי (הוא סורק את כל הווידאו ועולה זמן)
# סחיפה מתקדמת נמדדת רק על קובץ ארוך מספיק: בקליפ קצר ההפרש בין
# שני החצאים הוא רעש מדידה ולא סחיפה אמיתית
# הצלת קטעי דיבור שהתמלול פספס: אורך מינימלי שראוי לנסות שוב,
# תקרה למספר הניסיונות, וריפוד להקשר משני צידי החור
# סינון הזיות לפי VAD: איזה חלק מהקטע חייב להיות מכוסה בדיבור כדי
# שלא ייחשב המצאה, ועד כמה הוא יכול להיות ארוך. שמרני בכוונה —
# שורה אמיתית שנמחקה גרועה משורה מומצאת שנשארה
NONSPEECH_COVER = float(os.getenv("NONSPEECH_COVER") or 0.10)
NONSPEECH_MAX_CHARS = _int("NONSPEECH_MAX_CHARS", 80)
RECOVER_GAPS = _int("RECOVER_GAPS", 1)
RECOVER_MIN = float(os.getenv("RECOVER_MIN") or 1.2)
RECOVER_MAX = _int("RECOVER_MAX", 160)
RECOVER_PAD = float(os.getenv("RECOVER_PAD") or 0.8)
RECOVER_WORKERS = _int("RECOVER_WORKERS", 6)
# איזה חלק מקטע דיבור צריך להיות מכוסה בתמלול כדי שלא ייחשב חור.
# אפס פירושו הדרישה הישנה — אפס חפיפה בדיוק
RECOVER_COVER = float(os.getenv("RECOVER_COVER") or 0.6)
DRIFT_MIN_SPAN = float(os.getenv("DRIFT_MIN_SPAN") or 900)
# הפרש מינימלי בין שני החצאים שנחשב סחיפה ולא רעש
DRIFT_MIN_CHANGE = float(os.getenv("DRIFT_MIN_CHANGE") or 0.35)
# קצב סחיפה שמעליו ההנחה שגויה וההתערבות תזיק יותר משתועיל
DRIFT_MAX_RATE = float(os.getenv("DRIFT_MAX_RATE") or 0.01)
# הקדמה אחידה לכל הכתוביות. זיהוי הדיבור מכריז "יש דיבור" רק אחרי
# שהאנרגיה הצטברה, כלומר באיחור קל וקבוע — וכיוון שאנחנו גם מצמידים
# אליו וגם מודדים את ההיסט מולו, ההטיה הזאת בלתי נראית למדידה שלנו
# ומופיעה למשתמש כדיליי. בעריכת כתוביות מקצועית מקדימים מעט ממילא
# תצוגה מקדימה מותאמת. טלגרם חוסמת אותה ב-320 פיקסל וב-200KB בפורמט
# JPEG — מגבלה שלה, שאי אפשר לעקוף. מה שכן בידינו הוא לא לבזבז את
# התקרה הזאת: הקטנה עם לנצוש ואיכות גבוהה נראית הרבה יותר טוב
# מגרב־פריים של הווידאו, גם באותם 320 פיקסל
THUMB_MAX = _int("THUMB_MAX", 320)
THUMB_BYTES = _int("THUMB_BYTES", 190_000)
THUMB_QUALITY = _int("THUMB_QUALITY", 2)
# כמה זמן כתובית נשארת מעבר למה שנדרש כדי לקרוא אותה. מקטע תמלול
# ארוך למשפט קצר הוא מצב נפוץ — מוזיקה או שקט סביב הדיבור — ובלי
# התקרה הזאת "תלכי" נשארה על המסך שבע שניות, 0.7 תווים לשנייה.
# נמדד מול קובץ רשמי של פלטפורמת סטרימינג: שם אין אף כתובית על
# תקרת שבע השניות, ואצלנו היו 21
SRT_LINGER = float(os.getenv("SRT_LINGER") or 1.2)
SRT_LEAD = float(os.getenv("SRT_LEAD") or 0.18)
SRT_SNAP_CUTS = _int("SRT_SNAP_CUTS", 1)
SCENE_THRESHOLD = float(os.getenv("SCENE_THRESHOLD") or 0.35)


# תקרה עליונה למקביליות, לא משנה כמה מפתחות יש
PARALLEL_CEILING = _int("PARALLEL_CEILING", 16)


def parallel(setting: int, keys: list[str], ceiling: int = 0) -> int:
    """כמה בקשות במקביל: לפי ההגדרה, או לפי מספר המפתחות שיש.

    כל מפתח הוא חשבון נפרד עם מכסה משלו, ולכן יותר מפתחות פירושם יותר
    עבודה בו-זמנית ולא רק גיבוי.
    """
    if setting > 0:
        return setting
    return max(1, min(len(keys) or 1, ceiling or PARALLEL_CEILING))


def validate() -> list[str]:
    problems = []
    if not TG_API_ID or not TG_API_HASH:
        problems.append("חסר TG_API_ID / TG_API_HASH")
    if not GROQ_API_KEYS:
        problems.append("חסר GROQ_API_KEYS")
    if not GEMINI_API_KEYS:
        problems.append("חסר GEMINI_API_KEYS")
    return problems


# זיהוי דיבור. silencedetect מודד עוצמה ולכן סופר מוזיקת רקע כדיבור;
# מודל VAD אמיתי מבדיל ביניהם. ריק או קובץ חסר = חוזרים לשיטה הישנה
VAD_MODEL = os.getenv("VAD_MODEL") or "/opt/zovexsub/models/silero_vad.onnx"
# סף זיהוי דיבור. 0.5 פספס דיבור שנאמר מעל מוזיקה — בדיוק המקרה שבו
# כתוביות "צפות" מעל שקט לכאורה. 0.35 תופס אותו, במחיר זיהויי שווא
# שההצמדה המוגבלת שלמעלה ממילא חוסמת
VAD_THRESHOLD = float(os.getenv("VAD_THRESHOLD") or 0.35)
# תקרת ההצמדה לדיבור, בשניות. ראו ההסבר ב-srt.py
SNAP_RAW = float(os.getenv("SNAP_RAW") or 1.5)
SNAP_ACCURATE = float(os.getenv("SNAP_ACCURATE") or 0.4)
# תיקון שעון מוסט: עד כמה לחפש התאמה, מהו היסט שכדאי לתקן, כמה דגימות
# דרושות, ומהו פיזור שמעליו הנתונים רועשים מדי מכדי להסיק מהם
OFFSET_SEARCH = float(os.getenv("OFFSET_SEARCH") or 6.0)
OFFSET_MIN = float(os.getenv("OFFSET_MIN") or 0.35)
OFFSET_MIN_SAMPLES = _int("OFFSET_MIN_SAMPLES", 12)
# כמה קרוב נחשב "מיושר", ואיזה חלק מהכתוביות חייב להתיישר כדי שתיקון
# גלובלי ייחשב אמיתי ולא התאמה מקרית לרעש
OFFSET_TOLERANCE = float(os.getenv("OFFSET_TOLERANCE") or 0.35)
OFFSET_MIN_RATIO = float(os.getenv("OFFSET_MIN_RATIO") or 0.45)
# מאיזה אורך קטע דיבור בלי כתובית נחשב אובדן ולא נשימה בין משפטים
MISSED_MIN = float(os.getenv("MISSED_MIN") or 1.2)
# ריפוד סביב כל קטע דיבור, כדי לא לחתוך הברה ראשונה או אחרונה
VAD_PAD = float(os.getenv("VAD_PAD") or 0.15)
# פער קצר בין שני קטעים הוא נשימה באמצע משפט, לא סוף דיבור
VAD_JOIN = float(os.getenv("VAD_JOIN") or 0.35)
VAD_MIN_SPEECH = float(os.getenv("VAD_MIN_SPEECH") or 0.20)


# יישור כפוי: מצמיד כל מילה למקום האמיתי שלה באודיו. התזמונים של
# Whisper סוטים בסדר גודל של שנייה; היישור מוריד את זה לעשרות
# מילישניות. ריק או מודל חסר = נשארים בתזמונים של Whisper
# טורנט: כמה שניות בלי שום התקדמות לפני שמוותרים, ותקרת העלאה בזמן
# ההורדה (פרוטוקול BitTorrent לא מוריד בכלל בלי להעלות קצת)
TORRENT_STALL = _int("TORRENT_STALL", 900)
TORRENT_UPLOAD_LIMIT = os.getenv("TORRENT_UPLOAD_LIMIT") or "50K"
ALIGN_MODEL = os.getenv("ALIGN_MODEL") or "/opt/zovexsub/models/aligner"
# אורך החלון נמדד: הקשב של המודל גדל ריבועית עם האורך, ולכן חלון קצר
# יעיל יותר. תפוקה לליבה בשני חוטים — 15 שניות: 3.7x · 25: 2.75x · 40: 1.85x
ALIGN_WINDOW = float(os.getenv("ALIGN_WINDOW") or 15)   # שניות לחלון
ALIGN_PAD = float(os.getenv("ALIGN_PAD") or 0.5)        # ריפוד סביב החלון
# חלון ארוך מזה לא מיושר כלל: הזמן גדל ריבועית, וחלון של דקות תוקע הכול
ALIGN_MAX_SPAN = float(os.getenv("ALIGN_MAX_SPAN") or 45)
# זיהוי הזיות מתוך היישור: ממוצע ציוני המילים בסגמנט. מילים שנאמרו
# נמדדו בין 0 ל-1-, טקסט מומצא בין 6- ל-12-. הרף באמצע, עם מרווח
ALIGN_DROP_INVENTED = os.getenv("ALIGN_DROP_INVENTED", "1") != "0"
ALIGN_INVENTED = float(os.getenv("ALIGN_INVENTED") or -5.0)
ALIGN_INVENTED_SHORT = float(os.getenv("ALIGN_INVENTED_SHORT") or -8.0)
# גם כשהתזמונים הגיעו מהמודל עצמו מריצים את המעבר לבדיקת הזיות בלבד.
# זה מוסיף את זמן היישור, ולכן אפשר לכבות
ALIGN_VERIFY = os.getenv("ALIGN_VERIFY", "1") != "0"
# בתמלול ג'ימיני: המעבר גם מתקן זמנים, אבל רק תיקון קטן מזה. ג'ימיני
# הוא מודל שפה, וזמניו נסחפים; היישור מדויק לעשרות אלפיות — אבל
# בקטע של מוזיקה הוא עלול לטעות בגדול, ושם עדיף לא לזוז. 0 = בדיקה בלבד
ALIGN_GEMINI_MAX_SHIFT = float(os.getenv("ALIGN_GEMINI_MAX_SHIFT") or 2.0)
# חוטים לכל חלון יישור. שווה ל-BURN_SEGMENT_THREADS בכוונה: שניהם
# לוקחים מקום אחד מאותה בריכה, ומקום חייב להיות באותו גודל לשניהם
ALIGN_THREADS = _int("ALIGN_THREADS", 2)


# כשכל מודלי ג'מיני במכסה לדקה, ההרצה ממתינה ומנסה שוב במקום להיכשל.
# מכסה לדקה מתאפסת תוך דקה, וליפול בגללה זה לאבד עבודה שלמה
# תקרה לחלון תרגום/בדיקה בודד. ask_json עוטף 2 ניסיונות, כל אחד
# GEMINI_ROUNDS סבבים עם המתנה ביניהם, וכל סבב עובר שרשרת מודלים עם
# 300 שניות לכל אחד — כלומר קריאה בודדת יכולה להימשך עשרות דקות.
# asyncio.gather ממתין לאיטי שבהם, ולכן חלון אחד כזה מחזיק שלב שלם.
# נמדד אצל המשתמש: שלב של 1159 שניות עם 1.2 קריאות באוויר בממוצע
# מתוך שמונה, ו-429 אפס — הגרורים היו הצוואר, לא המכסות
# כמה שורות בודדות מותר לתקן אחרי חלון תרגום. התיקון רץ בטור,
# ולכן חלון שלם שנפל היה הופך לחמישים קריאות רצופות
# כמה תווים מהתמליל נשלחים למיפוי הדמויות. זה השלב שקובע מגדר,
# ודמות שנחתכה ממנו לא תקבל מגדר כלל. ג'מיני מחזיק הקשר של מיליון
# טוקנים, ו-120 אלף תווים היו זהירות מיותרת שעלתה בדיוק במקום
# שהכי כואב — סוף הסרט
# זיכרון התרגום: תרגומים שהמנהל אישר, ומשמשים כדוגמאות בפרומפט.
# הקובץ יושב ליד ה-.env ולא בתיקיית העבודה, שנמחקת בסוף כל עבודה
# בדיקות איכות בקוד (qa_checks): מעל זה כתובית נחשבת מהירה מדי לקריאה
QA_MAX_CPS = _int("QA_MAX_CPS", 20)
# קיצור שורות שמהירות מדי לקריאה (hebrew.condense): מעל CONDENSE_CPS
# תווים לשנייה השורה מנוסחת קצר יותר, עד CONDENSE_TARGET_CPS. כמו עורך
# כתוביות מקצועי — אותה משמעות ואותו מגדר, פחות מילים
CONDENSE = os.getenv("CONDENSE", "1") != "0"
CONDENSE_CPS = float(os.getenv("CONDENSE_CPS") or QA_MAX_CPS)
CONDENSE_TARGET_CPS = float(os.getenv("CONDENSE_TARGET_CPS") or 17)
CONDENSE_MAX_LINES = _int("CONDENSE_MAX_LINES", 150)
# מילון שמות לכל סדרה: פרק 2 כותב את השמות בדיוק כמו פרק 1
SERIES_NAMES_FILE = os.getenv("SERIES_NAMES_FILE") or str(
    Path(__file__).resolve().parent.parent / "series_names.json")
MEMORY_PATH = os.getenv("MEMORY_PATH") or str(
    Path(__file__).resolve().parent.parent / "memory.jsonl")
# כמה דוגמאות נכנסות לכל חלון תרגום. הספרות מזהירה שדוגמה אחת
# גרועה מקלקלת את התוצאה, ולכן מעט וטובות עדיף על הרבה ורחוקות
MEMORY_EXAMPLES = _int("MEMORY_EXAMPLES", 4)
# סף הדמיון שמתחתיו דוגמה אינה נכנסת. התאמה רחוקה גרועה מאין התאמה
MEMORY_FLOOR = float(os.getenv("MEMORY_FLOOR") or 0.12)
# בדיקת איות עברית אחרי התרגום. המילון (Hspell, פורמט hunspell) יורד
# ב-update.sh ויושב ליד ה-.env. בלי המילון השלב מדלג בשקט. 0 מכבה
SPELL_CHECK = _int("SPELL_CHECK", 1)
SPELL_DICT = os.getenv("SPELL_DICT") or str(
    Path(__file__).resolve().parent.parent / "spell" / "he_IL")
# כמה שורות חשודות נשלחות לתיקון לכל היותר. מעבר לזה משהו אחר שבור
SPELL_MAX_LINES = _int("SPELL_MAX_LINES", 120)
# למידה בזמן מת: כשאין עבודה, הבוט מתרגם אחורה את כתוביות האולפן
# שבספרייה ושומר זוגות לזיכרון. ראו idle.py. 0 מכבה
IDLE_LEARN = _int("IDLE_LEARN", 1)
# כמה דקות שקט אחרי העבודה האחרונה לפני שמתחילים
IDLE_QUIET = _int("IDLE_QUIET", 15)
# כמה קטעים (12 שורות כל אחד) ביום לכל היותר — שומר מכסה לסרטים
IDLE_DAILY = _int("IDLE_DAILY", 150)
# כל כמה שניות נבדק אם אפשר ללמוד קטע נוסף
IDLE_EVERY = _int("IDLE_EVERY", 90)
# כמה דקות עוצרים אחרי שגיאה מהמודל
IDLE_BACKOFF = _int("IDLE_BACKOFF", 60)
# כתוביות טקסט שכבר יושבות בתוך קובץ הווידאו (MKV של סרט מגיע כמעט
# תמיד עם אנגלית). הטקסט והתזמון שלהן מדויקים, ושום תמלול אינו
# משתווה לזה — ולכן "תייצר לי כתוביות" מתרגם אותן במקום להקשיב.
# 0 מחזיר לתמלול תמיד
EMBEDDED_SUBS = _int("EMBEDDED_SUBS", 1)
# כתוביות לכבדי שמיעה (SDH) נושאות תיאורי צליל ושמות דוברים. כתוביות
# עבריות של אולפן אינן נושאות אותם. 0 משאיר ומתרגם אותם
SDH_STRIP = _int("SDH_STRIP", 1)
# עברית ישראלית-קולנועית ועברית תקנית: מה שנמדד מכתוביות האולפן
# שבספרייה. הכל מחושב **פעם אחת** בעת קליטת הקבצים ונשמר כקובץ
# מוכן, ולכן בזמן תרגום זה קריאת קובץ ולא חישוב. כיבוי מוציא את
# המדריך מהפרומפטים ואינו מוחק דבר
IDIOM_GUIDE = _int("IDIOM_GUIDE", 1)
# כמה שורות חייבות להיות בכל צד לפני שההשוואה אומרת משהו. מתחת לזה
# התדירויות הן רעש, ורשימה מרעש גרועה מאין רשימה
IDIOM_MIN_LINES = _int("IDIOM_MIN_LINES", 400)
# תקרת הקורפוס שלנו. אנחנו משווים את האולפן לעברית שלנו **עכשיו**,
# ולכן הוא נגזם מהסוף ולא גדל בלי גבול
IDIOM_OURS_MAX = _int("IDIOM_OURS_MAX", 40_000)
# כמה שורות אולפן נכנסות לכל מגדר במעבר מגדר הפנייה
IDIOM_GENDER_EXAMPLES = _int("IDIOM_GENDER_EXAMPLES", 6)
PEOPLE_CHARS = _int("PEOPLE_CHARS", 400_000)
TRANSLATE_RETRY_MAX = _int("TRANSLATE_RETRY_MAX", 8)
# כמה פעמים לנסות חלון תרגום שחזר ריק לגמרי, והמתנה בין הניסיונות.
# חלון שנפל הוא כמעט תמיד מכסה רגעית, והמכסה לדקה מתאפסת תוך דקה —
# ולכן המתנה והמשך עדיפים על פליטת טקסט המקור לקובץ הסופי
TRANSLATE_WINDOW_TRIES = _int("TRANSLATE_WINDOW_TRIES", 4)
TRANSLATE_WINDOW_REST = float(os.getenv("TRANSLATE_WINDOW_REST") or 20)
# סבבי הצלה לחלונות שנכשלו כולם, אחרי שכל שאר הסרט תורגם. ההמתנה
# מוכפלת מסבב לסבב (60, 120, 240 שניות): מכסה לדקה מתאפסת בזמן הזה
TRANSLATE_RESCUE_ROUNDS = _int("TRANSLATE_RESCUE_ROUNDS", 3)
TRANSLATE_RESCUE_REST = float(os.getenv("TRANSLATE_RESCUE_REST") or 60)
# מעל האחוז הזה של שורות לא מתורגמות הקובץ אינו נשלח. חצי סרט בשפת
# המקור אינו תוצאה — נמדד אצל המשתמש: 58% מהקובץ נשאר בטורקית
TRANSLATE_FAIL_SHARE = float(os.getenv("TRANSLATE_FAIL_SHARE") or 5)
# תקרת זמן לחלון תרגום. נמדד בלוג אצל המשתמש: ממוצע קריאה 65 שניות,
# אבל חלק מהחלונות עוברים 240 באופן לגיטימי — וכל חלון שנחתך נזרק
# ומטופל מחדש, כך ש-14 חלונות הפכו ל-67 קריאות. חיתוך עולה הרבה
# יותר מהמתנה, ולכן התקרה נדיבה: היא נועדה לתפוס חלון שבאמת מת,
# לא חלון שעובד לאט
GEMINI_WINDOW_TIMEOUT = float(os.getenv("GEMINI_WINDOW_TIMEOUT") or 540)
# התאמת המגדר מקבלת תקרה נדיבה משלה. היא התיקון הנראה ביותר
# בעברית, וחלון שמדולג בה משאיר "אתה" לדמות אישה — נמדד מול
# תרגום אולפן: צורות זכר קפצו מ-14 ל-51 כשהתקרה כאן הושוותה לשאר
ADDRESSEE_TIMEOUT = float(os.getenv("ADDRESSEE_TIMEOUT") or 600)
# בקשת גיבוי לחלון איטי ("hedged request", Dean & Barroso, The Tail at
# Scale, 2013): אחרי כך וכך שניות בלי תשובה נשלחת אותה בקשה שוב, במפתח
# אחר, והתשובה הראשונה שחוזרת זוכה. נמדד אצל המשתמש: "מתאים מגדר
# פנייה 1681/1801 · אין תזוזה 9:34" — חלון אחרון אחד החזיק את כל
# השלב, כי התקרה כאן נדיבה בכוונה (דילוג על חלון פוגע במגדר). הגיבוי
# מקצר את הזנב בלי לדלג. 0 מכבה
ADDRESSEE_HEDGE_AFTER = float(os.getenv("ADDRESSEE_HEDGE_AFTER") or 150)
# מעבר המגדר מקבל מודל ורמת חשיבה משלו. הוא דורש הסקה — מי מדבר
# אל מי — ונפגע קשות ממודל מהיר עם חשיבה נמוכה, בעוד שאר הצינור
# לא. נמדד על אותו סרט: במעבר ל-3.8-flash עם LOW צורות הזכר עלו
# מ-52 ל-76 בעוד שתי הדמויות נשים. הוא גם 23 קריאות מתוך מאות,
# ולכן מודל יקר כאן כמעט אינו עולה בזמן
ADDRESSEE_MODEL = os.getenv("ADDRESSEE_MODEL") or "gemini-3.8-flash"
ADDRESSEE_THINKING = (os.getenv("ADDRESSEE_THINKING") or "HIGH").strip().upper()
# [WATCH_SCENE] מעבר הפנייה מקבל גם את הסצנה עצמה, תמונה וקול מוקטנים.
# אל מי פונים לרוב לא כתוב בטקסט, אבל רואים אותו. בלי קריאות נוספות: הקטע
# מצורף לאותה בקשה. כשאין וידאו, או כשהוא נדחה — הטקסט לבדו, כמו קודם
ADDRESSEE_VIDEO = os.getenv("ADDRESSEE_VIDEO", "1") != "0"
# כמה שניות לחכות לעותק המוקטן אם התרגום הסתיים לפניו
ADDRESSEE_VIDEO_WAIT = float(os.getenv("ADDRESSEE_VIDEO_WAIT") or 240)
# תקרה לבקשה מוטבעת היא 20MB, ו-base64 מוסיף שליש
ADDRESSEE_VIDEO_MB = float(os.getenv("ADDRESSEE_VIDEO_MB") or 12)
# תקרת חיבורים בלקוח המשותף של ג'מיני. שווה למקביליות המקסימלית
# (PARALLEL_CEILING) ועוד מרווח, כדי שחיבור לא יהיה הצוואר
# רמת החשיבה של המודל בקריאות JSON. ריק = לא שולחים את השדה כלל,
# כלומר ברירת המחדל של המודל. MINIMAL / LOW / MEDIUM / HIGH —
# הערכים אומתו מול ThinkingLevel ב-SDK הרשמי. תיקון מגדר ובקרת
# איכות הן משימות סכמה קצרות שאינן צריכות חשיבה עמוקה
GEMINI_THINKING = (os.getenv("GEMINI_THINKING") or "LOW").strip().upper()
if GEMINI_THINKING in ("", "0", "OFF", "NO", "DEFAULT"):
    GEMINI_THINKING = ""
GEMINI_CONNECTIONS = _int("GEMINI_CONNECTIONS", 24)
GEMINI_ROUNDS = _int("GEMINI_ROUNDS", 4)
# כמה סבבים להמתין למודלים הטובים לפני שיורדים לחלש, בתרגום ובבדיקות
GEMINI_STRONG_ROUNDS = _int("GEMINI_STRONG_ROUNDS", 3)
# רמת החשיבה של התרגום ושל בדיקת המשמעות. החשיבה הכללית נשארת LOW
# למשימות הקטנות; כאן היא מה שמבדיל בין משפט שהובן למשפט שהומצא
TRANSLATE_THINKING = (os.getenv("TRANSLATE_THINKING") or "MEDIUM").strip().upper()
REVIEW_THINKING = (os.getenv("REVIEW_THINKING") or "HIGH").strip().upper()
GEMINI_COOLDOWN = float(os.getenv("GEMINI_COOLDOWN") or 50)


# תמלול דרך gemini-transcribe-1: מודל ASR ייעודי שמחזיר תזמוני מילים
# ומי אמר אותן. התזמונים שלו מדויקים במקור, בלי צורך ביישור בדיעבד
# שם מודל התמלול. היה קבוע בקוד, ונמדד אצל המשתמש שגוגל מחזירה עליו
# 404 — עכשיו אפשר להחליף בלי עדכון קוד
GEMINI_STT_MODEL = os.getenv("GEMINI_STT_MODEL") or "gemini-transcribe-1"
# הדור הקודם: אותה בקשה בדיוק, ולכן הוא הגיבוי כשהחדש אינו בחשבון
GEMINI_STT_FALLBACK = os.getenv("GEMINI_STT_FALLBACK") or "gemini-3.5-transcribe"
# חור ארוך מזה (שניות) בתוך חלק נבדק מול ה-VAD: דווח שהמודל החדש מחזיר
# לפעמים תמלול חלקי בלי שום שגיאה
GEMINI_STT_HOLE = float(os.getenv("GEMINI_STT_HOLE") or 60)
GEMINI_STT_API_VERSION = os.getenv("GEMINI_STT_API_VERSION") or "v1beta"
# בתרגום של קובץ כתוביות שהמשתמש הביא: תמלול מלא של הסרט רק כדי לזהות
# דוברים (בשביל המגדר). מועיל, אבל כבד — ולכן עם תקרת זמן ואפשרות כיבוי
SPEAKER_SCAN = os.getenv("SPEAKER_SCAN", "1") != "0"
SPEAKER_SCAN_MAX = float(os.getenv("SPEAKER_SCAN_MAX") or 480)

# מגדר מהקול לכל שורה (voicegender.py): מודל ECAPA קטן, רישיון MIT,
# רץ ב-onnxruntime בלי PyTorch. נמדד על 200 הקלטות: 98.5-100% עם מוזיקה
# חזקה ברקע, 92-95% כששני קולות מדברים יחד — ולכן סף ביטחון 0.9. update.sh מוריד אותו ובודק חתימה.
# קובץ חסר = המגדר חוזר להקשר בלבד, כמו קודם
VOICE_GENDER = os.getenv("VOICE_GENDER", "1") != "0"
VOICE_GENDER_MODEL = (os.getenv("VOICE_GENDER_MODEL")
                      or "/opt/zovexsub/models/ecapa_gender.onnx")
VOICE_GENDER_THREADS = _int("VOICE_GENDER_THREADS", 4)
# מאיזה ביטחון המודל מכריע. מתחת לזה השורה לא מקבלת תווית
VOICE_GENDER_SURE = float(os.getenv("VOICE_GENDER_SURE") or 0.9)
# שורה קצרה מזה לא נמדדת: חצי שנייה של קול היא ניחוש
VOICE_GENDER_MIN_SECONDS = float(os.getenv("VOICE_GENDER_MIN_SECONDS") or 0.8)
VOICE_GENDER_MAX_SECONDS = float(os.getenv("VOICE_GENDER_MAX_SECONDS") or 6.0)
# מגדר לתווית דובר שלמה: כמה שורות מוכרעות לפחות, וכמה מהן חייבות להסכים
VOICE_GENDER_MIN_LINES = _int("VOICE_GENDER_MIN_LINES", 3)
VOICE_GENDER_AGREE = float(os.getenv("VOICE_GENDER_AGREE") or 0.8)
# רמז נמען מחילופי דברים: שורה סמוכה במרחק עד כך שניות נחשבת תגובה
VOICE_ADDRESSEE = os.getenv("VOICE_ADDRESSEE", "1") != "0"
VOICE_GENDER_TURN_GAP = float(os.getenv("VOICE_GENDER_TURN_GAP") or 2.5)
# גיבוי לחלק תמלול תקוע: אחרי פי כמה מהחציון של החלקים שהסתיימו (ולא
# פחות מהמינימום) נשלחת אותה בקשה שוב במפתח אחר
GEMINI_STT_HEDGE_FACTOR = float(os.getenv("GEMINI_STT_HEDGE_FACTOR") or 2.0)
GEMINI_STT_HEDGE_MIN = float(os.getenv("GEMINI_STT_HEDGE_MIN") or 180)
GEMINI_STT = (os.getenv("GEMINI_STT") or "0").strip().lower() not in ("0", "off", "no", "")
GEMINI_STT_SPEAKERS = (os.getenv("GEMINI_STT_SPEAKERS") or "1").strip() not in ("0", "off", "no")
# עם תזמוני מילים המודל מקבל עד שלושים דקות לבקשה, אז עשרים בטוח
# מכסת בקשות לדקה לכל מפתח ג'מיני. גוגל לא מפרסמת טבלה מחייבת והמספר
# משתנה לפי שכבה, ולכן הוא נמדד ולא מנוחש. בלי מגביל יזום אנחנו יורים
# בקשות עד שמתקבל 429 — ואז כבר שרפנו קריאה וקיבלנו קירור. 0 = ללא
GEMINI_RPM_PER_KEY = _int("GEMINI_RPM_PER_KEY", 10)
# תקרת בקשות לדקה לכל מפתחות ג'ימיני ביחד. התיעוד של גוגל: המכסה היא
# לפי פרויקט ולא לפי מפתח, ולכן חמישה מפתחות מאותו פרויקט הם מכסה
# אחת. הערך הוא תקרה בלבד — הקצב בפועל מתכווץ לבד כשחוזרים 429
# ומתאושש כשהם נפסקים. 0 מכבה את התקציב המשותף
# 0 כברירת מחדל, וזה מכוון: מפתחות מחשבונות שונים הם מכסות נפרדות
# באמת, ותקרה משותפת רק תחנוק אותם ללא סיבה. מפעילים אותה רק כשכל
# המפתחות יושבים באותו פרויקט, ואז המכסה אכן אחת
GEMINI_RPM_TOTAL = _int("GEMINI_RPM_TOTAL", 0)
# כמה קריאות חקר מחוברות-חיפוש מותר להחזיק באוויר בבת אחת. לחיפוש
# מכסה נפרדת וקטנה מאוד, ויש עליו מפסק זרם — אבל ירי מקבילי מרוקן
# אותה לפני שהמפסק מספיק להיסגר, כי כולן כבר באוויר כשהראשונה נכשלת
SEARCH_PARALLEL = _int("SEARCH_PARALLEL", 2)
# תקרת זמן לחלק תמלול בודד. בלעדיה חלק אחד שנתקע מחזיק את כל העבודה
# לנצח, כי asyncio.gather ממתין לאיטי שבהם
GEMINI_STT_TIMEOUT = float(os.getenv("GEMINI_STT_TIMEOUT") or 900)
# כמה מהחלקים מספיק שיצליחו כדי להשתמש בתוצאה. מתחת לזה עדיף Groq
# על תמלול מחורר, כי חור פירושו דקות שלמות בלי כתוביות
GEMINI_STT_MIN_GOOD = float(os.getenv("GEMINI_STT_MIN_GOOD") or 0.8)
# עשר דקות ולא עשרים: דיווחים חוזרים על סחיפת תזמונים בג'מיני שגדלה
# עם אורך הקטע (בערבית במיוחד), וגם — סרט של 95 דקות בחלקים של 20
# הפעיל רק 5 מפתחות מתוך 10. בחלקים של 10 כל המפתחות עובדים במקביל
GEMINI_STT_CHUNK = float(os.getenv("GEMINI_STT_CHUNK") or 600)
GEMINI_STT_OVERLAP = float(os.getenv("GEMINI_STT_OVERLAP") or 10)
# איך לקבץ מילים לשורות כתוביות
GEMINI_STT_PAUSE = float(os.getenv("GEMINI_STT_PAUSE") or 0.72)
GEMINI_STT_WORDS = _int("GEMINI_STT_WORDS", 18)
GEMINI_STT_CHARS = _int("GEMINI_STT_CHARS", 110)

# ‫מודל תרגום מקומי על השרת (DictaLM 3.0 דרך llama.cpp). גיבוי בלבד:
# כשחלונות נכשלים בג'ימיני גם אחרי סבבי ההצלה — מכסה שנגמרה או מפתח
# שנחסם — השורות שנשארו מתורגמות כאן במקום להישאר בשפת המקור.
# נמדד: איטי (CPU) ומעט חלש יותר מג'ימיני במגדר, אבל חינמי ובלי מכסה.
# ריק = כבוי. מותקן עם local_llm_setup.sh
LOCAL_LLM_URL = (os.getenv("LOCAL_LLM_URL") or "").rstrip("/")
# שורות בכל בקשה. מודל קטן מאבד את המספור בחלונות גדולים
LOCAL_LLM_CHUNK = _int("LOCAL_LLM_CHUNK", 25)
# תקרה לבקשה אחת. ‏25 שורות ב-6 טוקנים לשנייה הן כדקה וחצי
LOCAL_LLM_TIMEOUT = float(os.getenv("LOCAL_LLM_TIMEOUT") or 900)
# ‫שירות systemd של המודל. הוא תופס כ-8GB זיכרון, ולכן לא רץ כל הזמן:
# הבוט מפעיל אותו רק כשצריך גיבוי, ומכבה בסוף. ריק = השרת מנוהל ידנית
LOCAL_LLM_SERVICE = os.getenv("LOCAL_LLM_SERVICE") or ""

# ‫גיבוי בענן לפני המודל המקומי. כשג'ימיני לא תרגם חלונות, הם עוברים
# לפי הסדר: OpenRouter (מודלים חינמיים, 50 בקשות ביום לחשבון) ← Groq
# ← המודל בשרת. נמדד על Omega: ‏Nemotron 3 Ultra קרוב לג'ימיני ובכמה
# שורות טוב ממנו; ‏Qwen ב-Groq מהיר מאוד אך טועה יותר במשמעות.
# מפתח אחד לכל ספק — מפתחות מכמה חשבונות מפרים את תנאי השימוש
OPENROUTER_API_KEYS = _keys("OPENROUTER_API_KEYS")
OPENROUTER_MODELS = [m.strip() for m in (os.getenv("OPENROUTER_MODELS")
                     or "nvidia/nemotron-3-ultra-550b-a55b:free,"
                        "z-ai/glm-5.3:free").split(",") if m.strip()]
# ריק = Groq לא משמש לתרגום (רק לתמלול, כמו קודם)
GROQ_TRANSLATE_MODEL = os.getenv("GROQ_TRANSLATE_MODEL",
                                 "openai/gpt-oss-120b,qwen/qwen3.8-27b")
# שורות בבקשה. במכסה של 50 בקשות ביום, בקשה גדולה = יותר סרטים
CLOUD_CHUNK = _int("CLOUD_CHUNK", 60)
CLOUD_TIMEOUT = float(os.getenv("CLOUD_TIMEOUT") or 240)
