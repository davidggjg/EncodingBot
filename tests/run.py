"""בדיקות ליבה — רצות בלי שום תלות חיצונית.

    /opt/zovexsub/venv/bin/python bot/tests/run.py

חובה להריץ עם הפייתון של הסביבה הווירטואלית — פייתון של המערכת לא רואה
את הספריות של הבוט.

נכתבו אחרי שרגרסיה אמיתית הגיעה למשתמש: החלפת פרמטר בחתימה של burn
עודכנה במימוש ולא בעוטפת שמעליו, וכל צריבה נפלה. בדיקה אחת הייתה תופסת
את זה בשנייה, ולכן הראשונה כאן היא בדיוק זו.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from zovexsub import config, fetch, hebrew, media, pipeline, srt   # noqa: E402
    from zovexsub.keypool import AllKeysBusy, KeyPool                  # noqa: E402
except ModuleNotFoundError as missing:                                 # noqa: E402
    # הבוט רץ מתוך סביבה וירטואלית, ופייתון של המערכת לא רואה את
    # הספריות שלו. בלי ההודעה הזאת השגיאה נראית כמו תקלה בקוד
    print(f"חסרה הספרייה '{missing.name}'.\n"
          f"הבדיקות חייבות לרוץ עם הפייתון של הבוט:\n"
          f"    /opt/zovexsub/venv/bin/python {Path(__file__).name}\n"
          f"(או הנתיב המלא: /opt/zovexsub/venv/bin/python "
          f"/opt/zovexsub/repo/bot/tests/run.py)")
    raise SystemExit(2)

# הבדיקות לעולם לא נוגעות במודל המקומי האמיתי. בשרת .env מגדיר אותו,
# ואז בדיקת סבבי ההצלה הפעילה את השירות ותרגמה בו באמת
_UNSENT = tempfile.mkdtemp(prefix="zovex-unsent-")


def _isolate() -> None:
    """מנתק את הבדיקות מה-.env של השרת. נקרא לפני כל בדיקה, ולא פעם אחת:
    בדיקה שטוענת את config מחדש החזירה את הכול, ובדיקות תקינות שאחריה
    נכשלו רק בשרת. מי שבודק הגדרה קובע אותה בעצמו"""
    config.LOCAL_LLM_URL = ""
    config.LOCAL_LLM_SERVICE = ""
    config.UNSENT_DIR = _UNSENT
    config.OPENROUTER_API_KEYS = []
    config.GROQ_TRANSLATE_MODEL = ""
    config.FETCH_PROXY, config.FETCH_PROXY_GEO = "", ""
    config.FETCH_PROXY_HOSTS = []
    config.FETCH_PROXY_EXTRA = []
    config.FETCH_PROXY_HOME = ""
    # שמות מודלים שב-.env של השרת: הבדיקות על ההתנהגות, לא על הבחירה שלו
    config.GEMINI_STRONG_MODELS = ["gemini-helium", "gemini-4-hydrogen",
                                   "gemini-3.8-flash", "gemini-3.6-flash",
                                   "gemini-3-flash-preview"]
    config.GEMINI_MODEL = "gemini-pro-latest"
    config.GEMINI_FALLBACK_MODEL = "gemini-flash-latest"
    config.GEMINI_LAST_RESORT_MODEL = "gemini-flash-lite-latest"
    config.REVIEW_MODEL = "gemini-4-hydrogen"
    config.ADDRESSEE_MODEL = "gemini-3.8-flash"
    config.LIGHT_MODEL = "gemini-3.6-flash"
    config.GROQ_FIX_MODELS = ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
    config.GROQ_PROOF_BATCH = 100


_isolate()

CHECKS: list = []


def check(name: str):
    def wrap(fn):
        CHECKS.append((name, fn))
        return fn
    return wrap


# ---------------------------------------------------------------- חתימות
@check("חתימות שרשרת הצריבה תואמות")
def _signatures():
    for fn in (pipeline.burn, media.burn):
        params = inspect.signature(fn).parameters
        assert "style" in params, f"{fn.__qualname__} בלי style"
        assert "size" not in params, f"{fn.__qualname__} עדיין עם size"
    # והעוטפת באמת מעבירה הלאה, לא רק מקבלת
    body = inspect.getsource(pipeline.burn)
    assert "style=style" in body, "pipeline.burn מקבל style ולא מעביר אותו"


# ---------------------------------------------------------------- תזמונים
@check("אין פונקציה שקוראת לעצמה בלי תנאי עצירה")
def _no_runaway_recursion():
    """תפס רקורסיה אינסופית אמיתית ב-pipeline.make.

    החלפה גורפת של קריאה אחת בשמה של הפונקציה העוטפת פגעה גם בגוף
    שלה, והפכה את הנפילה-לאחור לקריאה עצמית. זה לא התפוצץ עד שהגיע
    מסלול שלא העביר את הפרמטר שעוקף אותה
    """
    import ast
    root = Path(__file__).resolve().parents[1] / "zovexsub"
    bad = []
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for inner in ast.walk(node):
                target = getattr(inner, "func", None)
                # רק קריאה בשם חשוף. x.name() הוא מודול אחר ולא רקורסיה
                if getattr(target, "id", None) != node.name:
                    continue
                # רקורסיה מכוונת מותרת כשיש בפונקציה חסם עומק מפורש
                body = ast.unparse(node)
                if "depth" in body or "limit" in body:
                    continue
                bad.append(f"{path.name}:{inner.lineno} {node.name}")
    assert not bad, "רקורסיה בלי חסם: " + ", ".join(bad)


@check("תזמונים: אין חפיפות ואין אורך שלילי")
def _timing_overlaps():
    cues = srt._fix_timing([srt.Cue(i, i * 0.25, i * 0.25 + 1.5, f"שורה {i}")
                            for i in range(12)])
    for a, b in zip(cues, cues[1:]):
        assert a.end <= b.start, f"חפיפה בין {a.index} ל-{b.index}"
    for c in cues:
        assert c.end > c.start, f"אורך לא חיובי בכתובית {c.index}"


@check("תזמונים: המינימום והמקסימום נאכפים")
def _timing_bounds():
    long_text = "מילה " * 40
    out = srt._fix_timing([srt.Cue(1, 0.0, 0.2, long_text)])[0]
    assert out.end - out.start <= config.SRT_MAX_DURATION + 1e-6
    out = srt._fix_timing([srt.Cue(1, 0.0, 0.1, "קצר")])[0]
    assert out.end - out.start >= config.SRT_MIN_DURATION - 1e-6


@check("הצמדה לדיבור חסומה לפי דיוק המקור")
def _snap_bounded():
    speech = [(14.0, 18.0)]                      # זיהוי רחוק, כנראה שגוי
    for accurate in (False, True):
        out = srt._snap_to_speech([srt.Cue(1, 2.0, 16.0, "טקסט")],
                                  speech, accurate)[0]
        assert out.start == 2.0, "כתובית נזרקה למקום אחר בגלל זיהוי שווא"


# ---------------------------------------------------------------- שבירה
@check("היסט גלובלי: מזוהה נכון, ונחסם כשאין בו טעם")
def _offset():
    speech = [(i * 5.0, i * 5.0 + 2.5) for i in range(40)]

    def cues(shift, jitter=0.0):
        import random
        random.seed(7)
        return [srt.Cue(i, a + shift + random.uniform(-jitter, jitter),
                        a + shift + 2.3, f"שורה {i}")
                for i, (a, _) in enumerate(speech)]

    # דיליי שיטתי — הסימן והגודל חייבים להיות מדויקים. גרסה קודמת
    # זיהתה +3 כ--2, כלומר תיקון שמחמיר פי שניים
    got = srt.global_offset(cues(3.0), speech)
    assert abs(got - 3.0) < 0.1, f"דיליי 3ש זוהה כ-{got}"
    got = srt.global_offset(cues(-1.2), speech)
    assert abs(got + 1.2) < 0.1, f"הקדמה 1.2ש זוהתה כ-{got}"
    # תזמונים תקינים, רועשים, או מעט מדי — אסור לגעת
    assert abs(srt.global_offset(cues(0.0), speech)) < config.OFFSET_MIN
    assert srt.global_offset(cues(0.0, jitter=3.0), speech) == 0.0
    assert srt.global_offset(cues(3.0)[:5], speech) == 0.0


@check("שבירת שורות: אף שורה לא חורגת, ואין אובדן טקסט")
def _wrap():
    limit = config.SRT_MAX_CHARS_PER_LINE
    for text in ("מילה " * 30, "א" * 100, "שלום עולם",
                 "מילהארוכהמאודבלירווחים" * 4,
                 "זו שורה בינונית שאמורה להישבר יפה לשתי שורות מאוזנות"):
        lines = srt.wrap(text).split("\n")
        assert all(len(l) <= limit for l in lines), f"שורה ארוכה מדי: {text[:20]}"
        assert "".join(text.split()) == "".join("".join(lines).split()), "טקסט אבד"


# ---------------------------------------------------------------- מפתחות
@check("מאגר מפתחות: סבב שווה, דלי אסימונים וקירור")
def _keypool():
    keys = [f"AQ.key{i}abcdefgh{i}" for i in range(3)]

    pool = KeyPool("t", keys)
    got = [asyncio.run(pool.acquire()) for _ in range(9)]
    assert {k: got.count(k) for k in keys} == {k: 3 for k in keys}, "סבב לא שווה"

    pool = KeyPool("t", keys, rpm=2)
    for _ in range(6):
        asyncio.run(pool.acquire())
    try:
        asyncio.run(pool.acquire())
        raise AssertionError("הדלי נתן בקשה מעבר למכסה")
    except AllKeysBusy:
        pass

    pool = KeyPool("t", keys)
    pool.penalize(keys[0], 30)
    assert keys[0] not in {asyncio.run(pool.acquire()) for _ in range(6)}


# ---------------------------------------------------------------- פרופילים
@check("פרופילים: הסולם האוטומטי הוא HEVC בלבד")
def _ladder():
    for megabytes in (100, 800, 2000, 4000):
        chosen = config.profile_for(megabytes * 1024 ** 2, 6360)
        assert chosen["codec"] == "libx265", f"{megabytes}MB נתן {chosen['codec']}"


@check("פרופילים: הערכת הגודל מתחשבת ברזולוציה")
def _mbps_scales():
    ceiling = config.UPLOAD_CEILING_MB
    try:
        # התקרה גדלה יחד עם קצב הסיביות של הפרופילים אחרי הורדת
        # ה-CRF. ערך נמוך מדי מפיל את כל הסולם לדרגה האחרונה,
        # ואז הבדיקה לא בודקת כלום
        config.UPLOAD_CEILING_MB = 1000
        low = config.profile_name(config.profile_for(2000 * 1024 ** 2, 6360, 720))
        high = config.profile_name(config.profile_for(2000 * 1024 ** 2, 6360, 1080))
        assert low != high, "הרזולוציה לא השפיעה על בחירת הפרופיל"
    finally:
        config.UPLOAD_CEILING_MB = ceiling


@check("ליבות: הקצאת־יתר ותקרת זיכרון")
def _slots():
    slots = config.burn_slots(18)
    assert slots == 18 * config.BURN_OVERSUBSCRIBE // config.BURN_SEGMENT_THREADS
    assert media._memory_cap(slots) <= slots
    assert media._memory_cap(slots) >= 1


@check("בריכת הליבות משנה גודל תוך כדי ריצה")
def _resize():
    async def body():
        pool = media.CorePool(8)
        async with pool.job() as token:
            held = []
            for _ in range(5):
                cm = pool.slot(token)
                await cm.__aenter__()
                held.append(cm)
            await pool.resize(3)
            assert pool.free < 0, "צמצום לא הקטין את המקום הפנוי"
            try:
                await asyncio.wait_for(pool.slot(token).__aenter__(), timeout=0.6)
                raise AssertionError("נתן מקום למרות הצמצום")
            except asyncio.TimeoutError:
                pass
            for cm in held:
                await cm.__aexit__(None, None, None)
    asyncio.run(body())


@check("נתיב מהיר: H.264 נכנס לצד צריבה ארוכה על מכסה קטנה")
def _fast_lane():
    from zovexsub import botjob

    class Pick:
        speed = "מהיר"
    assert botjob._fast_lane(Pick())
    Pick.speed = "איכותי"
    assert not botjob._fast_lane(Pick())
    assert botjob._lane_gate(Pick()) is botjob._burn_gate()

    async def body():
        pool = media.CorePool(18)
        keep = []   # מחזיקים את מנהלי ההקשר, אחרת איסוף זבל משחרר אותם

        def take(token):
            cm = pool.slot(token)
            keep.append(cm)
            return asyncio.ensure_future(cm.__aenter__())

        async with pool.job() as big:
            mine = []
            for _ in range(18):
                cm = pool.slot(big)
                await cm.__aenter__()
                mine.append(cm)
            big_wait = take(big)   # הסרט הגדול ממתין לעוד קטעים
            mark = media.LIGHT_CAP.set(4)
            try:
                async with pool.job() as light:
                    assert pool.limit_for(light) == 4
                    assert pool.limit_for(big) == 14
                    for _ in range(4):
                        want = take(light)
                        await asyncio.sleep(0.02)
                        await mine.pop().__aexit__(None, None, None)
                        await asyncio.wait_for(want, 1)
                    assert pool.held[light] == 4, pool.held
                    assert not big_wait.done(), "הגדול עקף את הנתיב המהיר"
                    # מעבר למכסה הקלה, ליבה שמתפנה חוזרת לגדול
                    extra = take(light)
                    await asyncio.sleep(0.02)
                    for _ in range(4):
                        await mine.pop().__aexit__(None, None, None)
                    await asyncio.sleep(0.05)
                    assert big_wait.done(), "הגדול לא קיבל את הליבות בחזרה"
                    extra.cancel()
                    await asyncio.sleep(0)
            finally:
                media.LIGHT_CAP.reset(mark)
            # הקלה יצאה: הגדול לבדו שוב מקבל הכול
            assert pool.limit_for(big) == 18
            assert not pool.caps
    asyncio.run(body())


@check("הורדה בלבד: קישור ופוסטר — שום דבר אחר")
def _download_only():
    from zovexsub import allowlist, botmenu, localbot
    real_path, real_owner = allowlist.PATH, config.BOT_OWNER
    allowlist.PATH = Path(tempfile.mkdtemp()) / "allow.json"
    config.BOT_OWNER = "111"
    said, linked, started = [], [], []

    async def say(chat, text, **kw):
        said.append(text)
        return {"message_id": 9}

    async def edit(*a, **kw):
        return {}

    async def greet_link(chat, url):
        linked.append(url)

    async def on_choice(choice):
        started.append(choice.source)
    saved = (localbot.say, localbot.edit, localbot.tap, botmenu.greet_link,
             botmenu.on_choice, botmenu.on_wanting_cover)

    async def tap(*a, **kw):
        return {}
    localbot.say, localbot.edit, localbot.tap = say, edit, tap
    botmenu.on_choice = on_choice
    botmenu.on_wanting_cover = lambda chat: False
    try:
        allowlist.add(222, role=allowlist.DOWNLOAD)
        allowlist.add(333)
        assert allowlist.download_only(222) and allowlist.permitted(222)
        assert not allowlist.full(222), "מוגבל קיבל גישה מלאה במסלול החשבון"
        assert allowlist.full(333) and not allowlist.download_only(333)
        assert not allowlist.download_only(111), "המנהל הוגבל"

        def msg(who, **kw):
            return {"chat": {"id": who}, "from": {"id": who}, **kw}

        botmenu.greet_link = greet_link
        asyncio.run(botmenu._incoming(msg(222, text="https://drive.google.com/x")))
        assert linked == ["https://drive.google.com/x"], linked
        # קובץ וידאו / כתוביות / פקודה — רק הסבר, שום עבודה
        asyncio.run(botmenu._incoming(msg(222, document={
            "file_id": "f", "file_name": "a.srt", "file_size": 5})))
        asyncio.run(botmenu._incoming(msg(222, text="/addkey x")))
        assert len(linked) == 1 and sum("הורדה מקישורים בלבד" in t
                                        for t in said) == 2, said
        # כפתורים: רק עצור עובר
        botmenu._open[50] = botmenu.Choice(chat_id=222, message_id=50)
        asyncio.run(botmenu._press({"id": "q", "data": "src:make",
                                    "from": {"id": 222},
                                    "message": {"message_id": 50,
                                                "chat": {"id": 222}}}))
        assert not started, "משתמש מוגבל הפעיל יצירת כתוביות"
        # קישור אצל מוגבל מתחיל הורדה בלבד, בלי תפריט
        botmenu.greet_link = saved[3]
        real_expand = botmenu.fetch.expand

        async def settle():
            await botmenu.greet_link(222, "https://drive.google.com/z")
            await asyncio.sleep(0.05)
        botmenu.fetch.expand = lambda u: u
        try:
            asyncio.run(settle())
        finally:
            botmenu.fetch.expand = real_expand
        assert started and set(started) == {"raw"}, started
        # /approve פותח הכול
        allowlist.add(222)
        assert not allowlist.download_only(222)
    finally:
        (localbot.say, localbot.edit, localbot.tap, botmenu.greet_link,
         botmenu.on_choice, botmenu.on_wanting_cover) = saved
        allowlist.PATH, config.BOT_OWNER = real_path, real_owner
        botmenu._open.pop(50, None)


@check("קרדיט אישי ב-/credit: לכל אחד שלו, רק מי שהותר, והצריבה משתמשת בו")
def _credit_choice():
    # [CREDITS]
    from zovexsub import allowlist, botmenu, credits, localbot, media
    tmp = Path(tempfile.mkdtemp())
    real = (allowlist.PATH, credits.PATH, config.BOT_OWNER, config.USER_CREDITS,
            config.CREDIT_TEXT)
    allowlist.PATH, credits.PATH = tmp / "allow.json", tmp / "credits.json"
    config.BOT_OWNER, config.CREDIT_TEXT = "111", "ברירת|מחדל"
    config.USER_CREDITS = {555: "אישי|של 555"}
    said, edits = [], []

    async def say(chat, text, **kw):
        said.append((chat, text, kw.get("buttons", "")))
        return {"message_id": 9}

    async def edit(chat, mid, text, **kw):
        edits.append((chat, text, kw.get("buttons", "")))
        return {}

    async def quiet(*a, **kw):
        return {}
    saved = (localbot.say, localbot.edit, localbot.tap, localbot.call)
    localbot.say, localbot.edit, localbot.tap, localbot.call = say, edit, quiet, quiet

    def msg(who, text):
        return {"chat": {"id": who}, "from": {"id": who}, "text": text}

    def press(who, data):
        asyncio.run(botmenu._press({"id": "q", "data": data, "from": {"id": who},
                                    "message": {"message_id": 9, "chat": {"id": who}}}))
    try:
        assert credits.text_for_burn(111) == "ברירת|מחדל"
        assert credits.text_for_download(555) == "אישי|של 555"
        # המנהל מוסיף קרדיט ובוחר אותו — רק לעצמו
        asyncio.run(botmenu._incoming(msg(111, "/addcredit מר בדיקה|ID: 8658294616")))
        key = next(k for k, v in credits.presets().items() if "מר בדיקה" in v)
        asyncio.run(botmenu._incoming(msg(111, "/credit")))
        assert f"crd:111:{key}" in said[-1][2], said[-1]
        press(111, f"crd:111:{key}")
        assert credits.text_for_burn(111) == "מר בדיקה|ID: 8658294616"
        assert credits.text_for_burn(222) == "ברירת|מחדל", "הבחירה שינתה לאחרים"
        with credits.using(111):
            assert credits.current() == "מר בדיקה|ID: 8658294616"
            ass = media.credit_file(tmp)
            assert ass and "מר בדיקה" in ass.read_text(encoding="utf-8")
        assert credits.current() == "ברירת|מחדל"
        # [CREDIT_PIN] קרדיט שננעל לעבודה לא משתנה כשמחליפים באמצע
        async def pinned_job():
            credits.use(111)
            credits.pin(credits.text_for_burn(111))
            credits.set_choice(111, credits.NONE)
            text = credits.current()
            credits.set_choice(111, key)
            return text
        assert asyncio.run(pinned_job()) == "מר בדיקה|ID: 8658294616"
        # משתמש רגיל: אין /credit, ולחיצה מזויפת לא משנה
        allowlist.add(222)
        n = len(said)
        asyncio.run(botmenu._people_command(msg(222, "/credit")))
        assert len(said) == n, "/credit עבד למי שלא הותר"
        press(222, f"crd:222:{key}")
        assert credits.choice_of(222) == ""
        press(222, f"crd:111:{credits.NONE}")
        assert credits.choice_of(111) == key, "משתמש שינה את הקרדיט של המנהל"
        # המנהל מתיר — עכשיו הוא בוחר לעצמו בלבד
        asyncio.run(botmenu._incoming(msg(111, "/allowcredit 222")))
        press(222, f"crd:222:{credits.NONE}")
        assert credits.text_for_burn(222) == "" and credits.text_for_download(222) == ""
        assert credits.choice_of(111) == key
        press(222, "crd:222:reset")
        assert credits.text_for_burn(222) == "ברירת|מחדל"
        # המנהל קובע למשתמש אחר
        press(111, f"crd:555:{key}")
        assert credits.text_for_download(555) == "מר בדיקה|ID: 8658294616"
        asyncio.run(botmenu._incoming(msg(111, "/denycredit 222")))
        assert not credits.may_choose(222)
        # מחיקה מחזירה את מי שבחר לברירת המחדל
        assert credits.remove(key) and credits.choice_of(111) == ""
    finally:
        (allowlist.PATH, credits.PATH, config.BOT_OWNER, config.USER_CREDITS,
         config.CREDIT_TEXT) = real
        localbot.say, localbot.edit, localbot.tap, localbot.call = saved
        shutil.rmtree(tmp, ignore_errors=True)


@check("תפקידים: צריבה בלבד, הורדה וצריבה, ומנהל משתמשים מוגבל")
def _roles():
    # [ROLES][MANAGERS]
    from zovexsub import allowlist, botmenu, localbot
    tmp = Path(tempfile.mkdtemp())
    real = (allowlist.PATH, config.BOT_OWNER)
    allowlist.PATH, config.BOT_OWNER = tmp / "allow.json", "111"
    said = []

    async def say(chat, text, **kw):
        said.append((chat, text))
        return {"message_id": 9}

    async def quiet(*a, **kw):
        return {}
    saved = (localbot.say, localbot.edit, localbot.tap, localbot.call)
    localbot.say, localbot.edit, localbot.tap, localbot.call = say, quiet, quiet, quiet

    def msg(who, text):
        return {"chat": {"id": who}, "from": {"id": who}, "text": text}

    def sources(who, link=False, subs=None):
        _, keys = botmenu.source_screen(who, link=link, subs=subs)
        return {d[4:] for row in keys for _, d in row if d.startswith("src:")}
    heb = [{"code": "he", "name": "עברית", "auto": False}]
    try:
        asyncio.run(botmenu._incoming(msg(111, "/role 301 צריבה")))
        asyncio.run(botmenu._incoming(msg(111, "/role 302 הורדה+צריבה")))
        asyncio.run(botmenu._incoming(msg(111, "/approve 303")))
        assert allowlist.role(301) == allowlist.BURN and allowlist.is_allowed(301)
        assert allowlist.role(302) == allowlist.DLBURN
        assert sources(301) == {"own", "qcover"}, sources(301)
        assert sources(302) == {"own", "qcover"}
        assert sources(302, link=True, subs=heb) == {"raw", "own", "linked_raw"}
        assert {"make", "translate", "own"} <= sources(303)
        assert not allowlist.may_link(301) and allowlist.may_link(302)
        # צריבה בלבד: קישור נחסם בהודעה
        asyncio.run(botmenu.greet_link(301, "https://example.com/a.mp4"))
        assert "צריבה בלבד" in said[-1][1]
        # לחיצה מזויפת על ייצור כתוביות נחסמת
        botmenu._open[90] = botmenu.Choice(chat_id=301, message_id=90)
        asyncio.run(botmenu._press({"id": "q", "data": "src:make", "from": {"id": 301},
                                    "message": {"message_id": 90, "chat": {"id": 301}}}))
        assert botmenu._open[90].source != "make" and 90 in botmenu._open
        botmenu._open.pop(90, None)
        # מנהל משתמשים: מאשר וקובע תפקיד, אבל לא נוגע במנהל או במנהלים
        asyncio.run(botmenu._incoming(msg(111, "/manager 400")))
        assert allowlist.is_manager(400) and allowlist.is_allowed(400)
        asyncio.run(botmenu._incoming(msg(400, "/role 304 הורדה")))
        assert allowlist.download_only(304)
        asyncio.run(botmenu._incoming(msg(111, "/manager 401")))
        asyncio.run(botmenu._incoming(msg(400, "/remove 401")))
        assert allowlist.is_manager(401), "מנהל משתמשים הסיר מנהל אחר"
        asyncio.run(botmenu._incoming(msg(400, "/role 111 הורדה")))
        assert allowlist.role(111) == ""
        assert not asyncio.run(botmenu._people_command(msg(400, "/manager 304")))
        assert not allowlist.is_manager(304), "מנהל משתמשים מינה מנהל"
        assert not asyncio.run(botmenu._people_command(msg(303, "/approve 305")))
        assert not allowlist.is_allowed(305), "משתמש רגיל אישר משתמש"
        asyncio.run(botmenu._incoming(msg(111, "/unmanager 400")))
        assert not allowlist.is_manager(400) and allowlist.is_allowed(400)
    finally:
        allowlist.PATH, config.BOT_OWNER = real
        localbot.say, localbot.edit, localbot.tap, localbot.call = saved
        shutil.rmtree(tmp, ignore_errors=True)


@check("אחרי מסירה עם תמונה: נשלח שוב לפי file_id עם cover חד, והראשון נמחק")
def _sharp_cover():
    # [SHARP_COVER]
    from zovexsub import botjob, localbot
    calls = []

    async def call(method, read=600.0, **fields):
        calls.append((method, fields))
        return {}
    saved = (localbot.call, localbot._to_container)
    localbot.call = call
    localbot._to_container = lambda p: "file://" + str(p)
    tmp = Path(tempfile.mkdtemp())
    pic = tmp / "full.jpg"
    pic.write_bytes(b"x")
    try:
        botjob._delivered[7] = {"message_id": 55, "caption": "🔥 כיתוב",
                                "video": {"file_id": "VID"}}
        asyncio.run(botjob._sharpen_cover(7, pic))
        assert calls[0][0] == "sendVideo" and calls[0][1]["video"] == "VID"
        assert calls[0][1]["cover"].endswith("full.jpg")
        assert calls[0][1]["caption"] == "🔥 כיתוב"
        assert calls[1] == ("deleteMessage", {"chat_id": "7", "message_id": "55"})
        # בלי תמונה מהמשתמש — לא נוגעים
        calls.clear()
        botjob._delivered[7] = {"message_id": 56, "video": {"file_id": "V2"}}
        asyncio.run(botjob._sharpen_cover(7, None))
        assert not calls and 7 not in botjob._delivered
        # השליחה החוזרת נכשלה — הראשון נשאר
        async def broken(method, read=600.0, **fields):
            calls.append((method, fields))
            raise RuntimeError("no")
        localbot.call = broken
        botjob._delivered[7] = {"message_id": 57, "video": {"file_id": "V3"}}
        asyncio.run(botjob._sharpen_cover(7, pic))
        assert [m for m, _ in calls] == ["sendVideo"], calls
    finally:
        localbot.call, localbot._to_container = saved
        botjob._delivered.clear()
        shutil.rmtree(tmp, ignore_errors=True)


@check("תמונה שנשלחה לפני הסרטון או תוך כדי עבודה הופכת לתצוגה המקדימה")
def _auto_cover():
    # [AUTO_COVER]
    from zovexsub import botjob, botmenu, localbot, quickcover
    calls, said = [], []

    async def call(method, read=600.0, **fields):
        calls.append((method, fields))
        return {}

    async def say(chat, text, **kw):
        said.append(text)
        return {"message_id": 7}

    async def quiet(*a, **kw):
        return {}
    saved = (localbot.call, localbot.say, localbot.edit, botmenu.on_loose_photo,
             botmenu.on_take_loose, botmenu.on_wanting_cover)
    localbot.call, localbot.say, localbot.edit = call, say, quiet
    botmenu.on_loose_photo = botjob.hold_photo
    botmenu.on_take_loose = botjob.take_loose
    botmenu.on_wanting_cover = botjob.wanting_cover
    try:
        # בלי עבודה: התמונה נשמרת לסרטון הבא, ולא נזרקת
        assert not botjob.wanting_cover(444)
        assert asyncio.run(botmenu._hold_photo(
            {"chat": {"id": 444}, "photo": [{"file_id": "P1", "file_size": 3}]}, 444))
        asyncio.run(asyncio.sleep(0))
        asyncio.run(botjob.hold_photo(444, "P1"))
        assert any("קיבלתי את התמונה" in t for t in said), said
        # "רק להחליף תמונת תצוגה" עם התמונה השמורה — מוצמדת מיד
        botmenu._open[81] = botmenu.Choice(chat_id=444, message_id=81)
        botmenu._open[81].file_id = "VID9"

        async def flow():
            await botmenu._press({"id": "q", "data": "src:qcover", "from": {"id": 444},
                                  "message": {"message_id": 81, "chat": {"id": 444}}})
            await asyncio.sleep(0.05)
        real_owner = config.BOT_OWNER
        config.BOT_OWNER = "444"
        try:
            asyncio.run(flow())
        finally:
            config.BOT_OWNER = real_owner
        sent = [f for m, f in calls if m == "sendVideo"]
        assert sent and sent[0]["video"] == "VID9" and sent[0]["cover"] == "P1", calls
        assert not quickcover.wanting(444) and botjob.take_loose(444) is None
        # תמונה ישנה פגה
        botjob._loose[444] = ("OLD", time.time() - botjob.LOOSE_TTL - 5, False)
        assert botjob.take_loose(444) is None
        # עבודה רצה: תמונה נקלטת גם בלי ששאלו עליה
        async def running():
            botjob.claim(445)
            try:
                return botjob.wanting_cover(445)
            finally:
                botjob.release(445)
        assert asyncio.run(running()), "תמונה בזמן עבודה לא נקלטת"
        # נעילה: עבודה אחרת שעוד לא נעלה תמונה חוסמת לקיחה מאוחרת
        botjob._prelock.setdefault(446, set()).add(1)
        botjob._unlock(446, 1)
        assert 446 not in botjob._prelock
    finally:
        (localbot.call, localbot.say, localbot.edit, botmenu.on_loose_photo,
         botmenu.on_take_loose, botmenu.on_wanting_cover) = saved
        botjob._loose.clear()
        botmenu._open.pop(81, None)


@check("תמונת תצוגה בלי צריבה: סרטון ואז תמונה, לכולם")
def _quick_cover():
    from zovexsub import allowlist, botmenu, localbot, quickcover
    real_path, real_owner = allowlist.PATH, config.BOT_OWNER
    allowlist.PATH = Path(tempfile.mkdtemp()) / "allow.json"
    config.BOT_OWNER = "111"
    calls, said = [], []

    async def call(method, read=600.0, **fields):
        calls.append((method, fields))
        return {}

    async def say(chat, text, **kw):
        said.append(text)
        return {"message_id": 7}

    async def quiet(*a, **kw):
        return {}
    saved = (localbot.call, localbot.say, localbot.edit, localbot.tap,
             botmenu.on_wanting_cover)
    localbot.call, localbot.say, localbot.edit, localbot.tap = call, say, quiet, quiet
    botmenu.on_wanting_cover = lambda chat: False

    def msg(who, **kw):
        return {"chat": {"id": who}, "from": {"id": who}, **kw}
    try:
        assert quickcover.video_of({"video": {"file_id": "v"}})[3] == "video"
        assert quickcover.video_of({"document": {"file_id": "d", "file_name": "a.mkv"}})[3] == "document"
        assert not quickcover.video_of({"document": {"file_id": "s", "file_name": "a.srt"}})[0]
        assert not quickcover.video_of({"document": {"file_id": "p", "mime_type": "image/jpeg"}})[0]
        # מוגבל: סרטון → בקשת תמונה → נשלח שוב לפי file_id עם cover
        allowlist.add(222, role=allowlist.DOWNLOAD)

        async def flow():
            await botmenu._incoming(msg(222, video={"file_id": "VID", "file_size": 9},
                                        caption="פרק 3"))
            assert quickcover.wanting(222), "המוגבל לא נשאל על תמונה"
            await botmenu._incoming(msg(222, photo=[{"file_id": "PIC", "file_size": 5}]))
            await asyncio.sleep(0.05)
        asyncio.run(flow())
        sent = [f for m, f in calls if m == "sendVideo"]
        assert sent and sent[0]["video"] == "VID" and sent[0]["cover"] == "PIC", calls
        assert sent[0].get("caption") == "פרק 3", "הכיתוב המקורי אבד"
        assert not quickcover.wanting(222)
        # ביטול
        asyncio.run(quickcover.ask(222, "VID2"))
        asyncio.run(botmenu._press({"id": "q", "data": "qc:cancel", "from": {"id": 222},
                                    "message": {"message_id": 70, "chat": {"id": 222}}}))
        assert not quickcover.wanting(222), "הביטול לא עבד"
        # משתמש מלא: הכפתור קיים לסרטון ולא לקישור
        _, keys = botmenu.source_screen(333)
        assert any(d == "src:qcover" for row in keys for _, d in row)
        _, keys = botmenu.source_screen(333, link=True)
        assert not any(d == "src:qcover" for row in keys for _, d in row)
        allowlist.add(333)
        botmenu._open[71] = botmenu.Choice(chat_id=333, message_id=71)
        botmenu._open[71].file_id = "VID3"
        asyncio.run(botmenu._press({"id": "q", "data": "src:qcover", "from": {"id": 333},
                                    "message": {"message_id": 71, "chat": {"id": 333}}}))
        assert quickcover.wanting(333) and 71 not in botmenu._open
        quickcover.cancel(333)
    finally:
        (localbot.call, localbot.say, localbot.edit, localbot.tap,
         botmenu.on_wanting_cover) = saved
        allowlist.PATH, config.BOT_OWNER = real_path, real_owner
        botmenu._open.pop(71, None)


@check("קרדיט אישי: רק למי שמוגדר, והכפתור עובר גם אצל מוגבל")
def _user_credit():
    from zovexsub import allowlist, botjob, botmenu, localbot
    assert "המלך של הטלגרם" in config.credit_for(8584553163)
    assert config.credit_for(111) == "" and config.credit_for("x") == ""
    import os
    os.environ["USER_CREDITS"] = "5=שורה א|שורה ב;bad=z;6="
    try:
        assert config._user_credits() == {5: "שורה א|שורה ב"}
    finally:
        del os.environ["USER_CREDITS"]
    ass = media.credit_file(Path(tempfile.mkdtemp()), 0.0, "א|ב|ג")
    assert ass.read_text(encoding="utf-8").count("\\N") == 2, "לא שלוש שורות"
    real_path, real_owner = allowlist.PATH, config.BOT_OWNER
    allowlist.PATH = Path(tempfile.mkdtemp()) / "allow.json"
    config.BOT_OWNER = "111"
    edited = []

    async def edit(chat, mid, text, **kw):
        edited.append(text)
        return {}

    async def quiet(*a, **kw):
        return {}
    saved = (localbot.edit, localbot.tap, botmenu.on_credit)
    localbot.edit, localbot.tap = edit, quiet
    botmenu.on_credit = botjob.answer_credit
    try:
        allowlist.add(222, role=allowlist.DOWNLOAD)

        async def flow():
            waiting = asyncio.get_running_loop().create_future()
            botjob._credit_ask[222] = waiting
            await botmenu._press({"id": "q", "data": "credit:yes", "from": {"id": 222},
                                  "message": {"message_id": 80, "chat": {"id": 222}}})
            return waiting.result()
        assert asyncio.run(flow()) is True, "התשובה לא הגיעה"
        assert edited and "עם קרדיט" in edited[-1]
        assert not botjob.answer_credit(222, True), "תשובה בלי שאלה פתוחה"
    finally:
        botjob._credit_ask.pop(222, None)
        (localbot.edit, localbot.tap, botmenu.on_credit) = saved
        allowlist.PATH, config.BOT_OWNER = real_path, real_owner


@check("noise=drop מזוהה רק כשהאופציה באמת קיימת (לא dropamount)")
def _noise_drop():
    old_ffmpeg = ("Bit stream filter noise\nnoise AVOptions:\n"
                  "  -amount            <int>        ...VA...B..\n"
                  "  -dropamount        <int>        ...VA...B..\n")
    new_ffmpeg = old_ffmpeg + "  -drop              <string>     ...VA...B..\n"
    real = media._run
    try:
        for text, want in ((old_ffmpeg, False), (new_ffmpeg, True)):
            async def fake(cmd, **kw):
                return text
            media._run = fake
            media._encoders.pop("noise-drop", None)
            assert asyncio.run(media._has_noise_drop()) is want, text
    finally:
        media._run = real
        media._encoders.pop("noise-drop", None)


# ---------------------------------------------------------------- עברית
@check("טבלת המגדר מחולצת ונעוצה בפרומפטים")
def _gender():
    notes = "הנחיות כלשהן\n@מגדר: A=זכר, B=נקבה"
    assert hebrew.gender_table(notes) == "A=זכר, B=נקבה"
    assert hebrew.gender_table("בלי שורה") == ""
    built = hebrew._quality_prompt(notes, "[0] מקור: hi\n[0] עברית: היי")
    assert built.startswith("מגדר הדוברים"), "הטבלה לא נעוצה בבקרת האיכות"
    assert hebrew._quality_prompt(notes, "") == ""


# ---------------------------------------------------------------- הורדה
@check("מפסק הזרם של יוטיוב נסגר ונפתח")
def _breaker():
    fetch._note_success()
    assert fetch._breaker_open() == 0
    assert fetch._is_block("Sign in to confirm you are not a bot")
    assert not fetch._is_block("ERROR: Private video")
    for _ in range(config.FETCH_BREAKER_FAILS):
        fetch._note_failure()
    assert fetch._breaker_open() > 0, "המפסק לא נסגר"
    fetch._note_success()
    assert fetch._breaker_open() == 0, "הצלחה לא פתחה את המפסק"


@check("פענוח file_id למיקום MTProto")
def _fileid():
    """המסלול שמחליף את ההורדה הסדרתית של שרת הבוט."""
    from zovexsub import fileid

    sample = fileid.Located(dc_id=2, id=5295129377295024127,
                            access_hash=-7126845109898138049,
                            file_reference=bytes(range(1, 19)), file_type=4)
    packed = fileid.encode(sample)
    assert packed.startswith("BAACAgI"), packed
    assert fileid.decode(packed) == sample

    bare = fileid.Located(dc_id=5, id=1, access_hash=2,
                          file_reference=b"", file_type=5)
    assert fileid.decode(fileid.encode(bare)) == bare

    raw = bytes(300) + b"ab" + bytes(5)
    assert fileid.rle_decode(fileid.rle_encode(raw)) == raw

    for bad in ("", "!!!!", "AAAA"):
        try:
            fileid.decode(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} היה אמור להידחות")

    # תמונה אינה מסמך ואין לה מיקום כזה — חייב ליפול לגיבוי
    photo = fileid.Located(dc_id=2, id=1, access_hash=2,
                           file_reference=b"", file_type=2)
    try:
        fileid.decode(fileid.encode(photo))
    except ValueError:
        pass
    else:
        raise AssertionError("סוג תמונה לא נדחה")


@check("לולאת העדכונים של הבוט לא ממתינה לעבודה ארוכה")
def _pump_stays_free():
    """תפס בוט שהפסיק להגיב מרגע הלחיצה על הכפתור האחרון.

    _pump קרא לעבודה ב-await ישיר, ולכן הורדה, תרגום וצריבה החזיקו את
    הלולאה היחידה שמושכת עדכונים מטלגרם.
    """
    import inspect

    from zovexsub import botmenu

    body = inspect.getsource(botmenu)
    assert "_detach(choice.done(choice)" in body, \
        "העבודה מהכפתור חזרה להיקרא בתוך הלולאה"
    assert "await choice.done(" not in body, "await ישיר על עבודה ארוכה"
    assert "await on_subtitle(" not in body, "await ישיר על קובץ כתוביות"



@check("שמע לא תואם מומר ל-AAC ולא מועתק כמו שהוא")
def _audio_converted():
    """תפס סרטון שיצא אילם ברוב המכשירים.

    EAC3 הועתק פנימה ב--c:a copy, הווידאו התנגן והקול שתק. רצועת
    השמע גם שקלה יותר מהווידאו, כי 640kbps עברו ללא נגיעה.
    """
    import inspect

    from zovexsub import media

    body = inspect.getsource(media)
    assert '"-c:a", "copy", "-movflags"' not in body, "העתקה עיוורת חזרה"
    assert "_audio_args" in body

    async def pick(streams):
        async def fake(_path):
            return {"streams": streams}
        real, media.probe = media.probe, fake
        try:
            return await media._audio_args(Path("x.mp4"))
        finally:
            media.probe = real

    aac = asyncio.run(pick([{"codec_type": "audio", "codec_name": "aac",
                             "channels": 2}]))
    assert aac == ["-c:a", "copy"], aac

    eac3 = asyncio.run(pick([{"codec_type": "audio", "codec_name": "eac3",
                              "channels": 6}]))
    assert "aac" in eac3 and "-ac" in eac3, eac3
    assert eac3[eac3.index("-ac") + 1] == "2", "5.1 לא עורבל לסטריאו"

    silent = asyncio.run(pick([{"codec_type": "video"}]))
    assert silent == ["-an"], silent


@check("ערכי ה-CRF בטווח שמתאים לצפייה ולא רק לגודל")
def _crf_sane():
    for name, settings in config.PROFILES.items():
        crf = settings["crf"]
        top = 24 if settings["codec"] == "libx265" else 21
        assert crf <= top, f"{name}: CRF{crf} גבוה מדי ל-{settings['codec']}"



@check("בקשה אחת לכל חיבור — יותר מזה מנתק את ההורדה")
def _one_request_per_connection():
    """תפס Server disconnected without sending a response.

    16 חיבורים כפול 8 בקשות הם 128 באוויר, וטלגרם סגר את החיבורים בלי
    לענות. המימוש שבוטי ההעברה המהירים משתמשים בו מחזיק בקשה אחת
    לכל חיבור ומגיע לקצב דרך מספר החיבורים בלבד.
    """
    assert config.TG_PIPELINE == 1, (
        f"TG_PIPELINE={config.TG_PIPELINE} — ערימת בקשות על חיבור אחד "
        "היא בדיוק מה שגרם לניתוקים")
    assert config.TG_INFLIGHT_MAX <= config.TG_CONNECTIONS, (
        "התקרה גבוהה ממספר החיבורים, כלומר יותר מבקשה אחת לכל אחד")
    # גבול עליון ולא תחתון, וזה היפוך של מה שהנחתי. הלקוח הרשמי של
    # טלגרם מגביל את עצמו לארבעה עובדים ל-DC, והתיעוד של Telethon
    # אומר שמקביליות רק מקרבת את FLOOD_WAIT. עשרים חיבורים נתנו
    # 7.5MB/s בהתחלה, ואחרי שימוש ממושך שמונה שניות ללחיצת יד
    # ו-0.5MB/s — חניקה, לא איטיות
    # עשרים נמדדו כמהירים משמעותית אצל המשתמש, והוא ביקש אותם
    # במפורש. זה מעל הארבעה של הלקוח הרשמי ומזמין FLOOD_WAIT — אבל
    # עכשיו יש רשת ביטחון: חיבורים שמתו נפתחים מחדש וההורדה ממשיכה
    # במקום להיזרק. בלי TG_REVIVALS הערך הזה מסוכן
    assert config.TG_CONNECTIONS <= 24, config.TG_CONNECTIONS
    assert config.TG_REVIVALS >= 2, (
        "מספר חיבורים גבוה בלי פתיחה מחדש מאבד הורדות שלמות")



@check("לקוח הבוט אינו מבקש עדכונים — רק שרת ה-Bot API עושה זאת")
def _bot_client_silent():
    """תפס לולאת התחברות מחדש וניתוקים באמצע הורדה.

    טלגרם מתיר צרכן עדכונים אחד לכל טוקן. שרת ה-Bot API המקומי הוא
    הצרכן, ולקוח Telethon שני שביקש עדכונים לאותו טוקן נאבק איתו.
    """
    import inspect

    from zovexsub import botapi

    body = inspect.getsource(botapi._connect)
    assert "receive_updates" in body, "לקוח הבוט שוב מבקש עדכונים"
    assert "if bot_token else" in body, \
        "ההשתקה חלה גם על חשבונות המשתמש, שכן צריכים עדכונים"



@check("בחירת איכות הצריבה מגיעה עד הקודק בפועל")
def _speed_choice():
    import inspect

    from zovexsub import botjob, botmenu, media, pipeline

    fields = [step[2] for step in botmenu.STEPS]
    assert "speed" in fields, f"אין שלב בחירת איכות: {fields}"
    assert "speed" in botmenu.Choice.__dataclass_fields__

    # הכפתורים חייבים לשלוח בדיוק את הערכים שהמיפוי מכיר
    keys = next(step[1] for step in botmenu.STEPS if step[2] == "speed")
    sent = {data.split(":", 1)[1] for row in keys for _, data in row}
    assert sent == {"מהיר", "איכותי"}, sent

    body = inspect.getsource(botjob._burn_now)
    for value in sent:
        assert f'"{value}"' in body, f"{value} לא ממופה לפרופיל"
    assert "profile=profile" in body, "הבחירה לא מועברת ל-media.burn"

    # והשרשרת כולה מקבלת את הפרמטר
    for fn in (media.burn, pipeline.burn, media._burn_single,
               media._burn_parallel):
        assert "profile" in inspect.signature(fn).parameters, fn.__qualname__

    # בחירה מפורשת גוברת גם כשהסולם האוטומטי אוסר על H.264
    chosen = asyncio.run(media._settings_for(Path(__file__), 600.0, 1080, "fast"))
    assert chosen["codec"] == "libx264", chosen
    fine = asyncio.run(media._settings_for(Path(__file__), 600.0, 1080, "fast265"))
    assert fine["codec"] == "libx265", fine
    # ה-preset הוא מנוף המהירות הגדול. נמדד על 1080p עם כתוביות באותו
    # CRF 23: superfast 1.40x מול veryfast 1.06x. "איכותי" חייב להישאר
    # על superfast, אחרת שליש מהמהירות הולך על הפרש שאינו נראה
    assert fine["preset"] == "superfast", fine



@check("מספר שאבד בתרגום מזוהה ומתוקן")
def _numbers_survive():
    """תפס את "Not so fast, 511" שהפך ל"לא כל כך מהר, מטר עשרים".

    מספר טיסה פורש כמידת גובה. זו מחלקה שלמה — קודים, שנים ודגמים
    שמתורגמים במקום להיות מועתקים.
    """
    import inspect

    from zovexsub import hebrew

    lost = hebrew.lost_numbers
    assert lost("Not so fast, 511.", "לא כל כך מהר, מטר עשרים.") == ["511"]
    assert lost("Not so fast, 511.", "לא כל כך מהר, 511.") == []
    assert lost("A vintage 1969 Super Camaro.", "קמארו אספנות משנת 1969.") == []
    assert lost("It's also 2,000 miles away.", "זה גם 2000 קילומטר מכאן.") == []

    # מספרים קטנים נכתבים במילים בעברית, וזו כתיבה תקינה
    assert lost("nine miles out", "במרחק תשעה מייל") == []
    assert lost("Ten days.", "עשרה ימים.") == []

    # קלט ריק או חסר אינו מפיל כלום
    assert lost("", "") == [] and lost("511", "") == []

    # והתיקון באמת מחובר למסלול הניסיון החוזר
    body = inspect.getsource(hebrew._translate_all)
    assert "lost_numbers" in body, "הבדיקה לא מחוברת לתרגום"
    assert "damaged" in body



@check("קובץ כתוביות מזוהה גם כששמו חסר או מטעה")
def _subtitle_routing():
    """תפס מסלול "קובץ משלי" שלא עשה כלום.

    media_of ממציא "document.mp4" כש-file_name חסר, ואז בדיקת הסיומת
    נכשלה והבוט פתח עבודה שלמה חדשה במקום להשתמש בקובץ שנשלח.
    """
    import inspect

    from zovexsub import botjob, botmenu, localbot

    sub = localbot.looks_like_subtitle
    assert sub({"document": {"file_name": "a.srt"}})
    assert sub({"document": {"file_name": "A.ASS"}})
    assert sub({"document": {"mime_type": "text/plain", "file_size": 2048}})
    # שם חסר לגמרי, מסמך קטן — בדיוק המקרה שנשבר
    assert sub({"document": {"mime_type": "application/octet-stream",
                             "file_size": 1500}})
    # סרטון אינו כתוביות, וגם לא מסמך וידאו גדול
    assert not sub({"video": {"file_name": "x.mp4"}})
    assert not sub({"document": {"mime_type": "video/mp4",
                                 "file_size": 900_000_000}})
    assert not sub({})

    # ועבודה שממתינה גוברת על כל זיהוי
    body = inspect.getsource(botmenu._incoming)
    assert "on_waiting" in body, "מצב ההמתנה לא נבדק"
    assert hasattr(botjob, "waiting_for")
    assert "botmenu.on_waiting" in inspect.getsource(botjob.install)



@check("ההרכבה המקבילית אינה מאבדת פריימים, והאימות תופס אם כן")
def _frames_survive():
    """תפס פלט של 0.374 פריימים לשנייה במקום 23.976.

    מכולת MP4 אינה תומכת בקצב משתנה, ולכן ffmpeg מנחש קצב לכל קטע
    בנפרד. במקור VFR הניחושים נבדלים, צירי הזמן אינם תואמים,
    וה-concat מפיק חותמות זמן שבורות — 2,800 פריימים במקום 181,000.

    האימות לא תפס את זה כי הוא בדק רק אורך: הקובץ ההרוס נמשך 02:06:15
    מול 02:06:07, סטייה של עשירית האחוז, והוא נשלח למשתמש בשקט.
    """
    import inspect

    from zovexsub import media

    # קצב אחיד נכפה על כל קטע
    body = inspect.getsource(media._burn_parallel)
    assert "video_fps(video)" in body, "קצב המקור לא נקרא"
    assert "cfr_args(fps)" in body, "הקטעים אינם מקבלים קצב קבוע"
    # ורק כשצריך: על מקור CFR הדגלים מיותרים, וכבר הפילו צריבה שלמה
    assert "if vfr:" in body, "הדגלים נוספים גם למקור CFR"
    assert "is_vfr(video)" in body

    # והאימות בודק פריימים ולא רק שניות
    check_body = inspect.getsource(media._verify)
    assert "avg_frame_rate" in check_body, "האימות עדיין עיוור לפריימים"
    assert "source_fps" in inspect.signature(media._verify).parameters
    assert "_verify(dst, duration, fps)" in body, "קצב המקור לא מועבר לאימות"

    # פענוח קצב משבר אמיתי
    assert media.video_fps.__doc__



@check("כתוביות שנשלחו תוך כדי ההורדה נקלטות ולא נזרקות")
def _early_subtitle():
    """תפס את המקרה הרגיל, לא את החריג.

    ההודעה "שלח עכשיו את קובץ הכתוביות" מופיעה מיד עם הלחיצה, אבל
    _waiting נרשם רק אחרי שההורדה מסתיימת — דקות אחר כך. הקובץ
    שהמשתמש שולח תוך כדי נפל בין הכיסאות בלי שום תשובה.
    """
    import inspect

    from zovexsub import botjob

    body = inspect.getsource(botjob.run)
    assert '_waiting[int(chat_id)] = None' in body, \
        "ההמתנה עדיין נרשמת רק אחרי ההורדה"
    assert body.index('_waiting[int(chat_id)] = None') < body.index('_fetch('), \
        "הרישום חייב לקדום להורדה"
    assert "_given.pop" in body, "קובץ שהגיע מוקדם אינו נאסף"

    take = inspect.getsource(botjob.take_subtitle)
    # ההבחנה הקריטית: "אין עבודה" מול "ההורדה עדיין רצה"
    assert "not in _waiting" in take, "שני המצבים עדיין מזוהים כ-None"
    assert "_given[chat]" in take, "הקובץ המוקדם אינו נשמר"
    assert take.count("קיבלתי את הכתוביות") >= 2, "אין אישור קבלה למשתמש"

    # ומצב ההמתנה נכון גם כשהערך None
    botjob._waiting.clear()
    botjob._waiting[5] = None
    assert botjob.waiting_for(5) and botjob.waiting_for("5")
    assert not botjob.waiting_for(6)
    botjob._waiting.clear()



@check("yt-dlp מתעדכן ל-nightly כשיוטיוב שוברת את הנגן")
def _ytdlp_nightly():
    """יוטיוב משנה את הנגן כל כמה ימים.

    התיקון נכנס לערוץ nightly תוך שעות וליציב רק אחרי שבועות, ולכן
    nightly הוא הערוץ שהתיעוד של yt-dlp ממליץ עליו. קודם ההודעה רק
    ביקשה מהמשתמש להריץ pip ביד, וכל הורדה נכשלה עד שעשה את זה.
    """
    import asyncio
    import inspect

    from zovexsub import config, fetch

    stale = fetch._stale_player
    assert stale("ERROR: unable to extract nsig function")
    assert stale("Failed to extract any player response")
    assert stale("Please report this issue on https://github.com/yt-dlp")
    # חסימה אינה גרסה ישנה, ואין טעם לעדכן בגללה
    assert not stale("Sign in to confirm you're not a bot")
    assert not stale("HTTP Error 429: Too Many Requests")
    assert not stale("Private video")

    # ניסיון אחד נוסף בלבד, ורק אחרי עדכון שהצליח
    body = inspect.getsource(fetch._download)
    assert "except StalePlayer" in body, "אין ניסיון חוזר אחרי עדכון"
    assert body.count("_ytdlp(") == 2, "הניסיון החוזר חייב להיות יחיד"
    assert issubclass(fetch.StalePlayer, fetch.FetchError)

    # והמרווח נאכף: קריאה שנייה מיד אחרי הראשונה מדלגת
    was, config.YTDLP_AUTO_UPDATE = config.YTDLP_AUTO_UPDATE, 0
    try:
        assert asyncio.run(fetch.update_nightly()) is False
    finally:
        config.YTDLP_AUTO_UPDATE = was



@check("בשליחה יש דופק ולא הודעה קפואה")
def _upload_heartbeat():
    """ההודעה "שולח…" נשארה ללא שינוי דקות ארוכות.

    השליחה היא קריאה אחת לשרת המקומי ואין ממנה דיווח בייטים, אבל
    קובץ של כמה ג'יגה לוקח דקות — והודעה קפואה אינה נבדלת משירות שמת.
    """
    import inspect

    from zovexsub import botjob

    body = inspect.getsource(botjob._burn_now)
    assert "שולח {megabytes:.0f}MB" in body, "הגודל אינו מוצג"
    assert body.count("async def beat") == 1, "אין דופק בשליחה"
    assert "pulse.cancel()" in body, "הדופק אינו נעצר"
    # הדופק חייב להיעצר גם כששליחה נכשלת
    send = body[body.index("pulse = asyncio.create_task(beat())"):]
    assert "finally:" in send[:send.index("✅ הסתיים")], \
        "ביטול הדופק אינו ב-finally"



@check("קישור נשאל על איכות לפני ההורדה, והעבודה יוצאת לרקע")
def _link_job():
    """שני באגים באותו מסלול.

    קישור שנשלח לבוט לא עשה כלום: _incoming בדק רק מדיה. וכשהוא כן
    התחיל, שלב האיכות ישב בטעות בתפריט הצריבה — שמופיע רק אחרי
    שהכתוביות כבר נוצרו, כלומר אחרי ההורדה.
    """
    import inspect

    from zovexsub import botjob, botmenu, fetch

    body = inspect.getsource(botmenu._incoming)
    assert "fetch.find_url" in body, "הטקסט לא נבדק לקישור"
    assert "greet_link" in body

    assert "QUALITY" in inspect.getsource(botmenu.greet_link)
    assert not any(st[2] == "quality" for st in botmenu.STEPS), \
        "האיכות חזרה לתפריט הצריבה, שהוא אחרי ההורדה"

    press = inspect.getsource(botmenu._press)
    assert press.index('data.startswith("q:")') < press.index('data.startswith("src:")'), \
        "האיכות חייבת לקדום לבחירת המקור"
    assert "_detach(on_choice(choice)" in press, "await ישיר על העבודה"
    assert "await on_choice(choice)" not in press

    for row in botmenu.QUALITY_KEYS:
        for _, data in row:
            if not data.startswith("q:"):
                continue
            value = data.split(":", 1)[1]
            fmt = fetch.format_for(value)
            assert "bestvideo" in fmt, (value, fmt)
            if value.isdigit():
                assert f"height<={value}" in fmt, fmt
    assert "height<=" not in fetch.format_for("best")

    assert "fmt" in inspect.signature(fetch.download).parameters
    assert "fmt=want" in inspect.getsource(botjob._from_link)


@check("איכויות הקישור אמיתיות, וההתקדמות מראה כמה מתוך כמה ומתי יסתיים")
def _link_progress():
    """רשימת איכויות קבועה היא הבטחה שאי אפשר לעמוד בה.

    לסרטון אחד יש 1080p ולאחר רק 360p. וההתקדמות הראתה אחוז בלבד,
    בלי כמה ירד מתוך כמה ובלי זמן משוער.
    """
    import inspect

    from zovexsub import botjob, botmenu, config, fetch

    # הכפתורים נבנים מהרזולוציות שהתקבלו
    rows = botmenu.quality_keys([1080, 720, 480, 360, 240, 144])
    sent = [d for row in rows for _, d in row if d.startswith("q:")]
    assert sent == ["q:1080", "q:720", "q:480", "q:360", "q:240", "q:144",
                    "q:best"], sent
    assert all(len(row) <= 2 for row in rows[:-2]), "יותר משניים בשורה"
    # רשימה ריקה נופלת לגיבוי במקום להשאיר תפריט ללא כפתורים
    assert botmenu.quality_keys([]) is botmenu.QUALITY_KEYS

    # הבדיקה עצמה מתעלמת ממסלולי שמע נקיים
    body = inspect.getsource(fetch.heights)
    assert 'vcodec' in body and '"none"' in body, "מסלול שמע ייספר כרזולוציה"
    assert "reverse=True" in body, "הסדר אינו מהגבוה לנמוך"

    # ETA עובר מ-yt-dlp עד המסך
    assert "progress.eta" in fetch.TEMPLATE
    shown = inspect.getsource(botjob._from_link)
    assert "נותרו" in shown and "/{total / 1048576" in shown, \
        "אין כמה מתוך כמה או זמן משוער"
    # והמקביליות אינה שמרנית מדי
    assert config.FETCH_CONNECTIONS >= 8, config.FETCH_CONNECTIONS



@check("גודל הכתוביות תואם למדידה מול קובץ מקצועי")
def _subtitle_size():
    """נמדד בצילום מסך של נגן אמיתי עם כתוביות של מקודד מקצועי.

    המדד היציב הוא המרחק בין ראש שורה לראש השורה הבאה, כאחוז מגובה
    אזור הווידאו: הוא אינו תלוי בהחלקת קצוות או בדחיסת התמונה.
    מקצועי 8.40%; FontSize 20 נתן 7.04% ו-22 נתן 8.70%.
    """
    from zovexsub import media

    # נובמבר 2026: המשתמש השווה מול ערוץ אחר — שם הכתובית מודגשת וגדולה
    # בכרבע (גובה אות 5.8% מגובה התמונה מול 4.7% אצלנו). בקשה מפורשת
    # שלו גוברת על המדידה הישנה של 22
    # דצמבר 2026: מול מקודדים מקצועיים — גובה אות 37 מתוך 720, וזה 24
    small = media.SUB_SIZES["קטן"]
    assert small["font"] == 24, f"קטן הוא {small['font']} ולא 24"
    # הגופן מגיע עם הקוד ונטען דרך fontsdir
    from pathlib import Path as _P
    assert media.PRO_FONT_FILE.is_file(), media.PRO_FONT_FILE
    flt = media._video_filters(_P("a.srt"), None, media.Style(look="קו"))
    assert ":fontsdir='" in flt and "/fonts'" in flt, flt
    pro = media.sub_style("קטן", "", "קו")
    for part in ("FontName=Suez One,", "Bold=1", "Outline=0.8", "Shadow=1.0",
                 "BackColour=&H00000000"):
        assert part in pro, (part, pro)
    # בלי הקובץ — Noto, ולא שם גופן שאינו קיים
    kept = media.PRO_FONT_FILE
    try:
        media.PRO_FONT_FILE = _P("/nonexistent.ttf")
        assert "FontName=Noto Sans Hebrew," in media.sub_style("קטן", "", "קו")
    finally:
        media.PRO_FONT_FILE = kept
    # גופן שהמשתמש בחר במפורש לא מוחלף
    assert "FontName=DejaVu Sans," in media.sub_style("קטן", "dejavu", "קו")
    box = media.sub_style("גדול", "", "קופסה")
    assert "BorderStyle=3" in box and "Outline=6.8" in box, box
    assert "ScaleX" not in box, "ScaleX ב-force_style נקרא כמכפיל"
    # הסולם עולה, וקו המתאר עולה איתו
    fonts = [media.SUB_SIZES[k]["font"] for k in ("קטן", "בינוני", "גדול")]
    assert fonts == sorted(fonts) and len(set(fonts)) == 3, fonts
    lines = [media.SUB_SIZES[k]["outline"] for k in ("קטן", "בינוני", "גדול")]
    assert lines == sorted(lines), lines

    # MarginV אחיד: 28 הרחיק את הכתוביות לעשרה אחוזים מהתחתית
    # במקום 7.11 שנמדדו אצל המקצוענים
    margins = {media.SUB_SIZES[k]["margin"] for k in media.SUB_SIZES}
    assert margins == {15}, margins

    # והערכים באמת מגיעים ל-force_style
    style = media.sub_style("קטן", "dejavu", "קו")
    assert "FontSize=24" in style and "MarginV=15" in style, style



@check("דגל הקצב הקבוע מותאם לגרסת ffmpeg המותקנת")
def _cfr_flag_portable():
    """תפס צריבה מקבילית שנפלה על כל סרט.

    -fps_mode נוסף ב-ffmpeg 5.0. על 4.x, שהיא הגרסה ב-Ubuntu 22.04,
    הוא אופציה לא מוכרת ו-ffmpeg נופל מיד — כלומר הדגל שנועד לתקן
    אובדן פריימים הפיל את המסלול המקבילי כולו.
    """
    import asyncio
    import inspect

    from zovexsub import media

    body = inspect.getsource(media.cfr_args)
    assert '"-vsync"' in body and '"-fps_mode"' in body, \
        "אין נפילה אחורה לשם הישן"

    args = asyncio.run(media.cfr_args(23.976024))
    assert args[0] in ("-fps_mode", "-vsync"), args
    assert args[1] == "cfr" and "-r" in args, args
    assert "23.976024" in " ".join(args), args
    # קצב לא ידוע לא מוסיף דגלים בכלל
    assert asyncio.run(media.cfr_args(0)) == []

    # והכישלון מדווח את הסיבה ולא רק את שם המחלקה. הנפילה למסלול
    # היחיד יושבת ב-burn, לא ב-_burn_parallel
    outer = inspect.getsource(media.burn)
    assert "{tail}" in outer and "tail = why[-1]" in outer, \
        "ההודעה עדיין מציגה שם מחלקה במקום את הסיבה"



@check("סיבת הנפילה למסלול האיטי נשלחת בהודעה נפרדת")
def _fast_failure_visible():
    """הסיבה מעולם לא הגיעה לעיניים.

    _fast הציג אותה בעריכה של אותה הודעה, ודופק הגיבוי מתחיל תוך
    שניות ודורס כל עריכה. התוצאה: המשתמש רואה רק "השרת מוריד" ואין
    שום רמז למה המסלול המהיר לא עבד.
    """
    import inspect

    from zovexsub import botjob

    body = inspect.getsource(botjob._fast)
    assert "localbot.say(chat_id_of(screen)" in body, \
        "הסיבה עדיין נכתבת בעריכה שנדרסת"
    assert "screen.show(f\"⚠️" not in body, "נשארה עריכה עם אזהרה"
    # שני המסלולים מדווחים: פענוח שנכשל וגם הורדה שנכשלה
    assert body.count("localbot.say(chat_id_of(screen)") >= 2, \
        "רק אחד משני מצבי הכישלון מדווח"
    assert botjob.chat_id_of(botjob.Screen(777, 1)) == 777



@check("חיבורי ההורדה נפתחים בזה אחר זה, כפי שנמדד כמהיר")
def _senders_parallel():
    """שתי מדידות שסותרות את האינטואיציה.

    ראשית, TimeoutError ריק הפיל כל הורדה לגיבוי: הקמה סדרתית של
    עשרים חיבורים חצתה את פסק הזמן לבייט הראשון. התיקון הנכון היה
    להרחיב את פסק הזמן, לא להאיץ את ההקמה.

    שנית, פתיחה מקבילית נראתה כשיפור מובן מאליו — ונמדדה איטית פי
    שמונה: 7.5MB/s בזה אחר זה מול 0.9MB/s יחד. היא נשארת מאחורי מתג
    כבוי, כי ההשערה סבירה אך המדידה גוברת עליה.
    """
    import inspect

    from zovexsub import config, fastio

    body = inspect.getsource(fastio._open_senders)
    # הפתיחה סדרתית כברירת מחדל. המקבילית נראתה נכונה אבל נמדדה
    # גרועה: 7.5MB/s בזה אחר זה מול 0.9MB/s יחד
    assert config.TG_OPEN_PARALLEL == 0, \
        "הפתיחה המקבילית חזרה לברירת המחדל אף שנמדדה איטית פי שמונה"
    assert "config.TG_OPEN_PARALLEL" in body, "אין מתג בין שתי הדרכים"
    assert "senders.append(await one(key, where=media))" in body, \
        "חסר המסלול הסדרתי"
    # הראשון תמיד לבדו — הוא מייצא את ההרשאה
    assert body.index("first = (ready.pop() if ready") < body.index("count > 1")
    assert "ExportAuthorizationRequest" in body

    # פסק הזמן לבייט הראשון חייב להכיל הקמה סדרתית מלאה
    assert config.FAST_START_TIMEOUT >= 180, config.FAST_START_TIMEOUT

    # מספר החיבורים שקמו בפועל מגיע למסך, אחרת קצב נמוך נראה בלתי מוסבר
    par = inspect.getsource(fastio._parallel_download)
    assert "workers = max(1, len(senders))" in par, \
        "התקרה מחושבת מהמספר המבוקש ולא מזה שקם"
    assert '"senders": len(senders)' in par
    assert "רק {got} מתוך {asked} חיבורים" in inspect.getsource(fastio._note)

    # והתקרה גדולה דיה להקמה מקבילית של מלוא החיבורים
    assert config.TG_CONNECT_TIMEOUT >= 30, config.TG_CONNECT_TIMEOUT
    assert config.FAST_START_TIMEOUT >= config.TG_CONNECT_TIMEOUT, (
        "פסק הזמן לבייט הראשון קצר מפסק הזמן להקמת החיבורים")



@check("הורדה שחיבוריה מתו ממשיכה במקום להיזרק")
def _download_revives():
    """תפס אובדן של יותר מגיגה־בייט וחצי.

    הורדה של שני ג'יגה הגיעה ל-69 אחוזים, כל החיבורים מתו, והלולאה
    יצאה אף שנשארו חלקים — מה שהסתיים בשגיאה והכל נזרק. הקובץ כתוב
    לפי היסטים בתוך שטח שהוקצה מראש, ולכן חיבורים חדשים יכולים פשוט
    להמשיך מאיפה שנעצרו.
    """
    import inspect

    from zovexsub import config, fastio

    body = inspect.getsource(fastio._parallel_download)
    assert "while not pending.empty()" in body, \
        "הלולאה עדיין יוצאת כשהחיבורים מתים"
    assert "revivals" in body and "config.TG_REVIVALS" in body
    assert "_open_senders(client, dc_id, fresh, media_ok=True)" in body, \
        "אין פתיחה מחדש של חיבורים"
    # והמספר חסום, אחרת הורדה אבודה תסתובב לנצח
    assert "revivals >= config.TG_REVIVALS" in body, "אין תקרה לסבבים"
    assert 2 <= config.TG_REVIVALS <= 10, config.TG_REVIVALS



@check("קובץ כתוביות נקרא בכל קידוד, לא רק UTF-8")
def _subtitle_encoding():
    """תפס "codec can't decode byte 0xbb" שהפיל צריבה שלמה.

    קובצי כתוביות בעברית מופצים לרוב ב-cp1255. קריאה עיוורת כ-UTF-8
    נכשלת עליהם בשגיאה שאינה אומרת למשתמש דבר.
    """
    import inspect
    import tempfile

    from zovexsub import media
    from zovexsub import srt as S

    body = "1\n00:00:01,000 --> 00:00:04,000\nשלום עולם\n"
    with tempfile.TemporaryDirectory() as room:
        room = Path(room)
        for name, enc in (("u.srt", "utf-8"), ("b.srt", "utf-8-sig"),
                          ("w.srt", "cp1255"), ("i.srt", "iso-8859-8")):
            (room / name).write_bytes(body.encode(enc))
            got = S.read_subtitle(room / name)
            assert "שלום עולם" in got, (name, enc, got[:40])
            assert len(S.parse(got)) == 1, name

        # הבייט שהפיל בפועל, בתוך קובץ שאינו UTF-8 תקין
        broken = room / "x.srt"
        broken.write_bytes(body.encode("utf-8")[:62] + b"\xbb" +
                           body.encode("utf-8")[62:])
        assert S.read_subtitle(broken), "קובץ פגום לא החזיר טקסט"

        # והנורמליזציה כותבת UTF-8 ודאי
        out = S.normalize(room / "w.srt", room / "out.srt")
        assert out.read_bytes().decode("utf-8")

    # ושני הקוראים משתמשים בה
    assert "read_subtitle" in inspect.getsource(media.rtl_copy), \
        "rtl_copy עדיין קורא UTF-8 בלבד"
    assert "read_subtitle(source)" in inspect.getsource(S.slice_file)



@check("התקדמות מדווחת מהדיסק כשהמוריד החיצוני שותק")
def _fetch_disk_progress():
    """aria2c הוא תת-תהליך, ו-yt-dlp אינו מדווח עליו כלל.

    בלי קריאה מהדיסק המסך קופא על "מוריד" לאורך כל ההורדה, וזה
    נראה למשתמש כמו תקיעה אף שהקובץ יורד בפועל
    """
    import tempfile

    from zovexsub import fetch

    with tempfile.TemporaryDirectory() as raw:
        work = Path(raw)
        assert fetch.disk_bytes(work) == 0
        (work / "source.mp4.part").write_bytes(b"x" * 5000)
        (work / "source.f140.m4a").write_bytes(b"y" * 1200)
        (work / "notes.txt").write_bytes(b"z" * 9999)   # לא קובץ הורדה
        got = fetch.disk_bytes(work)
        assert got == 6200, got

    source = inspect.getsource(fetch._ytdlp_once)
    assert "disk_bytes(work)" in source, "אין שעון דיסק ב-_ytdlp"
    assert "FETCH_STALL" in source, "אין זיהוי תקיעה"

    # המקבל חייב לדעת לקבל הערה, אחרת הדיווח מהדיסק יפיל אותו
    from zovexsub import botjob
    inner = inspect.getsource(botjob._from_link)
    assert "note: str" in inner, "on_progress של הקישור אינו מקבל הערה"


@check("ההורדה מנסה חשבון משתמש דרך האחסון לפני הבוט")
def _storage_download_lane():
    """תקרת ההורדה של טוקן בוט אינה ניתנת לכוונון מסביבה.

    חשבון משתמש אינו כפוף לה, אבל אינו רואה את הצ'אט שבין האדם
    לבוט. ערוץ האחסון — שעד כה שימש רק להעלאה — הוא הדרך לתת לו
    לראות את הקובץ, וזה הסדר שחייב להתקיים
    """
    import inspect

    from zovexsub import botjob, botmenu, localbot

    assert hasattr(localbot, "forward"), "אין העברת הודעה לאחסון"
    assert hasattr(botjob, "_via_storage"), "אין מסלול דרך האחסון"

    order = inspect.getsource(botjob._fetch)
    # הסדר נקבע בזמן ריצה לפי DOWNLOAD_FIRST, ולכן בדיקת סדר בטקסט
    # המקור הייתה עוברת מסיבה לא נכונה
    assert "config.DOWNLOAD_FIRST" in order, "הסדר אינו ניתן לשינוי"
    assert order.index("for attempt in order") < order.index(
        "localbot.locate"), "getFile אינו אחרון"

    # ברירת המחדל היא החשבון. קודם היה כאן הבוט, מהנימוק ש-
    # FLOOD_PREMIUM_WAIT מתקבל רק אחרי שהמשתמש העלה עשרות ג'יגה ולכן
    # ההעלאות מהטלפון ממלאות את תקציב החשבון. הנימוק הזה אינו תקף
    # יותר: ההורדות עברו ל-Premium בלבד, וחשבון Premium אינו יכול
    # לקבל את השגיאה הזאת כלל. ובפועל נתיב הבוט נמדד כנתקע לפני
    # הבייט הראשון, 0% אחרי שתי דקות
    assert config.DOWNLOAD_FIRST == "account", config.DOWNLOAD_FIRST

    lane = inspect.getsource(botjob._via_storage)
    assert "botapi.premium()" in lane, "אינו משתמש בחשבון משתמש"
    assert "return False" in lane, "אינו נופל אחורה בכשל"

    # בלי מזהה ההודעה המקורית אין מה להעביר, וכל המסלול מתבטל
    assert "source_message" in botmenu.Choice.__annotations__
    greet = inspect.signature(botmenu.greet).parameters
    assert "source_message" in greet, "greet אינו מקבל את ההודעה המקורית"


@check("מגדר הדוברים נקבע מהתמלול ומייתר סריקה שלמה")
def _speaker_gender_table():
    """המגדר נשרף קודם ממסמך החקר בביטוי רגולרי שחיפש "@מגדר:".

    כשהמסמך ניסח אחרת לא ננעץ דבר, והתרגום חזר לנחש מגדר מהטקסט —
    בדיוק הנקודה שבה זכר ונקבה מתהפכים. התמלול כבר מחזיר מי אמר כל
    מילה, ולכן אפשר להכריע פעם אחת ולנעוץ
    """
    import inspect

    from zovexsub import config, hebrew
    from zovexsub.stt import Segment

    assert hasattr(hebrew, "speaker_genders"), "אין טבלת מגדר מהדוברים"

    # בלי זיהוי דוברים נשארים על מסמך החקר ולא נופלים
    bare = [Segment(index=i, start=i, end=i + 1, text="שלום") for i in range(3)]
    row, sure = asyncio.run(hebrew.speaker_genders(bare, "en", "@מגדר: דן זכר"))
    assert row == "דן זכר", row
    assert sure is False, "בלי דוברים אי אפשר להיות ודאי"

    # הטבלה נעוצה בחלון התרגום, ואינה נשרפת שם מחדש מהפרוזה
    # שהטבלה באמת מגיעה לפרומפטים נבדק בהרצה מלאה, ב-[GENDERS_REACH_PROMPTS]
    # מעבר התיקון מדולג כשהטבלה ודאית, אלא אם נדרש במפורש
    flow = inspect.getsource(hebrew.build_hebrew)
    assert "speaker_genders" in flow, "הטבלה אינה נבנית"
    assert "ADDRESSEE_ALWAYS" in flow, "אין דילוג על מעבר התיקון"
    # [ADDRESSEE_IS_NOT_SPEAKER] הטבלה קובעת מי מדבר, לא אל מי — ולכן
    # המעבר רץ כברירת מחדל, והדילוג נשאר רק כבחירה מפורשת ב-.env
    assert config.ADDRESSEE_ALWAYS == 1, "ברירת המחדל אמורה להריץ"


@check("כתוביות מורחקות מחיתוכי צילום")
def _snap_to_shot_changes():
    """נטפליקס אוסרת על כתובית לחצות חיתוך צילום.

    הנימוק מתועד: כתובית שמופיעה רגע לפני חיתוך נקראת פעמיים, כי
    החיתוך מחזיר את העין אל הטקסט. זו אריתמטיקה בלבד — אפס קריאות
    מודל ואפס המתנה
    """
    from zovexsub import config, srt

    def cue(start, end, text="שלום"):
        return srt.Cue(index=1, start=start, end=end, text=text)

    # חיתוך ממש אחרי סוף הכתובית: הסוף נמשך אליו
    cues = [cue(1.0, 3.0)]
    assert srt.snap_to_cuts(cues, [3.2], 24.0) == 1
    assert cues[0].end == 3.2, cues[0].end

    # חיתוך ממש בהתחלה: הכתובית מתחילה עליו ולא לפניו
    cues = [cue(1.0, 5.0)]
    assert srt.snap_to_cuts(cues, [1.3], 24.0) == 1
    assert cues[0].start == 1.3, cues[0].start

    # חיתוך באמצע כתובית ארוכה נשאר כמו שהוא — פיצול שובר את הטקסט
    cues = [cue(1.0, 6.0)]
    assert srt.snap_to_cuts(cues, [3.5], 24.0) == 0
    assert (cues[0].start, cues[0].end) == (1.0, 6.0)

    # הזזה לא תקצר כתובית מתחת למינימום
    cues = [cue(1.0, 1.0 + config.SRT_MIN_DURATION)]
    before = cues[0].end
    srt.snap_to_cuts(cues, [1.2], 24.0)
    assert cues[0].end == before, "קיצר מתחת למינימום"

    # ובלי חיתוכים כלום לא זז
    cues = [cue(1.0, 3.0)]
    assert srt.snap_to_cuts(cues, [], 24.0) == 0


@check("לשלב החקר יש תקרת זמן, ומה שהספיק נכנס")
def _research_budget():
    """החקר הוא שיפור ולא תנאי: הוא שומר על עקביות שמות לאורך פרק.

    חיפוש אחד איטי החזיק עד כה את כל השלב, והמשתמש חיכה בלי לקבל
    דבר. מסמך חלקי עדיף על התחלה מאוחרת
    """
    import inspect

    from zovexsub import config, hebrew

    source = inspect.getsource(hebrew.research_notes)
    assert "RESEARCH_BUDGET" in source, "אין תקרת זמן לחקר"
    assert "asyncio.wait(" in source, "עדיין ממתין לכל הקריאות"
    assert "job.cancel()" in source, "קריאה שחרגה אינה מבוטלת"
    # קריאה שנפלה או בוטלה אינה מפילה את השלב
    assert 'parts.append("")' in source, "כשל בקריאה אינו מדולג"
    assert config.RESEARCH_BUDGET > 0

    # הדליפה שנמדדה: שלב שתוקצב ל-150 שניות נמדד ב-510, כי קריאת
    # אימות הרשת רצה אחרי התקרה ולא בתוכה
    assert "deadline" in source, "אין מועד סיום משותף לכל השלב"
    assert source.count("deadline") >= 3, "האימות אינו חולק את התקרה"
    assert "asyncio.wait_for(" in source, "האימות עדיין מחוץ לתקרה"
    assert "VERIFY_MIN_SECONDS" in source, "אין רצפה לפתיחת חיפוש"
    # הזמן שנותר מהתקרה, ולא תקרה חדשה משל עצמו
    assert "deadline - time.monotonic()" in source, "האימות מקבל תקרה נפרדת"

    # ושתיקת התמלול: בלי סיבה בלוג אי אפשר לדעת למה רץ יישור כפוי
    from zovexsub import gemini_stt
    why = inspect.getsource(gemini_stt.transcribe)
    assert "GEMINI_STT" in why, "אינו אומר שהתמלול כבוי"
    assert why.count("log.warning") >= 2, "עדיין מחזיר None בשקט"


@check("מכסת ג'ימיני משותפת לכל המפתחות ומתכווצת על 429")
def _shared_rate_budget():
    """התיעוד של גוגל: המכסה היא לפי פרויקט ולא לפי מפתח.

    כל ההנחה שמפתח נוסף הוא מכסה נוספת שגויה כששני המפתחות באותו
    פרויקט, ואז ירי מקבילי מחזיר 429 ותו לא. ובנוסף היו שני מאגרים
    נפרדים על אותם מפתחות, וכל אחד ספר לעצמו
    """
    from zovexsub import gemini, gemini_stt
    from zovexsub.keypool import Budget

    # שני המאגרים חייבים לחלוק מופע אחד, אחרת הם יורים כפול
    assert gemini._pool.shared is gemini_stt._pool.shared, \
        "המאגרים אינם חולקים תקציב"

    budget = Budget(ceiling=8, floor=2)
    now = 1000.0
    for _ in range(8):
        assert budget.room(now), "נחסם בתוך התקרה"
        budget.charge(now)
    assert not budget.room(now), "לא נחסם בתקרה"

    # 429 מחצי את הקצב, אבל לא מתחת לרצפה
    budget.throttle(now)
    assert budget.rate == 4.0, budget.rate
    budget.throttle(now + 10)
    assert budget.rate == 2.0, budget.rate
    budget.throttle(now + 20)
    assert budget.rate == 2.0, "ירד מתחת לרצפה"

    # גל אחד של 429 אינו מכווץ פעמיים
    fresh = Budget(ceiling=8)
    fresh.throttle(now)
    fresh.throttle(now + 1)
    assert fresh.rate == 4.0, fresh.rate

    # ודקה נקייה מחזירה בקשה אחת
    fresh._sent = []
    assert fresh.room(now + 70)
    assert fresh.rate == 5.0, fresh.rate


@check("שלב שעומד במקום אומר זאת, ולא נראה פשוט כמו אפס")
def _stage_stall_is_announced():
    """"0%" לבדו אינו מבדיל בין קריאה ארוכה לבין תהליך מת.

    זו הייתה התלונה החוזרת ביותר: המסך עומד על אפס דקות ארוכות
    ואין דרך לדעת אם לחכות או להרוג. עכשיו זה נאמר במפורש, גם על
    המסך וגם בלוג
    """
    import time as clock_mod

    from zovexsub import progress

    seen = []

    async def edit(text):
        seen.append(text)

    async def drive():
        stage = progress.Stage(edit, "🇮🇱 מתרגם")
        # רגע לפני הסף — עוד לא מכריזים
        stage.step_started = clock_mod.monotonic() - (progress.STALL_AFTER - 5)
        await stage._flush(force=True)
        assert "אין תזוזה" not in seen[-1], seen[-1]

        # ואחריו — כן, ועם שעון
        stage.step_started = clock_mod.monotonic() - (progress.STALL_AFTER + 60)
        stage.last_edit = 0.0
        await stage._flush(force=True)
        assert "אין תזוזה" in seen[-1], seen[-1]
        assert stage._said_stalled is True

        # תזוזה אמיתית מנקה את ההכרזה, אחרת היא נדבקת לנצח
        await stage.show(0.4)
        assert stage._said_stalled is False
        stage.last_edit = 0.0
        await stage._flush(force=True)
        assert "אין תזוזה" not in seen[-1], seen[-1]

    asyncio.run(drive())


@check("התמלול מדווח מה קורה בתוך חלק, ומעלה בסיומת הנכונה")
def _stt_live_reporting():
    """חלק הוא 20 דקות, והאחוז זז רק כשהוא נגמר במלואו.

    עד כה פירוש הדבר היה "0%" לאורך 13 דקות, שנראה זהה לתהליך מת.
    ובדרך התגלה שהקובץ נקרא .wav אבל תוכנו FLAC, וה-SDK גוזר את
    mime_type מהסיומת — כלומר הצהרנו audio/wav על בייטים של FLAC
    """
    import inspect

    from zovexsub import gemini_stt, pipeline

    src = inspect.getsource(gemini_stt.transcribe)
    assert '.flac"' in src, "עדיין מעלה בסיומת wav"
    assert '.wav"' not in src, "נשארה סיומת wav"
    assert '"חותך"' in src and '"מתמלל"' in src, "אין דיווח על שלב בתוך חלק"
    assert "ticker()" in src, "אין דופק בזמן חלק ארוך"
    # הדופק נעצר גם כשחלק נופל, אחרת הוא נשאר חי אחרי השלב
    tail = src[src.index("finally:", src.index("pulse =")):]
    assert "pulse.cancel()" in tail, "הדופק אינו מבוטל ב-finally"

    # והמקבל חייב להסכים לקבל הערה, אחרת כל דיווח יפיל את השלב
    got = inspect.signature(pipeline.run).parameters
    assert got is not None
    inner = inspect.getsource(pipeline.run)
    assert "note: str = \"\"" in inner, "on_chunk אינו מקבל הערה"


@check("חלק תמלול תקוע או שנפל אינו מפיל את כל העבודה")
def _stt_chunk_isolation():
    """gather ממתין לאיטי שבחלקים, ובלי תקרה אין לזה גבול.

    וללא return_exceptions חלק אחד שנפל מחק גם את השבעה שהצליחו
    והעיף את כל התמלול ל-Groq מאפס
    """
    import inspect

    from zovexsub import config, gemini_stt

    src = inspect.getsource(gemini_stt.transcribe)
    assert "GEMINI_STT_TIMEOUT" in src, "אין תקרה לחלק בודד"
    assert "return_exceptions=True" in src, "חלק שנפל מפיל את כולם"
    assert "GEMINI_STT_MIN_GOOD" in src, "אין סף לתמלול מחורר"

    assert config.GEMINI_STT_TIMEOUT > 0
    assert 0 < config.GEMINI_STT_MIN_GOOD <= 1.0

    # והנפילה ל-Groq נשארת כשיותר מדי חלקים חסרים
    assert "return None" in src.split("GEMINI_STT_MIN_GOOD")[1][:400], \
        "לא נופל ל-Groq כשהתמלול מחורר"


@check("קריאות חיפוש נחסמות בשער, והתקציב המשותף כבוי כברירת מחדל")
def _search_gate_and_budget_default():
    """מפתחות מחשבונות שונים הם מכסות נפרדות באמת.

    תקרה משותפת רק תחנוק אותם ללא סיבה, ולכן היא כבויה כברירת
    מחדל. ה-429 שנמדדו היו של מכסת החיפוש — נפרדת וקטנה — ושם
    המפסק היה חסר אונים: בירי מקבילי כל הקריאות באוויר לפני
    שהראשונה חוזרת ומספיקה לסגור אותו
    """
    import inspect

    from zovexsub import config, gemini

    assert config.GEMINI_RPM_TOTAL == 0, "תקרה משותפת פעילה כברירת מחדל"
    assert config.SEARCH_PARALLEL >= 1
    assert gemini._pool.shared is None, "המאגר חנוק בלי סיבה"

    src = inspect.getsource(gemini.research)
    assert "_search_gate" in src, "אין שער לקריאות חיפוש"
    # נבדק שוב בתוך השער, אחרת ההמתנה מבזבזת את המפסק שכבר נסגר
    after = src[src.index("async with _search_gate"):]
    assert "_search_usable()" in after, "אינו נבדק שוב בתוך השער"
    # והקוד שמריץ בפועל חייב להישאר נגיש, לא אחרי return
    assert src.count("async def run(") == 1, "לולאת הניסיונות אינה פונקציה"
    assert "return await run(" in src


@check("תרגום קצר מהמקור אינו מוחק בשקט את זנב הסרט")
def _cue_length_mismatch():
    """zip עוצר ברשימה הקצרה ואינו אומר דבר.

    שורת תרגום אחת חסרה הייתה מוחקת את כל מה שאחריה — למשתמש זה
    נראה כמו "חור בכתוביות" בלי שום דרך לאבחן אותו
    """
    from zovexsub import config, srt
    from zovexsub.stt import Segment

    segments = [Segment(index=i, start=i * 2.0, end=i * 2.0 + 1.5,
                        text=f"line {i}") for i in range(10)]

    # התרגום חזר קצר בשלוש שורות — הזנב חייב לשרוד
    cues = srt.build_cues(segments, ["שלום"] * 7)
    assert cues, "לא נוצרו כתוביות"
    assert len(cues) == 7, (len(cues), "שורות אבדו")
    # ההקדמה האחידה מזיזה כל כתובית מעט אחורה, ולכן ההשוואה עם
    # סבילות: מה שנבדק כאן הוא שהזנב קיים, לא מיקומו המדויק
    assert cues[-1].start >= segments[6].start - config.SRT_LEAD - 0.01, \
        "הזנב נמחק בשקט"

    # ואורך זהה ממשיך לעבוד בדיוק כמו קודם
    same = srt.build_cues(segments, ["שלום"] * 10)
    assert len(same) >= len(cues), (len(same), len(cues))

    # וגם רשימה ארוכה מדי אינה מפילה
    srt.build_cues(segments, ["שלום"] * 14)


@check("פלט מעל תקרת הבוט נמסר דרך ערוץ האחסון ולא מסורב")
def _large_output_relay():
    """הבוט סירב "נדרש חשבון Premium" אחרי שהצריבה כבר הסתיימה.

    זו לא גזירה: חשבון משתמש מעלה לערוץ האחסון והבוט מעביר משם.
    העברה אינה העלאה, ולכן תקרת הבוט אינה חלה עליה — אותו מבנה
    שבנינו להורדה, בכיוון ההפוך. התשתית הייתה קיימת ולא מחוברת
    """
    import inspect

    from zovexsub import botjob, fastio, localbot

    assert hasattr(botjob, "_relay_video"), "אין מסירה דרך האחסון"

    burn = inspect.getsource(botjob._burn_now)
    assert "localbot.MAX_BYTES" in burn, "אינו בודק את תקרת הבוט"
    assert "_relay_video" in burn, "אינו עובר לאחסון מעל התקרה"
    # והקטנים ממשיכים בדרך הזולה, דרך השרת המקומי
    assert "localbot.send_video" in burn, "הקטנים אינם עוברים בשרת המקומי"

    relay = (inspect.getsource(botjob._relay_video) + inspect.getsource(botjob._relay_with))
    assert "localbot.forward" in relay, "אינו מעביר מהאחסון למשתמש"
    assert "botapi.uploader" in relay, "אינו בוחר חשבון לפי גודל"
    assert "return False" in relay, "כשל אינו מדווח לקורא"

    # fastio.upload קורא עם שלושה ארגומנטים, טלתון עם שניים.
    # חתימה צרה מדי הייתה מפוצצת את ההעלאה אחרי צריבה שלמה
    got = [line for line in relay.splitlines() if "async def on_upload" in line]
    assert got and "note" in got[0], got


@check("ערוץ האחסון נפתר לכל חשבון בנפרד")
def _storage_entity_per_account():
    """access_hash של ערוץ ייחודי לחשבון.

    peer שחשבון אחד פתר אינו תקף אצל אחר, וטלגרם עונה "invalid
    Peer". מטמון גלובלי יחיד גרם בדיוק לזה: ההורדה פתרה את הערוץ
    עם החשבון הרגיל, וההעלאה קיבלה את הישות שלו במקום של Premium
    """
    import inspect

    from zovexsub import botapi

    assert isinstance(botapi._storage, dict), "המטמון עדיין גלובלי יחיד"

    src = inspect.getsource(botapi.storage)
    assert "id(client)" in src, "המטמון אינו לפי חשבון"
    # וגם: חשבון שלא "ראה" את הערוץ בסשן הזה נכשל ב-get_input_entity
    assert "get_dialogs" in src, "אין מילוי מטמון כשהערוץ לא נפתר"
    assert "return None" in src, "כשל אינו מדווח לקורא"

    class Fake:
        def __init__(self, tag):
            self.tag = tag

        async def get_input_entity(self, want):
            return f"peer-{self.tag}"

    one, two = Fake("a"), Fake("b")
    got_one = asyncio.run(botapi.storage(one))
    got_two = asyncio.run(botapi.storage(two))
    if config.STORAGE_CHAT:
        assert got_one != got_two, "שני חשבונות קיבלו אותו peer"
    botapi._storage.clear()


@check("סחיפה שגדלה עם הזמן מתוקנת ליניארית, לא בהיסט אחד")
def _progressive_drift():
    """היסט קבוע אחד מיישר את האמצע ומשאיר את שני הקצוות שגויים.

    פרק של 20 דקות נראה תקין וסרט של שעתיים מתפרק — בדיוק הדפוס
    שדווח. התיקון חייב להיות ליניארי, ועם שמרנות: בקובץ קצר ההפרש
    בין שני החצאים הוא רעש מדידה ולא סחיפה
    """
    from zovexsub import config, srt

    def cue(start, text="שלום"):
        return srt.Cue(index=1, start=start, end=start + 1.2, text=text)

    # דיבור כל 10 שניות לאורך שעה
    speech = [(i * 10.0, i * 10.0 + 1.0) for i in range(360)]

    # כתוביות שמאחרות יותר ויותר: אפס בהתחלה, שתי שניות בסוף
    total = 3590.0
    cues = [cue(i * 10.0 + 2.0 * (i * 10.0) / total) for i in range(360)]
    base, rate, pivot = srt.drift_fit(cues, speech)
    assert rate > 0, (base, rate)
    srt.apply_drift(cues, base, rate, pivot)
    # אחרי התיקון שני הקצוות אמורים לשבת על תחילת דיבור
    for probe in (cues[5], cues[-5]):
        near = min(abs(probe.start - a) for a, _ in speech)
        assert near <= 0.6, (probe.start, near)

    # קליפ קצר: אין מספיק טווח, ואין להתערב
    short = [cue(i * 10.0) for i in range(12)]
    assert srt.drift_fit(short, speech[:12])[1] == 0.0, "התערב בקליפ קצר"

    assert config.DRIFT_MIN_SPAN > 0 and config.DRIFT_MAX_RATE > 0


@check("דיבור שהתמלול פספס מתומלל שוב ולא רק נרשם בלוג")
def _gap_recovery():
    """נמדד בשרת: 19 עד 45 שניות דיבור בכל פרק נשמעו ל-VAD וחזרו
    ריקות מהתמלול, וכל מה שקרה היה שורת אזהרה.

    וחור אינו נשאר חור: הכתוביות סביבו נמתחות לכסות אותו, וכתובית
    שנמתחה על פני עשר שניות מופיעה בזמן הלא נכון — ולכן מילים
    חסרות נראות למשתמש כבעיית תזמון
    """
    import inspect

    from zovexsub import config, pipeline, stt
    from zovexsub.stt import Segment

    # רק מה שגם זוהה כדיבור וגם אין לו תמלול, ורק מעל אורך מינימלי
    segments = [Segment(index=0, start=0.0, end=5.0, text="a"),
                Segment(index=1, start=30.0, end=35.0, text="b")]
    speech = [(0.0, 5.0), (10.0, 14.0), (30.0, 35.0), (40.0, 40.4)]
    gaps = stt.speech_gaps(segments, speech, 1.2)
    assert gaps == [(10.0, 14.0)], gaps

    # קטע קצר מהסף אינו נבחר, גם כשאין לו תמלול
    assert stt.speech_gaps(segments, [(40.0, 40.4)], 1.2) == []

    # והבנייה מתשובת תמלול מזיזה לזמן האמיתי בסרטון
    built = stt._segments_from(
        {"segments": [{"text": "שלום", "start": 1.0, "end": 2.0}],
         "words": [{"start": 1.0, "end": 2.0, "word": "שלום"}]}, offset=100.0)
    assert built and abs(built[0].start - 101.0) < 0.01, built[0].start

    flow = inspect.getsource(pipeline.run)
    assert "recover_gaps" in flow, "ההשלמה אינה רצה בצינור"
    # לפני התרגום, אחרת אין טעם — המילים כבר אבדו
    assert flow.index("recover_gaps") < flow.index("build_hebrew")
    assert config.RECOVER_GAPS == 1


@check("כל הכתוביות מוקדמות מעט, לא רק אלה שהוצמדו")
def _uniform_lead():
    """זיהוי הדיבור מכריז על דיבור רק אחרי שהאנרגיה הצטברה.

    האיחור הזה קבוע, ומכיוון שאנחנו גם מצמידים אליו וגם מודדים את
    ההיסט מולו — הוא בלתי נראה למדידה שלנו. הלוג אומר "אין היסט
    שיטתי" והמשתמש רואה דיליי, ושניהם צודקים
    """
    from zovexsub import config, srt

    def cue(start, end):
        return srt.Cue(index=1, start=start, end=end, text="שלום")

    cues = [cue(10.0, 12.0), cue(20.0, 22.0)]
    srt.apply_lead(cues, 0.2)
    assert abs(cues[0].start - 9.8) < 0.01, cues[0].start
    assert abs(cues[1].start - 19.8) < 0.01, cues[1].start
    # הסוף נשאר במקומו: הכתובית מופיעה מוקדם יותר, לא נעלמת מוקדם יותר
    assert abs(cues[0].end - 12.0) < 0.01, cues[0].end

    # ואינה דורכת על הכתובית שלפניה
    tight = [cue(10.0, 12.0), cue(12.05, 14.0)]
    srt.apply_lead(tight, 0.5)
    assert tight[1].start >= tight[0].end, (tight[0].end, tight[1].start)

    # ולא לפני תחילת הסרטון
    edge = [cue(0.1, 2.0)]
    srt.apply_lead(edge, 0.5)
    assert edge[0].start == 0.0, edge[0].start

    assert config.SRT_LEAD > 0


@check("כל קטע בצריבה המקבילית נצרב בקצב פריימים קבוע")
def _segments_always_cfr():
    """נמדד בשרת: הפלט יצא 0.381 פריימים לשנייה במקום 23.976.

    הכפייה הוחלה רק כשהמקור זוהה כ-VFR, והמקורות שנכשלו היו CFR
    נקי. ההנחה הייתה שגויה: concat אינו דורש קצב קבוע מ-VFR בלבד,
    הוא דורש אותו מכל קטע — כל קטע נחתך מאמצע הסרט ומקבל חותמות
    זמן יחסיות למקור
    """
    import inspect

    from zovexsub import media

    source = inspect.getsource(media._burn_parallel)
    assert "cfr_args(fps)" in source, "אין כפיית קצב בקטעים"
    # ללא גייט: שורת הכפייה אינה יושבת בתוך "if vfr"
    where = source.index("cfr_args(fps)")
    before = source[:where]
    assert "if vfr:\n            cmd" not in before, "הכפייה עדיין מותנית"
    # והבדיקה שתפסה את זה חייבת להישאר
    verify = inspect.getsource(media._verify)
    assert "איבדה פריימים" in verify, "בדיקת הפריימים הוסרה"


@check("התאוששות מחיבורים שמתו אינה נספרת כתקיעה")
def _revival_is_not_a_stall():
    """נמדד בשרת: "ההורדה תקועה 184 שניות על 36%" על קובץ 2.7GB.

    כשכל החיבורים מתים ההורדה מנסה להתאושש, וההתאוששות לוקחת עד
    30 שניות המתנה ועוד עד 45 לפתיחת חיבורים — זמן שבו לא יורד אף
    בייט מעצם טבעה. השומר ספר אותו כתקיעה והרג את ההתאוששות בדיוק
    כשהיא עבדה, וכמעט ג'יגה־בייט שכבר ירד נזרק.

    המנגנון כבר היה שם: השומר מכבד state["until"] עבור המתנה
    שטלגרם ביקש. ההתאוששות פשוט לא עדכנה אותו
    """
    import inspect

    from zovexsub import config, fastio

    src = inspect.getsource(fastio._parallel_download)
    revival = src[src.index("revivals += 1"):]

    # הסימון חייב לקרות לפני ההמתנה, אחרת השומר כבר ספר אותה
    mark = revival.index('state["until"] = max(')
    assert mark < revival.index("await asyncio.sleep(rest)"), \
        "ההמתנה אינה מסומנת לפני שהיא מתחילה"
    # והחלון חייב לכסות גם את ההמתנה וגם את פתיחת החיבורים
    assert "TG_CONNECT_TIMEOUT + 5" in revival, "החלון קצר מדי"
    # ואחרי שהחיבורים קמו השעון מתחיל מחדש
    after = revival[revival.index("senders.extend(healthy)"):]
    assert "last_progress = time.monotonic()" in after, \
        "השעון ממשיך מהבייט שלפני הנפילה"

    # והשומר עצמו עדיין מכבד את החלון
    assert 'if now < state["until"]' in src, "השומר אינו מכבד המתנה"
    assert config.TG_STALL_TIMEOUT > 0 and config.TG_CONNECT_TIMEOUT > 0


@check("סף התקיעה גדול מתקציב הניסיונות של חלק בודד")
def _stall_beats_retry_budget():
    """נמדד בשרת: "ההורדה תקועה 184 שניות על 36%".

    חלק בודד רשאי לנסות שלוש פעמים, 60 שניות כל אחת, עם המתנות
    ביניהן — 186 שניות. סף התקיעה היה 180. כלומר חלק שנזקק למלוא
    זכות הניסיונות שלו לא יכול לסיים לעולם, כי השומר הורג את
    ההורדה לפניו. 184 נופל בדיוק בחלון שבין 180 ל-186.
    """
    from zovexsub import config

    budget = config._retry_budget()
    assert budget > 0

    # החשבון עצמו: ניסיונות מלאים ועוד ההמתנות שביניהם
    waits = sum(min(8, 2 ** step)
                for step in range(1, config.TG_READ_RETRIES))
    expected = config.TG_READ_TIMEOUT * config.TG_READ_RETRIES + waits
    assert abs(budget - expected) < 0.01, (budget, expected)

    # והיחס שחייב להתקיים תמיד
    assert config.TG_STALL_TIMEOUT > budget, \
        f"סף {config.TG_STALL_TIMEOUT} אינו גדול מתקציב {budget}"
    # עם שוליים של ממש, לא בשערה
    assert config.TG_STALL_TIMEOUT >= budget + 30, \
        "השוליים צרים מדי — ניסיון תקין ייחתך"


@check("תמונת תצוגה מקדימה נקלטת, מוכנה ומחליפה את הפריים")
def _custom_cover():
    """טלגרם חוסמת תצוגה מקדימה ב-320 פיקסל וב-200KB.

    תמונת 4K תוקטן תמיד — זו מגבלה שלה. מה שכן בידינו הוא לא לבזבז
    את התקרה: הקטנה בלנצוש באיכות גבוהה נראית טוב בהרבה מגרב־פריים
    של הווידאו באותם 320 פיקסל
    """
    import inspect

    from zovexsub import botjob, botmenu, config, localbot, media

    # השאלה קיימת בתפריט, לפני בחירת הצריבה
    fields = [step[2] for step in botmenu.STEPS]
    assert "cover" in fields, fields
    assert fields.index("cover") < fields.index("speed"), fields
    assert "cover" in botmenu.Choice.__annotations__

    # תמונה מגיעה כ-photo, ש-media_of מתעלם ממנו — צריך קורא משלה
    assert localbot.media_of({"photo": [{"file_id": "x"}]}) == ("", 0, "")
    got, _ = localbot.photo_of(
        {"photo": [{"file_id": "small", "file_size": 10},
                   {"file_id": "big", "file_size": 900}]})
    assert got == "big", got
    # ותמונה שנשלחה כקובץ שומרת על האיכות — גם אותה קולטים
    assert localbot.photo_of(
        {"document": {"file_id": "d", "mime_type": "image/png"}})[0] == "d"
    assert localbot.photo_of({"document": {"mime_type": "text/plain"}})[0] == ""

    assert hasattr(media, "thumb_from_image")
    assert config.THUMB_MAX <= 320, "מעל התקרה של טלגרם"
    assert config.THUMB_BYTES < 200_000, "מעל התקרה של טלגרם"

    # התמונה שהתקבלה גוברת על הפריים מהסרטון, ואינה זולגת לעבודה הבאה
    burn = inspect.getsource(botjob._burn_now)
    assert "_cover.pop(" in inspect.getsource(botjob._burn), "אינו משתמש בתמונה שהתקבלה"
    assert burn.index("chosen_poster") < burn.index("media.poster("), \
        "הפריים גובר על התמונה"
    assert "_cover_wait.discard" in burn, "ההמתנה אינה מתנקה"

    # ובהעלאה: כמה מתוך כמה, לא רק אחוז
    relay = (inspect.getsource(botjob._relay_video) + inspect.getsource(botjob._relay_with))
    assert "/{total / 1048576:.0f}MB" in relay, "אין כמה מתוך כמה"


@check("ההגדרות נזכרות, והפרק הבא מתחיל בלחיצה אחת")
def _settings_are_remembered():
    """חמש שאלות בכל פרק, באותן תשובות בדיוק.

    המשתמש מעלה פרקים של אותה סדרה שוב ושוב. זיכרון הופך את זה
    ללחיצה אחת, ומשאיר את השינוי זמין למי שבאמת רוצה אותו
    """
    import importlib
    import tempfile

    from zovexsub import config as live

    live.PREFS_FILE = tempfile.mktemp(suffix=".json")
    from zovexsub import prefs
    importlib.reload(prefs)

    # ברירות מחדל שלמות גם כשאין קובץ בכלל
    first = prefs.get(7)
    assert set(first) == set(prefs.FIELDS), first
    assert all(first.values()), first

    prefs.remember(7, {"size": "גדול", "speed": "מהיר", "zzz": "להתעלם"})
    again = prefs.get(7)
    assert again["size"] == "גדול" and again["speed"] == "מהיר"
    assert "zzz" not in again, "שדה לא מוכר נשמר"
    # ומה שלא נשמר חוזר לברירת המחדל ולא נעלם
    assert again["look"] == prefs.DEFAULTS["look"]

    # הסיכום קריא ומכסה את כל השדות
    line = prefs.summary(again)
    assert "גדול" in line and line.count("·") == len(prefs.FIELDS) - 1, line

    # ומסך הפתיחה מציג אותו, עם דרך לשנות
    from zovexsub import botmenu
    text, keys = botmenu.source_screen(7)
    assert "ההגדרות שלך" in text and "גדול" in text
    flat = [data for row in keys for _, data in row]
    assert "settings" in flat, flat
    assert "src:make" in flat and "src:own" in flat


@check("אחרי תקרת מהירות על החשבון מדלגים עליו, ולא שורפים עוד רבע שעה")
def _premium_flood_backoff():
    """FLOOD_PREMIUM_WAIT הוא תקרה שטלגרם מצמידה לחשבון ללא Premium
    אחרי עשרות ג'יגה־בייט מצטברים, והיא אינה חולפת תוך שניות.

    נמדד בשטח: ההורדה בחשבון רצה 25 דקות, הגיעה ל-78% ונפלה עם
    FLOOD_PREMIUM_WAIT_8. בלי זיכרון כל קובץ הבא שורף עוד רבע שעה
    על אותו מסלול ונכשל באותו אופן בדיוק
    """
    import inspect
    import time as clock

    from zovexsub import botjob, config

    assert config.PREMIUM_FLOOD_REST > 0

    # בלי אירוע — המסלול פתוח
    botjob._premium_flood_until = 0.0
    assert botjob._account_rested() == 0.0

    botjob._note_premium_flood()
    left = botjob._account_rested()
    assert left > 0, "ההימנעות לא נרשמה"
    assert left <= config.PREMIUM_FLOOD_REST + 1, left

    # והיא חולפת מעצמה
    botjob._premium_flood_until = clock.monotonic() - 1
    assert botjob._account_rested() == 0.0
    botjob._premium_flood_until = 0.0

    lane = inspect.getsource(botjob._via_storage)
    # הבדיקה לפני שנפתח חשבון, אחרת כבר שילמנו על הניסיון
    assert lane.index("_account_rested()") < lane.index("botapi.downloader"), \
        "ההימנעות נבדקת מאוחר מדי"
    assert '"PREMIUM" in str(exc).upper()' in lane, "אינו מזהה את התקרה"


@check("דיליי קבוע נתפס גם כשיש הרבה כתוביות ומעט תחילות דיבור")
def _onset_anchored_offset():
    """דווח דיליי של כשלוש שניות, והלוג אמר "אין היסט שיטתי".

    global_evaluate סורק כל כתובית ושואל אם היא קרובה לתחילת דיבור.
    ה-VAD מוצא כ-200 קטעי דיבור ארוכים ובתוכם 2000 כתוביות, ולכן
    לרוב המוחלט אין בכלל תחילת־דיבור מתאימה — הן באמצע מונולוג,
    נספרות כרעש, וההיסט האמיתי נבלע
    """
    from zovexsub import srt

    def cue(start):
        return srt.Cue(index=1, start=start, end=start + 1.5, text="שלום")

    # עשרים קטעי דיבור ארוכים, ובתוך כל אחד שש כתוביות
    speech, cues = [], []
    lag = 3.0
    for block_no in range(20):
        begin = block_no * 30.0
        speech.append((begin, begin + 15.0))
        for inner in range(6):
            cues.append(cue(begin + lag + inner * 2.2))

    # המדידה מתחילות הדיבור מוצאת את הדיליי האמיתי
    found = srt.onset_offset(cues, speech)
    assert abs(found - lag) < 0.4, (found, lag)

    # ובלי דיבור או בלי כתוביות היא לא ממציאה דבר
    assert srt.onset_offset([], speech) == 0.0
    assert srt.onset_offset(cues, []) == 0.0

    # והיא נדרשת בפועל, לא רק קיימת
    import inspect
    flow = inspect.getsource(srt.build_cues)
    assert "onset_offset(" in flow, "המדידה אינה בשימוש"


@check("TG_PART_MAX הוא תקרה אמיתית, וניתן לרדת ל-128KB מה-.env")
def _part_cap():
    from zovexsub import fastio
    big = 2 * 1024 * 1024 * 1024
    saved = config.TG_PART_MAX
    try:
        config.TG_PART_MAX = 1024 * 1024
        assert fastio._parts(big) == 1024 * 1024
        # הלקוח הרשמי מבקש 128KB לכל חלק, ואי אפשר להכריע בלי מדידה.
        # לכן חייב להיות אפשר לרדת לשם בלי לגעת בקוד
        config.TG_PART_MAX = 128 * 1024
        chosen = fastio._parts(big)
        assert chosen == 128 * 1024, chosen
        assert chosen % 4096 == 0 and (1024 * 1024) % chosen == 0
    finally:
        config.TG_PART_MAX = saved


@check("צריבה שנכשלה בהרכבה מנסה שוב על הקטעים, ולא צורבת הכל מחדש")
def _burn_retry():
    import asyncio
    import inspect

    # הקטעים שכבר נצרבו נבדקים לפני שצורבים אותם שוב
    body = inspect.getsource(media._burn_parallel)
    assert "piece.exists()" in body, "אין דילוג על קטע קיים"
    assert "shutil.rmtree" in body

    calls = {"parallel": 0, "single": 0}

    async def parallel(*a, **k):
        calls["parallel"] += 1
        raise media.FFmpegError("ההרכבה נכשלה")

    async def single(*a, **k):
        calls["single"] += 1
        return Path("out.mp4")

    async def duration(_path):
        return 60 * 60.0

    saved = (media._burn_parallel, media._burn_single, media.duration_seconds)
    try:
        media._burn_parallel = parallel
        media._burn_single = single
        media.duration_seconds = duration
        out = asyncio.run(media.burn(Path("in.mp4"), Path("in.srt"),
                                     Path("out.mp4")))
    finally:
        (media._burn_parallel, media._burn_single,
         media.duration_seconds) = saved

    assert out == Path("out.mp4")
    # שני ניסיונות מקביליים: הראשון צורב, השני רק מרכיב מחדש
    assert calls["parallel"] == 2, calls
    # ורק אחרי שגם השני נכשל יורדים לתהליך יחיד
    assert calls["single"] == 1, calls


@check("קובץ מעל 2 ג'יגה עולה דרך Premium, וההמתנה של ההורדה לא חוסמת אותו")
def _premium_upload_lane():
    import inspect
    from zovexsub import botapi, botjob

    # ניתוב לפי גודל: מעל תקרת החשבון הרגיל — Premium, תמיד.
    # מתחת לתקרה הבחירה מתחלפת בתורות (ראו _upload_turns), ולכן
    # נבדק כאן שהחשבון הרגיל אכן מגיע לתורו ולא שהוא הראשון
    import tempfile
    saved_dir = config.WORK_DIR
    config.WORK_DIR = Path(tempfile.mkdtemp())
    botapi._lite = object()
    try:
        picks = {botapi.uploader(config.LITE_UPLOAD_MAX, "PREM")[1]
                 for _ in range(4)}
        big = botapi.uploader(config.LITE_UPLOAD_MAX + 1, "PREM")
    finally:
        botapi._lite = None
        config.WORK_DIR = saved_dir
    # העלאה תמיד ב-Premium: לחשבון רגיל טלגרם מגבילה מהירות העלאה
    assert picks == {"Premium"}, picks
    assert big == ("PREM", "Premium"), big

    # ובהורדה אין פיצול בכלל: Premium תמיד. חשבון ללא מנוי סופג
    # FLOOD_PREMIUM_WAIT אחרי עשרות ג'יגה, וזה הקצב שמתמוטט באמצע
    botapi._premium, botapi._lite = "PREM", object()
    try:
        for bytes_ in (1, config.LITE_UPLOAD_MAX, config.LITE_UPLOAD_MAX + 1):
            assert botapi.downloader(bytes_, "ARG") == ("PREM", "Premium"), \
                f"ההורדה של {bytes_} בייט לא עברה ב-Premium"
        # ובלי Premium מחובר, חשבון רגיל עדיף על כלום
        botapi._premium = None
        assert botapi.downloader(1, None)[1] == "רגיל"
    finally:
        botapi._premium, botapi._lite = None, None

    # תקרת המהירות שנתפסת בהורדה משביתה את מסלול החשבון להורדה בלבד.
    # אם היא תחסום גם את ההעלאה, קובץ של 3 ג'יגה פשוט לא יימסר
    assert "_account_rested" in inspect.getsource(botjob._via_storage)
    assert "_account_rested" not in (inspect.getsource(botjob._relay_video) + inspect.getsource(botjob._relay_with))


@check("בקשות קבצים הולכות לכתובת ה-DC שטלגרם ייעד לקבצים")
def _media_dc():
    from types import SimpleNamespace
    from zovexsub import fastio

    def opt(**kw):
        base = dict(id=2, ip_address="general", port=443, media_only=False,
                    cdn=False, ipv6=False)
        base.update(kw)
        return SimpleNamespace(**base)

    class Client:
        _config = SimpleNamespace(dc_options=[
            opt(),
            opt(ip_address="media", media_only=True),
            opt(ip_address="cdn", media_only=True, cdn=True),
            opt(id=4, ip_address="other-dc", media_only=True),
        ])
        _use_ipv6 = False

    client = Client()
    # [MEDIA_DC] דולק כברירת מחדל, עם בדיקה מהירה ונפילה לכתובת הרגילה.
    # בודקים את ברירת המחדל בקוד ולא את הערך שרץ: בשרת אפשר לכבות
    # (TG_MEDIA_DC=0 ב-.env), וזו לא תקלה שצריכה לעצור עדכון
    assert 'TG_MEDIA_DC = _int("TG_MEDIA_DC", 1)' in Path(
        config.__file__).read_text(encoding="utf-8")
    fastio._media_bad.clear()

    saved = config.TG_MEDIA_DC
    try:
        config.TG_MEDIA_DC = 1
        # הכתובת הכללית היא הראשונה ברשימה, וזו שטלתון היה בוחר.
        # התיעוד הרשמי מחייב לשלוח קבצים לכתובת עם media_only
        chosen = fastio._media_option(client, 2)
        assert chosen is not None and chosen.ip_address == "media", chosen
        # CDN אינו מסלול שיש לנו תמיכה בו, ו-DC אחר אינו רלוונטי
        assert fastio._media_option(client, 3) is None
        # כתובת לחיבור מוסווה בלבד לא תענה ל-TcpFull — מדלגים
        Client._config = SimpleNamespace(dc_options=[
            opt(ip_address="obf", media_only=True, tcpo_only=True),
            opt(ip_address="media2", media_only=True)])
        assert fastio._media_option(client, 2).ip_address == "media2"
        # הרשימה של החשבון עצמו גוברת על זו שעל המחלקה
        client._zovex_config = SimpleNamespace(dc_options=[
            opt(ip_address="mine", media_only=True)])
        assert fastio._media_option(client, 2).ip_address == "mine"
        del client._zovex_config
        # כתובת שנכשלה לא נוסה שוב עד שתעבור ההפסקה
        fastio._media_bad[2] = time.monotonic() + 60
        assert fastio._media_option(client, 2) is None
        fastio._media_bad.clear()
        # ובלי כתובת כזו נשארים על ההתנהגות של טלתון
        Client._config = SimpleNamespace(dc_options=[opt()])
        assert fastio._media_option(client, 2) is None
        # דגל כיבוי, אם הכתובת הזאת מתנהגת רע בפועל
        Client._config = SimpleNamespace(dc_options=[
            opt(ip_address="media", media_only=True)])
        config.TG_MEDIA_DC = 0
        assert fastio._media_option(client, 2) is None
    finally:
        config.TG_MEDIA_DC = saved


@check("כתובת הקבצים: כל חיבור מאותחל ב-initConnection, ובכתובת תקועה נופלים מיד לרגילה")
def _media_dc_senders():
    # [MEDIA_DC]
    import asyncio
    from types import SimpleNamespace
    from zovexsub import fastio
    from telethon.tl import functions

    def opt(**kw):
        base = dict(id=2, ip_address="general", port=443, media_only=False,
                    cdn=False, ipv6=False, tcpo_only=False, secret=None)
        base.update(kw)
        return SimpleNamespace(**base)
    opened, inits = [], []

    class FakeSender:
        def __init__(self, key, loggers=None):
            self.auth_key = key
        async def connect(self, conn):
            self.ip = conn; opened.append(conn)
        async def send(self, req):
            inits.append((self.ip, req))
            assert isinstance(req, functions.InvokeWithoutUpdatesRequest)
            assert isinstance(req.query, functions.InvokeWithLayerRequest)
            if self.ip == "stuck":
                await asyncio.sleep(5)
        async def disconnect(self):
            pass

    class Client:
        _use_ipv6 = False
        _log = None
        _proxy = None
        _init_request = functions.InitConnectionRequest(
            api_id=1, device_model="x", system_version="x", app_version="x",
            system_lang_code="en", lang_pack="", lang_code="en", query=None)
        session = SimpleNamespace(dc_id=2, auth_key=b"k")
        def __init__(self, media_ip):
            self._zovex_config = SimpleNamespace(dc_options=[
                opt(), opt(ip_address=media_ip, media_only=True)])
            self._zovex_config_at = time.monotonic()
        async def _get_dc(self, dc_id):
            return opt()
        def _connection(self, ip, port, dc, loggers=None, proxy=None):
            return ip
    saved = (fastio.MTProtoSender, config.TG_MEDIA_INIT_TIMEOUT, config.TG_MEDIA_DC)
    fastio.MTProtoSender = FakeSender
    config.TG_MEDIA_INIT_TIMEOUT, config.TG_MEDIA_DC = 0.05, 1
    fastio._media_bad.clear()
    try:
        got = asyncio.run(fastio._open_senders(Client("media"), 2, 3, media_ok=True))
        assert len(got) == 3 and opened == ["media"] * 3, opened
        assert [ip for ip, _ in inits] == ["media"] * 3
        assert 2 in fastio._media_live
        # העלאה (media_ok=False) נשארת בכתובת הרגילה ובלי שום שינוי
        fastio._media_live.clear()
        opened.clear(); inits.clear()
        asyncio.run(fastio._open_senders(Client("media"), 2, 2))
        assert opened == ["general"] * 2 and not inits
        # כתובת שלא עונה: בדיקה אחת קצרה, ואז הכול ברגילה
        opened.clear(); inits.clear()
        got = asyncio.run(fastio._open_senders(Client("stuck"), 2, 3, media_ok=True))
        assert len(got) == 3 and opened == ["stuck", "general", "general", "general"], opened
        assert fastio._media_bad.get(2, 0) > time.monotonic()
        assert 2 not in fastio._media_live
    finally:
        fastio.MTProtoSender, config.TG_MEDIA_INIT_TIMEOUT, config.TG_MEDIA_DC = saved
        fastio._media_bad.clear(); fastio._media_live.clear()


@check("מרווח הבהוב בין כתוביות נסגר לשני פריימים, כחוק התזמון")
def _close_gaps():
    fps = 24.0
    frame = 1.0 / fps

    def cue(start, end, text="שלום"):
        return srt.Cue(index=1, start=start, end=end, text=text)

    # מרווח של 8 פריימים — בתוך הטווח האסור, נסגר לשניים
    cues = [cue(1.0, 2.0), cue(2.0 + 8 * frame, 4.0)]
    assert srt.close_gaps(cues, fps) == 1
    assert abs((cues[1].start - cues[0].end) - 2 * frame) < 1e-6

    # מרווח של שני פריימים בדיוק — כבר תקין, לא נוגעים
    cues = [cue(1.0, 2.0), cue(2.0 + 2 * frame, 4.0)]
    assert srt.close_gaps(cues, fps) == 0

    # מרווח של שנייה שלמה — זמן אמיתי לחזור לתמונה, נשאר
    cues = [cue(1.0, 2.0), cue(3.0, 4.0)]
    assert srt.close_gaps(cues, fps) == 0
    assert cues[0].end == 2.0

    # והארכה שתעבור את האורך המרבי אינה נעשית
    long_end = config.SRT_MAX_DURATION + 0.9
    cues = [cue(0.0, long_end), cue(long_end + 8 * frame, long_end + 2)]
    assert srt.close_gaps(cues, fps) == 0, "הכתובית הוארכה מעל המרבי"

    # ההתחלה של הכתובית הבאה לא זזה אף פעם — היא על פריים האודיו
    cues = [cue(1.0, 2.0), cue(2.2, 4.0)]
    srt.close_gaps(cues, fps)
    assert cues[1].start == 2.2


@check("סט חיבורים שמת כולו חוזר קטן יותר, ולא באותו גודל")
def _revival_shrinks():
    import inspect
    from zovexsub import fastio

    body = inspect.getsource(fastio._parallel_download)
    assert "room = max(2, workers >> revivals)" in body, \
        "ההחייאה פותחת שוב את אותו מספר חיבורים"

    # חצי בכל סבב, ולעולם לא מתחת לשניים: חיבור אחד הוא כבר
    # המסלול האיטי, ואין טעם ליפול לשם דרך המסלול המהיר
    workers = 16
    rounds = [max(2, workers >> n) for n in (1, 2, 3, 4, 5)]
    assert rounds == [8, 4, 2, 2, 2], rounds


@check("תקרת ה-bitrate חסומה, וסרטון קצר לא מפיל את הצריבה")
def _bitrate_cap_clamped():
    # 26 שניות הפילו צריבה בשרת: bufsize של 2,292,270k, מעל התקרה של
    # מספר שלם 32 ביט, ו-ffmpeg דחה את האפשרות
    for seconds in (1.0, 5.0, 26.0, 60.0, 3600.0):
        cap = media._bitrate_cap(seconds)
        assert cap >= 300, (seconds, cap)
        assert cap <= config.BITRATE_CAP_MAX, (seconds, cap)
        # זה האילוץ האמיתי: bufsize הוא פי שתיים, והוא חייב להיכנס
        # במספר שלם 32 ביט כשהוא מוכפל ב-1000 על ידי ffmpeg
        assert cap * 2 * 1000 < 2 ** 31, (seconds, cap)

    # אורך לא ידוע נשאר בלי תקרה בכלל, כמו קודם
    assert media._bitrate_cap(0) == 0
    assert media._bitrate_cap(-1) == 0

    # וסרט שלם מקבל תקרה נמוכה מזו של סרטון קצר: החלוקה לפי האורך
    # עדיין עובדת, והחסימה לא השטיחה את כולם לאותו מספר
    assert media._bitrate_cap(2.5 * 3600) <= media._bitrate_cap(60.0)


@check("המסירה עוברת בחשבון לכל גודל, והבוט נשאר גיבוי")
def _upload_via_account():
    import inspect
    from zovexsub import botjob

    body = inspect.getsource(botjob._burn_now)
    # מסלול אחד לכל הגדלים: שני מסלולים לאותה פעולה הם שני מקומות
    # שבהם משהו יכול להישבר, וזה בדיוק מה שקרה
    assert "config.UPLOAD_VIA_ACCOUNT or big" in body, \
        "המסירה עדיין מתפצלת לפי גודל בלבד"
    assert config.UPLOAD_VIA_ACCOUNT == 1, config.UPLOAD_VIA_ACCOUNT
    # והבוט נשאר כגיבוי אמיתי, ולא נחסם
    assert "נופלים לבוט" in body, "אין נפילה חזרה לבוט"
    # אבל מעל תקרת הבוט אין גיבוי, ולכן שם זו שגיאה ולא נפילה
    assert "not relayed and big" in body, "מעל התקרה חייב להיכשל בקול"


@check("תיקון האותיות הזרות חסום בזמן, ומזיז את המסך בינתיים")
def _repair_bounded():
    import asyncio
    import inspect
    from zovexsub import hebrew

    # התקרה נמצאת בעוזר, כי הפיצול לשתי קבוצות יושב בפונקציה שמעליו
    body = (inspect.getsource(hebrew.repair_foreign)
            + inspect.getsource(hebrew._repair_batch))
    # פסק הזמן הפנימי של ג'ימיני הוא 300 שניות לניסיון, על פני כמה
    # מפתחות. בלי תקרה משלנו זה רבע שעה חוקית בלי שהמסך יזוז
    assert "config.REPAIR_TIMEOUT" in body, "אין תקרת זמן לשלב"
    assert "asyncio.wait_for" in body
    assert "pulse.cancel()" in body, "הדופק אינו נעצר"
    assert config.REPAIR_TIMEOUT <= 300, config.REPAIR_TIMEOUT

    # ובפועל: קריאה שתקועה מחזירה את השורות כמו שהן, ולא מפילה
    # את הסרט ולא תולה אותו
    saved = (hebrew.gemini.ask_json, config.REPAIR_TIMEOUT)
    seen = []

    async def never(*a, **k):
        await asyncio.sleep(30)

    async def step(text, _frac):
        seen.append(text)

    lines = ["שלום", "hello שלום"]
    try:
        hebrew.gemini.ask_json = never
        config.REPAIR_TIMEOUT = 0.2
        out = asyncio.run(hebrew.repair_foreign(
            [hebrew.Segment(index=0, start=0.0, end=1.0, text="x")] * 2,
            list(lines), [1], step))
    finally:
        hebrew.gemini.ask_json, config.REPAIR_TIMEOUT = saved

    assert out == lines, out


@check("כתובית שלא נכנסת בשתי שורות מפוצלת לשתיים, ולא מקבלת שורה שלישית")
def _split_overlong():
    fps = 24.0
    frame = 1.0 / fps
    long_text = " ".join(["מילה"] * 40)

    cue = srt.Cue(index=1, start=10.0, end=18.0, text=long_text)
    assert srt.wrap(cue.text).count("\n") >= 2, "הטקסט אמור לחרוג"

    cues = [cue]
    assert srt.split_overlong(cues, fps) == 1
    # כמה שצריך, לא בהכרח שתיים: טקסט ארוך מאוד אינו נכנס בשתי
    # כתוביות של שתי שורות
    assert len(cues) >= 2

    # אף כתובית לא נשארת עם שלוש שורות
    for one in cues:
        assert srt.wrap(one.text).count("\n") < config.SRT_MAX_LINES, one.text

    # הטקסט נשמר במלואו, ושום מילה לא נבלעה
    assert " ".join(c.text.replace("\n", " ") for c in cues).split() == \
        long_text.split()

    # הזמנים לא חורגים מהמקור, ויש מרווח תקין ביניהן
    assert cues[0].start == 10.0 and cues[-1].end == 18.0
    for before, after in zip(cues, cues[1:]):
        assert abs((after.start - before.end) - 2 * frame) < 1e-6
    for one in cues:
        assert one.end - one.start >= config.SRT_MIN_DURATION, one

    # והמספור רץ מחדש, אחרת הקובץ שבור
    assert [c.index for c in cues] == list(range(1, len(cues) + 1))

    # כתובית קצרה מדי לפיצול נשארת כמו שהיא — עדיף שלוש שורות
    # מאשר שתי כתוביות שמהבהבות
    tight = [srt.Cue(index=1, start=0.0, end=1.2, text=long_text)]
    assert srt.split_overlong(tight, fps) == 0
    assert len(tight) == 1

    # וכתובית תקינה אינה נגעת כלל
    fine = [srt.Cue(index=1, start=0.0, end=3.0, text="שלום לך")]
    assert srt.split_overlong(fine, fps) == 0


@check("שורה שלא תורגמה ונשארה בשפה זרה נתפסת, גם בלי עברית לידה")
def _foreign_detector():
    from zovexsub import cleanup

    # המקרה שמתרגם מקצועי מצא בפלט: קטעים שלמים בסינית. קודם הגלאי
    # דרש שתהיה גם עברית באותה שורה, ולכן שורה שכולה סינית עברה בשקט
    for text in ("他说你好", "こんにちは", "안녕하세요",
                 "Привет", "Γειά σου", "مرحبا"):
        assert cleanup.has_foreign(text), text
        assert cleanup.has_foreign(f"שלום {text} לך"), text

    # עברית נקייה עוברת, וגם לטינית: שמות ומותגים לגיטימיים בכתובית
    for text in ("שלום לך", "שלום OK גמור", "נתניה 2026", "דוד ג'ונס"):
        assert not cleanup.has_foreign(text), text

    # והאיתור ברמת הרשימה מחזיר את המיקומים הנכונים
    lines = ["שלום", "他说", "בסדר", "Привет"]
    assert cleanup.foreign_lines(lines) == [1, 3]


@check("הקטעים נחתכים על גבולות פריימים, ולא סוחפים את הקול")
def _frame_aligned_segments():
    import inspect

    body = inspect.getsource(media._burn_parallel)
    assert "frames // segments" in body, "החיתוך אינו על גבולות פריימים"
    assert "index == segments - 1" in body, "הקטע האחרון אינו לוקח את השארית"

    # החשבון עצמו, על קצבים ואורכים אמיתיים. נמדד ב-ffmpeg לפני
    # התיקון: ביקשנו 7.500 וקיבלנו 7.5075 — 180 פריימים במקום 179.82,
    # וכל קטע גדל. האודיו נלקח מהמקור שלם, ולכן הווידאו נגרר אחריו
    for fps in (24000 / 1001, 25.0, 30000 / 1001, 24.0):
        for duration in (1891.0, 7200.5, 3600.25):
            for segments in (4, 8, 12, 18):
                step = 1.0 / fps
                frames = round(duration * fps)
                per = frames // segments
                span = per * step
                # כל קטע הוא מספר שלם של פריימים — אין מה לעגל
                assert abs(span * fps - round(span * fps)) < 1e-6, (fps, span)

                # והקטעים מכסים את הסרט במדויק, בלי חור ובלי חפיפה
                spans = [span] * (segments - 1)
                spans.append(duration - span * (segments - 1))
                assert abs(sum(spans) - duration) < 1e-6, (fps, duration)
                assert spans[-1] > 0, (fps, duration, segments)


@check("עטיפת הווידאו נשלחת במלוא הרזולוציה בשני מסלולי ההעלאה")
def _full_resolution_cover():
    import inspect
    from zovexsub import botjob, localbot

    # שורש הטשטוש: נשמרה רק הגרסה המוקטנת ל-320 פיקסלים, והמקור נזרק.
    # בזמן ההעלאה כבר לא היה מה לשלוח באיכות גבוהה
    intake = inspect.getsource(botjob.take_cover)
    assert "shutil.copy2" in intake, "התמונה המקורית אינה נשמרת"
    assert "_cover_full" in intake

    # מסלול החשבון: video_cover מקבל InputPhoto ואינו כפוף לתקרת
    # 320 הפיקסלים שחלה על thumbnail
    relay = (inspect.getsource(botjob._relay_video) + inspect.getsource(botjob._relay_with))
    assert "video_cover" in relay, "מסלול החשבון אינו שולח עטיפה מלאה"
    assert "InputMediaUploadedPhoto" in relay, "העטיפה אינה מועלית כתמונה"
    # וכשל בשדה הזה אינו שווה סרט שלא נמסר אחרי ארבעים דקות צריבה
    assert "ממשיכים עם תצוגה מקדימה רגילה" in relay, "אין נפילה רכה"

    # מסלול הבוט: cover נוסף ב-Bot API 8.3, ושרת ישן ידחה אותו
    assert "cover" in inspect.signature(localbot.send_video).parameters
    sender = inspect.getsource(localbot.send_video)
    assert 'fields.pop("cover")' in sender, "אין שליחה חוזרת בלי cover"

    # והמוקטנת נשארת בכל מקרה: היא התצוגה המקדימה ברשימת הצ'אטים
    assert "thumbnail" in sender
    assert config.THUMB_MAX <= 320, config.THUMB_MAX


@check("התקדמות ההעלאה האמיתית אינה נדרסת בידי הדופק הכללי")
def _upload_progress_not_clobbered():
    import inspect
    from zovexsub import botjob

    body = inspect.getsource(botjob._burn_now)
    # הדופק נוצר רק במסלול הבוט. במסלול החשבון יש בייטים אמיתיים,
    # והדופק דרס אותם כל כמה שניות בהודעה כללית — שגם אינה נכונה,
    # כי "דרך השרת המקומי" נאמר בזמן שהמסירה עוברת בחשבון
    assert "pulse = None" in body, "הדופק עדיין מופעל תמיד"
    spot = body.index("if not relayed:\n                pulse = asyncio")
    assert spot > body.index("_relay_video("), \
        "הדופק נוצר לפני שידוע אם מסלול החשבון הצליח"
    assert "if pulse is not None:" in body, "ביטול הדופק יקרוס כשאין דופק"

    # ומסלול החשבון באמת מדווח כמה מתוך כמה, ולא רק אחוז
    relay = (inspect.getsource(botjob._relay_video) + inspect.getsource(botjob._relay_with))
    assert "/{total / 1048576" in relay or "מתוך" in relay, \
        "אין דיווח של כמה מתוך כמה"


@check("תמונה וכתוביות נדרשות בתור, ולא שתיהן פתוחות בבת אחת")
def _sequential_requests():
    import inspect
    from zovexsub import botjob

    start = inspect.getsource(botjob.run)
    # כשגם תמונה וגם קובץ כתוביות נדרשים, הפתיחה אומרת שזה שלב 1
    assert "שלב 1 מתוך 2" in start, "אין סימון תור בפתיחה"
    assert 'both = choice.cover == "כן" and _brings_own(choice)' in start
    # והתור תקף לשני המסלולים שבהם המשתמש שולח קובץ: "צרוב כמו
    # שהוא" ו"תרגם לעברית". קודם נבדק כאן טקסט מדויק עם "own"
    # בלבד, והמסלול השלישי היה נופל בין הכיסאות

    class _Pick:
        def __init__(self, source):
            self.source = source

    assert botjob._brings_own(_Pick("own"))
    assert botjob._brings_own(_Pick("translate"))
    assert not botjob._brings_own(_Pick("make"))
    assert not botjob._brings_own(_Pick(""))

    # ולא מבקשים כתוביות בזמן שהתמונה עדיין חסרה
    assert "if int(chat_id) in _cover_wait:" in start, \
        "הבקשה לכתוביות יוצאת גם כשהתמונה עוד לא הגיעה"

    # ומיד כשהתמונה מגיעה, מגיעה הבקשה הבאה בתור
    intake = inspect.getsource(botjob.take_cover)
    assert "שלב 2 מתוך 2" in intake, "אין שרשור לבקשה הבאה"
    assert "if chat in _waiting" in intake

    # וכשאין כתוביות בכלל, ההודעה נשארת פשוטה ובלי מספור שלבים
    assert "היא תהיה " in intake


@check("בכל הודעה כתוב מה נדרש מהמשתמש עכשיו")
def _what_now_banner():
    from zovexsub import botjob

    chat = 987654
    saved = (set(botjob._cover_wait), dict(botjob._waiting))
    try:
        botjob._cover_wait.clear()
        botjob._waiting.clear()

        # כשלא מחכים לכלום אין באנר: שורה כזאת בכל עדכון היא רעש
        assert botjob._banner(chat) == ""

        # ממתינים לתמונה, ואחריה גם קובץ כתוביות — שניהם נאמרים,
        # בסדר, וברור מה עכשיו ומה אחר כך
        botjob._cover_wait.add(chat)
        botjob._waiting[chat] = None
        now = botjob._banner(chat)
        assert "עכשיו: שלח לי את התמונה" in now, now
        assert "אחר כך" in now and "כתוביות" in now, now

        # התמונה הגיעה, ההורדה עדיין רצה: אומרים שנבקש בהמשך
        botjob._cover_wait.discard(chat)
        waiting = botjob._banner(chat)
        assert "ברגע שההורדה תסתיים" in waiting, waiting

        # ההורדה הסתיימה: עכשיו באמת צריך את הקובץ
        botjob._waiting[chat] = Path("video.mp4")
        ready = botjob._banner(chat)
        assert "עכשיו: שלח לי את קובץ הכתוביות" in ready, ready

        # והבאנר באמת נדבק לכל הודעה, ולא רק קיים כפונקציה
        import inspect
        assert "_banner(self.chat_id)" in inspect.getsource(botjob.Screen.show)
    finally:
        botjob._cover_wait.clear()
        botjob._cover_wait.update(saved[0])
        botjob._waiting.clear()
        botjob._waiting.update(saved[1])


@check("נקודה בודדת אינה כתובית ואינה קרדיט")
def _no_stray_dot():
    import inspect

    # כתובית שכל תוכנה סימן פיסוק יורדת, והמספור רץ מחדש
    cues = [srt.Cue(index=1, start=0.0, end=2.0, text="."),
            srt.Cue(index=2, start=3.0, end=5.0, text="שלום"),
            srt.Cue(index=3, start=6.0, end=8.0, text=" - "),
            srt.Cue(index=4, start=9.0, end=11.0, text="מה נשמע")]
    assert srt.drop_blank(cues) == 2
    assert [c.text for c in cues] == ["שלום", "מה נשמע"]
    assert [c.index for c in cues] == [1, 2]

    # טקסט אמיתי עם פיסוק נשאר, וגם מספרים לבדם
    keep = [srt.Cue(index=1, start=0.0, end=2.0, text="...טוב"),
            srt.Cue(index=2, start=3.0, end=5.0, text="1948")]
    assert srt.drop_blank(keep) == 0

    # והניקוי באמת רץ בשרשרת, ולא רק קיים כפונקציה
    assert "drop_blank(cues)" in inspect.getsource(srt.build_cues)

    # אותו כלל בקרדיט: חלק בלי אות או ספרה אינו קרדיט
    assert "any(ch.isalnum() for ch in part)" in \
        inspect.getsource(media.credit_file)


@check("‏503 מג'ימיני מקבל סבב נוסף, ולא מפיל תרגום באמצע")
def _gemini_retries_5xx():
    from zovexsub import gemini

    # זו ההודעה המדויקת שהפילה עבודה אחרי 35% מתוך 1602 שורות
    crash = "כל המודלים נכשלו — gemini-flash-lite-latest: HTTP 503"
    assert gemini._transient(crash), "‏503 עדיין נחשב סופי"

    # כל ה-5xx, לא רק 503
    for code in (500, 502, 503, 504, 529):
        assert gemini._transient(f"model: HTTP {code}"), code

    # מה שהיה מזוהה קודם ממשיך להיות מזוהה
    assert gemini._transient("כל המודלים במכסה לדקה")
    assert gemini._transient("המודל עמוס")

    # ושגיאה אמיתית נשארת סופית: אין טעם לנסות שוב מפתח פסול
    for final in ("Gemini HTTP 400: bad request",
                  "מפתח לא תקין", "HTTP 404: model not found"):
        assert not gemini._transient(final), final

    # והתנאי באמת בשימוש בשרשרת, ולא רק קיים
    import inspect
    assert "_transient(str(exc))" in inspect.getsource(gemini._call)


@check("חלון תרגום שנכשל אינו מפיל את הסרט, והמקור נשמר במקומו")
def _window_failure_survives():
    import inspect
    from zovexsub import hebrew

    body = inspect.getsource(hebrew._translate_all)
    # נמדד בשרת: "לא התקבל JSON תקין מ-Gemini" על חלון בודד הרג את
    # כל התרגום, אחרי ש-1056 מתוך 1606 שורות כבר תורגמו
    assert "return_exceptions=True" in body, "חלון שנכשל עדיין מפיל הכל"

    # מה שנשאר ריק מקבל את שורת המקור, ולא נמחק
    assert "out[index] = segments[index].text" in body, "אין גיבוי למקור"

    # אבל כשכל החלונות נכשלו אין סרט, וכישלון שקט גרוע מהודעה ברורה
    assert "if len(broken) == len(starts):" in body, \
        "כישלון מלא עובר בשקט"
    assert "raise broken[0]" in body

    # והכישלונות נרשמים, אחרת סרט חלקי נראה כמו סרט תקין
    assert "חלונות תרגום נכשלו" in body


@check("קטעים נשמרים רק כשתוכנית החיתוך זהה, אחרת מתחילים נקי")
def _segment_plan_guard():
    import inspect

    body = inspect.getsource(media._burn_parallel)
    # הדילוג על קטע קיים הניח שהקטעים שייכים לאותה תוכנית ולא בדק.
    # בשרת נמדדו קטעים של 239.9 מול תוכנית שמחפשת 119.9 — 48 מתוך
    # 49 נצרבו מחדש, והמשתמש ראה צריבה שלמה מתחילה מאפס
    assert 'card = work / "plan.json"' in body, "אין תוכנית שמורה"
    assert '"segments": segments' in body and '"span": round(span, 3)' in body

    # הקטעים הם וידאו עם כתוביות כבר צרובות בתוכו, ולכן הטביעה
    # חייבת לכלול גם את קובץ הכתוביות ואת הסגנון. המסלול המיידי
    # משתמש באותה תיקיית עבודה של יצירת הכתוביות, ורק בו אפשר
    # לפגוש קטעים משיוט קודם — זה ההבדל מול צריבה נפרדת
    assert '"srt": subtitles' in body, "הכתוביות אינן בטביעת התוכנית"
    assert '"style": repr(style)' in body, "הסגנון אינו בטביעת התוכנית"
    assert '"profile": profile or ""' in body, "הפרופיל אינו בטביעה"
    assert "shutil.rmtree(work, ignore_errors=True)" in body, \
        "תוכנית שונה אינה מנקה את הקטעים הישנים"

    # והבדיקה קודמת לשימוש בקטעים, אחרת היא חסרת ערך
    assert body.index('card = work / "plan.json"') < body.index("piece.exists()")

    # שיתוף קטעים מותר רק בתוך אותה צריבה, ולעולם לא בין עבודות:
    # המסלול המיידי רץ בתיקיית העבודה של יצירת הכתוביות, וקטע
    # משיוט קודם נושא בתוכו תזמונים וסגנון ישנים
    assert "reuse: bool = False" in inspect.signature(
        media._burn_parallel).__str__().replace("'", "") or \
        "reuse" in inspect.signature(media._burn_parallel).parameters
    assert "if not reuse:" in body, "ניסיון ראשון אינו מתחיל נקי"
    caller = inspect.getsource(media.burn)
    assert "reuse=attempt > 1" in caller, \
        "הניסיון הראשון מקבל רשות להשתמש בקטעים ישנים"

    # הקבצים שנמחקו יחד עם התיקייה נוצרים מחדש
    after = body[body.index("shutil.rmtree(work, ignore_errors=True)"):]
    assert "marked = rtl_copy(srt)" in after[:400], "הכתוביות לא נוצרו מחדש"
    assert "credit = credit_file(work, top_bar)" in after[:400], "הקרדיט לא נוצר מחדש"


@check("הרכבה שנכשלה מנסה דרך חיבור שנייה, ולא צורבת הכל מחדש")
def _assembly_second_route():
    import inspect

    body = inspect.getsource(media._burn_parallel)
    # הקטעים נצרבו ותקינים. ליפול מכאן לתהליך יחיד זה לצרוב ארבעים
    # דקות מחדש בגלל שלב חיבור שנמשך דקות
    assert "async def through_ts()" in body, "אין דרך חיבור שנייה"
    assert "concat:" in body, "אין שרשור דרך פרוטוקול concat"
    assert "mpegts" in body

    # מסנן הביטסטרים נבחר לפי הקודק בפועל, אחרת ה-TS יוצא פגום
    assert "hevc_mp4toannexb" in body and "h264_mp4toannexb" in body

    # והדרך השנייה נכנסת רק אחרי שהראשונה נכשלה
    first = body.index("await assemble_and_check(demuxer)")
    second = body.index("await assemble_and_check(through_ts)")
    assert first < second, "הדרך השנייה רצה לפני המהירה"
    assert "except (FFmpegError, OSError)" in body[first:second]

    # והאימות חייב להיות בתוך הניסיון, לא אחריו: ffmpeg מסיים בקוד
    # אפס ומפיק קובץ שאיבד כמעט את כל הפריימים — נמדד בשרת כ"קצב
    # הפריימים בפלט 0.490 במקום 24.000". כשהאימות היה מחוץ ל-try,
    # דרך החיבור השנייה לא רצה אף פעם בדיוק במקרה שבשבילו נבנתה
    inner = inspect.getsource(media._burn_parallel)
    start = inner.index("async def assemble_and_check")
    end = inner.index("try:", start)
    assert "_verify(dst, duration, fps)" in inner[start:end], \
        "האימות מחוץ לניסיון — הדרך השנייה לא תרוץ על פלט פגום"

    # והמשתמש רואה שמשהו השתנה, ולא מסך שנתקע על "מרכיב"
    assert "מרכיב בדרך אחרת" in body


@check("חשבון המשתמש אינו מגיב בעצמו, והבוט ממשיך לעבוד")
def _userbot_silent():
    import inspect
    from zovexsub import bot as botmain

    # החשבון הפרטי שותק לחלוטין — לא בשיחות, לא בקבוצות ולא בהודעות
    # השמורות. זהו חשבון אישי, והמסלול הזה התפרץ לשיחות עם חברים
    assert config.USERBOT_TRIGGER == 0, config.USERBOT_TRIGGER
    guard = inspect.getsource(botmain.on_message)
    assert "if not config.USERBOT_TRIGGER:" in guard, "אין מתג כיבוי"
    # והיציאה היא הדבר הראשון, לפני כל קריאה או ניתוב
    assert guard.index("USERBOT_TRIGGER") < guard.index("clean(event.raw_text)")

    # והמסלול של @zooigrmbot נפרד לגמרי — רישום אחר, התקנה אחרת
    launch = inspect.getsource(botmain.main) if hasattr(botmain, "main") \
        else inspect.getsource(botmain)
    assert "botjob.install()" in launch, "מסלול הבוט לא מותקן"
    assert "add_event_handler(on_message" in launch, \
        "הרישום של חשבון המשתמש אינו נפרד"


@check("הסשן הראשי נטען גם ממחרוזת, ולא רק מקובץ")
def _main_session_from_string():
    import inspect
    from zovexsub import bot as botmain, botapi

    # קובץ סשן מתבטל ברגע שמנתקים את ההתחברות מהאפליקציה. טלתון מבקש
    # אז מספר טלפון, בשירות אין מסוף, נזרק EOFError, ו-Restart=always
    # הופך את זה ללולאת קריסה שבה הבוט "מתחבר" כל 11 שניות בלי להגיב
    assert hasattr(config, "TG_STRING"), "אין תמיכה במחרוזת לחשבון הראשי"

    body = inspect.getsource(botmain.main)
    assert "config.TG_STRING" in body, "המחרוזת אינה נקראת"
    assert "botapi._string_session(config.TG_STRING)" in body, \
        "המחרוזת אינה עוברת דרך הנרמול שסולח לטעויות העתקה"
    # מחרוזת גוברת על קובץ, ולא להפך
    assert body.index("config.TG_STRING") < body.index("else config.TG_SESSION")

    # והנרמול באמת סולח לשורה שהועתקה כולה, כולל שם המשתנה
    cleaned = botapi._string_session.__doc__ or ""
    assert "TG_STRING_LITE" in cleaned or "שם" in cleaned

    # וסשן שבוטל אומר זאת במפורש, במקום EOFError סתום שחוזר כל 11
    # שניות ומשאיר בוט שלא מגיב בלי שום הסבר
    assert "is_user_authorized()" in body, "אין בדיקת הרשאה לפני start"
    assert "אינו מורשה" in body, "השגיאה אינה מסבירה מה קרה"
    assert "mksession.py" in body, "השגיאה אינה אומרת מה לעשות"
    assert body.index("is_user_authorized()") < body.index("await client.start()")


@check("חלק שנכשל בהעלאה אינו מפיל אותה, וההעלאה ממשיכה באותו קובץ")
def _upload_survives_part_failure():
    import inspect
    from zovexsub import fastio

    body = inspect.getsource(fastio._parallel_upload)
    # נמדד בשרת: שלושה חלקים שלא נענו הפילו 80 אחוז מהעלאה של 779MB,
    # והקובץ עלה מאפס דרך טלתון
    assert "return_exceptions=True" in body, "חלק שנכשל עדיין מפיל הכל"
    # החלק שנכשל חוזר לתור, ולכן יש מה להמשיך
    assert "queue.put_nowait(index)" in inspect.getsource(fastio._parallel_upload)
    # ואותו file_id נשמר — זו אותה העלאה, לא חדשה
    assert body.count("file_id = ") == 1, "file_id נוצר יותר מפעם אחת"
    assert body.index("file_id = ") < body.index("return_exceptions=True")

    # סט חיבורים שמת חוזר קטן יותר, כמו בהורדה
    assert "workers >> (revival + 1)" in body, "אותו מספר חיבורים חוזר"
    # ורק אחרי שהסבבים נגמרו נופלים חזרה
    assert "נופלים חזרה" in body


@check("מעבר אחרון לפני הכתיבה חוסם כתוביות פגומות")
def _finalize_gate():
    # נמדד על קובץ אמיתי שנמסר למשתמש, 1778 כתוביות: אחת עם סוף לפני
    # התחלה, חמש מתחת למינימום, 14 מעל המקסימום, 31 שורות מעל 42 תווים
    # ושמונה בנות שלוש שורות. כולן עברו את כל הבדיקות שבדרך, כי אלה
    # רצו לפני השלבים ששברו אותן
    def cue(start, end, text):
        return srt.Cue(index=1, start=start, end=end, text=text)

    cues = [
        cue(1.0, 0.98, "סוף לפני התחלה"),          # הפוכה
        cue(5.0, 5.20, "קצרה מדי"),                 # מתחת למינימום
        cue(10.0, 25.0, "ארוכה מדי"),               # מעל המקסימום
        cue(30.0, 33.0, "א\nב\nג"),                 # שלוש שורות קצרות
        cue(40.0, 43.0, "מילה " * 12),              # שורה רחבה מדי
    ]
    srt.finalize(cues, 23.976)

    for one in cues:
        assert one.end > one.start, one
        span = one.end - one.start
        assert span >= config.SRT_MIN_DURATION - 1e-6, (one.index, span)
        assert span <= config.SRT_MAX_DURATION + 1e-6, (one.index, span)
        assert one.text.count("\n") < config.SRT_MAX_LINES, one.text
        for line in one.text.split("\n"):
            assert len(line) <= config.SRT_MAX_CHARS_PER_LINE, line

    # אין חפיפות, והמספור רץ מחדש
    for before, after in zip(cues, cues[1:]):
        assert after.start >= before.end, (before.index, after.index)
    assert [c.index for c in cues] == list(range(1, len(cues) + 1))

    # ושבירה קיימת נשמרת כשהיא חוקית — שתי שורות עוברות כמו שהן
    two = [cue(0.0, 3.0, "שורה ראשונה\nשורה שנייה")]
    srt.finalize(two, 23.976)
    assert two[0].text == "שורה ראשונה\nשורה שנייה", two[0].text


@check("שגיאה עם סוגריים משולשים אינה מבריחה את ההודעה")
def _html_escaped_errors():
    import inspect
    from zovexsub import localbot

    # נמדד אצל המשתמש: שגיאת רשת שהכילה "<HTTPError...>" חזרה כ-
    # "can't parse entities: Unsupported start tag httperror",
    # והסיבה האמיתית לא הגיעה אליו מעולם
    out = localbot.code("<HTTPError 403> a & b")
    assert "&lt;HTTPError 403&gt;" in out, out
    assert "&amp;" in out, out
    assert out.startswith("<code>") and out.endswith("</code>")

    # ואין יותר הזרקה ישירה של טקסט שגיאה לתוך HTML
    body = inspect.getsource(__import__("zovexsub.botjob", fromlist=["x"]))
    assert "<code>{" not in body, "טקסט שגיאה עדיין נדחף ל-HTML בלי בריחה"

    # רשת ביטחון: הודעה שנדחתה בגלל עיצוב נשלחת בלי עיצוב, כי הודעת
    # שגיאה שנעלמת גרועה מהודעה בלי הדגשה
    sender = inspect.getsource(localbot.say)
    assert "parse entities" in sender and 'fields.pop("parse_mode")' in sender
    editor = inspect.getsource(localbot.edit)
    assert "parse entities" in editor and 'fields.pop("parse_mode")' in editor


@check("קישור שאינו יוטיוב מקבל כותרות דפדפן, ויוטיוב לא")
def _browser_headers():
    import inspect
    from zovexsub import fetch

    # נמדד אצל המשתמש: קישור m3u8 שעבד בכל דפדפן חזר כאן עם
    # "HTTP Error 403: Forbidden". ‏yt-dlp שולח User-Agent משלו
    # ואינו שולח Referer כלל, ורוב ה-CDN בודקים בדיוק את השניים
    link = "https://s1.cdnmvs.online/abc/videos_new/1080.mp4/index-v1-a1.m3u8"
    args = fetch._browser_args(link)
    assert "--user-agent" in args, args
    assert "--referer" in args, args
    # ה-Referer נגזר מהקישור עצמו כשלא הוגדר אחר
    assert "https://s1.cdnmvs.online/" in args, args

    # ביוטיוב לא נוגעים בכותרות: שם ה-UA חלק מזרימת ה-PO token.
    # נבדק לפי מה שאסור להופיע, ולא לפי רשימה ריקה בדיוק — יוטיוב כן
    # מקבלת את דגל פותר האתגר, שאינו כותרת דפדפן
    for site in ("https://www.youtube.com/watch?v=x",
                 "https://youtu.be/x",
                 "https://www.youtube-nocookie.com/embed/x"):
        head = fetch._browser_args(site)
        assert "--user-agent" not in head, (site, head)
        assert "--referer" not in head, (site, head)

    # ושני מסלולי הקריאה ל-yt-dlp מקבלים אותן — גם בדיקת האיכויות
    # וגם ההורדה. אחרת התפריט יוצא ריק וההורדה נחסמת
    assert "_info_json(" in inspect.getsource(fetch.heights)
    assert "_browser_args(link, mode, proxy)" in inspect.getsource(
        fetch._read_info)
    assert "_browser_args(url, mode, proxy)" in inspect.getsource(fetch._ytdlp_once)

    # ואחרי 403 יש סולם: בלי כותרות בכלל, ו-Referer של כאן. נמדד אצל
    # המשתמש: קישור של כאן נכשל עם Referer של רשת ההפצה ועבר בלעדיו
    assert "--referer" not in fetch._browser_args(link, "bare")
    kan = fetch._browser_args(link, "kan")
    assert "https://www.kan.org.il/" in kan, kan
    assert fetch.HEADER_LADDER[0] == "origin"


@check("חסימת 403 מוסברת, ואפשר לנתב דרך פרוקסי")
def _blocked_link_explained():
    import inspect
    from zovexsub import fetch

    # ההודעה כשאין פרוקסי. על השרת יש FETCH_PROXY ב-.env, והבדיקה
    # נפלה שם בגלל שההודעה עם פרוקסי שונה בכוונה
    _saved = (config.FETCH_PROXY, config.FETCH_PROXY_HOSTS)
    config.FETCH_PROXY, config.FETCH_PROXY_HOSTS = "", []
    try:
        _blocked_link_explained_body(fetch, inspect)
    finally:
        config.FETCH_PROXY, config.FETCH_PROXY_HOSTS = _saved


def _blocked_link_explained_body(fetch, inspect):

    # נמדד בשרת: curl חשוף, curl עם UA של דפדפן, yt-dlp נקי ו-yt-dlp
    # עם aria2c — כולם 403. אותו קישור בדיוק עובר מטלפון סלולרי באותה
    # עיר. המסנן פועל על ה-IP, לפני שהבקשה נקראת
    said = fetch._explain("ERROR: Unable to download webpage: "
                          "HTTP Error 403: Forbidden",
                          "https://s1.cdnmvs.online/x/index-v1-a1.m3u8")
    assert "403" in said and "שרת" in said, said
    assert "לשלוח את הקובץ" in said, "אין דרך פעולה למשתמש"

    # והפרוקסי מגיע ל-yt-dlp כשהוגדר, לכל קישור — גם יוטיוב, כי
    # החסימה היא על ה-IP ולא על האתר
    saved = config.FETCH_PROXY
    try:
        config.FETCH_PROXY = "socks5://127.0.0.1:1080"
        for link in ("https://example.com/a.m3u8",
                     "https://www.youtube.com/watch?v=x"):
            args = fetch._browser_args(link)
            assert "--proxy" in args, link
            assert "socks5://127.0.0.1:1080" in args, link
        config.FETCH_PROXY = ""
        assert "--proxy" not in fetch._browser_args("https://example.com/a")
    finally:
        config.FETCH_PROXY = saved


@check("הסבר של יוטיוב אינו ניתן לקישור שאינו יוטיוב")
def _explain_scoped():
    from zovexsub import fetch

    # נמדד אצל המשתמש: קישור HLS נכשל, והבוט ענה לו על PO token
    # ועוגיות של יוטיוב — ושלח אותו לרדוף אחרי פתרון שאינו קשור
    noise = "ERROR: Sign in to confirm you are not a bot"
    other = fetch._explain(noise, "https://zovex.duckdns.org/x.m3u8")
    assert "PO token" not in other and "יוטיוב" not in other, other

    # ועל קישור יוטיוב ההסבר נשאר
    tube = fetch._explain(noise, "https://www.youtube.com/watch?v=x")
    assert "יוטיוב" in tube, tube


@check("תקרת ההצלה חותכת לפי אורך החור ולא לפי מקומו בסרט")
def _recover_picks_longest():
    from zovexsub import stt

    # נמדד על "כוכבי הכלב": 369 חורים בסרט אחד, והחיתוך לפי זמן עצר
    # בדקה 14 — החור של 239 שניות ב-1:45 מעולם לא תומלל שוב
    gaps = [(float(i), float(i) + 1.2) for i in range(0, 300, 3)]
    gaps.append((6324.0, 6563.0))
    picked = stt.pick_gaps(gaps, 40)
    assert len(picked) == 40, len(picked)
    assert (6324.0, 6563.0) in picked, "החור הארוך ביותר נחתך"
    assert picked == sorted(picked), "הרשימה חייבת לחזור בסדר הזמנים"

    # מתחת לתקרה לא נוגעים בכלום חוץ מהמיון
    assert stt.pick_gaps([(5.0, 6.0), (1.0, 2.0)], 40) == [(1.0, 2.0), (5.0, 6.0)]


@check("קטע דיבור שמקטע תמלול רק נגע בו נחשב חור וזוכה להצלה")
def _gaps_partial_cover():
    from zovexsub import config, stt

    # מקטע התמלול נמתח 0.5 שניות לתוך קטע דיבור של עשר שניות.
    # בדרישת אפס־החפיפה הקודמת זה הכשיר את כל הקטע כמכוסה
    seg = stt.Segment(0, 24.0, 30.5, "שלום")
    speech = [(30.0, 40.0)]
    assert stt.speech_gaps([seg], speech, 1.2) == [(30.0, 40.0)]

    # קטע שמכוסה ממש אינו נחשב חור
    full = stt.Segment(0, 30.0, 39.5, "משפט שלם שנאמר כאן")
    assert stt.speech_gaps([full], speech, 1.2) == []

    # וקטע קצר מהמינימום לא נבדק בכלל
    assert stt.speech_gaps([], [(30.0, 30.5)], 1.2) == []
    assert 0.0 <= config.RECOVER_COVER <= 1.0


@check("קישור דרייב מוריד את הקובץ המקורי ולא את זרמי הנגן של גוגל")
def _drive_takes_source():
    from zovexsub import config, fetch

    # המחלץ של yt-dlp נותן ל-source רק url, ext ו-quality — בלי
    # height ובלי vcodec. התבנית הרגילה דורשת אותם, ולכן בדרייב
    # ירדו זרמי הנגן המצומצמים ולא הקובץ
    for link in ("https://drive.google.com/file/d/abc123/view",
                 "https://drive.usercontent.google.com/download?id=abc123",
                 "https://docs.google.com/uc?id=abc123"):
        assert fetch._format_for(link) == config.FETCH_FORMAT_DRIVE, link
        assert "source" in fetch._format_for(link), link

    # ובדרייב גם בחירת איכות של המשתמש אינה דורסת את זה: אין איכויות
    # לבחור מהן, יש קובץ אחד
    assert "source" in fetch._format_for(
        "https://drive.google.com/file/d/abc123/view",
        "bestvideo[height<=720]+bestaudio")

    # מחוץ לדרייב שום דבר לא משתנה
    assert fetch._format_for("https://www.youtube.com/watch?v=x") == config.FETCH_FORMAT
    assert fetch._format_for("https://example.com/a.m3u8", "bestaudio") == "bestaudio"


@check("[DRIVE] גוגל חסמה את המקור: עותק 360p לא נצרב בשקט")
def _drive_never_blurry():
    import yt_dlp
    from zovexsub import fetch, media
    link = "https://drive.google.com/file/d/abc123/view"

    def pick(names):
        """מה yt-dlp בוחר באמת, מהתבניות שדרייב מציעה"""
        every = {
            "source": dict(quality=1),
            "18": dict(width=640, height=360, vcodec="avc1", acodec="mp4a"),
            "136": dict(width=1280, height=720, vcodec="avc1", acodec="none"),
            "137": dict(width=1920, height=800, vcodec="avc1", acodec="none"),
            "140": dict(vcodec="none", acodec="mp4a")}
        with yt_dlp.YoutubeDL({"quiet": True, "simulate": True,
                               "format": fetch._format_for(link)}) as ydl:
            info = {"id": "a", "title": "t", "extractor": "GoogleDrive",
                    "extractor_key": "GoogleDrive", "webpage_url": link,
                    "formats": [dict(every[n], format_id=n, ext="mp4",
                                     url="https://x/" + n) for n in names]}
            try:
                return ydl.process_ie_result(info, download=False)["format_id"]
            except yt_dlp.utils.YoutubeDLError as exc:
                return str(exc)
    assert pick(["18", "136", "137", "140", "source"]) == "source"
    assert pick(["18", "136", "137", "140"]) == "137+140"
    for few in (["18"], ["18", "136", "140"]):
        error = pick(few)
        assert "צור עותק" in fetch._explain(error, link), error

    real = media.video_height
    with tempfile.TemporaryDirectory() as box:
        work, got = Path(box), Path(box) / "source.mp4"
        got.write_bytes(b"x")

        def said(form, height, url=link):
            async def tall(path):
                return height
            media.video_height = tall
            (work / fetch.FORMAT_FILE).write_text(form + "\n")
            return asyncio.run(fetch.drive_note(url, work, got))
        try:
            assert said("source", 1080) == ""
            assert "עותק של גוגל" in said("137+140", 800)
            assert "360p" in said("source", 360)
            assert said("18", 360, "https://example.com/a.mp4") == ""
        finally:
            media.video_height = real


@check("[THIN] מקור דחוס מאוד לא נצרב בקצב שמטשטש, ומקור רגיל נשאר בקצב שלו")
def _thin_source_keeps_its_picture():
    from zovexsub import media

    async def info(codec, width=1920, height=1080):
        return {"streams": [{"codec_type": "video", "codec_name": codec,
                             "width": width, "height": height}]}
    real, burn = media.probe, config.BURN_CODEC
    config.BURN_CODEC = ""
    ask = lambda kbps, target, *what: (
        setattr(media, "probe", lambda path: info(*what)),
        asyncio.run(media._enough_kbps(Path("x"), kbps, 1080, target)))[1]
    try:
        assert ask(390, "libx264", "h264") == 2500
        assert ask(450, "libx265", "hevc") == 1200
        # מה שכבר טוב לא משתנה
        assert ask(6000, "libx264", "h264") == 6000
        assert ask(9000, "libx264", "hevc") == 9000
        assert ask(2400, "libx265", "hevc") == 2400
        assert ask(2400, "libx264", "hevc") == 3840
        # תמונה קטנה לא מקבלת ביטים של 1080p, ורחבה כן נחשבת גדולה
        assert 400 < ask(200, "libx264", "h264", 640, 360) < 700
        assert ask(400, "libx264", "h264", 1920, 800) > 1900

        # והקצב הזה מגיע לצריבה עצמה
        async def low(video, duration=0.0):
            return 390.0
        media.probe = lambda path: info("h264")
        kept, media.source_video_kbps = media.source_video_kbps, low
        try:
            chosen = asyncio.run(media._settings_for(Path("x"), 7800, 1080, "fast"))
        finally:
            media.source_video_kbps = kept
        args = media._encoder_args(chosen, 2, 7800.0)
        assert args[args.index("-b:v") + 1] == "2500k", args
    finally:
        media.probe, config.BURN_CODEC = real, burn


@check("מכסת ההורדות של דרייב מוסברת, ולא כ\"דווח על באג\"")
def _drive_quota_explained():
    from zovexsub import fetch

    raw = ("WARNING: [GoogleDrive] Too many users have viewed or downloaded "
           "this file recently.\nERROR: [GoogleDrive] abc: No video formats "
           "found!; please report this issue on https://github.com/yt-dlp")
    said = fetch._explain(raw, "https://drive.google.com/file/d/abc/view")
    assert "מכסת" in said, said
    assert "צור עותק" in said, said
    assert "report this issue" not in said, said

    # ואותה שגיאה בלי דרייב אינה מקבלת את ההסבר הזה
    other = fetch._explain("ERROR: No video formats found!",
                           "https://example.com/a.m3u8")
    assert "מכסת" not in other, other


@check("חלון שנכשל נספר, והמונה מגיע ל-100% ולא נתקע")
def _failed_window_counts():
    import asyncio
    from zovexsub import gemini, hebrew

    # נמדד אצל המשתמש: "99% · בודק איכות 14/15 · אין תזוזה 10:26"
    # על שלב שלמעשה הסתיים. חלון שנכשל החזיר return בלי לקדם
    segments = [hebrew.Segment(i, float(i), float(i) + 1.0, f"line {i}")
                for i in range(hebrew.QUALITY_WINDOW * 3)]
    lines = [f"שורה {i}" for i in range(len(segments))]
    windows = len(range(0, len(segments), hebrew.QUALITY_WINDOW))

    seen: list[str] = []

    async def on_step(note, _fraction):
        seen.append(note)

    async def boom(*_args, **_kwargs):
        raise gemini.GeminiError("נפל")

    saved = gemini.ask_json
    gemini.ask_json = boom
    try:
        out = asyncio.run(hebrew._quality_pass(segments, lines, "", on_step))
    finally:
        gemini.ask_json = saved

    # הטקסט לא נפגע, וכל חלון דווח — גם אלה שנכשלו
    assert out == lines, "חלון שנכשל לא אמור לשנות טקסט"
    assert len(seen) == windows, f"{len(seen)} דיווחים מול {windows} חלונות"
    assert seen[-1] == f"בודק איכות {windows}/{windows}", seen[-1]


@check("רמת החשיבה נשלחת, ומודל שדוחה אותה אינו מפיל את הקריאה")
def _thinking_level_sent():
    import asyncio
    from zovexsub import config, gemini

    seen: dict = {}

    async def fake_call(model, body, **_kw):
        seen.update(body)
        return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    saved_call, saved_level = gemini._call, config.GEMINI_THINKING
    gemini._call, config.GEMINI_THINKING = fake_call, "LOW"
    try:
        asyncio.run(gemini.ask_json("sys", "user"))
    finally:
        gemini._call, config.GEMINI_THINKING = saved_call, saved_level

    # השם אומת מול ThinkingLevel ב-SDK הרשמי: thinkingConfig/thinkingLevel
    gen = seen["generationConfig"]
    assert gen["thinkingConfig"] == {"thinkingLevel": "LOW"}, gen

    # ומודל שמחזיר 400 על השדה הזה — מורידים אותו וממשיכים
    body = {"generationConfig": dict(gen)}
    assert gemini._drop_thinking(body) is True
    assert "thinkingConfig" not in body["generationConfig"]
    # פעם שנייה אין מה להוריד, ולכן לא נכנסים ללופ אין-סופי
    assert gemini._drop_thinking(body) is False


@check("לקוח ה-HTTP של ג'מיני משותף ואינו נפתח מחדש לכל קריאה")
def _gemini_client_shared():
    import asyncio
    from zovexsub import gemini

    async def twice():
        return await gemini.client(), await gemini.client()

    first, second = asyncio.run(twice())
    try:
        assert first is second, "לקוח חדש לכל קריאה = מסירת יד TLS מחדש"
    finally:
        asyncio.run(first.aclose())


@check("רצועת שמע נבחרת, וקובץ עם שתי רצועות אינו מתומלל תמיד מהראשונה")
def _audio_track_choice():
    import asyncio
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path
    from zovexsub import media

    if not shutil.which("ffmpeg"):
        return                      # בלי ffmpeg אין מה לבדוק כאן

    with tempfile.TemporaryDirectory() as box:
        work = Path(box)
        clip = work / "two.mp4"
        # שתי רצועות בתדרים שונים, מתויגות eng ו-heb
        subprocess.run([
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=160x90:r=12",
            "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000",
            "-f", "lavfi", "-i", "sine=frequency=1200:sample_rate=48000",
            "-t", "2", "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-metadata:s:a:0", "language=eng",
            "-metadata:s:a:1", "language=heb",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
            str(clip)], check=True)

        found = asyncio.run(media.audio_tracks(clip))
        assert [t["language"] for t in found] == ["eng", "heb"], found
        assert found[1]["name"] == "עברית", found[1]
        assert media.track_label(found[0]).startswith("אנגלית")

        # והחילוץ באמת שולף רצועה אחרת, ולא את אותה אחת פעמיים
        first = work / "a0.flac"
        second = work / "a1.flac"
        asyncio.run(media.extract_audio(clip, first, track=0))
        asyncio.run(media.extract_audio(clip, second, track=1))
        assert first.read_bytes() != second.read_bytes(), "אותה רצועה פעמיים"

        # רצועה שאינה קיימת נצמדת לקיימת ולא מפילה את הצריבה
        args = asyncio.run(media._audio_args(clip, 99))
        assert args and args != ["-an"], args


@check("שאלת הרצועה נבנית מהקובץ, ונשאלת רק כשיש יותר מרצועה אחת")
def _track_question():
    import inspect
    from zovexsub import botjob, botmenu

    rows = botmenu.track_keys([
        {"index": 0, "label": "אנגלית"},
        {"index": 1, "label": "עברית · Hebrew dub"},
    ])
    # כפתור לכל רצועה, ועוד שורת ביטול
    assert len(rows) == 3, rows
    assert rows[0][0][1] == "trk:0" and rows[1][0][1] == "trk:1", rows
    assert "עברית" in rows[1][0][0], rows[1]

    # רצועה בלי תווית לא מייצרת כפתור ריק
    bare = botmenu.track_keys([{"index": 0}])
    assert "רצועה 1" in bare[0][0][0], bare

    # ורק קובץ עם כמה רצועות נשאל — אחרת זו לחיצה מיותרת בכל סרטון.
    # נבדק לפי התנהגות ולא לפי מחרוזת מדויקת: הבדיקה אכפה קודם את
    # הטקסט "if len(tracks) > 1:" ונשברה כשהבלוק עבר ל-_with_track
    # עם יציאה מוקדמת, אף שההתנהגות לא השתנתה כלל
    asked: list = []
    picked: list = []

    async def fake_tracks(_source):
        return fake_tracks.answer

    async def fake_offer(chat_id, tracks, on_done):
        asked.append(tracks)

    class _Screen:
        async def show(self, *a, **k):
            pass

    async def then(track):
        picked.append(track)

    real_tracks = botjob.media.audio_tracks
    real_offer = botjob.botmenu.offer_track
    botjob.media.audio_tracks = fake_tracks
    botjob.botmenu.offer_track = fake_offer
    try:
        # המבנה זהה למה ש-audio_tracks מחזיר בפועל, אחרת הבדיקה
        # מאמתת מבנה מומצא ולא את המציאות
        one = {"index": 0, "language": "eng", "name": "אנגלית",
               "title": "", "channels": 2}
        two = {"index": 1, "language": "heb", "name": "עברית",
               "title": "דיבוב", "channels": 6}

        # רצועה אחת: ממשיכים מיד, בלי שאלה
        fake_tracks.answer = [dict(one)]
        asyncio.run(botjob._with_track(1, Path("x.mkv"), Path("/tmp"),
                                       _Screen(), then))
        assert not asked, "השאלה נשאלת גם על רצועה אחת"
        assert picked == [0], picked

        # שתיים: נשאלת, ולא ממשיכים עד שנבחר
        asked.clear(); picked.clear()
        fake_tracks.answer = [dict(one), dict(two)]
        asyncio.run(botjob._with_track(1, Path("x.mkv"), Path("/tmp"),
                                       _Screen(), then))
        assert len(asked) == 1, asked
        assert not picked, "המשיך בלי לחכות לבחירה"
        # ולכל רצועה יש תווית קריאה
        assert all(t.get("label") for t in asked[0]), asked[0]
    finally:
        botjob.media.audio_tracks = real_tracks
        botjob.botmenu.offer_track = real_offer
    # והמסלול הרגיל מוסר את ההמשך שלו לאותו עוזר, במקום לקרוא לו
    # ישירות. קודם נבדק כאן "await go(0)" כטקסט, וזה נשבר כשהבלוק
    # אוחד — אף שההתנהגות זהה
    # ‏go חי ב-_make_subtitles מאז שהמסלול המלא הוצא לשם, כדי
    # שמסלול הכתוביות-מהקישור יוכל ליפול אליו כשהמשיכה נכשלת
    assert "_with_track(chat_id, source, work, screen, go)" in \
        inspect.getsource(botjob._make_subtitles)


@check("שפות השמע נקראות מהקישור, אחת לשפה, והתבנית נבנית סביבן")
def _link_audio_languages():
    import asyncio
    import json
    import os
    import stat
    import tempfile
    from zovexsub import fetch

    # מה ש-yt-dlp מחזיר על קישור עם שתי שפות: כמה מסלולי שמע לכל
    # שפה בקצבי סיב שונים, ועוד מסלולי וידאו נקיים
    payload = {"formats": [
        {"format_id": "137", "vcodec": "avc1", "acodec": "none", "height": 1080},
        {"format_id": "140", "vcodec": "none", "acodec": "mp4a",
         "language": "eng", "abr": 128.0, "format_note": "medium"},
        {"format_id": "139", "vcodec": "none", "acodec": "mp4a",
         "language": "eng", "abr": 48.0, "format_note": "low"},
        {"format_id": "251", "vcodec": "none", "acodec": "opus",
         "language": "heb", "abr": 160.0, "format_note": "high"},
        {"format_id": "600", "vcodec": "none", "acodec": "none"},
    ]}

    with tempfile.TemporaryDirectory() as box:
        fake = os.path.join(box, "fake-ytdlp")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncat <<'JSON'\n" + json.dumps(payload)
                     + "\nJSON\n")
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)

        saved = fetch._command
        fetch._command = lambda: [fake]
        try:
            found = asyncio.run(fetch.audio_options("https://example.com/v"))
        finally:
            fetch._command = saved

    # אחת לכל שפה, והטובה שבקצבי הסיב — לא שתים־עשרה כפתורים
    assert [v["language"] for v in found] == ["eng", "heb"], found
    assert [v["id"] for v in found] == ["140", "251"], found
    assert found[1]["name"] == "עברית", found[1]

    # והמזהה נכנס לתבנית, עם נפילה אחורה שלא תפיל הורדה
    built = fetch.format_for("1080", "251")
    assert "+251/bestaudio" in built, built
    # בלי בחירה שום דבר לא משתנה
    assert fetch.format_for("1080") == (
        "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best")


@check("הורדה שנקטעה ממשיכה מהחלקים שכבר על הדיסק, ולא מאפס")
def _download_ledger():
    import tempfile
    from pathlib import Path
    from zovexsub import fastio

    with tempfile.TemporaryDirectory() as box:
        dst = Path(box) / "source.mp4"
        size, part, total = 1035466213, 1048576, 988

        # יומן חדש הוא ריק, ולא קורס על קובץ שאינו קיים
        marks = fastio._ledger_load(dst, size, part, total)
        assert len(marks) == total and not any(marks)

        # 557 חלקים ירדו — זה המקרה שנמדד אצל המשתמש: 584 מתוך 1035MB
        for index in range(557):
            marks[index] = 1
        fastio._ledger_save(dst, size, part, marks)

        back = fastio._ledger_load(dst, size, part, total)
        assert sum(1 for m in back if m) == 557, sum(back)
        landed = sum(min(part, size - i * part)
                     for i in range(total) if back[i])
        # 557 חלקים של מגה־בייט = 584056832 בייט, בדיוק המספר
        # שהופיע בשגיאה אצל המשתמש לפני התיקון
        assert landed == 584056832, landed

        # תוכנית חיתוך אחרת פוסלת את היומן: ההיסטים שונים, והחלקים
        # הישנים יושבים במקומות הלא נכונים
        other = fastio._ledger_load(dst, size, part * 2, total)
        assert not any(other), "יומן מחיתוך אחר נלקח בטעות"
        assert not any(fastio._ledger_load(dst, size + 1, part, total))

        # ואחרי הצלחה הוא נמחק
        fastio._ledger_clear(dst)
        assert not fastio._ledger_path(dst).exists()
        assert not any(fastio._ledger_load(dst, size, part, total))


@check("חסימת שליחה של טלגרם (429): הודעה ממתינה ולא מפילה עבודה, עדכון התקדמות מדלג")
def _flood_wait():
    # [FLOOD]
    from zovexsub import localbot
    calls = []
    state = {"fail": 1}

    async def call(method, read=600.0, **fields):
        calls.append(method)
        if state["fail"]:
            state["fail"] -= 1
            localbot._hold_from(fields, 0.2)
            raise localbot.FloodWait("Too Many Requests: retry after 1", 0.2)
        return {"message_id": 5}
    saved = (localbot.call, config.BOT_SEND_GAP, config.BOT_CHAT_EDIT_GAP)
    localbot.call, config.BOT_SEND_GAP, config.BOT_CHAT_EDIT_GAP = call, 0.0, 0.0
    try:
        got = asyncio.run(localbot.say(901, "שלום"))
        assert got == {"message_id": 5} and calls == ["sendMessage", "sendMessage"], calls
        # בזמן חסימה: עדכון התקדמות מדלג מיד, בלי לשלוח
        calls.clear()
        localbot._hold_from({"chat_id": "902"}, 30)
        assert asyncio.run(localbot.edit(902, 1, "x", quiet=True)) == {} and not calls

        # בלולאת העדכונים לא ממתינים חסימה ארוכה
        async def in_pump():
            localbot.PUMP.set(True)
            await localbot.say(902, "x")
        try:
            asyncio.run(in_pump())
            raise AssertionError("הלולאה המתינה לחסימה ארוכה")
        except localbot.FloodWait:
            pass
        # מרווח משותף לעדכוני התקדמות בצ'אט
        config.BOT_CHAT_EDIT_GAP = 60.0
        asyncio.run(localbot.edit(903, 1, "a", quiet=True))
        asyncio.run(localbot.edit(903, 2, "b", quiet=True))
        assert calls == ["editMessageText"], calls
    finally:
        localbot.call, config.BOT_SEND_GAP, config.BOT_CHAT_EDIT_GAP = saved
        localbot._hold.clear(); localbot._last_quiet.clear()


@check("קבצים לשליחה מונחים כל אחד בתיקייה משלו — עבודות במקביל לא מוחקות זו לזו")
def _outbox_unique():
    # [OUTBOX_UNIQUE]
    from zovexsub import localbot
    tmp = Path(tempfile.mkdtemp())
    saved = (config.BOT_API_DATA, config.BOT_API_INSIDE)
    config.BOT_API_DATA, config.BOT_API_INSIDE = str(tmp / "data"), "/var/lib/x"
    try:
        a, b = tmp / "a" / "full.jpg", tmp / "b" / "full.jpg"
        for f in (a, b):
            f.parent.mkdir(parents=True); f.write_bytes(b"x")
        ua, ub = localbot._to_container(a), localbot._to_container(b)
        assert ua != ub and ua.endswith("/full.jpg") and ub.endswith("/full.jpg")
        localbot.clear_outbox(a)
        left = list((tmp / "data" / "outbox").rglob("full.jpg"))
        assert len(left) == 1 and ub.endswith("/".join(left[0].parts[-2:])), left
        localbot.clear_outbox(b)
        assert not list((tmp / "data" / "outbox").rglob("*.jpg"))
    finally:
        config.BOT_API_DATA, config.BOT_API_INSIDE = saved
        shutil.rmtree(tmp, ignore_errors=True)


@check("פרק MKV שנשלח כמסמך בזמן שסרט מחכה לכתוביות לא נתפס ככתוביות ולא מקפיא את הבוט")
def _big_sub_guard():
    # [BIG_SUB_GUARD]
    import asyncio
    import inspect
    import tempfile
    from zovexsub import botjob, localbot, media
    from zovexsub import srt as S
    mkv = {"document": {"file_name": "Chicago.P.D.S13E14.mkv",
                        "mime_type": "video/x-matroska", "file_size": 928 << 20}}
    nameless = {"document": {"file_name": "", "mime_type": "application/octet-stream",
                             "file_size": 900 << 20}}
    srt = {"document": {"file_name": "ep.srt", "mime_type": "", "file_size": 90_000}}
    assert localbot.looks_like_video(mkv) and localbot.looks_like_video(nameless)
    assert not localbot.looks_like_video(srt)
    assert "looks_like_video" in inspect.getsource(botmenu_incoming())
    # רשת ביטחון: קובץ ענק שהגיע בכל זאת נדחה בלי לפענח אותו
    d = Path(tempfile.mkdtemp())
    big = d / "x.bin"
    with open(big, "wb") as f:
        f.truncate(localbot.SUBTITLE_MAX_BYTES + 1)
    said = []

    async def locate(file_id):
        return big, ""

    async def say(chat, text, **k):
        said.append(text); return {}
    saved = (localbot.locate, localbot.say)
    localbot.locate, localbot.say = locate, say
    botjob._waiting[555] = None
    try:
        asyncio.run(botjob.take_subtitle(555, "f", "Chicago.P.D.S13E14.mkv"))
        assert said and "לא קובץ כתוביות" in said[0], said
        assert 555 not in botjob._given and botjob._waiting.get(555, 1) is None
    finally:
        localbot.locate, localbot.say = saved
        botjob._waiting.pop(555, None)
    # הצריבה המקבילית קוראת את הכתוביות פעם אחת, מחוץ ללולאה
    src = inspect.getsource(media._burn_parallel)
    assert "to_thread" in src and "slice_cues(all_cues" in src
    one = d / "a.srt"
    one.write_text("1\n00:00:01,000 --> 00:00:03,000\nשלום\n\n"
                   "2\n00:02:01,000 --> 00:02:03,000\nעוד\n", encoding="utf-8")
    a = S.slice_file(one, 120, 240, d / "p1.srt").read_text(encoding="utf-8")
    b = S.slice_cues(S.parse(S.read_subtitle(one)), 120, 240, d / "p2.srt").read_text(encoding="utf-8")
    assert a == b and "00:00:01,000" in a and "עוד" in a


def botmenu_incoming():
    from zovexsub import botmenu
    return botmenu._incoming


@check("הודעה אחת לכל עבודה: שלב חדש עורך או מעביר לתחתית, עם שם הקובץ — לא עוד הודעות")
def _one_message_per_job():
    # [ONE_MESSAGE]
    import asyncio
    import time as _t
    from zovexsub import botjob, localbot
    log_ = []

    async def say(chat_id, text, *, buttons="", **kw):
        log_.append(("say", text)); return {"message_id": 10 + len(log_)}

    async def edit(chat_id, message_id, text, *, buttons="", quiet=False):
        log_.append(("edit", message_id, text)); return {}

    async def call(method, read=600.0, **fields):
        log_.append((method, fields.get("message_id"))); return {}
    saved = (localbot.say, localbot.edit, localbot.call)
    localbot.say, localbot.edit, localbot.call = say, edit, call
    work = Path("/tmp/zovexsub-test/onemsg")
    try:
        botjob._names[str(work)] = "Kurulus.Osman.S07E12"
        screen = botjob.Screen(77, 5, work=work)
        screen.born = _t.monotonic()
        botjob._screens[str(work)] = screen
        # הודעה טרייה: עריכה במקום, עם שם הפרק
        got = asyncio.run(botjob._job_screen(77, work, "⏳ בתור"))
        assert got is screen and log_[-1][0] == "edit", log_
        assert "Kurulus.Osman.S07E12" in log_[-1][2] and "⏳ בתור" in log_[-1][2]
        # הודעה ישנה (נקברה בצ'אט): נשלחת חדשה, והישנה נמחקת
        screen.born -= botjob.MOVE_AFTER + 1
        log_.clear()
        got = asyncio.run(botjob._job_screen(77, work, "🔥 צורב…"))
        assert [e[0] for e in log_] == ["say", "deleteMessage"], log_
        assert log_[1][1] == "5" and got.message_id == 11, (log_, got.message_id)
        assert "Kurulus.Osman.S07E12" in log_[0][1]
        # בסוף העבודה הכול נשכח
        botjob._forget_job(work)
        assert str(work) not in botjob._screens and str(work) not in botjob._names
    finally:
        localbot.say, localbot.edit, localbot.call = saved
        botjob._forget_job(work)


@check("כפתור עצור שורד כל עדכון התקדמות, ונעצר גם מהודעה שאינה בתפריט")
def _stop_button_survives():
    import asyncio
    import inspect
    from zovexsub import botjob, botmenu, localbot

    # localbot.edit שולח reply_markup ריק כשלא מעבירים כפתורים, ולכן
    # מסך ההתקדמות חייב לשלוח אותם מחדש בכל עריכה — אחרת הכפתור
    # נמחק שניות אחרי שהופיע, וזה מה שנראה כמו "פג תוקף"
    sent: list = []

    async def fake_edit(chat_id, message_id, text, *, buttons="", quiet=False):
        sent.append(buttons)
        return {}

    saved = localbot.edit
    localbot.edit = fake_edit
    try:
        screen = botjob.Screen(1, 2, buttons=botmenu.stop_keys(1))
        asyncio.run(screen.show("אחד", force=True))
        asyncio.run(screen.show("שתיים", force=True))
    finally:
        localbot.edit = saved

    assert len(sent) == 2, sent
    assert all("stop:1" in b for b in sent), sent

    # והלחיצה מטופלת לפני ה-return על Choice חסר: הודעת ההתקדמות
    # אינה רשומה ב-_open, ולכן שם היא הייתה נופלת בשקט
    body = inspect.getsource(botmenu._press)
    before = body.index('data.startswith("stop:")')
    after = body.index("if choice is None:")
    assert before < after, "עצור מטופל אחרי ה-return ולכן לא יעבוד"

    # ויש מה לבטל: העבודה נרשמת ומשתחררת
    assert "claim(chat_id)" in inspect.getsource(botjob)
    assert "release(chat_id)" in inspect.getsource(botjob)


@check("עצור עוצר רק את העבודה שעליה הוא יושב — שאר העבודות בצ'אט ממשיכות")
def _stop_one_job():
    # [STOP_ONE]
    import asyncio
    from zovexsub import botjob, botmenu, localbot
    assert "stop:5:abcdef0123" in botmenu.stop_keys(5, "abcdef0123")
    said, edits = [], []

    async def say(chat, text, **k):
        said.append(text); return {"message_id": 1}

    async def edit(chat, mid, text, *, buttons="", quiet=False):
        edits.append(text); return {}
    saved = (localbot.say, localbot.edit)
    localbot.say, localbot.edit = say, edit
    root = config.WORK_DIR
    jobs = ["aaaaaaaaa1", "bbbbbbbbb2", "ccccccccc3"]
    try:
        async def scenario():
            stopped = []

            async def job(name):
                work = root / name
                work.mkdir(parents=True, exist_ok=True)
                botjob._screens[str(work)] = botjob.Screen(9, 1, work=work)
                botjob.claim(9, work)
                try:
                    await asyncio.sleep(5)
                except asyncio.CancelledError:
                    stopped.append(name)
                    raise
                finally:
                    botjob.release(9)
            tasks = [asyncio.create_task(job(n)) for n in jobs]
            await asyncio.sleep(0.01)
            await botjob.stop(9, "bbbbbbbbb2")
            await asyncio.sleep(0.01)
            alive = [t for t in tasks if not t.done()]
            assert stopped == ["bbbbbbbbb2"], stopped
            assert len(alive) == 2, alive
            assert not (root / "bbbbbbbbb2").exists()
            assert (root / "aaaaaaaaa1").exists() and (root / "ccccccccc3").exists()
            assert any("נעצר" in e for e in edits), edits
            # מזהה לא תקין לא נוגע בדיסק ולא עוצר כלום
            await botjob.stop(9, "..")
            assert all(not t.done() for t in alive)
            for t in alive:
                t.cancel()
            await asyncio.gather(*alive, return_exceptions=True)
        asyncio.run(scenario())
    finally:
        localbot.say, localbot.edit = saved
        for n in jobs:
            botjob._forget_job(root / n)
            shutil.rmtree(root / n, ignore_errors=True)


@check("הצריבה האיכותית היא CRF טהור בלי תקרת ביטרייט")
def _quality_profile_uncapped():
    import inspect
    from zovexsub import botjob, config, media

    want = config.PROFILES["quality"]
    assert want["codec"] == "libx265", want
    assert want["preset"] == "medium", want
    assert want["crf"] == 20, want

    saved = config.UPLOAD_LIMIT_MB
    config.UPLOAD_LIMIT_MB = 1900          # מה שהיה אצל המשתמש
    try:
        # סרט של 98 דקות. התקרה שיצאה שם הייתה 2439kbps, ו-1080p
        # ב-HEVC בתנועה רוצה 4000 ומעלה — כלומר הרעבה
        args = media._encoder_args(want, 4, 98 * 60)
        assert "-maxrate" not in args, args
        assert "-bufsize" not in args, args
        assert "-crf" in args and "20" in args, args
        assert "libx265" in args, args

        # ובפרופיל רגיל התקרה נשארת: היא המגן מפני קובץ שלא ייעלה
        other = media._encoder_args(config.PROFILES["balanced"], 4, 98 * 60)
        assert "-maxrate" in other, other
    finally:
        config.UPLOAD_LIMIT_MB = saved

    # ו"איכותי" בתפריט מצביע על הפרופיל הזה, ולא על fast265
    body = inspect.getsource(botjob)
    assert '"איכותי": "quality"' in body, "הכפתור עוד מצביע על fast265"


@check("מסלול הבוט סגור ללא מורשים, והמנהל מקבל התראה")
def _bot_path_gated():
    import asyncio
    import inspect
    from zovexsub import allowlist, botmenu, config, localbot

    sent: list = []

    async def fake_say(chat, text, **_kw):
        sent.append((int(chat), text))
        return {"message_id": 1}

    saved_say, saved_owner, saved_ids = (
        localbot.say, config.BOT_OWNER, config.ALLOW_IDS)
    saved_file = allowlist.PATH
    localbot.say = fake_say
    config.BOT_OWNER = 8658294616
    config.ALLOW_IDS = (1179463907, 850190626)
    allowlist.PATH = allowlist.Path("/nonexistent/allowlist.json")
    botmenu._alerted.clear()
    try:
        # המנהל ושני המורשים עוברים
        assert allowlist.permitted(8658294616)
        assert allowlist.permitted(1179463907)
        assert allowlist.permitted(850190626)
        # וזר לא
        assert not allowlist.permitted(123456789)
        assert not allowlist.permitted(0)

        stranger = {"from": {"id": 123456789, "first_name": "ישראל",
                             "last_name": "ישראלי", "username": "someone"},
                    "chat": {"id": 123456789}}
        allowed = asyncio.run(botmenu._permitted(stranger, "סרטון / קובץ"))
        assert allowed is False

        # התראה למנהל, עם המזהה ועם פקודת האישור
        alert = next((t for who, t in sent if who == 8658294616), "")
        assert "לא מורשה" in alert, alert
        assert "123456789" in alert and "/approve 123456789" in alert, alert
        assert "@someone" in alert, alert

        # והמשתמש עצמו מקבל תשובה ולא שתיקה
        reply = next((t for who, t in sent if who == 123456789), "")
        assert "פרטי" in reply, reply

        # ניסיון שני באותו חלון זמן אינו מציף את המנהל
        before = len([1 for who, _ in sent if who == 8658294616])
        asyncio.run(botmenu._permitted(stranger, "קישור"))
        after = len([1 for who, _ in sent if who == 8658294616])
        assert after == before, "התראה כפולה על אותו משתמש"
    finally:
        localbot.say, config.BOT_OWNER, config.ALLOW_IDS = (
            saved_say, saved_owner, saved_ids)
        allowlist.PATH = saved_file

    # והשער נמצא לפני העבודה בשני השערים של מסלול הבוט
    for fn in (botmenu._incoming, botmenu._press):
        body = inspect.getsource(fn)
        assert "_permitted(" in body, f"{fn.__name__} אינו מגודר"


@check("גם חלון התרגום עצמו חסום בזמן, ולא רק המעברים שאחריו")
def _translate_window_bounded():
    import asyncio
    import inspect
    from zovexsub import config, hebrew

    # נמדד אצל המשתמש: "מתרגם 609/659 · 1 חלונות בעבודה · ממתין
    # למודל · אין תזוזה 6:25". התקרה הייתה רק בהתאמת המגדר ובבקרת
    # האיכות, ומעבר התרגום עצמו נשאר בלי גבול
    body = inspect.getsource(hebrew.translate_segments) if hasattr(
        hebrew, "translate_segments") else inspect.getsource(hebrew)
    assert body.count("GEMINI_WINDOW_TIMEOUT") >= 3, \
        "מעבר אחד לפחות נשאר בלי תקרת זמן"

    saved = config.GEMINI_WINDOW_TIMEOUT
    config.GEMINI_WINDOW_TIMEOUT = 0.05
    try:
        async def slow():
            await asyncio.sleep(5)
            return {"lines": [{"i": 0, "he": "לא אמור להגיע"}]}

        # קריאה שנתקעת מוחזרת ריקה, ולא מחזיקה את העבודה
        assert asyncio.run(hebrew._bounded(slow())) == {}

        # וקריאה שמחזירה בזמן עוברת כמו שהיא
        async def quick():
            return {"lines": [{"i": 0, "he": "שלום"}]}

        assert asyncio.run(hebrew._bounded(quick()))["lines"][0]["he"] == "שלום"

        # וכשל של ג'מיני אינו מתפשט אלא חוזר ריק
        async def broken():
            raise hebrew.gemini.GeminiError("נפל")

        assert asyncio.run(hebrew._bounded(broken())) == {}
    finally:
        config.GEMINI_WINDOW_TIMEOUT = saved


@check("רמז התמלול נבנה משם הקובץ, נשלח לכל קטע, ושם כללי נדחה")
def _title_hint():
    import inspect
    from pathlib import Path
    from zovexsub import stt

    # שם אמיתי נותן רמז: prompt של Whisper הוא המנגנון להטיית
    # הפענוח לשמות פרטיים, ושם הקובץ הוא המקור היחיד שיש לפני
    # התמלול — מילון מהתמלול עצמו הוא מעגל
    assert stt.title_hint(Path(
        "Avatar.Seven.Havens.S01E13.1080p.WEB.h264-GROUP.mkv")) == \
        "Avatar Seven Havens."
    assert stt.title_hint(Path(
        "The.Dog.Stars.2026.1080p.AMZN.WEB-DL.DDP5.1.H.264-KyoGo.srt")) == \
        "The Dog Stars."

    # הורדה מקישור נקראת תמיד source.mp4, ורמז כזה מטה את המודל
    # למילה "source" במקום לשמות שבסרט
    for junk in ("source.mp4", "video.mkv", "download.mp4", "a.mp4"):
        assert stt.title_hint(Path(junk)) == "", junk

    # והרמז נשלח לכל קטע ולא רק לראשון
    body = inspect.getsource(stt.transcribe)
    assert "hint if index == 0" not in body, "הרמז חזר להיות רק לקטע הראשון"
    assert "pool, chunk, hint," in body, body[:0] or "הרמז אינו מועבר"


@check("דרייב מדלג על שאלת האיכות, והצריבה מדווחת זמן משוער")
def _drive_skips_quality_and_burn_eta():
    import inspect
    from zovexsub import botjob, botmenu, progress

    # לקובץ בדרייב יש איכות אחת, ואנחנו ממילא כופים את תבנית source.
    # השאלה שם היא לחיצה על שאלה שאין לה תשובה
    body = inspect.getsource(botmenu.greet_link)
    assert "_is_drive(url)" in body, "דרייב עוד נשאל על איכות"
    assert body.index("_is_drive") < body.index("QUALITY"), \
        "הבדיקה חייבת לקרות לפני מסך האיכות"

    # הצריבה עוברת דרך מנוע ההתקדמות המשותף ולא בונה טקסט ביד,
    # ולכן היא מקבלת שעון וזמן משוער כמו שאר השלבים
    burn = inspect.getsource(botjob._burn_now)
    assert "prog.Stage(" in burn, "הצריבה עוד כותבת טקסט ישירות"
    assert 'f"🔥 צורב · {fraction' not in burn, "הטקסט הידני נשאר"

    # ו-Stage באמת מוציא "נותרו" כשיש מספיק מידע להעריך
    stage = progress.Stage(lambda _text: None, "🔥 צורב")
    stage.fraction = 0.5
    stage.started -= 600          # חצי שעבדה עשר דקות
    assert stage.eta() > 1, stage.eta()
    assert "נותרו" in stage._render(), stage._render()


@check("כתובית שחוזרת על קודמתה נמחקת, ודיאלוג חוזר נשמר")
def _drop_echoes():
    from zovexsub import srt

    def cue(start, end, text):
        return srt.Cue(index=0, start=start, end=end, text=text)

    # אותו דיבור שתומלל פעמיים: שתי כתוביות בהפרש שנייה.
    # נמדד בקובץ של המשתמש, 26 כאלה מתוך 648
    cues = [cue(5.0, 6.0, "שים את המזוודות. שתינו נסתדר מכאן."),
            cue(6.1, 7.0, "שים את המזוודות.")]
    assert srt.drop_echoes(cues) == 1
    assert len(cues) == 1
    # הארוכה נשמרת, והטווח מאוחד
    assert cues[0].text.startswith("שים את המזוודות. שתינו")
    assert cues[0].start == 5.0 and cues[0].end == 7.0

    # דיאלוג חוזר על מילים כדרך שגרה — שתי "כן." רחוקות זו מזו
    # הן שתי כתוביות נכונות ולא כפילות
    far = [cue(10.0, 11.0, "כן."), cue(40.0, 41.0, "כן.")]
    assert srt.drop_echoes(far) == 0, "נמחק דיאלוג תקין"

    # והכלה נבדקת רק בטקסט ממשי: "כן." בתוך "כן, בסדר" אינה כפילות
    short = [cue(1.0, 2.0, "כן."), cue(2.1, 3.0, "כן, בסדר.")]
    assert srt.drop_echoes(short) == 0, short

    # והשער האחרון סופר אותן
    report = srt.finalize([cue(5.0, 6.0, "שלום לך חבר טוב"),
                           cue(6.1, 7.0, "שלום לך חבר טוב")], 24.0)
    assert report["כפולות"] == 1, report


@check("הזיות על שקט נמחקות בשני המסלולים, ודיבור אמיתי נשאר")
def _hallucinations():
    from zovexsub import config, stt

    # קרדיט מתרגם בכל שפה. נמדד אצל המשתמש: שורה בשוודית באמצע
    # סרט יפני, בתוך חור של שתי דקות. הרשימה שהייתה כללה אנגלית
    # ועברית בלבד ולכן פספסה אותה
    for junk in ("Undertexter av Nicolai Winther",
                 "Subtitles by the Amara.org community",
                 "Sous-titres par Jean Dupont",
                 "Untertitel von Hans Meier",
                 "תרגום: דוד לוי"):
        assert stt._CREDIT.search(junk.lower()), junk

    # ודיבור אמיתי על כתוביות אינו נתפס
    for real in ("אני קורא את הכתוביות",
                 "the subtitles are wrong",
                 "תודה רבה לך"):
        assert not stt._CREDIT.search(real.lower()), real

    # סינון לפי VAD: קטע שיושב בשקט נמחק, קטע על דיבור נשאר.
    # זה מה שמגן גם על מסלול ג'מיני, שאינו מחזיר no_speech_prob
    speech = [(10.0, 20.0), (40.0, 50.0)]
    segments = [
        stt.Segment(0, 11.0, 13.0, "דיבור אמיתי"),
        stt.Segment(1, 25.0, 28.0, "Undertexter av Nicolai Winther"),
        stt.Segment(2, 41.0, 44.0, "עוד דיבור"),
    ]
    gone = stt.drop_nonspeech(segments, speech)
    assert gone == 1, gone
    assert [s.text for s in segments] == ["דיבור אמיתי", "עוד דיבור"]

    # והנסיגה שנמדדה ביוקר: דיאלוג רגיל שיושב מחוץ לדיבור לפי
    # ה-VAD **אינו** נמחק. הגרסה שדרשה VAD בלבד מחקה בקובץ אמיתי
    # שלוש דקות דיבור ופתחה חמישה חורים חדשים, מול שלוש שורות
    # הזיה שנחסכו. VAD מפספס לחישה ודיבור מעל מוזיקה
    whisper = [stt.Segment(0, 25.0, 28.0, "אל תזוזי, הוא שומע אותנו."),
               stt.Segment(1, 29.0, 31.0, "מה זה היה?")]
    assert stt.drop_nonspeech(whisper, speech) == 0, \
        "דיבור אמיתי נמחק רק מפני שה-VAD לא שמע אותו"
    assert len(whisper) == 2

    # שורה ארוכה אינה נמחקת גם בשקט: VAD מפספס לחישה ודיבור מעל
    # מוזיקה, ושורה אמיתית שנמחקה גרועה משורה מומצאת שנשארה
    long_one = [stt.Segment(0, 25.0, 30.0, "א" * (config.NONSPEECH_MAX_CHARS + 5))]
    assert stt.drop_nonspeech(long_one, speech) == 0

    # ובלי VAD לא נוגעים בכלום
    keep = [stt.Segment(0, 25.0, 28.0, "משהו")]
    assert stt.drop_nonspeech(keep, []) == 0


@check("אות ערבית מוחזרת לעברית בלי קריאה למודל, וערבית אמיתית נשמרת")
def _mend_arabic():
    import inspect
    from zovexsub import cleanup, hebrew

    # שלוש השורות שנמדדו בקובץ של המשתמש. ערבית ועברית הן אותן
    # אותיות שמיות: lam הוא למד, ha הוא חית, mim הוא מם
    assert cleanup.mend_arabic("איירי, עדיף שתבلي זמן עם החיים,") == \
        "איירי, עדיף שתבלי זמן עם החיים,"
    assert cleanup.mend_arabic("איירי, תברحي.") == "איירי, תברחי."
    # אות סופית: "הם" ולא "המ"
    assert cleanup.mend_arabic("הم, הבנתי.") == "הם, הבנתי."

    # שורה שכולה ערבית היא טקסט ערבי אמיתי ולא שיבוש, ואסור
    # להפוך אותה לג'יבריש עברי
    arabic = "مرحبا بك في العالم"
    assert cleanup.mend_arabic(arabic) == arabic
    assert cleanup.mend_arabic("שלום עולם") == "שלום עולם"

    # והתיקון רץ בתוך clean, לפני שמחליטים שהשורה "זרה"
    fixed, foreign = cleanup.clean(["איירי, תברحي."])
    assert fixed == ["איירי, תברחי."], fixed
    assert foreign == [], foreign

    # תקרה אפסית אינה "בלי הגבלה" אלא ביטול. נמדד אצל המשתמש:
    # REPAIR_TIMEOUT=0 ב-.env, wait_for נכשל מיד, והלוג אמר
    # "עבר 0 שניות" כאילו ניסה
    body = (inspect.getsource(hebrew.repair_foreign)
            + inspect.getsource(hebrew._repair_batch))
    assert "REPAIR_TIMEOUT <= 0" in body, "מלכודת האפס נשארה"


@check("כל ההעלאות ב-Premium; החשבון הרגיל רק כשאין Premium")
def _upload_turns():
    from zovexsub import botapi

    saved_lite, saved_prem = botapi._lite, botapi._premium
    botapi._lite = "LITE"
    gig = 1024 ** 3
    try:
        # נמדד: העלאה בחשבון הרגיל ב-1.2MB/s — טלגרם מגבילה חשבון בלי מנוי
        for size in (gig // 2, gig, 3 * gig):
            assert botapi.uploader(size, "PREMIUM") == ("PREMIUM", "Premium")
        botapi._premium = None
        assert botapi.uploader(gig, None) == ("LITE", "רגיל")
    finally:
        botapi._lite, botapi._premium = saved_lite, saved_prem


@check("שם הסרטון מגיע לחקר, והחיפוש נדלק רק כשיש מה לחפש")
def _research_gets_title():
    import inspect
    from zovexsub import hebrew, pipeline

    # החקר חילץ שמות מהתמליל וחיפש אותם ברשת — כלומר אימת את מה
    # שהתמלול כבר שגה בו. נמדד אצל המשתמש: הגיבורה Airi יצאה
    # "היידי" בשישה מתוך תשעה אזכורים, והאימות לא יכול היה לעזור
    # כי הוא חיפש "היידי". שם הסרטון הוא הנתון היחיד שאינו מגיע
    # מהתמליל, ולכן היחיד שיכול לתקן אותו
    assert "title" in inspect.signature(hebrew.research_notes).parameters
    assert "title" in inspect.signature(hebrew.build_hebrew).parameters

    body = inspect.getsource(hebrew.research_notes)
    assert "grounded=bool(title)" in body, "החיפוש אינו תלוי בשם הסרטון"
    assert "FACTS_TITLE" in body, "השם אינו נכנס לפרומפט"

    filled = hebrew.FACTS_TITLE.format(title="Never After Dark")
    assert "Never After Dark" in filled
    assert "השם הרשמי" in filled, filled

    # ובלי שם, הפרומפט נשאר בדיוק כפי שהיה
    plain = hebrew.FACTS_USER.format(titled="", part=1, total=1,
                                     language="יפנית", transcript="שלום")
    assert plain.startswith("להלן קטע"), plain[:40]

    # והצינור מעביר את שם הקובץ, אחרי ניקוי תגיות ההפצה
    assert "title=stt_title_hint(source)" in inspect.getsource(pipeline.run)


@check("חלון תרגום שנפל כולו אינו מטופל שורה-שורה")
def _failed_window_not_serial():
    import inspect
    from zovexsub import config, hebrew

    # מסלול השורות הבודדות נבנה לכמה שורות שהמודל השמיט, והוא רץ
    # בטור. חלון של חמישים שורות שנחתך בתקרה הפך לחמישים קריאות
    # רצופות, כל אחת עד GEMINI_WINDOW_TIMEOUT, והן מחזיקות מקום
    # בגייט כל הזמן הזה. נמדד אצל המשתמש: "2 חלונות בעבודה ·
    # אין תזוזה 13:35" על שלב שתוקצב בהרבה פחות
    body = inspect.getsource(hebrew)
    assert "len(missing) == len(window)" in body, \
        "חלון שנפל כולו עדיין נכנס למסלול השורות הבודדות"
    assert "TRANSLATE_RETRY_MAX" in body, "אין גבול למספר התיקונים"

    # הגבול קיים והוא קטן מחלון שלם
    assert 1 <= config.TRANSLATE_RETRY_MAX < hebrew.WINDOW, \
        (config.TRANSLATE_RETRY_MAX, hebrew.WINDOW)

    # וכשגם הניסיון השני נופל, השורות נשארות בשפת המקור ולא
    # נעלמות: שורה באנגלית גרועה פחות משורה חסרה
    assert "out[idx] = segments[idx].text" in body


@check("מעבר המגדר מקבל תקרה נדיבה וניסיון שני, ולא מדולג בשקט")
def _addressee_not_skipped():
    import inspect
    from zovexsub import config, hebrew

    # נמדד מול תרגום אולפן על אותו סרט, לפני ואחרי שהתקרה האחידה
    # הוחלה גם כאן: צורות זכר קפצו מ-14 ל-51 בעוד שתי הדמויות
    # נשים. חלון שדולג פשוט נשאר בלי תיקון מגדר, וזה התיקון
    # הנראה ביותר בעברית
    assert config.ADDRESSEE_TIMEOUT > config.GEMINI_WINDOW_TIMEOUT, \
        (config.ADDRESSEE_TIMEOUT, config.GEMINI_WINDOW_TIMEOUT)

    body = inspect.getsource(hebrew)
    start = body.index("ADDRESSEE_SYSTEM, prompt")
    chunk = body[start:start + 2000]
    assert chunk.count("ADDRESSEE_TIMEOUT") >= 2, "אין ניסיון שני"
    assert "ניסיון שני" in chunk, chunk[:120]
    # והדילוג נשאר אפשרות אחרונה, אחרי שני כשלונות
    assert "פעמיים" in chunk


@check("קולות ושברי מילים נמחקים, ודיבור אמיתי נשאר")
def _drop_filler():
    from zovexsub import srt

    # נמדד מול תרגום אולפן של אותו סרט: במקומות האלה הכתוביות
    # המקצועיות ריקות לגמרי, ואצלנו הופיעו שורות
    for junk in ("Mm-mm. Mm-mm. Mm-mm. Mm-mm.", "Mm-mm.", "אה.",
                 "הממ.", "הו.", "ההמ?", "Hmm", "uh"):
        assert srt.is_filler(junk), junk
    for stray in ("The", "I", "and"):
        assert srt.is_stray(stray), stray

    # דיבור אמיתי נשאר, גם כשהוא מתחיל בקול
    for real in ("אה, מאיה?", "אה, סליחה.", "האורות.", "ממש כאן?",
                 "לא.", "כן.", "שלום"):
        assert not srt.is_filler(real), real
        assert not srt.is_stray(real), real

    # ומילה לועזית ממשית אינה שבר: שם או מונח נשמרים
    for keep in ("Radioactivity", "OK", "The Dog Stars"):
        assert not srt.is_stray(keep), keep

    def cue(start, end, text):
        return srt.Cue(index=0, start=start, end=end, text=text)

    cues = [cue(1.0, 2.0, "שלום לך"), cue(3.0, 4.0, "הממ."),
            cue(5.0, 6.0, "The"), cue(7.0, 8.0, "מה קרה?")]
    assert srt.drop_filler(cues) == 2
    assert [c.text for c in cues] == ["שלום לך", "מה קרה?"]

    # והשער האחרון סופר אותן
    report = srt.finalize([cue(1.0, 2.0, "שלום לך"), cue(3.0, 4.0, "אה.")], 24.0)
    assert report["קולות"] == 1, report


@check("מעבר המגדר מקבל מודל ורמת חשיבה משלו")
def _addressee_own_model():
    import asyncio
    import inspect
    from zovexsub import config, gemini, hebrew

    # נמדד על אותו סרט מול תרגום אולפן, אחרי המעבר ל-3.8-flash
    # עם חשיבה LOW: צורות הזכר עלו מ-52 ל-76 בעוד שתי הדמויות
    # נשים. קביעת הנמען דורשת הסקה, וזה בדיוק מה שחשיבה נמוכה
    # מורידה — בעוד שאר הצינור לא נפגע
    assert config.ADDRESSEE_THINKING == "HIGH", config.ADDRESSEE_THINKING

    body = inspect.getsource(hebrew)
    start = body.index("ADDRESSEE_SYSTEM, prompt")
    chunk = body[start:start + 1600]
    assert chunk.count("ADDRESSEE_THINKING") >= 2, "גם הניסיון השני צריך אותה"
    assert chunk.count("ADDRESSEE_MODEL") >= 2, chunk[:200]

    # ו-ask_json באמת מכבד עקיפה לכל קריאה
    seen: dict = {}

    async def fake_call(model, body_, **_kw):
        seen["gen"] = body_["generationConfig"]
        return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    saved_call, saved_level = gemini._call, config.GEMINI_THINKING
    gemini._call, config.GEMINI_THINKING = fake_call, "LOW"
    try:
        asyncio.run(gemini.ask_json("sys", "user", thinking="HIGH"))
        assert seen["gen"]["thinkingConfig"] == {"thinkingLevel": "HIGH"}, seen
        asyncio.run(gemini.ask_json("sys", "user"))
        assert seen["gen"]["thinkingConfig"] == {"thinkingLevel": "LOW"}, seen
        # ועקיפה ריקה מכבה את השדה לגמרי
        asyncio.run(gemini.ask_json("sys", "user", thinking=""))
        assert "thinkingConfig" not in seen["gen"], seen
    finally:
        gemini._call, config.GEMINI_THINKING = saved_call, saved_level


@check("טבלת מגדר לפי שם דמות, שעובדת גם בלי זיהוי דוברים")
def _cast_table():
    import inspect
    from zovexsub import hebrew

    notes = ("טקסט חופשי\n"
             "@מגדר: A=נקבה, B=זכר\n"
             "@דמויות: איירי=נקבה, מיקו=נקבה, גונג'י=זכר")
    assert hebrew.cast_table(notes).startswith("איירי=נקבה")
    assert hebrew.gender_table(notes) == "A=נקבה, B=זכר"

    pinned = hebrew.pinned_genders(notes)
    # הדמויות קודם: היא לפי שם, ולכן עובדת גם בלי זיהוי דוברים,
    # והיא זו שעונה על "אל מי פונים" — 12 השגיאות שנמדדו מול
    # תרגום אולפן היו כולן על הנמען ולא על הדובר
    assert pinned.index("הדמויות") < pinned.index("הדוברים"), pinned
    assert "אל תסיק מגדר מצורת הפנייה" in pinned

    # בלי זיהוי דוברים הטבלה השנייה נופלת, והראשונה ממשיכה לעבוד
    only_cast = "@דמויות: איירי=נקבה\n@מגדר: אין"
    out = hebrew.pinned_genders(only_cast)
    assert "איירי=נקבה" in out and "הדוברים" not in out, out

    # ובלי שום טבלה לא נעוץ כלום — ונרשמת אזהרה
    assert hebrew.pinned_genders("שום דבר") == ""

    # והחקר באמת מתבקש לשתי השורות
    body = inspect.getsource(hebrew)
    assert "@דמויות: שם=מגדר" in body, "הפרומפט אינו מבקש את הטבלה"
    assert "רשימת\nהדמויות והשחקנים שחיפשת ברשת" in body or \
        "הדמויות והשחקנים שחיפשת ברשת" in body


@check("כתובית ארוכה מתפצלת בשקט שבין מילים, ולא באמצע דיבור")
def _split_at_silence():
    from zovexsub import srt

    # דיבור עד 2.0, שקט עד 3.4, דיבור שוב. חלוקה לפי תווים לבדה
    # יכולה ליפול בדיוק באמצע מילה — נמדד אצל המשתמש: "הוא חותך
    # בחצי של מילה בשורה שהייתה תקינה"
    words = [(0.0, 0.9), (1.0, 2.0), (3.4, 4.2), (4.3, 5.0), (5.1, 7.0)]
    cue = srt.Cue(0, 0.0, 7.0, "משפט ראשון. משפט שני כאן.", words=words)

    for guess in (2.4, 2.9, 3.2):
        assert abs(srt.snap_to_silence(cue, guess) - 2.7) < 0.01, guess
    # ניחוש רחוק מכל שקט נשאר במקומו
    assert srt.snap_to_silence(cue, 5.05) == 5.05
    # ובלי תזמוני מילים אין מה להצמיד אליו
    bare = srt.Cue(0, 0.0, 7.0, "טקסט")
    assert srt.snap_to_silence(bare, 3.0) == 3.0

    # והפיצול עצמו נופל שם, בגבול משפט — ולכן לעולם לא באמצע מילה
    cues = [srt.Cue(0, 0.0, 7.0, "משפט ראשון. משפט שני כאן.", words=words)]
    assert srt.split_long_cues(cues) == 1
    assert len(cues) == 2
    assert abs(cues[0].end - 2.7) < 0.01, cues[0].end
    assert cues[0].end == cues[1].start
    assert cues[0].text.strip() == "משפט ראשון."
    assert cues[1].text.strip() == "משפט שני כאן."

    # כתובית קצרה או חד-משפטית אינה נגעת
    short = [srt.Cue(0, 0.0, 2.0, "משפט אחד בלבד.", words=words)]
    assert srt.split_long_cues(short) == 0


@check("שקט ממשי מפצל כתובית גם כשהיא קצרה")
def _split_on_gap():
    from zovexsub import config, srt

    # הכלל נלמד מכללי החלוקה הפומביים של stable-ts: פיצול בכל פער
    # מעל חצי שנייה, בלי קשר לאורך הכתובית. אצלנו הפיצול היה מותנה
    # באורך בלבד, ולכן כתובית קצרה שנמתחת על שקט עברה — וזה מה
    # שהמשתמש תיאר: "הוא כותב עכשיו משהו שאמור להיות בעוד 20 שניות"
    short_with_hush = [srt.Cue(
        0, 0.0, 3.5, "משפט ראשון. משפט שני.",
        words=[(0.0, 0.6), (0.7, 1.2), (2.6, 3.0), (3.1, 3.5)])]
    assert srt.split_long_cues(short_with_hush) == 1
    assert len(short_with_hush) == 2
    # והחיתוך באמצע השקט, לא באמצע דיבור
    assert 1.2 < short_with_hush[0].end < 2.6, short_with_hush[0].end

    # כתובית קצרה עם דיבור רצוף אינה מתפצלת
    continuous = [srt.Cue(
        0, 0.0, 3.0, "משפט ראשון. משפט שני.",
        words=[(0.0, 0.7), (0.8, 1.5), (1.6, 2.2), (2.3, 3.0)])]
    assert srt.split_long_cues(continuous) == 0

    # widest_hush מודד את השקט הארוך ביותר
    cue = srt.Cue(0, 0.0, 3.5, "טקסט",
                  words=[(0.0, 0.6), (0.7, 1.2), (2.6, 3.0)])
    assert abs(srt.widest_hush(cue) - 1.4) < 0.01, srt.widest_hush(cue)
    assert srt.widest_hush(srt.Cue(0, 0.0, 1.0, "טקסט")) == 0.0
    assert config.SRT_GAP_SPLIT > 0


@check("audit תופס כל פגם שנטען בכוונה")
def _audit_catches_planted_faults() -> None:
    import audit
    text = "\n\n".join([
        "1\n00:00:01,000 --> 00:00:03,200\nשלום, מה קורה פה?",
        # קצרה, מהירה, חופפת, והזיה של מילה חוזרת
        "2\n00:00:03,300 --> 00:00:03,500\nמהר מדי מדי מדי מדי",
        # ציווי בזכר ליד ציווי בנקבה — שגיאה תמיד, בלי קשר למי הדובר
        "3\n00:00:03,450 --> 00:00:09,000\nבוא הנה, קחי את זה",
        # נגמרת במילת קישור שמחייבת המשך
        "4\n00:00:09,200 --> 00:00:11,000\nזה הבית של",
        "5\n00:00:11,200 --> 00:00:13,000\nאבא שלי",
        # ארוכה מעל שבע שניות
        "6\n00:00:13,200 --> 00:00:23,000\nארוכה מדי בהרבה",
        # זמן הפוך
        "7\n00:00:31,000 --> 00:00:29,000\nזמן הפוך",
    ])
    cues = srt.parse(text)
    assert len(cues) == 7, len(cues)

    found = (audit.check_timing(cues, cps_limit=17.0, fps=24.0,
                                min_dur=1.0, max_dur=7.0)
             + audit.check_layout(cues, line_limit=42, max_lines=2)
             + audit.check_language(cues)
             + audit.check_gender(cues)
             + audit.check_content(cues))
    kinds = {f.kind for f in found}
    for want in ("קצרה מדי", "מהירה לקריאה", "חפיפה", "מילה חוזרת",
                 "מגדר מתנגש", "חיתוך באמצע צירוף", "ארוכה מדי",
                 "זמן הפוך"):
        assert want in kinds, f"{want} לא נתפס · נמצאו {sorted(kinds)}"

    # והעיקר: הכתובית התקינה הראשונה אינה מייצרת שום התראה
    assert not [f for f in found if f.index == 1], \
        [f.kind for f in found if f.index == 1]


@check("audit לא מתריע על קובץ תקין")
def _audit_quiet_on_clean_file() -> None:
    import audit
    # שלוש כתוביות בתקן: מתחת ל-42 תווים, משך סביר, רווח של שני
    # פריימים ומעלה, בלי מילת קישור תלויה בסוף
    text = "\n\n".join([
        "1\n00:00:01,000 --> 00:00:03,500\nבוקר טוב, איך ישנת?",
        "2\n00:00:03,600 --> 00:00:06,000\nלא רע, תודה ששאלת.",
        "3\n00:00:06,200 --> 00:00:09,000\nאני הולך לעבודה עכשיו.",
    ])
    cues = srt.parse(text)
    found = (audit.check_timing(cues, cps_limit=17.0, fps=24.0,
                                min_dur=1.0, max_dur=7.0)
             + audit.check_layout(cues, line_limit=42, max_lines=2)
             + audit.check_language(cues)
             + audit.check_gender(cues)
             + audit.check_content(cues))
    assert not found, [(f.kind, f.detail) for f in found]


@check("audit מודד קצב קריאה כמו שהתקן מודד")
def _audit_measures_reading_speed() -> None:
    import audit
    # עשרים תווים בשתי שניות = עשרה תווים לשנייה
    cue = srt.Cue(1, 0.0, 2.0, "א" * 20)
    assert abs(audit._cps(cue) - 10.0) < 0.01, audit._cps(cue)
    # סימני כיווניות אינם תווים לצורך קריאה
    marked = srt.Cue(1, 0.0, 2.0, "\u202b" + "א" * 20 + "\u202c")
    assert abs(audit._cps(marked) - 10.0) < 0.01, audit._cps(marked)


@check("כתובית בלי שום פיסוק עדיין מתפצלת בשקט")
def _splits_unpunctuated_on_silence() -> None:
    # המקרה שהמשתמש דיווח עליו: "היי היי" שנאמר פעמיים נדבק ל"היי"
    # שבא עשר שניות אחר כך. קודם הפונקציה יצאה מיד כשאין נקודה
    # בטקסט, ולכן דווקא הכתוביות שהמודל החזיר כרצף אחד — אלה שהכי
    # צריכות פיצול — נשארו שלמות
    cue = srt.Cue(1, 0.0, 9.0, "היי היי אחי אתה שומע אותי",
                  words=[(0.0, 0.4), (0.5, 0.9),          # "היי היי"
                         (8.0, 8.3), (8.4, 8.7), (8.8, 9.0)])
    cues = [cue]
    assert srt.split_long_cues(cues) >= 1, "לא פוצל בכלל"
    assert len(cues) >= 2, len(cues)
    # החיתוך נופל בתוך השקט הגדול, לא באמצע הדיבור
    assert 0.9 <= cues[0].end <= 8.0, cues[0].end
    # ושתי החלקים נושאים טקסט אמיתי, לא נחתכו באמצע מילה
    for part in cues[:2]:
        assert part.text.strip(), part
        assert not part.text.startswith(" "), repr(part.text)


@check("גבול מילה נבחר ולא אמצע מילה")
def _word_bound_lands_on_space() -> None:
    text = "אחת שתיים שלוש ארבע חמש"
    for share in (0.0, 0.25, 0.5, 0.75, 1.0):
        mark = srt._word_bound(text, share)
        assert text[mark] == " " or mark == 0, (share, mark, text[mark:])
    # בלי רווחים אין איפה לחתוך, ומחזירים אפס כדי שהקורא ידלג
    assert srt._word_bound("מילהאחת", 0.5) == 0


@check("hush_middle מוצא גם את רוחב השקט וגם את מקומו")
def _hush_middle_locates_silence() -> None:
    cue = srt.Cue(0, 0.0, 10.0, "טקסט",
                  words=[(0.0, 1.0), (1.2, 1.5), (7.5, 8.0), (9.0, 10.0)])
    width, mid = srt.hush_middle(cue)
    assert abs(width - 6.0) < 0.01, width      # מ-1.5 עד 7.5
    assert abs(mid - 4.5) < 0.01, mid          # האמצע
    # בלי תזמוני מילים אין מה למצוא, ואין קריסה
    assert srt.hush_middle(srt.Cue(0, 0.0, 5.0, "טקסט")) == (0.0, 0.0)


@check("audit מבדיל צעקה אמיתית ממיזוג, ושאלה מצירוף שנקרע")
def _audit_tells_real_speech_from_defect() -> None:
    import audit
    # "תעצרי! תעצרי! תעצרי!" הוא דיבור אמיתי בסרט אימה, לא הזיה.
    # הוא יורד להערה; מה שנשאר חסימה הוא צירוף שחוזר בתוך כתובית,
    # שהוא חתימה של הדבקת שתי אמירות נפרדות
    shout = srt.parse("1\n00:00:01,000 --> 00:00:03,000\n"
                      "תעצרי! תעצרי! תעצרי!")
    found = audit.check_content(shout)
    assert found and all(f.severity == audit.NOTE for f in found), \
        [(f.severity, f.kind) for f in found]

    merged = srt.parse("1\n00:00:01,000 --> 00:00:08,000\n"
                       "בחווה של חיות הבית שלי בחווה של חיות הבית שלי")
    kinds = {f.kind for f in audit.check_content(merged)}
    assert "מיזוג כפול" in kinds, sorted(kinds)

    # "מה?" היא שאלה שלמה ולא צירוף שנקרע, ואין להתריע עליה
    question = srt.parse("1\n00:00:01,000 --> 00:00:02,500\nמה?"
                         "\n\n2\n00:00:02,700 --> 00:00:04,000\nשום דבר.")
    kinds = {f.kind for f in audit.check_content(question)}
    assert "חיתוך באמצע צירוף" not in kinds, sorted(kinds)

    # אבל "של" בסוף כתובית נקרע, תמיד
    broken = srt.parse("1\n00:00:01,000 --> 00:00:02,500\nזה הבית של"
                       "\n\n2\n00:00:02,700 --> 00:00:04,000\nאבא שלי.")
    kinds = {f.kind for f in audit.check_content(broken)}
    assert "חיתוך באמצע צירוף" in kinds, sorted(kinds)


@check("חלון תרגום שנפל מקבל כמה ניסיונות, והאובדן נאמר למשתמש")
def _failed_window_retries_and_reports() -> None:
    flow = inspect.getsource(hebrew._translate_all)
    # קודם היה ניסיון שני אחד ואז טקסט המקור. נמדד בקובץ של סרט שלם:
    # 189 מתוך 840 כתוביות יצאו בשפת המקור, בשני רצפים רצופים
    assert "TRANSLATE_WINDOW_TRIES" in flow, "אין לולאת ניסיונות"
    assert "TRANSLATE_WINDOW_REST" in flow, "אין המתנה בין ניסיונות"
    assert config.TRANSLATE_WINDOW_TRIES >= 3, config.TRANSLATE_WINDOW_TRIES
    assert config.TRANSLATE_WINDOW_REST > 0, config.TRANSLATE_WINDOW_REST
    # והאובדן נאמר למשתמש, לא רק נכתב ללוג על השרת
    assert "untranslated" in flow and "on_step" in flow
    said = flow[flow.index("untranslated = "):]
    assert "await on_step(" in said, "האובדן לא מדווח למסך"


@check("ההמתנה על 429 היא מה שגוגל ביקשה, לא מספר קבוע")
def _honours_googles_retry_delay() -> None:
    from zovexsub import gemini
    # גוגל מחזירה RetryInfo בגוף התשובה, והתיעוד הרשמי אומר לכבד אותו.
    # קודם ישנו כאן GEMINI_COOLDOWN שניות קבועות בלי קשר לבקשה שלה,
    # וכל החלונות המקבילים נכנסו לשינה באותו רגע וחזרו ביחד — זה מה
    # שנראה כ"תקוע על 80 אחוז ואז קופץ עשר בבת אחת"
    assert gemini._retry_delay('{"retryDelay": "17s"}') == 17.0
    assert gemini._retry_delay('{"retryDelay": "4.5s"}') == 4.5
    assert gemini._retry_delay("{}") == 0.0

    fail = gemini.GeminiError("נפל", retry_after=23.0)
    assert fail.retry_after == 23.0
    assert gemini.GeminiError("בלי").retry_after == 0.0

    flow = inspect.getsource(gemini._call)
    assert "retry_after" in flow, "ההמתנה של גוגל אינה נקראת"
    assert "GEMINI_WAIT_CAP" in flow, "אין תקרה להמתנה"
    assert "random" in flow, "אין פיזור מקרי — החלונות יחזרו ביחד"
    # והתקרה אמיתית: מכסה יומית לא משתקת את ההרצה לשעות
    assert 30 <= gemini.GEMINI_WAIT_CAP <= 180, gemini.GEMINI_WAIT_CAP


@check("לולאת הפרומפט נותנת ציון, ומשווה רק מה שהשתנה")
def _harness_scores_translations() -> None:
    import harness
    from zovexsub import stt
    segs = [stt.Segment(index=i, start=i * 2.0, end=i * 2.0 + 1.8, text=t)
            for i, t in enumerate(["Hello there", "How are you",
                                   "Come here now"])]
    clean = harness.grade(segs, ["שלום לך.", "מה שלומך?", "בוא הנה."])
    assert clean.points == 0.0, clean.counts

    # כל פגם שהפרומפט אחראי לו נתפס ומקבל משקל
    broken = harness.grade(segs, ["שלום לך.", "How are you",
                                  "בוא הנה, קחי את זה."])
    assert broken.points > 0, broken.counts
    assert "לא תורגם" in broken.counts, broken.counts
    assert "מגדר מתנגש" in broken.counts, broken.counts
    # שורה שלא תורגמה שוקלת יותר מכל פגם אחר: זו אנגלית על המסך
    assert harness.WEIGHT["לא תורגם"] == max(harness.WEIGHT.values())

    # הציון מנורמל למאה שורות, אחרת אי אפשר להשוות בין קטעים
    longer = harness.grade(segs * 2, ["שלום לך.", "How are you",
                                      "בוא הנה."] * 2)
    one = harness.grade(segs, ["שלום לך.", "How are you", "בוא הנה."])
    assert abs(longer.points - one.points) < 0.01, (longer.points, one.points)

    # הבסיס חייב להיות בין הווריאציות, אחרת אין מול מה להשוות
    assert harness.VARIANTS["base"] == "", harness.VARIANTS["base"]
    # וכל ווריאציה היא תוספת לבסיס, לא שכתוב שלו
    for name, extra_text in harness.VARIANTS.items():
        assert name == "base" or extra_text.strip(), name


@check("מסלול שלישי: קובץ שהובא מתורגם בלי שהתזמונים יזוזו")
def _given_subtitle_translation_keeps_timing() -> None:
    from zovexsub import botmenu

    # הכפתור קיים, ושני המסלולים של "יש לי קובץ" נפרדים
    keys = [row[0][1] for row in botmenu.source_screen(1)[1]]
    assert "src:translate" in keys, keys
    assert "src:own" in keys, keys

    flow = inspect.getsource(pipeline.translate_given)
    # רק הגוף, בלי ה-docstring: הוא מונה בדיוק את השמות האלה כדי
    # להסביר למה הם אינם רצים, והבדיקה הייתה נתפסת על ההסבר עצמו
    body = "\n".join(line for line in flow.splitlines()
                     if not line.strip().startswith("#"))
    doc = pipeline.translate_given.__doc__ or ""
    body = body.replace(doc, "")
    # העיקר: אף פונקציה שמזיזה זמנים אינה נקראת. התזמונים של המשתמש
    # נכונים, והם בדיוק מה שהכי קשה לנו לייצר
    for moves_time in ("build_cues(", "split_overlong(", "split_long_cues(",
                       "snap_to_cuts(", "close_gaps(", "finalize(",
                       "apply_lead(", "apply_offset(", "drift_fit("):
        assert moves_time not in body, f"{moves_time} מזיז זמנים"
    # ‏wrap כן: הוא משנה רק היכן נשברת שורה, לא מתי היא מופיעה
    assert "srt.wrap(" in flow
    assert "cue.start" in flow and "cue.end" in flow

    # והאודיו נסרק — אבל רק בשביל מי מדבר
    assert "_carry_speakers" in flow
    assert "build_hebrew" in flow


@check("דובר מוצמד לפי חפיפה בזמן, ולא היכן שלא דיברו")
def _speakers_carry_by_overlap() -> None:
    from zovexsub import stt
    given = [stt.Segment(index=i, start=a, end=b, text=t)
             for i, (a, b, t) in enumerate([
                 (0.0, 2.0, "Hello"), (2.5, 4.5, "How are you"),
                 (5.0, 6.0, "Fine"), (20.0, 21.0, "Nobody")])]
    heard = [stt.Segment(index=0, start=0.0, end=2.1, text="x", speaker="A"),
             stt.Segment(index=1, start=2.4, end=4.6, text="y", speaker="B"),
             stt.Segment(index=2, start=4.9, end=5.1, text="z", speaker="A"),
             stt.Segment(index=3, start=5.1, end=6.2, text="w", speaker="B")]
    tagged = pipeline._carry_speakers(given, heard)
    assert tagged == 3, tagged
    # הדובר עם החפיפה הגדולה ביותר מנצח, גם כששניים נוגעים בכתובית
    assert [g.speaker for g in given[:3]] == ["A", "B", "B"], \
        [g.speaker for g in given]
    # והיכן שלא דיברו אין תווית, ולא ניחוש
    assert not given[3].speaker
    # בלי תוויות דובר בכלל אין קריסה — התרגום ימשיך בלי מגדר מהאודיו
    assert pipeline._carry_speakers(given, [stt.Segment(0, 0, 1, "a")]) == 0


@check("תדר היסוד נמדד נכון, ודממה ורעש אינם קול")
def _pitch_is_measured_not_guessed() -> None:
    import numpy as np, statistics
    from zovexsub import voice

    for want in (95, 113, 181, 220):
        moment = np.arange(int(voice.RATE * 1.2)) / voice.RATE
        # קול אנושי אינו סינוס טהור: הרמוניות, כמו בדיבור
        wave = sum(np.sin(2 * np.pi * want * h * moment) / h
                   for h in (1, 2, 3, 4, 5)).astype("float32")
        wave = (wave / np.max(np.abs(wave)) * 0.5).astype("float32")
        track = voice.pitch_track(wave)
        assert track, want
        got = statistics.median(track)
        assert abs(got - want) / want < 0.03, (want, got)

    assert not voice.pitch_track(np.zeros(16000, dtype="float32"))
    noise = (np.random.default_rng(1).standard_normal(16000) * 0.3)
    assert not voice.pitch_track(noise.astype("float32"))


@check("התפלגות רחבה אינה מכריעה מגדר — זו מוזיקה, לא קול")
def _wide_spread_refuses_to_decide() -> None:
    from zovexsub import voice

    # נמדד בפועל: קול של גבר עם מוזיקת רקע החזיר "נקבה" בביטחון מלא.
    # ההתפלגות הסגירה את הסיבה — שטוחה מ-90 עד 260 הרץ, בלי שום
    # פסגה. האוטוקורלציה עקבה אחרי המוזיקה, והחציון של רעש הוא
    # מספר חסר משמעות שנפל במקרה בצד הנשי
    assert voice.PACKED >= 0.5, voice.PACKED
    assert 0.1 <= voice.SPREAD <= 0.3, voice.SPREAD

    # תחום החפיפה בין גברים לנשים אמיתי, ושם אין הכרעה
    assert voice.decide(113.0) == "זכר"
    assert voice.decide(181.0) == "נקבה"
    assert voice.decide(150.0) == "", "בתחום החפיפה אסור להכריע"
    assert voice.MALE_BELOW < voice.FEMALE_ABOVE

    # ושורת הפרומפט נבנית רק ממי שהוכרע
    sure = voice.Verdict("א", 113.0, 300, "זכר", 0.9)
    unsure = voice.Verdict("ב", 150.0, 300, "", 0.9)
    row = voice.table({"א": sure, "ב": unsure})
    assert "א=זכר" in row and "ב" not in row, row
    assert voice.table({"ב": unsure}) == "", "בלי הכרעה אין שורה"


@check("מדידה מהקול גוברת על הסקה מהטקסט")
def _measured_gender_wins() -> None:
    flow = inspect.getsource(hebrew.build_hebrew)
    assert "measured" in flow
    # היכן שהמדידה שתקה, ההסקה מהטקסט ממשיכה להכריע לבדה
    assert "kept" in flow and "speaker_genders" in flow
    assert "measured" in inspect.signature(hebrew.build_hebrew).parameters
    assert "voice.measure" in inspect.getsource(pipeline.translate_given)


@check("המודד בודק הקצאות אמיתיות, ומסרב לרוץ על מכונה עמוסה")
def _bench_plans_are_meaningful() -> None:
    import bench

    cores = 18
    picks = [p for p in bench.plans(cores) if p[0] >= 1]
    # ההגדרה שרצה היום חייבת להיות בין הנבדקות, אחרת אין מול מה
    # להשוות. היא נקראת מההגדרות בפועל ולא מונחת מראש: הבדיקה
    # נשברה על השרת בדיוק מפני שהניחה מספרים, ושם .env מגדיר
    # BURN_SEGMENT_THREADS=3 — מה שהופך את burn_slots(18) ל-12
    now = bench.current(cores)
    assert now in picks, (now, picks)
    assert now == (config.burn_slots(cores), config.BURN_SEGMENT_THREADS)
    # ההקצאה הנוכחית נבדקת מול מספר הליבות, אבל אינה חייבת להיות
    # הקצאת-יתר: הבדיקה נפלה בדיוק כשהיא תוקנה ל-18 חוטים על 18
    # ליבות. מה שחייב להתקיים הוא שהיא סבירה ושהמודד יראה אותה
    assert cores // 2 <= now[0] * now[1] <= cores * 3, now

    totals = sorted({s * t for s, t in picks})
    # יש תצורות בדיוק על מספר הליבות, ויש מעליו — אחרת המדידה
    # לא יכולה להראות אם הקצאת-היתר עוזרת או מזיקה
    assert cores in totals, totals
    assert max(totals) > cores, totals
    # ושלוש תצורות נותנות אותו סך חוטים בחלוקה שונה: זו השאלה
    # שהספרות לא עונה עליה — הרבה תהליכים דקים מול מעט עבים
    same = [(s, t) for s, t in picks if s * t == cores]
    assert len(same) >= 3, same
    assert len({t for _, t in same}) >= 3, same

    # והמודד מסרב לרוץ כשיש ffmpeg אחר, אחרת המספרים חסרי ערך
    flow = inspect.getsource(bench.main)
    assert "pgrep" in flow and "ffmpeg" in flow
    assert "return 1" in flow


@check("שאלת רצועת השמע נשאלת בכל המסלולים, לא רק ביצירת כתוביות")
def _track_asked_on_every_path() -> None:
    from zovexsub import botjob

    # קודם שאלת הרצועה ישבה בתוך מסלול "תייצר לי כתוביות" בלבד,
    # והענף של "יש לי קובץ" יצא ב-return לפניה. מי שהביא קובץ
    # כתוביות משלו נצרב תמיד מהרצועה הראשונה בלי להישאל — גם
    # מטלגרם וגם מקישור
    run = inspect.getsource(botjob.run)
    assert run.count("_with_track(") == 2, run.count("_with_track(")
    # ואין יותר בלוק רצועות מועתק בתוך run עצמו
    assert "offer_track" not in run, "שאלת הרצועה שוכפלה"

    helper = inspect.getsource(botjob._with_track)
    assert "audio_tracks" in helper and "offer_track" in helper
    # רצועה אחת אינה מייצרת שאלה — לחיצה מיותרת בכל סרטון
    assert "len(tracks) <= 1" in helper and "await then(0)" in helper

    # הבחירה שורדת עד שקובץ הכתוביות מגיע, בהודעה נפרדת אחר כך
    assert "_track[int(chat_id)] = track" in run
    intake = inspect.getsource(botjob.take_subtitle)
    assert "_track.pop(chat, 0)" in intake, intake[-400:]

    # ומשם היא ממשיכה לתרגום ולצריבה
    after = inspect.getsource(botjob._after_subtitle)
    assert "track=track" in after and "work, track)" in after
    assert "track" in inspect.signature(botjob._after_subtitle).parameters
    # ‏_with_track שואל מה הרצועה ואינו מקבל אותה — הוא מקבל את
    # ההמשך שירוץ עם התשובה
    assert "then" in inspect.signature(botjob._with_track).parameters


@check("כתובית נעלמת עם סוף הדיבור ולא נשארת בשקט")
def _cue_leaves_when_speech_ends() -> None:
    # הכלל של ה-BBC: כתובית מופיעה עם תחילת הדיבור, נעלמת בערך עם
    # סיומו, ואינה נשארת יותר מכשנייה וחצי אחרי שהדובר הפסיק.
    # ‏finalize חתך עד כה לפי זמן קריאה בלבד ולא ידע מתי הדיבור נגמר
    cue = srt.Cue(1, 1.0, 9.0, "שלום לך",
                  words=[(1.0, 1.6), (2.2, 3.0)])
    assert srt.trim_to_speech([cue]) == 1
    assert abs(cue.end - (3.0 + config.SRT_LINGER)) < 0.01, cue.end

    # אבל קריאוּת גוברת: שורה צפופה שנאמרה מהר נשארת מספיק זמן
    dense = srt.Cue(2, 1.0, 9.0, "א" * 60, words=[(1.0, 1.5)])
    srt.trim_to_speech([dense])
    needed = 60 / config.SRT_READ_SPEED
    assert dense.end >= 1.0 + needed - 0.01, (dense.end, needed)

    # בלי תזמוני מילים אין מה לדעת, ולא נוגעים
    blind = srt.Cue(3, 1.0, 9.0, "טקסט")
    assert srt.trim_to_speech([blind]) == 0
    assert blind.end == 9.0

    # והפונקציה רק מקצרת. כתובית קצרה מכדי להיקרא אינה מתארכת כאן
    short = srt.Cue(4, 1.0, 1.4, "טקסט", words=[(1.0, 1.4)])
    srt.trim_to_speech([short])
    assert short.end == 1.4, short.end

    # ובצינור היא רצה לפני finalize, שאחרת היה חותך לפי קריאה בלבד
    flow = inspect.getsource(pipeline.run)
    assert flow.index("trim_to_speech") < flow.index("srt.finalize")


@check("הערה שזזה היא תנועה, וצריבה בסופה לא נראית תקועה")
def _note_movement_clears_stall() -> None:
    from zovexsub import progress as prog

    async def go() -> None:
        st = prog.Stage.__new__(prog.Stage)
        st.title = "🔥 צורב"; st.fraction = 0.0; st.note = ""
        st.total_bytes = 0; st.done_bytes = 0
        st.started = time.monotonic(); st.step_started = time.monotonic()
        st.last_edit = 0.0; st.last_text = ""; st._pulse = None
        st._lock = asyncio.Lock(); st._said_stalled = False; st.card = None

        async def flush(force): pass
        st._flush = flush

        await st.show(0.95, note="20/53 קטעים")
        st.step_started -= 300
        was = st.step_started
        # אותו אחוז בדיוק, הערה חדשה — זו תנועה אמיתית. נמדד אצל
        # המשתמש: "95% · אין תזוזה 48:01" בזמן ש-12 מקודדים עבדו,
        # והוא כמעט עצר עבודה תקינה בגלל זה
        await st.show(0.95, note="21/53 קטעים")
        assert st.step_started > was, "שעון התקיעה לא התאפס"

        st.step_started -= 300
        was = st.step_started
        # אותו אחוז ואותה הערה — כאן באמת אין תזוזה, והשעון נשאר
        await st.show(0.95, note="21/53 קטעים")
        assert st.step_started == was, "השעון התאפס לשווא"

    asyncio.run(go())

    # ובצריבה המקבילית ההערה נושאת את מונה הקטעים, שזז גם כשהאחוז
    # כמעט עומד — זו ההוכחה היחידה שהעבודה חיה
    burn = inspect.getsource(media.burn_parallel) \
        if hasattr(media, "burn_parallel") else inspect.getsource(media)
    assert "קטעים" in burn and "finished[0]" in burn
    # וכל קטע תורם לכל היותר את אורכו. בלי החסימה סכום החריגות
    # הקטנות של 53 קטעים נעל את האחוז על 95
    assert "min(1.0, max(0.0, fraction)) * length" in burn


@check("שאלת האיכות נשאלת רק כשיש באמת ממה לבחור")
def _quality_asked_only_when_real() -> None:
    from zovexsub import botmenu

    flow = inspect.getsource(botmenu.ask_quality) \
        if hasattr(botmenu, "ask_quality") else inspect.getsource(botmenu)

    # קודם כישלון בקריאת האיכויות הציג רשימה קבועה, וזו הבטחה שאי
    # אפשר לעמוד בה: המשתמש בחר 1080p מסרטון שאין לו. ביוטיוב
    # הקריאה נכשלת הרבה, ולכן זו הייתה התנהגות יומיומית
    assert "if len(tall) <= 1:" in flow, "עדיין נשאלת שאלה בלי איכויות"
    assert "_after_quality(choice, message_id)" in flow

    # ורזולוציה אחת אינה שאלה — ממשיכים איתה, כמו ברצועת שמע
    rows = botmenu.quality_keys([1080, 720, 360])
    picks = [b[1] for row in rows for b in row]
    assert "q:1080" in picks and "q:360" in picks, picks
    assert "q:best" in picks and "cancel" in picks, picks
    # הכפתורים נבנים מהרזולוציות שנמסרו, ולא מרשימה קבועה
    assert "q:480" not in picks, picks

    # וההמשך אחיד: אותה פונקציה גם כשנבחרה איכות וגם כשלא נשאלה
    after = inspect.getsource(botmenu._after_quality)
    assert "voice_keys" in after and "source_screen" in after


@check("קובץ עוגיות נבדק לפני שסומכים עליו")
def _cookie_file_is_checked() -> None:
    good = "\n".join([
        "# Netscape HTTP Cookie File",
        "\t".join([".youtube.com", "TRUE", "/", "TRUE", "1793000000",
                    "SID", "abc123"]),
        "\t".join([".youtube.com", "TRUE", "/", "TRUE", "1790000000",
                    "LOGIN_INFO", "xyz"]),
        "\t".join([".youtube.com", "TRUE", "/", "TRUE", "0",
                    "YSC", "session"]),
        # דומיין זר אינו נספר, אחרת קובץ של אתר אחר ייראה תקין
        "\t".join([".example.com", "TRUE", "/", "FALSE", "1793000000",
                    "foo", "bar"]),
    ])
    rows, soonest, keys = fetch.read_cookie_file(good)
    assert rows == 3, rows
    assert "SID" in keys and "LOGIN_INFO" in keys, keys
    # התפוגה הקרובה היא זו שתקבע מתי החיבור מת
    assert soonest == 1790000000.0, soonest

    # טקסט שאינו קובץ עוגיות אינו עובר בשקט
    assert fetch.read_cookie_file("סתם טקסט") == (0, 0.0, [])
    assert fetch.read_cookie_file("") == (0, 0.0, [])
    # ושורה קטועה אינה מפילה את הקריאה
    assert fetch.read_cookie_file(".youtube.com\tTRUE\t/") == (0, 0.0, [])

    # הבדיקה החיה מריצה simulate בלבד ואינה מורידה דבר
    probe = inspect.getsource(fetch.cookies_work)
    assert "--simulate" in probe and "--cookies" in probe
    assert "-o" not in probe, "הבדיקה אסור שתוריד קובץ"
    assert config.COOKIES_PATH.endswith("cookies.txt"), config.COOKIES_PATH


@check("יוטיוב מקבלת את פותר האתגר, ואתרים אחרים לא")
def _youtube_gets_challenge_solver() -> None:
    # יוטיוב דורשת פתרון אתגר JavaScript לפני שהיא מוסרת פורמטים.
    # בלי הסקריפט הפותר היא מחזירה "No video formats found" — שגיאה
    # שנראית כמו חסימה או כמו עוגיות פגות ואינה לא זה ולא זה. נמדד
    # אצל המשתמש עם עוגיות תקינות לגמרי
    was = config.YTDLP_COMPONENTS
    try:
        config.YTDLP_COMPONENTS = "ejs:github"
        for link in ("https://www.youtube.com/watch?v=x",
                     "https://youtu.be/x"):
            args = fetch._browser_args(link)
            assert "--remote-components" in args, (link, args)
            assert "ejs:github" in args, args
            # וביוטיוב לא נוגעים ב-User-Agent: הוא חלק מזרימת ה-PO token
            assert "--user-agent" not in args, args

        other = fetch._browser_args("https://example.com/v.mp4")
        assert "--remote-components" not in other, other
        assert "--user-agent" in other, other

        # וריק מכבה לגמרי, למי שמתקין את הפותר ידנית
        config.YTDLP_COMPONENTS = ""
        assert fetch._browser_args("https://youtu.be/x") == []
    finally:
        config.YTDLP_COMPONENTS = was

    # והקוד כבר יודע לאתר deno גם כשה-PATH של systemd לא כולל אותו
    assert hasattr(fetch, "deno_ready") and hasattr(fetch, "child_env")


@check("כתוביות הקישור נקראות, וידניות קודמות לאוטומטיות")
def _linked_subtitles_are_listed() -> None:
    import json

    # זה הקיצור הגדול ביותר שיש לנו: כתוביות שהועלו לסרטון נושאות
    # תזמונים נכונים — הדבר שהכי קשה לנו לייצר — ולכן קישור שיש לו
    # כתוביות אינו צריך תמלול בכלל, על כל ההזיות שבא איתו
    fake = json.dumps({
        "subtitles": {"en": [{"ext": "vtt"}], "he": [{"ext": "vtt"}]},
        "automatic_captions": {"en": [{"ext": "vtt"}],
                               "es": [{"ext": "vtt"}],
                               "he": [{"ext": "vtt"}]},
    }).encode()

    class _Proc:
        returncode = 0

        async def communicate(self):
            return fake, b""

    async def _fake_exec(*a, **k):
        return _Proc()

    real = fetch.asyncio.create_subprocess_exec
    fetch.asyncio.create_subprocess_exec = _fake_exec
    try:
        out = asyncio.run(fetch.subtitle_tracks("https://youtu.be/x"))
    finally:
        fetch.asyncio.create_subprocess_exec = real

    # ידניות ראשונות: האוטומטיות הן תמלול מכונה של יוטיוב, ואין להן
    # שום יתרון על התמלול שלנו חוץ מהתזמון
    assert [t["code"] for t in out][:2] == ["en", "he"], out
    assert all(not t["auto"] for t in out[:2]), out
    assert out[2]["code"] == "es" and out[2]["auto"], out
    # ושפה שיש לה ידנית אינה נספרת שוב כאוטומטית
    assert len(out) == 3, out
    # והשמות מתורגמים ולא נשארים קודים
    assert out[1]["name"] == "עברית", out[1]

    # ההורדה מבקשת SRT ואינה מורידה את הווידאו
    grab = inspect.getsource(fetch.grab_subtitles)
    assert "--skip-download" in grab and "--convert-subs" in grab
    assert "srt" in grab
    # ומסלול אוטומטי ומסלול ידני אינם אותו דגל
    assert "--write-auto-subs" in grab and "--write-subs" in grab


@check("כתוביות אוטומטיות מנוקות מתגיות ומחזרה מתגלגלת")
def _auto_captions_are_cleaned() -> None:
    # יוטיוב מציגה כתובית אוטומטית כשתי שורות שנעות מלמטה למעלה,
    # ולכן כל כתובית חוזרת על השורה האחרונה של קודמתה. היא גם נושאת
    # חותמת זמן לכל מילה בתוך הטקסט. בלי ניקוי הכל נכנס לתרגום
    raw = "\n\n".join([
        "1\n00:00:01,000 --> 00:00:03,000\n"
        "hello<00:00:01.500> there<00:00:02.100> friend",
        "2\n00:00:03,000 --> 00:00:05,000\n"
        "hello there friend\nhow are<00:00:04.200> you",
        "3\n00:00:05,000 --> 00:00:07,000\n"
        "how are you\n<c.colorE5E5E5>fine thanks</c>",
    ])
    cues = srt.parse(raw)
    assert srt.clean_auto_captions(cues) == 3
    assert cues[0].text == "hello there friend", cues[0].text
    # השורה שכבר הוצגה אינה מוצגת שוב
    assert cues[1].text == "how are you", cues[1].text
    assert cues[2].text == "fine thanks", cues[2].text
    # והתזמונים לא זזו — זו כל הסיבה שלקחנו את הכתוביות האלה
    assert cues[0].start == 1.0 and cues[2].end == 7.0

    # טקסט נקי אינו משתנה
    clean = srt.parse("1\n00:00:01,000 --> 00:00:03,000\nשלום לך")
    assert srt.clean_auto_captions(clean) == 0
    assert clean[0].text == "שלום לך"


@check("כתוביות עברית מהקישור אינן מתורגמות, ואחרות נשאלות")
def _hebrew_subs_are_not_translated() -> None:
    from zovexsub import botmenu

    assert botmenu.is_hebrew_code("he")
    assert botmenu.is_hebrew_code("iw"), "iw הוא הקוד הישן של עברית"
    assert botmenu.is_hebrew_code("he-IL")
    assert not botmenu.is_hebrew_code("en")
    assert not botmenu.is_hebrew_code("")

    def offered(code: str) -> list:
        _, keys = botmenu.source_screen(
            1, "", [{"code": code, "name": "שפה", "auto": False}])
        # כל כפתור הוא (תווית, מזהה), והמזהה הוא b[1]
        return [b[1] for row in keys for b in row
                if b[1].startswith("src:linked")]

    # עברית: אין מה לתרגם, ולכן אין בכלל אפשרות כזאת
    assert offered("he") == ["src:linked_raw"], offered("he")
    assert offered("iw") == ["src:linked_raw"], offered("iw")
    # שפה אחרת: שתי האפשרויות מוצגות במפורש
    assert set(offered("en")) == {"src:linked", "src:linked_raw"}, offered("en")

    # ובצד המבצע, רק "linked" מסומן לתרגום
    from zovexsub import botjob
    flow = inspect.getsource(botjob.run)
    assert 'choice.source in ("linked", "linked_raw")' in flow
    assert 'if choice.source == "linked":' in flow
    assert "_translating.add" in flow and "_translating.discard" in flow
    # וכתוביות אוטומטיות מנוקות לפני שהן ממשיכות
    assert "clean_auto_captions" in flow


@check("חסימה גיאוגרפית מוסברת, ואינה נראית כמו תקלה אצלנו")
def _geo_block_is_explained() -> None:
    # נמדד אצל המשתמש: heights ו-subtitle_tracks חזרו ריקים, הוא חיפש
    # את התקלה בקוד שלנו שעה שלמה, והסיבה הייתה שהמעלה חסם את ישראל
    raw = ("ERROR: [youtube] X: The uploader has not made this video "
           "available in your country")
    # ההודעה כשאין פרוקסי. על השרת יש פרוקסי ב-.env, והבדיקה נפלה שם
    saved = (config.FETCH_PROXY, config.FETCH_PROXY_GEO)
    config.FETCH_PROXY, config.FETCH_PROXY_GEO = "", ""
    try:
        said = fetch._explain(raw, "https://youtu.be/X")
    finally:
        config.FETCH_PROXY, config.FETCH_PROXY_GEO = saved
    assert "חסום" in said and "ישראל" in said, said
    assert "FETCH_PROXY" in said, said
    # ואומרים במפורש מה לא יעזור, כדי שלא ירדוף אחרי הפתרון הלא נכון
    assert "עוגיות" in said and "לא יעזרו" in said, said

    # הסבר אחר לא נגרר לכאן
    other = fetch._explain("ERROR: Sign in to confirm you are not a bot",
                           "https://youtu.be/X")
    assert "חסום לצפייה מישראל" not in other, other

    # והקריאות שבדקו את הקישור כבר אינן בולעות את השגיאה
    # כולן עוברות דרך _info_json, שקורא את השגיאה ומסביר אותה — ומנסה
    # שוב דרך הפרוקסי של חו"ל כשהסרטון חסום בישראל
    helper = inspect.getsource(fetch._read_info)
    assert "stderr=asyncio.subprocess.PIPE" in helper
    assert "_explain(" in helper
    assert fetch._next_route.__code__ and "FETCH_PROXY_GEO" in inspect.getsource(
        fetch._next_route)
    for name in ("heights", "subtitle_tracks", "audio_options"):
        flow = inspect.getsource(getattr(fetch, name))
        assert "_info_json(" in flow, f"{name} עדיין שותק על כישלון"


@check("תקרת הזמן של קטע מתחשבת בכמה רצים במקביל")
def _segment_timeout_knows_about_parallelism() -> None:
    flow = inspect.getsource(media._burn_parallel)

    # זה היה השורש של כל הלולאה. נמדד בלוג אצל המשתמש:
    #   "הצריבה עברה את תקרת הזמן (30 דקות) ונעצרה"
    # ואחריה 89 ניסיונות חוזרים. התקרה חושבה לקטע בודד, כאילו הוא
    # מקבל מכונה שלמה — בעוד תשעה קטעים חולקים אותה וכל אחד מתקדם
    # בתשיעית מהקצב. קטע תקין לגמרי נחתך באמצע, הצריבה נכשלה,
    # והניסיון החוזר התחיל הכל מחדש
    assert "burn_timeout(span * busy)" in flow, "התקרה אינה מתחשבת במקביליות"
    assert "burn_slots" in flow

    # ובמספרים: תשעה קטעים במקביל חייבים לקבל יותר מקטע בודד
    one = config.burn_timeout(119.0)
    many = config.burn_timeout(119.0 * 9)
    assert many > one * 2, (one, many)

    # קובץ שנפסל בבדיקת השימוש-מחדש עדיין נמחק, ולא נבדק שוב בסבב הבא
    assert "piece.unlink()" in flow

    # אבל אין יותר אימות שמודד קטע מיד אחרי הצריבה: הוא מדד גם
    # קבצים שעדיין נכתבו — ffprobe מחזיר עליהם "moov atom not found"
    # או את אורך המקור שנותר — ומחק קטעים תקינים
    after = flow[flow.index("_run_progress(cmd, length"):]
    assert "duration_seconds(piece)" not in after, \
        "אימות אחרי צריבה מודד קבצים שעדיין נכתבים"


@check("ירידה גדולה באחוז היא התחלה מחדש, ורעש קטן אינו")
def _big_drop_is_a_restart() -> None:
    from zovexsub import progress as prog

    async def go() -> None:
        st = prog.Stage.__new__(prog.Stage)
        st.title = "🔥 צורב"; st.fraction = 0.0; st.note = ""
        st.total_bytes = 0; st.done_bytes = 0
        st.started = time.monotonic(); st.step_started = time.monotonic()
        st.last_edit = 0.0; st.last_text = ""; st._pulse = None
        st._lock = asyncio.Lock(); st._said_stalled = False; st.card = None

        async def flush(force): pass
        st._flush = flush

        # נמדד אצל המשתמש: "95% · 0/87 קטעים". הצריבה המקבילית נפלה,
        # דחפה 95% לפס, והניסיון השני רץ מאפס מתחת לפס תקוע
        await st.show(0.95, note="82/87 קטעים")
        assert st.fraction == 0.95
        await st.show(0.0, note="מתחיל ניסיון שני")
        assert st.fraction == 0.0, st.fraction
        await st.show(0.03, note="2/87 קטעים")
        assert abs(st.fraction - 0.03) < 1e-9, st.fraction
        # אבל עדכון שהגיע לא בסדר עדיין אינו מקפיץ אחורה
        await st.show(0.01)
        assert abs(st.fraction - 0.03) < 1e-9, st.fraction

    asyncio.run(go())
    assert 0.05 <= prog.RESTART_DROP <= 0.5, prog.RESTART_DROP

    # והניסיון החוזר מדווח אפס, ולא "כמעט סיימתי"
    outer = inspect.getsource(media.burn)
    assert 'on_progress(0.0, "מתחיל ניסיון שני")' in outer, outer[-500:]
    assert 'on_progress(ASSEMBLE_FROM, "מרכיב שוב")' not in outer


@check("קובץ מעל שני ג'יגה עולה מקבילית ולא בחיבור יחיד")
def _big_upload_goes_parallel() -> None:
    from zovexsub import fastio

    # נמדד אצל המשתמש: 1.6MB/s על קובץ של 3.1GB, בזמן ששישה־עשר
    # חיבורים ישבו בטלים. MAX_PARTS היה 4000 קשיח — ערך החשבון
    # הרגיל — ולכן כל קובץ מעל 1.95GB חרג, והמסלול המקבילי ויתר
    assert fastio.MAX_PARTS == config.TG_MAX_PARTS
    assert config.TG_MAX_PARTS >= 8000, config.TG_MAX_PARTS

    def parallel(gb: float) -> bool:
        size = int(gb * 1073741824)
        return -(-size // fastio.PART) <= fastio.MAX_PARTS

    # בתיעוד של טלגרם התקרה אינה מתחשבת בגודל החלק, ולכן הגודל
    # המרבי מושג רק עם חלקים של 512KB: 8000 חלקים הם 4GB
    assert fastio.PART == 512 * 1024, fastio.PART
    for gb in (1.5, 2.5, 3.1, 3.9):
        assert parallel(gb), f"{gb}GB עדיין נופל לחיבור יחיד"
    # ומעבר לתקרת הפרימיום טלגרם ממילא דוחה
    assert not parallel(4.5)

    # והמסלול המקבילי פותח חיבורים אמיתיים, לא אחד
    assert config.TG_CONNECTIONS > 1, config.TG_CONNECTIONS
    assert fastio._connections(3 * 1073741824, config.TG_CONNECTIONS) \
        == config.TG_CONNECTIONS


@check("מודד הרשת מסרב לרוץ מול הבוט, ואינו שולח דבר")
def _netbench_is_safe() -> None:
    import netbench

    flow = inspect.getsource(netbench)
    # הבוט מחזיק את אותו סשן, ושתי התחברויות במקביל שוברות אותו
    assert "bot_running()" in flow and "is-active" in flow
    assert "systemctl stop zovexsub" in flow

    # החלקים מועלים ואינם נשלחים: טלגרם זורקת חלקים שלא הורכבו,
    # ולכן שום הודעה אינה נוצרת ושום מקום אחסון אינו נתפס
    assert "send_file" not in flow and "send_message" not in flow
    assert "_parallel_upload" in flow

    # נתונים אקראיים, אחרת דחיסה ברשת מזייפת את הקצב
    assert "os.urandom" in flow
    # וקובץ המבחן נמחק גם כשהמדידה נפלה
    assert "finally:" in flow and "unlink" in flow

    # ההגדרה שרצה היום נמדדת יחד עם השאר, אחרת אין מול מה להשוות
    assert "config.TG_CONNECTIONS" in flow


def _film(count: int = 160):
    """סרט מדומה: שני חלקי אודיו, ובכל חלק הדוברים A ו-B מחדש."""
    from zovexsub.stt import Segment
    out = []
    for i in range(count):
        part = 1 if i < count // 2 else 2
        out.append(Segment(index=i, start=i * 2.0, end=i * 2.0 + 1.5,
                           text=f"please bring me number {i}",
                           speaker=f"{part}-{'AB'[i % 2]}"))
    return out


def _build(segs, model, measured=None, notes="הנחיות\n@מגדר: 1-A=נקבה"):
    """מריץ את build_hebrew כולו מול מודל מדומה, בלי רשת."""
    from zovexsub import gemini, groqfix, spelling
    asked = []

    async def fake(system, prompt, **kw):
        asked.append((system, prompt, kw))
        if system == hebrew.TRANSLATE_SYSTEM and kw.get("trace") is not None:
            kw["trace"]["model"] = "gemini-flash-latest"
        return model(system, prompt, kw)

    async def ready():
        return notes

    async def clean_words(_lines, _known=""):
        return {}

    saved = gemini.ask_json, spelling.suspects, config.CONDENSE, config.GROQ_API_KEYS
    gemini.ask_json, spelling.suspects = fake, clean_words
    config.CONDENSE, config.GROQ_API_KEYS = False, []

    async def go():
        return await hebrew.build_hebrew(
            segs, "en", measured=measured, research=asyncio.ensure_future(ready()))

    try:
        lines, _ = asyncio.run(go())
    finally:
        (gemini.ask_json, spelling.suspects, config.CONDENSE,
         config.GROQ_API_KEYS) = saved
    return lines, asked


def _asked_lines(prompt: str) -> list[int]:
    tail = prompt.split("לפי האינדקסים שלהן:")[1].split("החזר JSON")[0]
    return [int(n) for n in re.findall(r"^\[(\d+)\]", tail, re.M)]


@check("[GENDERS_REACH_PROMPTS] המגדר שנמדד מהקול מגיע לכל שלב, וגובר על הניחוש")
def _measured_genders_reach_every_prompt() -> None:
    def model(system, prompt, kw):
        if system == hebrew.SPEAKER_SYSTEM:
            return {"speakers": [{"id": "1-A", "gender": "נקבה"},
                                 {"id": "1-B", "gender": "זכר"},
                                 {"id": "2-B", "gender": "לא ידוע"}]}
        if system == hebrew.TRANSLATE_SYSTEM:
            return {"lines": [{"i": i, "he": f"תביא לי את מספר {i}"}
                              for i in _asked_lines(prompt)]}
        return {"fixes": []}

    _, asked = _build(_film(), model, measured={"1-A": "זכר", "2-A": "נקבה"})
    # הקול אמר זכר, הטקסט והחקר אמרו נקבה — הקול קובע, ואין שורה סותרת
    for stage in (hebrew.TRANSLATE_SYSTEM, hebrew.CHECK_SYSTEM,
                  hebrew.ADDRESSEE_SYSTEM):
        prompts = [p for s, p, _ in asked if s == stage]
        assert prompts, stage[:40]
        first, last = prompts[0], prompts[-1]
        assert "1-A=זכר" in first and "1-A=נקבה" not in first, first[:400]
        assert "2-A=נקבה" in last, last[:400]
        # נעוצים רק הדוברים שבקטע, ומי שלא הוכרע אינו נועץ ניחוש
        row = next(r for r in last.splitlines() if r.startswith("מגדר הדוברים"))
        assert "2-A" in row and "2-B" not in row, row


@check("[ADDRESSEE_ALL_LINES] מגדר הפנייה נבדק בכל שורה, אחרון, ומשנה רק צורות")
def _addressee_checks_every_line() -> None:
    order = []

    def model(system, prompt, kw):
        if system == hebrew.SPEAKER_SYSTEM:
            return {"speakers": [{"id": w, "gender": "זכר"}
                                 for w in ("1-A", "1-B", "2-A")]}
        if system == hebrew.TRANSLATE_SYSTEM:
            return {"lines": [{"i": i, "he": f"תביא לי את מספר {i}"}
                              for i in _asked_lines(prompt)]}
        order.append("משמעות" if system == hebrew.CHECK_SYSTEM else "מגדר")
        if system == hebrew.ADDRESSEE_SYSTEM:
            body = prompt.split("השורות לבדיקה:")[1]
            rows = sorted({int(n) for n in re.findall(r"^\[(\d+)\]", body, re.M)})
            seen.update(rows)
            # תיקון נקי, ותיקון שמנצל את ההזדמנות לנסח מחדש
            return {"fixes": [
                {"i": i, "he": f"תביאי לי את מספר {i}" if i % 2
                 else f"תביאי מהר את המספר {i}"} for i in rows]}
        return {"fixes": []}

    seen: set = set()
    segs = _film()
    lines, _ = _build(segs, model)
    # גבר שמגדרו ודאי פונה לאישה: גם השורות שלו נבדקות
    assert seen == set(range(len(segs))), len(seen)
    assert order.index("מגדר") > max(i for i, s in enumerate(order)
                                     if s == "משמעות"), order
    assert lines[1] == "תביאי לי את מספר 1", lines[1]
    assert lines[2] == "תביאי לי את מספר 2", lines[2]


@check("[SPEAKER_PER_PART] אותיות דובר מחלקי אודיו שונים אינן אותו אדם")
def _speaker_labels_do_not_leak_between_parts() -> None:
    from zovexsub import gemini_stt

    def word(at, who, length=0.5):
        return {"text": "x", "start": at, "end": at + length, "speaker": who}

    # חלק 1 נגמר ב-600, חלק 2 מתחיל ב-590. בחפיפה מדבר האדם שחלק 1 קרא
    # לו B וחלק 2 קרא לו A
    results = {
        0: [word(5, "A"), word(300, "B"), *(word(590 + k * .5, "B") for k in range(8))],
        1: [*(word(590 + k * .5, "A") for k in range(8)), word(700, "A"), word(800, "B")],
        2: [word(1300, "A")],
    }
    flat = [{**w, "part": i} for i in results for w in results[i]]
    names = {(w["part"], old["speaker"]): w["speaker"]
             for w, old in zip(gemini_stt.link_speakers(flat, results), flat)}
    assert names[(0, "A")] != names[(1, "A")], names
    assert names[(0, "B")] == names[(1, "A")] == "1-B", names   # אותו אדם
    assert names[(1, "B")] not in (names[(0, "A")], names[(0, "B")]), names
    # בלי חפיפה אין לפי מה לחבר, ולכן אדם חדש
    assert names[(2, "A")] == "3-A", names
    # ובלי זיהוי דוברים כלום לא נתקע
    assert gemini_stt.link_speakers([{**word(1, ""), "part": 0}],
                                    {0: [word(1, "")]})[0]["speaker"] == ""


@check("[STUCK_ON_WEAK] מכסה שנגמרה פעם אחת אינה משאירה את הבוט על המודל החלש")
def _strong_model_returns_after_quota() -> None:
    import types
    from zovexsub import gemini
    now, state, used = [1000.0], {"code": "daily"}, []

    class Reply:
        def __init__(self, code, text): self.status_code, self.text = code, text
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    class Web:
        async def post(self, url, **kw):
            name = url.split("/")[-1].split(":")[0]
            if "lite" not in name and state["code"]:
                wait = "3600s" if state["code"] == "daily" else "20s"
                return Reply(429, '{"retryDelay": "%s"}' % wait)
            used.append(name)
            return Reply(200, "")

    class Pool:
        def __init__(self): self.turn = 0
        shared = None
        async def wait_for_free(self, usable=None):
            self.turn += 1
            keys = [k for k in ("k1", "k2") if usable is None or usable(k)]
            if not keys:
                raise gemini.AllKeysBusy("test")
            return keys[self.turn % len(keys)]
        def penalize(self, *a): pass
        def report_ok(self, *a): pass
        def mask(self, key): return key

    async def web(): return Web()
    async def same(name): return name
    async def nap(seconds):
        now[0] += seconds
        if state["code"] == "minute":
            state["code"] = ""                # המכסה לדקה חזרה

    saved = (gemini.client, gemini._resolve, gemini._pool, gemini.time,
             gemini.asyncio, config.GEMINI_API_KEYS)
    gemini.client, gemini._resolve, gemini._pool = web, same, Pool()
    gemini.time = types.SimpleNamespace(monotonic=lambda: now[0])
    gemini.asyncio = types.SimpleNamespace(**{**vars(asyncio), "sleep": nap})
    config.GEMINI_API_KEYS = ["k1", "k2"]
    gemini._blocked.clear()
    try:
        trace: dict = {}
        asyncio.run(gemini.ask_json("s", "u", strong=True, trace=trace))
        assert gemini.is_weak(trace["model"]), trace   # אין ברירה, ונאמר מי ענה
        assert not gemini.strong_ready()
        now[0] += 7200
        state["code"] = ""
        assert gemini.strong_ready()
        asyncio.run(gemini.ask_json("s", "u"))
        assert not gemini.is_weak(used[-1]), used      # חזר לבד למודל הטוב

        # מכסה לדקה: strong ממתין לה, ולא יורד למודל החלש
        state["code"] = "minute"
        asyncio.run(gemini.ask_json("s", "u", strong=True, trace=trace))
        assert not gemini.is_weak(trace["model"]), trace
    finally:
        (gemini.client, gemini._resolve, gemini._pool, gemini.time,
         gemini.asyncio, config.GEMINI_API_KEYS) = saved
        gemini._blocked.clear()
        gemini._overloaded.clear()


@check("[MEANING] בדיקת המשמעות רואה דובר, קול והקשר, ומכוונת לשורות חשודות")
def _meaning_review_sees_the_scene() -> None:
    from zovexsub import qa_checks
    # מקרים אמיתיים מקבצים שתוקנו ביד
    for source, line, why in (
            ("Not until he apologizes. To all of us.",
             "עד שהוא יתנצל. בפני כולנו.", "השלילה"),
            ("Oh, Miss Notty.", "מה קרה לך?", "שאלה"),
            ("- It's my deck. - You stacked the deck,", "- זה שלי.", "שני דוברים")):
        assert any(why in d for d in qa_checks.doubts(source, line)), (source, line)
    for source, line in (("I don't know what you want.", "אין לי מושג מה אתה רוצה."),
                         ("Are you ready?", "מוכנה?"), ("Ben gidiyorum.", "אני הולך.")):
        assert not qa_checks.doubts(source, line), qa_checks.doubts(source, line)

    segs = _film(100)
    segs[7].text = "I will never bring you number 7"
    segs[8].refs["קול"] = "אישה"

    def model(system, prompt, kw):
        if system == hebrew.TRANSLATE_SYSTEM:
            return {"lines": [{"i": i, "he": f"תביא לי את מספר {i}"}
                              for i in _asked_lines(prompt)]}
        if system == hebrew.CHECK_SYSTEM and "[7] ⚠" in prompt:
            return {"fixes": [
                {"i": 7, "he": "לעולם לא אביא לך את מספר 7"},
                {"i": 9, "he": "תביא let me see"},              # לא נקי
                {"i": 10, "he": "מאוד " * 40}]}                 # לא כתובית
        return {"fixes": []}

    lines, asked = _build(segs, model)
    first = next((p, k) for s, p, k in asked if s == hebrew.CHECK_SYSTEM)
    assert "[8] קול: אישה" in first[0] and "דובר: 1-A" in first[0]
    assert first[1]["thinking"] == config.REVIEW_THINKING and first[1]["strong"]
    assert lines[7] == "לעולם לא אביא לך את מספר 7", lines[7]
    assert lines[9] == "תביא לי את מספר 9" and lines[10] == "תביא לי את מספר 10"


@check("הגהה, עריכה וקיצור אינם הופכים זכר לנקבה אחרי שהמגדר נקבע")
def _late_stages_keep_gender() -> None:
    from zovexsub import genderforms as forms
    for a, b in (("עייף", "עייפה"), ("תביא", "תביאי"), ("אתה", "את"),
                 ("ואתה", "ואת"), ("שלך", "שלכם"), ("רוצה", "רוצים"),
                 ("ילד", "ילדה"), ("בוא", "בואי")):
        assert forms.variant(a, b) and forms.variant(b, a), (a, b)
    for a, b in (("עלי", "עליי"), ("תכנסו", "תיכנסו"), ("מטאטן", "מטאטא"),
                 ("בית", "כלב"), ("הולך", "הלך")):
        assert not forms.variant(a, b), (a, b)
    lines = ["תביאי לי את המטאטן", "אני עייפה מזה", "להקיא אותי החוצה"]
    hebrew._take_edits(lines, {0: "תביא לי את המטאטא", 1: "אני עייף מזה",
                               2: "לפלוט אותי"})
    assert lines == ["תביאי לי את המטאטן", "אני עייפה מזה", "לפלוט אותי"], lines
    flow = inspect.getsource(hebrew.build_hebrew)
    assert flow.count("_take_edits(lines") == 2
    for stage in (hebrew.repair_spelling, hebrew.condense):
        assert "genderforms.flips" in inspect.getsource(stage), stage


@check("חלון תרגום נחתך בשתיקה ולא באמצע שיחה, וכל שורה בדיוק בחלון אחד")
def _windows_cut_at_scene_breaks() -> None:
    from zovexsub.stt import Segment
    at, segs = 0.0, []
    for i in range(130):
        at += 30.0 if i == 41 else 2.0          # הסצנה מתחלפת לפני שורה 41
        segs.append(Segment(index=i, start=at, end=at + 1.5, text="x"))
    cuts = hebrew._windows(segs)
    assert cuts[0] == (0, 41), cuts
    assert [i for a, b in cuts for i in range(a, b)] == list(range(130)), cuts
    assert max(b - a for a, b in cuts) <= hebrew.WINDOW
    assert hebrew._windows(segs[:1]) == [(0, 1)] and hebrew._windows([]) == []


@check("חלון שהמודל החלש תרגם מתורגם שוב כשהמודל הטוב חוזר, ואחרת נשמר ונאמר")
def _weak_windows_are_redone() -> None:
    from zovexsub import gemini
    segs, said, state = _film(100), [], {"weak": True}

    async def fake(system, prompt, trace=None, **kw):
        rows = _asked_lines(prompt)
        weak = state["weak"] and rows[0] == 0
        trace["model"] = "gemini-flash-lite" if weak else "gemini-flash"
        word = "גרוע" if weak else "טוב"
        return {"lines": [{"i": i, "he": f"{word} {i}"} for i in rows]}

    async def watch(note, _fraction):
        said.append(note)
        if "משפר" in note:
            state["weak"] = state["stay"]

    saved = gemini.ask_json, gemini.strong_ready
    gemini.ask_json, gemini.strong_ready = fake, lambda: True
    try:
        state["stay"] = False
        out = asyncio.run(hebrew._translate_all(segs, "en", "", watch))
        assert all(line.startswith("טוב") for line in out), out[:3]
        assert not any("חלש" in s and "⚠️" in s for s in said)
        state.update(weak=True, stay=True)
        out = asyncio.run(hebrew._translate_all(segs, "en", "", watch))
        assert out[0] == "גרוע 0" and out[-1] == "טוב 99", (out[0], out[-1])
        assert any("⚠️" in s and "חלש" in s for s in said), said[-3:]
    finally:
        gemini.ask_json, gemini.strong_ready = saved


def _quota_world(answers, keys=("k1", "k2"), listed=None):
    """גוגל מדומה: answers(model, key, body) ← (קוד, טקסט). מחזיר מריץ ויומן."""
    import types
    from zovexsub import gemini, keypool
    asked, now = [], [1000.0]

    class Reply:
        def __init__(self, code, text): self.status_code, self.text = code, text
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    class Web:
        async def post(self, url, headers=None, json=None, timeout=None):
            model = url.split("/")[-1].split(":")[0]
            asked.append((model, headers["x-goog-api-key"], json))
            return Reply(*answers(model, headers["x-goog-api-key"], json))

    async def web(): return Web()
    async def names(key):
        return list(listed) if listed is not None else [
            *config.GEMINI_STRONG_MODELS, "gemini-pro-latest",
            "gemini-flash-latest", "gemini-flash-lite-latest"]
    async def nap(seconds): now[0] += max(seconds, 0.01)

    def run(make):
        fields = ("client", "_list_models", "_pool", "time", "asyncio")
        saved = [getattr(gemini, f) for f in fields]
        saved_keys, saved_time = config.GEMINI_API_KEYS, (keypool.time, keypool.asyncio)
        state = (gemini._blocked, gemini._overloaded, gemini._resolved,
                 gemini._dead, gemini._revoked)
        kept = [s.copy() for s in state]
        clock = types.SimpleNamespace(monotonic=lambda: now[0])
        slept = types.SimpleNamespace(**{**vars(asyncio), "sleep": nap})
        gemini.client, gemini._list_models = web, names
        gemini._pool = keypool.KeyPool("t", list(keys), rpm=0)
        gemini.time = keypool.time = clock
        gemini.asyncio = keypool.asyncio = slept
        config.GEMINI_API_KEYS = list(keys)
        for s in state: s.clear()
        try:
            return asyncio.run(make(gemini))
        finally:
            for f, v in zip(fields, saved): setattr(gemini, f, v)
            keypool.time, keypool.asyncio = saved_time
            config.GEMINI_API_KEYS = saved_keys
            for s, k in zip(state, kept): s.clear(); s.update(k)
    return run, asked, now


@check("[STRONG_CHAIN] מכסה יומית במודל חזק אחד ← החזק הבא, ולא flash-lite")
def _strong_chain_before_weak() -> None:
    strong = config.GEMINI_STRONG_MODELS
    assert len(strong) >= 5 and not any("lite" in m or "pro" in m for m in strong)
    # כך גוגל עונה באמת: מכסה יומית עם "נסה שוב בעוד 30 שניות"
    daily = ('{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", '
             '"retryDelay": "30s"} ' + "x" * 500)
    gone: set[str] = set()

    def answers(model, key, body):
        if model == "gemini-pro-latest":
            return 429, "x" * 600 + " limit: 0, model: pro"
        return (429, daily) if model in gone else (200, "")

    run, asked, now = _quota_world(answers)

    async def flow(gemini):
        who = []
        begun = now[0]
        for spent in range(len(strong) + 1):
            trace: dict = {}
            await gemini.ask_json("s", "u", strong=True, trace=trace)
            who.append(trace["model"])
            gone.update(strong[:spent + 1])
            if gone.issuperset(strong):
                gone.add("gemini-flash-latest")    # כינוי לאחד מהם, אותה מכסה
        # על מכסה יומית לא ממתינים: היא לא תחזור בעוד דקה
        assert gemini.is_weak(who[-1]) and now[0] - begun < 10, now[0] - begun
        # מודל שנגמר להיום לא נשאל שוב, גם אחרי "30 שניות"
        now[0] += 60
        before = len(asked)
        await gemini.ask_json("s", "u", strong=True)
        again = {m for m, _, _ in asked[before:]} & (gone | {"gemini-pro-latest"})
        now[0] += 26 * 3600
        gone.clear()
        trace = {}
        await gemini.ask_json("s", "u", strong=True, trace=trace)
        return who, again, trace["model"]

    who, again, morning = run(flow)
    assert who[:len(strong)] == strong, who
    assert not again, again
    assert morning == strong[0], morning


@check("[STRONG_CHAIN] מכסה לדקה חוסמת מודל אחד במפתח, לא את המפתח כולו")
def _minute_quota_blocks_only_the_model() -> None:
    strong = config.GEMINI_STRONG_MODELS
    run, asked, now = _quota_world(
        lambda m, k, b: (429, '{"retryDelay": "40s"}') if m == strong[0]
        else (200, ""), keys=("only",))

    async def flow(gemini):
        trace: dict = {}
        begun = now[0]
        await gemini.ask_json("s", "u", model=strong[0], strong=True, trace=trace)
        return trace["model"], now[0] - begun

    model, waited = run(flow)
    assert model == strong[1] and waited < 5, (model, waited)


@check("[STRONG_CHAIN] מודל שאינו בחשבון מדולג; שדה או קטע שנדחו לא מפילים את הקריאה")
def _missing_or_refusing_model_is_skipped() -> None:
    strong = config.GEMINI_STRONG_MODELS

    def answers(model, key, body):
        gen = body["generationConfig"]
        if model == strong[1]:
            return (400, "Unknown thinking level") if "thinkingConfig" in gen else (
                400, "video is not supported")
        if model == strong[2] and "thinkingConfig" not in gen:
            return 500, "החשיבה נעלמה גם מהמודל הבא"
        return 200, ""

    run, asked, _ = _quota_world(answers, listed=[
        *strong[1:], "gemini-9.9-pro", "gemini-flash-lite-latest"])

    async def flow(gemini):
        trace: dict = {}
        await gemini.ask_json("s", "u", model=strong[0], strong=True,
                              thinking="HIGH", clip=b"mp4", trace=trace)
        return trace["model"]

    assert run(flow) == strong[2]
    assert not any("pro" in m or m == strong[0] for m, _, _ in asked), asked
    part = asked[-1][2]["contents"][0]["parts"]
    assert part[0]["inlineData"]["mimeType"] == "video/mp4" and part[1] == {"text": "u"}
    assert part[0]["mediaProcessing"] == "STATIC"


@check("[STRONG_CHAIN] הבודק אינו המודל שתרגם, ומכסת החיפוש לא חוסמת את המודל")
def _reviewer_is_another_model() -> None:
    from zovexsub import gemini
    first = config.GEMINI_STRONG_MODELS[0]
    assert config.REVIEW_MODEL != first and config.ADDRESSEE_MODEL != first
    for lead in (config.REVIEW_MODEL, config.ADDRESSEE_MODEL, config.LIGHT_MODEL):
        chain = gemini._chain(lead)
        assert chain[0] == lead and gemini.is_weak(chain[-1])
        assert set(config.GEMINI_STRONG_MODELS) <= set(chain), chain
    run, asked, _ = _quota_world(
        lambda m, k, b: (429, '"PerDay" "retryDelay": "30s"') if b.get("tools")
        else (200, ""))

    async def flow(gemini):
        try:
            await gemini._call(first, {"tools": [1], "generationConfig": {}})
        except gemini.GeminiError:
            pass
        return gemini._spent(first)

    assert run(flow) is False
    assert len(asked) <= 10, len(asked)


@check("[GROQ_TWO_QUOTAS] שתי המכסות עובדות יחד, ומה שנבדק לא אובד כשהזמן נגמר")
def _groq_uses_both_quotas() -> None:
    from zovexsub import groqfix, cloudllm
    models = config.GROQ_FIX_MODELS
    assert len(models) >= 2 and not any("llama-3.3-70b" in m for m in models)
    # gpt-oss דרך Groq חינמי; ה-API הרשמי של OpenAI בתשלום ואינו בשימוש
    for name in ("groqfix", "cloudllm", "config", "stt"):
        text = (Path(config.__file__).parent / f"{name}.py").read_text(encoding="utf-8")
        assert "api.openai.com" not in text, name
    used, stuck = [], [False]

    async def ask(model, key, system, listing):
        used.append(model)
        if stuck[0] and "[0]" not in listing:
            raise groqfix.Busy("429", 3600.0)
        if len(used) == 1:
            raise groqfix.Busy("429", 0.3)
        first = int(re.search(r"\[(\d+)\]", listing).group(1))
        return [{"i": first, "he": "שלום לך חבר"}, "זבל", {"i": "x"}]

    saved = (groqfix._ask, config.GROQ_API_KEYS, config.GROQ_PROOF_TIMEOUT)
    groqfix._ask, config.GROQ_API_KEYS = ask, ["k"]
    lines = ["שלום לך חברר"] * 400
    try:
        groqfix._rest.clear()
        out = asyncio.run(groqfix.proofread(lines, ["hi"] * 400))
        assert sorted(out) == [0, 100, 200, 300], out
        assert set(used) == set(models), used
        groqfix._rest.clear()
        stuck[0], config.GROQ_PROOF_TIMEOUT = True, 5.0
        begun = time.monotonic()
        out = asyncio.run(groqfix.proofread(lines, ["hi"] * 400))
        assert sorted(out) == [0] and time.monotonic() - begun < 5, out
    finally:
        groqfix._ask, config.GROQ_API_KEYS, config.GROQ_PROOF_TIMEOUT = saved
        groqfix._rest.clear()


@check("[WATCH_SCENE] מעבר הפנייה מקבל את הסצנה הנכונה, והזמנים ליד השורות מדויקים")
def _addressee_watches_the_scene() -> None:
    import subprocess
    import tempfile
    from zovexsub import gemini, media
    work = Path(tempfile.mkdtemp())
    film = work / "film.mkv"
    # הבהירות עולה עם הזמן: מהפריים הראשון בקטע יודעים מאיזו שנייה הוא נגזר
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=black:s=128x72:r=6:d=400,format=gray,"
                    "geq=lum='mod(T\\,200)+16'",
                    "-f", "lavfi", "-i", "sine=300:r=16000:d=400",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                    str(film)], check=True)
    small = asyncio.run(media.small_copy(film, work / "small.mp4"))
    assert small.stat().st_size < 4 * 1024 * 1024

    def luma(clip: bytes) -> int:
        path = work / "c.mp4"
        path.write_bytes(clip)
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-f",
             "rawvideo", "-pix_fmt", "gray", "-"], check=True,
            capture_output=True).stdout[1000]

    segs = _film(160)                         # שורה כל שתי שניות
    asked, broken = [], [False]

    async def fake(system, prompt, **kw):
        asked.append((prompt, kw.get("clip")))
        if broken[0] and kw.get("clip"):
            raise gemini.GeminiError("video refused")
        return {"fixes": [{"i": 130, "he": "את באה"}]}

    async def go(footage):
        return await hebrew.enforce_addressee(
            segs, ["אתה בא"] * 160, "הנחיות", None, footage)

    async def ready(value):
        async def give():
            if isinstance(value, Exception):
                raise value
            return value
        return await go(asyncio.ensure_future(give()))

    saved = gemini.ask_json
    gemini.ask_json = fake
    try:
        assert asyncio.run(ready(small))[130] == "את באה"
        assert len(asked) == 2 and all(clip for _, clip in asked)
        prompt, clip = next(a for a in asked if "[159] דובר" in a[0])
        # החלון השני: שורות 120-159, מהשנייה 240. הקטע מתחיל ב-236
        # (הבהירות נמתחת מטווח 16-235 לטווח מלא)
        assert abs(luma(clip) - 36 * 255 / 219) <= 2, luma(clip)
        assert "[120] בקטע: 00:04" in prompt and "[159] בקטע: 01:22" in prompt
        assert "[110] בקטע" not in prompt and hebrew.SCENE_NOTE in prompt

        # הווידאו נדחה ← אותו חלון שוב, בלי וידאו ובלי ההוראה להסתכל
        broken[0] = True
        asked.clear()
        assert asyncio.run(ready(small))[130] == "את באה"
        plain = [p for p, clip in asked if not clip]
        assert len(plain) == 2 and not any("בקטע" in p for p in plain)

        # קובץ קול, או כשל בהכנה — עובד בדיוק כמו קודם
        for nothing in (None, media.FFmpegError("no video")):
            asked.clear()
            assert asyncio.run(ready(nothing))[130] == "את באה"
            assert len(asked) == 2 and not any(clip for _, clip in asked)
    finally:
        gemini.ask_json = saved
    # סרט דליל בדיבור: הקטע לא גדל בלי גבול, ואף שורה לא נופלת בין החלונות
    from zovexsub.stt import Segment
    sparse = [Segment(index=i, start=i * 30.0, end=i * 30.0 + 2, text="x")
              for i in range(200)]
    cuts = hebrew._addressee_starts(sparse, list(range(200)), True)
    assert [i for a, b in cuts for i in range(a, b)] == list(range(200))
    assert all(sparse[b - 1].end - sparse[a].start <= hebrew.ADDRESSEE_SPAN
               for a, b in cuts), cuts


@check("[SILENT_CUT] תמלול שחזר קטוע מתומלל שוב, ומודל שחסר מוחלף בדור הקודם")
def _silent_transcript_cut_is_noticed() -> None:
    from zovexsub import gemini_stt, vad
    assert len(gemini_stt.MODELS) >= 2, gemini_stt.MODELS
    known, new, old = gemini_stt.MODELS[:], "gemini-transcribe-1", "older"
    calls, state = [], {"missing": False}

    def chunk(path, key, diarize, model):
        calls.append(model)
        if model == new and state["missing"]:
            raise RuntimeError("404 NOT_FOUND model")
        stop = 200 if model == new else 590
        return [{"text": "a", "start": float(s), "end": s + 0.5, "speaker": "A"}
                for s in range(0, stop, 2)], "tr"

    spoken = [[(0.0, 600.0)]]
    async def speech(path): return spoken[0]

    saved = (gemini_stt._one_chunk, vad.speech_spans, config.GEMINI_API_KEYS,
             gemini_stt._missing[:], gemini_stt._pool._keys)
    gemini_stt._one_chunk, vad.speech_spans = chunk, speech
    config.GEMINI_API_KEYS = ["k"]
    gemini_stt._pool.replace_keys(["k"])

    async def go():
        words, _, _ = await gemini_stt._chunk_words(Path("x"), True)
        return await gemini_stt._whole(Path("x"), words, 600.0, True)

    try:
        gemini_stt._missing.clear()
        gemini_stt.MODELS[:] = [new, old]
        assert asyncio.run(go())[-1]["start"] > 580 and calls == [new, old], calls
        # אותו חור, אבל בלי דיבור בו (מוזיקה) — לא מתמללים שוב
        calls.clear()
        spoken[0] = [(0.0, 200.0)]
        asyncio.run(go())
        assert calls == [new], calls
        # המודל החדש אינו בחשבון: עוברים לישן, ולא מוותרים על ג'ימיני
        calls.clear()
        state["missing"] = True
        assert asyncio.run(go()) and calls == [new, old], calls
        assert gemini_stt._models() == [old]
    finally:
        (gemini_stt._one_chunk, vad.speech_spans, config.GEMINI_API_KEYS) = saved[:3]
        gemini_stt._missing[:] = saved[3]
        gemini_stt.MODELS[:] = known
        gemini_stt._pool.replace_keys(saved[4])


@check("קצב הקריאה הוא של מבוגרים, לא של ילדים")
def _reading_speed_matches_the_standards() -> None:
    # שלושה מקורות בלתי תלויים: נטפליקס 20 למבוגרים ו-17 לילדים,
    # IWSLT 2024 הגבילו ל-21, ומדריכי כתוביות נוקבים ב-17. כאן ישב
    # 13 — מתחת לכולם, קצב של ילדים — ולכן כל כתובית נמתחה מעבר
    # לנדרש, והחציון שלנו יצא קצר ברבע מתרגום אולפן באותו סרט
    assert 17.0 <= config.SRT_READ_SPEED <= 21.0, config.SRT_READ_SPEED

    # ובפועל: שורה של 34 תווים דורשת שתי שניות ולא שתיים ושלושה רבעים
    need = 34 / config.SRT_READ_SPEED
    assert abs(need - 2.0) < 0.1, need


@check("זיכרון התרגום שומר רק מה שאושר, ומתאים לפי מילים")
def _translation_memory_works() -> None:
    import tempfile
    from zovexsub import memory

    was = config.MEMORY_PATH
    config.MEMORY_PATH = tempfile.mktemp(suffix=".jsonl")
    try:
        added = memory.add([
            ("You should go home now, Sarah.",
             "כדאי שתלכי הביתה עכשיו, שרה."),
            ("Come here, my friend.", "בוא הנה, חבר שלי."),
            ("I am not going anywhere.", "אני לא הולך לשום מקום."),
            # אותו מקור פעמיים אינו מוסיף מידע, ורק מגדיל את הסיכוי
            # שדוגמה אחת תשתלט על הפרומפט
            ("You should go home now, Sarah.", "כפילות"),
            # שורה בלי מילות תוכן אינה יכולה להיות מותאמת לכלום
            ("...", "ריק"),
        ], source="he_12.srt")
        assert added == 3, added

        # התאמה לפי מילים, כפי שנמדד עדיף על התאמה לפי משמעות
        hits = memory.find(["You should go home, Sarah"])
        assert hits, "לא נמצאה התאמה קרובה"
        assert "Sarah" in hits[0]["src"], hits[0]
        assert hits[0]["score"] > 0.5, hits[0]

        # דוגמה רחוקה גרועה מאין דוגמה, ולכן יש סף
        assert memory.find(["Quantum entanglement physics lecture"]) == []
        assert config.MEMORY_FLOOR > 0

        # והפרומפט מבקש לחקות סגנון ולא תוכן
        text = memory.as_prompt(hits)
        assert "סגנון" in text and "לא את התוכן" in text, text
        assert memory.as_prompt([]) == ""

        # מעט דוגמאות וטובות, ולא הרבה ורחוקות
        assert 1 <= config.MEMORY_EXAMPLES <= 8, config.MEMORY_EXAMPLES
    finally:
        Path(config.MEMORY_PATH).unlink(missing_ok=True)
        config.MEMORY_PATH = was




@check("הזיכרון המובחר ממתין לאישור, ורק המנהל יכול לאשר")
def _curated_memory_is_owner_only() -> None:
    import asyncio
    import tempfile
    from zovexsub import allowlist, botmenu, localbot, memory

    was_path = config.MEMORY_PATH
    was_owner = config.BOT_OWNER
    folder = tempfile.mkdtemp()
    config.MEMORY_PATH = str(Path(folder) / "memory.jsonl")
    config.BOT_OWNER = 8658294616
    edits: list[str] = []

    async def fake_edit(chat, message_id, text, **kw):
        edits.append(text)
        return {}

    was_edit = localbot.edit
    was_tap = localbot.tap
    was_call = localbot.call

    async def fake_call(method, **kw):
        return {}

    async def fake_tap(*a, **kw):
        return {}

    localbot.edit = fake_edit
    localbot.tap = fake_tap
    localbot.call = fake_call
    try:
        # שני מסלולי התרגום כותבים את הזוגות לתיקיית העבודה
        work = Path(folder) / "work"
        work.mkdir()
        assert memory.write_pairs(work, [
            ("Come here, my friend.", "בוא הנה, חבר שלי."),
            ("You should go home, Sarah.", "כדאי שתלכי הביתה, שרה."),
            # שורה בלי תרגום אינה זוג
            ("Nothing", ""),
        ]) == 2
        pairs = memory.read_pairs(work)
        assert len(pairs) == 2, pairs

        token = memory.stage(pairs, source="movie.mkv")
        assert token and memory.waiting(token) == 2, token
        # הזוגות עברו לתיקיית ההמתנה, כי תיקיית העבודה נמחקת
        assert memory.pending_dir().exists()

        def press(user_id: int, data: str):
            return botmenu._press({
                "id": "1", "data": data,
                "from": {"id": user_id, "first_name": "x"},
                "message": {"message_id": 7, "chat": {"id": user_id}},
            })

        # מי שמורשה להשתמש בבוט אינו מורשה לזרוע את הזיכרון שמנחה
        # את כל התרגומים הבאים. 123 מורשה במפורש, כדי שהבדיקה
        # תעבור את שער ההרשאות הכללי ותגיע לשער של הקטגוריה
        was_ids = config.ALLOW_IDS
        config.ALLOW_IDS = tuple(was_ids) + (123,)
        try:
            asyncio.run(press(123, f"mem:{token}"))
        finally:
            config.ALLOW_IDS = was_ids
        assert memory.load() == [], memory.load()
        assert not edits, edits

        assert allowlist.owner() == 8658294616
        asyncio.run(press(8658294616, f"mem:{token}"))
        bank = memory.load()
        assert len(bank) == 2, bank
        assert bank[0]["from"] == "movie.mkv", bank[0]
        assert edits and "נשמר" in edits[-1], edits
        # הקובץ הממתין נעלם, כדי שהכפתור לא יישאר חי לנצח
        assert memory.waiting(token) == 0

        # ושם קובץ שמגיע מרשת אינו נקרא כנתיב
        try:
            memory._token_path("../../etc/passwd")
            raise AssertionError("מפתח לא חוקי התקבל")
        except ValueError:
            pass
    finally:
        localbot.edit = was_edit
        localbot.tap = was_tap
        localbot.call = was_call
        config.MEMORY_PATH = was_path
        config.BOT_OWNER = was_owner
        shutil.rmtree(folder, ignore_errors=True)


@check("חלון התרגום מקבל את ההתאמות מהזיכרון המובחר")
def _memory_reaches_the_prompt() -> None:
    source = Path("zovexsub/hebrew.py").read_text(encoding="utf-8")
    # ‫החיפוש הוא פר-חלון: התאמה רלוונטית לקטע אחד היא דוגמה רחוקה
    # לקטע אחר, ודוגמה רחוקה מזיקה
    assert "memory.find([s.text for s in window])" in source
    assert "{pinned}{examples}" in source



def _fake_film(count: int, even: bool, seed: int, scale: float,
               offset: float, drop: int = 0):
    """בונה שני קבצי כתוביות של "אותו סרט", מוסטים זה מזה.

    הצד העברי הוא ציר הזמן הנכון, והמקור מוסט בהיסט ובהפרש קצב —
    בדיוק מה שקורה בין שני קבצים שירדו ממקומות שונים. כל שורה נושאת
    את המספר שלה, ולכן אפשר לבדוק אם ההצמדה אמיתית או רק נראית טוב
    """
    import random
    random.seed(seed)
    raw, at = [], 10.0
    for i in range(count):
        span = 2.2 if even else max(1.0, random.randint(1, 9) * 0.45)
        raw.append((at, at + span, i, random.randint(3, 60)))
        at += span + (0.4 if even else random.uniform(0.1, 2.5))
    source = [srt.Cue(index=k + 1, start=(s - offset) / scale,
                      end=(e - offset) / scale, text=f"S{i} " + "x" * w)
              for k, (s, e, i, w) in enumerate(raw)]
    hebrew = [srt.Cue(index=k + 1, start=s, end=e, text=f"H{i} " + "ש" * w)
              for k, (s, e, i, w) in enumerate(raw)]
    if drop:
        # האולפן דילג על שורות, כמו שמתרגם אמיתי עושה
        hebrew = [c for k, c in enumerate(hebrew) if k % drop != 5]
    return source, hebrew


def _misaligned(pairs) -> int:
    wrong = 0
    for said, heb in pairs:
        want = heb.split()[0][1:]
        got = [p[1:] for p in said.split() if p.startswith("S")]
        if want not in got:
            wrong += 1
    return wrong


@check("הצמדת כתוביות אולפן עומדת בהיסט, בהפרש קצב ובהשמטות")
def _studio_alignment_is_exact() -> None:
    from zovexsub import studio

    # המקרה שהפיל את הגרסה הראשונה: כתוביות בקצב קבוע לגמרי, שבהן
    # הזזה בכתובית אחת נותנת כמעט אותו ציון חפיפה. 54 מתוך 54 הזוגות
    # יצאו אז שגויים בעוד הציון נראה מושלם
    source, hebrew = _fake_film(60, True, 3, 25 / 23.976, 7.3)
    pairs = studio.align(source, hebrew)
    assert len(pairs) == 60, len(pairs)
    assert _misaligned(pairs) == 0, _misaligned(pairs)

    # וקובץ שנראה כמו קובץ אמיתי: אורכים משתנים, והאולפן השמיט שורות
    source, hebrew = _fake_film(400, False, 7, 25 / 23.976, 7.3, drop=17)
    pairs = studio.align(source, hebrew)
    assert _misaligned(pairs) == 0, _misaligned(pairs)
    assert studio.aligned_well(pairs, len(hebrew))

    # היסט שלילי גדול, והכיוון ההפוך של הפרש הקצב
    for scale, offset in ((1.0, -43.5), (23.976 / 25, 2.0)):
        source, hebrew = _fake_film(200, False, 23, scale, offset)
        pairs = studio.align(source, hebrew)
        assert _misaligned(pairs) == 0, (scale, offset, _misaligned(pairs))

    # ושני קבצים של סרטים שונים אינם מצטמדים — ונזרקים
    one, _ = _fake_film(200, False, 31, 1.0, 0.0)
    _, two = _fake_film(200, False, 41, 1.0, 0.0)
    assert not studio.aligned_well(studio.align(one, two), len(two))


@check("כתוביות אולפן נשמרות בספרייה, ומזדווגות גם כשהגיעו בנפרד")
def _studio_library_learns() -> None:
    import tempfile
    from zovexsub import learn, memory, studio

    was = config.MEMORY_PATH
    folder = tempfile.mkdtemp()
    config.MEMORY_PATH = str(Path(folder) / "memory.jsonl")
    drop = Path(folder) / "incoming"
    drop.mkdir()
    try:
        source, hebrew = _fake_film(120, False, 5, 25 / 23.976, 6.0)
        src_file = drop / "The.Movie.2019.1080p.BluRay.x264-GRP.en.srt"
        heb_file = drop / "The Movie 2019 BluRay heb.srt"
        src_file.write_text(srt.render(source), encoding="utf-8")
        heb_file.write_text(srt.render(hebrew), encoding="utf-8")

        # קובץ מקור לבד אינו מלמד דבר על עברית — וגם אינו נזרק
        first = learn.absorb(src_file, src_file.name)
        assert first.waiting and not first.pairs, first.text()
        assert not first.style_blocks

        # ואז העברית של אותו סרט מגיעה, והזוגות נוצרים. שמות הקבצים
        # שונים לגמרי — הזיווג הוא לפי גלעין השם, בלי רעש המפיצים
        second = learn.absorb(heb_file, heb_file.name)
        assert second.pairs > 100, second.text()
        assert len(memory.load()) == second.pairs
        # הזוגות אמיתיים, ולא רק קיימים
        assert _misaligned([(i["src"], i["he"]) for i in memory.load()]) == 0
        # זווג, ולכן אינו נכנס גם לבנק הסגנון
        assert second.style_blocks == 0, second.text()

        # אותו קובץ שוב אינו מוסיף דבר. בלי הרישום, קטעי הסגנון היו
        # נכנסים שוב ומקבלים משקל כפול בלי שאיש החליט על כך
        again = learn.absorb(heb_file, heb_file.name)
        assert again.pairs == 0 and again.style_blocks == 0, again.text()
        assert len(memory.load()) == second.pairs

        # ועברית לבד, בלי מקור: סגנון ולא זוגות
        _, alone = _fake_film(80, False, 9, 1.0, 0.0)
        solo = drop / "Another Film 2021 hebrew.srt"
        solo.write_text(srt.render(alone), encoding="utf-8")
        third = learn.absorb(solo, solo.name)
        assert third.style_blocks > 0 and third.pairs == 0, third.text()
        assert len(memory.load()) == second.pairs

        # הסגנון נכנס לפרומפט במשבצת משלו, מסומן כסגנון ולא כתרגום
        text = studio.style_prompt(seed=1)
        assert "סגנון" in text and "אל תיקח ממנה מילים" in text, text

        # והמדידה: תקרות אמיתיות מתוך הקבצים, בלי מודל ובלי רשת
        stats = studio.profile(alone)
        assert stats["cues"] == len(alone), stats
        assert stats["cps_p90"] >= stats["cps_median"], stats
        assert learn.merge_profiles([stats])["files"] == 1
    finally:
        config.MEMORY_PATH = was
        shutil.rmtree(folder, ignore_errors=True)


@check("כתוביות שנשלחו בלי וידאו מגיעות ללימוד, ורק מהמנהל")
def _studio_files_route_to_learning() -> None:
    import asyncio
    from zovexsub import botmenu, learn, localbot

    was_owner = config.BOT_OWNER
    config.BOT_OWNER = 8658294616
    was_studio = botmenu.on_studio
    was_subtitle = botmenu.on_subtitle
    was_waiting = botmenu.on_waiting
    was_greet = botmenu.greet
    was_say = localbot.say
    seen: list[str] = []

    async def to_studio(chat, file_id, name):
        seen.append(f"studio:{name}")

    async def to_subtitle(chat, file_id, name):
        seen.append(f"subtitle:{name}")

    async def to_greet(chat, file_id, size, name, message_id):
        seen.append(f"greet:{name}")

    async def quiet(*a, **kw):
        return {}

    botmenu.on_studio = to_studio
    botmenu.on_subtitle = to_subtitle
    botmenu.greet = to_greet
    localbot.say = quiet
    try:
        def send(user_id, name, mime="", waiting=False):
            seen.clear()
            botmenu.on_waiting = (lambda chat: waiting)
            asyncio.run(botmenu._incoming({
                "message_id": 1,
                "chat": {"id": user_id},
                "from": {"id": user_id, "first_name": "x"},
                "document": {"file_id": "f", "file_name": name,
                             "file_size": 40_000, "mime_type": mime},
            }))
            return list(seen)

        owner = config.BOT_OWNER
        # המנהל שולח כתוביות בלי וידאו — זה לימוד, לא צריבה
        assert send(owner, "film.heb.srt") == ["studio:film.heb.srt"]
        # וחבילה שלמה, שהיא הדרך היחידה להכניס עשרות קבצים מטלפון
        assert send(owner, "pack.zip") == ["studio:pack.zip"]
        assert send(owner, "pack", mime="application/zip") \
            == ["studio:pack"]
        # אבל כשיש עבודה שממתינה דווקא לקובץ הזה, הוא לצריבה
        assert send(owner, "film.srt", waiting=True) == ["subtitle:film.srt"]
        # ומשתמש רגיל אינו מלמד את הבוט. שים לב ש-123 אינו מורשה
        # בכלל, ולכן הוא נעצר כבר בשער ההרשאות
        assert send(123, "film.heb.srt") == []
        # גם משתמש מורשה אינו מלמד: הספרייה מנחה כל תרגום עתידי
        was_ids = config.ALLOW_IDS
        config.ALLOW_IDS = tuple(was_ids) + (123,)
        try:
            assert send(123, "film.heb.srt") == ["subtitle:film.heb.srt"]
        finally:
            config.ALLOW_IDS = was_ids
        # וסרטון נשאר סרטון
        assert send(owner, "film.mp4", mime="video/mp4") == ["greet:film.mp4"]

        # וזיווג לפי גלעין השם עומד בשמות של קבוצות הפצה שונות
        assert learn.same_film("the movie 2019 grp", "the movie 2019")
        assert learn.same_film("the dark house 2012 yify",
                               "the dark house 2012 ctrlhd")
        # שנה אחרת היא סרט אחר, גם כששאר השם זהה
        assert not learn.same_film("the movie 2019", "the movie 2021")
        assert not learn.same_film("the movie 2019", "another film 2019")
    finally:
        botmenu.on_studio = was_studio
        botmenu.on_subtitle = was_subtitle
        botmenu.on_waiting = was_waiting
        botmenu.greet = was_greet
        localbot.say = was_say
        config.BOT_OWNER = was_owner


@check("מדריך העברית נמדד מהאולפן, ואינו מחושב בזמן תרגום")
def _hebrew_guide_is_measured() -> None:
    import random
    import tempfile
    from zovexsub import idiom, studio

    was_path = config.MEMORY_PATH
    was_floor = config.IDIOM_MIN_LINES
    folder = tempfile.mkdtemp()
    config.MEMORY_PATH = str(Path(folder) / "memory.jsonl")
    config.IDIOM_MIN_LINES = 100
    try:
        random.seed(5)
        # "אולפן": עברית מדוברת, כתיב מלא, גרשיים עבריים, מקף דו-שיח
        theirs = ["אין מצב שהוא דיבר ככה", "בוא נזוז מפה, יאללה",
                  "מה הולך כאן בכלל", "תקשיבי, זה לא עובד ככה",
                  "- תשמע אותי רגע\n- אין לי זמן",
                  'הוא קרא לזה \u05f4הפרויקט\u05f4', "אוקיי, הבנתי אותך"]
        cues = [srt.Cue(index=i + 1, start=i * 3.0, end=i * 3.0 + 2.0,
                        text=random.choice(theirs)) for i in range(400)]
        studio.add_style(cues, "studio.srt")
        # "אנחנו": נכון דקדוקית, אבל נשמע מתורגם — וכתיב חסר
        mine = ["זה בלתי אפשרי שהוא דבר בצורה הזאת",
                "הבה נעזוב את המקום הזה", "מה בדיוק מתרחש כאן",
                "הקשיבי, זה אינו עובד בצורה הזאת",
                'הוא קרא לזה "הפרויקט"', "אוקי, הבנתי אותך",
                "אינו יכול להיות"]
        idiom.remember_ours([random.choice(mine) for _ in range(400)],
                            "ours")

        data = idiom.cached_compare()
        studio_side = [row["gram"] for row in data["studio"]]
        ours_side = [row["gram"] for row in data["ours"]]
        # הכלי מוצא את ההבדל האמיתי בין השניים
        assert "ככה" in studio_side, studio_side
        assert "בצורה הזאת" in ours_side, ours_side
        # וחיתוכים חופפים של אותו ביטוי אינם מציפים את הרשימה.
        # נמדד: שמונה-עשר המקומות התמלאו בשלושה ביטויים בפועל
        assert not ("מה הולך" in studio_side
                    and "מה הולך כאן" in studio_side), studio_side

        # כתיב מלא וחסר, בלי רשימה ידנית
        forms = {row["use"]: row["not"] for row in idiom.spelling()}
        assert forms.get("אוקיי") == "אוקי", forms
        assert forms.get("דיבר") == "דבר", forms
        # ולא כל שתי מילים שנראות דומות הן אותה מילה. נמדד:
        # "אני" ו"אינו" קיבלו אותו מפתח, והמדריך יצא עם כלל שגוי
        assert "אני" not in forms, forms
        assert not idiom._same_word("אני", "אינו")
        assert idiom._same_word("דבר", "דיבר")
        assert idiom._same_word("אוקי", "אוקיי")

        # סימנים שאנגלית אינה מכירה כלל
        rules = " ".join(idiom.conventions())
        assert "גרשיים" in rules, rules
        assert "דובר שני" in rules, rules

        # והעיקר: המדריך נבנה פעם אחת ונשמר כטקסט. בזמן תרגום זו
        # קריאת קובץ ולא חישוב, כי חלון תרגום נקרא עשרות פעמים
        chars, gender = idiom.build_guide()
        assert chars > 200 and gender > 0, (chars, gender)
        assert idiom.guide_path().exists()
        guide = idiom.guide()
        assert "ככה" in guide and "אוקיי" in guide, guide
        assert "גרשיים" in guide, guide
        # הקריאה אינה תלויה בקורפוסים כלל — הם יכולים להיעלם
        studio.style_path().unlink()
        idiom.ours_path().unlink()
        assert idiom.guide() == guide

        # וכיבוי מוציא את המדריך מהפרומפט בלי למחוק דבר
        config.IDIOM_GUIDE = 0
        try:
            assert idiom.guide() == "" and idiom.gender_guide() == ""
        finally:
            config.IDIOM_GUIDE = 1
        assert idiom.guide_path().exists()
    finally:
        config.MEMORY_PATH = was_path
        config.IDIOM_MIN_LINES = was_floor
        shutil.rmtree(folder, ignore_errors=True)


@check("מדריך העברית מגיע לשני הפרומפטים — לתרגום ולמגדר הפנייה")
def _guide_reaches_both_prompts() -> None:
    source = Path("zovexsub/hebrew.py").read_text(encoding="utf-8")
    assert "rules = idiom.guide()" in source
    assert "{manner}{rules}" in source
    # ולמעבר מגדר הפנייה, שהוא הנקודה שבה צורה נכונה דקדוקית עדיין
    # יכולה להישמע כמו ספר לימוד
    assert "idiom.gender_guide()" in source
    # והפלט שלנו נשמר, אחרת אין מול מה להשוות בכלל
    flow = Path("zovexsub/pipeline.py").read_text(encoding="utf-8")
    assert flow.count("idiom.remember_ours(lines") == 2, flow.count(
        "idiom.remember_ours(lines")


@check("סימן סיום שהופיע בתחילת שורה עברית מועבר לסופה")
def _leading_marks_move_to_end() -> None:
    from zovexsub import cleanup
    assert cleanup.fix_leading_marks("?מה שלומך") == "מה שלומך?"
    assert cleanup.fix_leading_marks("!בוא הנה") == "בוא הנה!"
    # מקף דו-שיח ושלוש נקודות שפותחות שורה נשארים כמו שהם
    assert cleanup.fix_leading_marks("- תשמע אותי") == "- תשמע אותי"
    assert cleanup.fix_leading_marks("...אני לא יודע") == "...אני לא יודע"
    # שורה שאינה עברית לא נוגעים בה
    assert cleanup.fix_leading_marks("?ABC") == "?ABC"
    # וסימן שכבר בסוף נשאר שם
    assert cleanup.fix_leading_marks("מה שלומך?") == "מה שלומך?"


@check("שורה באנגלית שלא תורגמה נתפסת, ושם בודד אינו נתפס")
def _untranslated_english_is_caught() -> None:
    from zovexsub import cleanup
    # תיאורי צליל באנגלית: בדיוק מה שנשאר בקובץ של 1664 כתוביות
    assert cleanup.has_foreign("[Mommy boops softly]")
    assert cleanup.has_foreign("-[rhythmic grunting]")
    assert cleanup.has_foreign("[door creaks softly, closes]")
    assert cleanup.has_foreign("Hello there")
    # שם או מותג בודד בעברית אינם שגיאה
    assert not cleanup.has_foreign("בלה, OK")
    assert not cleanup.has_foreign("שלום Netflix")
    assert not cleanup.has_foreign("מה שלומך")
    # ותיקון ערבי קיים לא נשבר
    assert cleanup.has_foreign("לאחيك")


@check("שורות באנגלית מתורגמות בקריאה משלהן, לא בפרומפט של אותיות ערביות")
def _english_repair_translates() -> None:
    from zovexsub import gemini, hebrew
    from zovexsub.stt import Segment

    segs = [Segment(index=0, start=0, end=2, text="[Mommy boops softly]"),
            Segment(index=1, start=2, end=4, text="Hello there"),
            Segment(index=2, start=4, end=6, text="ok fine")]
    lines = ["[Mommy boops softly]", "Hello there", "שלום לך"]
    asked: list[str] = []

    async def fake(system, prompt, schema=None, temperature=0.0, **_kw):
        asked.append(system)
        return {"lines": [{"i": 0, "he": "[מלמלת ומלטפת]"},
                          {"i": 1, "he": "שלום שם"}]}

    was = gemini.ask_json
    gemini.ask_json = fake
    try:
        out = asyncio.run(hebrew.repair_foreign(segs, lines, [0, 1], None))
    finally:
        gemini.ask_json = was
    # התרגום נכנס, והשורה העברית לא נגעה בה
    assert out == ["[מלמלת ומלטפת]", "שלום שם", "שלום לך"], out
    # ורק קריאה אחת, עם הפרומפט של תרגום ולא של "אל תתרגם"
    assert len(asked) == 1, asked
    assert "מתרגם" in asked[0], asked[0]


@check("כתוביות זעירות של מילישניות נכנסות לשכנה ואינן נשארות על המסך")
def _slivers_are_absorbed() -> None:
    # המקרה מהקובץ האמיתי: כתוביות של 10 עד 230 מילישניות שצמודות לשכנה
    # ולכן אינן יכולות להתארך. בלי התיקון הן נשארו בקובץ הסופי
    cues = [srt.Cue(index=1, start=0.0, end=2.0, text="שלום"),
            srt.Cue(index=2, start=2.0, end=2.01, text="הוא."),
            srt.Cue(index=3, start=2.01, end=4.0, text="מה נשמע")]
    assert srt.absorb_slivers(cues) == 1
    assert len(cues) == 2, [c.text for c in cues]
    assert all(c.end - c.start >= 0.25 for c in cues), cues
    # ושום תוכן לא נמחק: הטקסט של הזעירה נשאר בתוך השכנה
    assert "הוא." in cues[0].text, cues[0].text
    # וכתובית זעירה שאין לה שכנה קרובה נשארת כמו שהיא, ולא מוחקים אותה
    lone = [srt.Cue(index=1, start=0.0, end=0.05, text="הה")]
    assert srt.absorb_slivers(lone) == 0 and len(lone) == 1


@check("שורות תיוג הנמען נושאות את הדובר של כל שורה")
def _addressee_rows_carry_speaker() -> None:
    from zovexsub import hebrew
    from zovexsub.stt import Segment
    segs = [Segment(index=0, start=0, end=1, text="hi", speaker="S1"),
            Segment(index=1, start=1, end=2, text="yo")]
    out = hebrew._addressee_listing(segs, ["שלום", "היי"], [0, 1])
    assert "דובר: S1" in out, out
    assert "דובר: לא ידוע" in out, out
    # המקור והעברית נשארים, כי התיוג מוסיף ולא מחליף
    assert "מקור: hi" in out and "עברית: שלום" in out, out


@check("כתוביות אוטומטיות של יוטיוב נפרסות למשפט בזמן שבו נאמר")
def _youtube_auto_captions_unroll() -> None:
    head = " align:start position:0%\n"
    blocks = [
        "00:00:28.870 --> 00:00:31.550" + head + " \nMehmet",
        "00:00:31.550 --> 00:00:31.560" + head + "Mehmet\n ",
        "00:00:31.560 --> 00:00:33.630" + head + "Mehmet\n"
        "ne<00:00:31.800><c> yapiyorsun</c><00:00:32.100><c> sen</c>",
        "00:00:33.630 --> 00:00:33.640" + head + "Mehmet\nne yapiyorsun sen",
        "00:00:33.640 --> 00:00:36.950" + head
        + "ne yapiyorsun sen\nkarima<00:00:34.000><c> nasil</c>",
        "00:00:36.950 --> 00:00:36.960" + head
        + "ne yapiyorsun sen\nkarima nasil",
        "00:00:36.960 --> 00:00:41.670" + head
        + " \nMehmet<00:00:37.000><c> gercekten</c>",
        "00:00:41.670 --> 00:00:41.680" + head + "Mehmet gercekten\n ",
    ]
    text = "WEBVTT\nKind: captions\n\n" + "\n\n".join(blocks) + "\n"
    got = srt.unroll_vtt(text)
    # משפט אחד לכל שורה שנאמרה, בזמן שבו הופיעה לראשונה. המשפט שאחרי
    # שתיקה (שורת רווח מעליו) הוא בדיוק מה שההמרה ל-SRT איבדה
    assert [(c.start, c.text) for c in got] == [
        (28.87, "Mehmet"), (31.56, "ne yapiyorsun sen"),
        (33.64, "karima nasil"), (36.96, "Mehmet gercekten")], got
    assert all(c.end - c.start > 1 for c in got), got
    assert not any("<" in c.text for c in got)

    # ורשת הביטחון לקובץ שכבר עבר את ההמרה: המשפט נאמר לפני הכתובית
    # הזעירה, ולכן היא נמתחת אחורה אל הרווח — ולא קדימה
    cues = [srt.Cue(index=1, start=33.64, end=36.95, text="א"),
            srt.Cue(index=2, start=41.67, end=41.68,
                    text="מהמט, מה אתה עושה?"),
            srt.Cue(index=3, start=41.68, end=43.87, text="ב")]
    assert srt.backfill_slivers(cues) == 1
    assert cues[1].end == 41.67 and 37.0 <= cues[1].start < 40.7, cues[1]
    assert cues[1].start >= cues[0].end
    # כתובית זעירה בלי רווח לפניה נשארת: אין לאן להחזיר אותה
    tight = [srt.Cue(index=1, start=0.0, end=2.0, text="א"),
             srt.Cue(index=2, start=2.0, end=2.01, text="ב")]
    assert srt.backfill_slivers(tight) == 0

    # והכתוביות האוטומטיות יורדות כ-VTT, לא בהמרה שמאבדת משפטים
    source = Path("zovexsub/fetch.py").read_text(encoding="utf-8")
    assert '["--sub-format", "vtt"] if auto' in source


@check("כתוביות SDH מנוקות מתיאורי צליל ומשמות דוברים, והמשפט נשאר")
def _sdh_is_stripped() -> None:
    def cue(text):
        return srt.Cue(index=1, start=0.0, end=2.0, text=text)

    cues = [cue("[door creaks softly, closes]"), cue("♪ ♪"),
            cue("-[rhythmic grunting]\n-♪ Boy meets girl... ♪"),
            cue("-Right? -BELA: Why not?"),
            cue("GRANDMA RUTH: You should visit me soon."),
            cue("[whispers]: What if I say no?"),
            cue("Hello (laughs) there"),
            # נקודתיים בתוך משפט אינן שם דובר
            cue("Note that: this stays? It's 6:00."),
            cue("-I love you. -Love you.")]
    srt.strip_sdh(cues)
    assert [c.text for c in cues] == [
        "♪ Boy meets girl... ♪", "-Right? -Why not?",
        "You should visit me soon.", "What if I say no?", "Hello there",
        "Note that: this stays? It's 6:00.", "-I love you. -Love you."], \
        [c.text for c in cues]
    assert [c.index for c in cues] == list(range(1, len(cues) + 1))


@check("בערבית סוגריים הם שם — השם נשאר, וסימני כיוון לא נשארים לבד")
def _arabic_names_kept() -> None:
    def cue(text):
        return srt.Cue(index=1, start=0.0, end=2.0, text=text)

    cues = [cue("\u202b(طيفون)"), cue("\u202bابنة (طيفون)"),
            cue("\u202bأالأب (يعقوب) متفرغ؟\n\u202bفي أمر مهم"),
            cue("\u202b[موسيقى]"), cue("Hello (laughs) there")]
    srt.strip_sdh(cues)
    assert [c.text for c in cues] == [
        "طيفون", "ابنة طيفون", "أالأب يعقوب متفرغ؟\nفي أمر مهم",
        "Hello there"], [c.text for c in cues]


@check("כתובית בלי שורה ריקה לפניה לא נדבקת לקודמת, וקרדיט המתרגם נמחק")
def _glued_cues_and_credits() -> None:
    text = ("1\n00:00:11,930 --> 00:00:14,930\n"
            "\u062a\u064e\u0631\u0652\u062c\u064e\u0645\u064e\u0629 "
            "\u0645\u062d\u0645\u062f\n\n"
            "2\n00:00:15,000 --> 00:00:17,000\n\u202bيا إلهي.\u202c\n\n"
            "3\n00:09:58,013 --> 00:09:59,889\n\u202bعلينا أن\u202c\n\u202b\n"
            "141\n00:09:58,973 --> 00:10:00,975\n\u202bلأن لدينا\u202c\n\n"
            "4\n00:10:04,978 --> 00:10:06,980\nHow many?\n- 3\n\n"
            "5\n00:10:07,000 --> 00:10:08,000\nSubtitles by someone\n")
    cues = srt.parse(text)
    assert len(cues) == 6, [c.text for c in cues]
    assert "141" not in cues[2].text and "-->" not in cues[2].text
    assert cues[4].text == "How many?\n- 3", cues[4].text
    assert srt.strip_credits(cues) == 2, [c.text for c in cues]
    assert [c.index for c in cues] == [1, 2, 3, 4]
    assert "يا إلهي" in cues[0].text
    # הכתובית השלישית מתחילה לפני שהשנייה נגמרה: הסוף מתקצר, ההתחלה לא
    assert srt.untangle(cues) == 1
    assert cues[1].end == cues[2].start and cues[1].start == 598.013
    # שורת דיאלוג באמצע הסרט נשארת גם כשהיא מדברת על תרגום
    middle = [srt.Cue(i, i, i + 1, "ok") for i in range(10)]
    middle[5].text = "תרגום של המכתב הזה"
    assert srt.strip_credits(middle) == 0
    # אבל קרדיט מפורש באמצע הסרט נמחק
    middle[6].text = "\u202bترجمة: محمد طالب\u202c\n\u202btik tok: dexter90\u202c"
    assert srt.strip_credits(middle) == 1 and len(middle) == 9


@check("שני דוברים בכתובית אחת מקבלים שורה ומקף לכל אחד")
def _dialogue_is_tidied() -> None:
    assert srt.tidy_dialogue("- היי. - הנה אהובה.") == "- היי.\n- הנה אהובה."
    assert srt.tidy_dialogue("-בסדר. -כן.") == "- בסדר.\n- כן."
    assert srt.tidy_dialogue("קדימה. / היי.") == "- קדימה.\n- היי."
    assert srt.tidy_dialogue("-אוהבת.\n-אוהב.") == "- אוהבת.\n- אוהב."
    # [HOUSE_STYLE] דובר אחד אינו דיאלוג, ולכן אין לו מקף
    assert srt.tidy_dialogue("- היי.") == "היי."
    assert srt.tidy_dialogue("-טוב, את לא מכירה אותה, אז...") == \
        "טוב, את לא מכירה אותה, אז..."
    assert srt.tidy_dialogue("<i>-טוב.</i>") == "<i>טוב.</i>"
    # מקף באמצע משפט נשאר כמו שהוא
    assert srt.tidy_dialogue("מה שלומך - טוב") == "מה שלומך - טוב"
    assert srt.tidy_dialogue("שלום לך") == "שלום לך"
    # ולא שוברים כשהתוצאה אינה נכנסת ברוחב
    wide = "- " + "א" * 50 + " - כן."
    assert srt.tidy_dialogue(wide) == wide


@check("כללי הכתיב הקבועים: מקף, גמגום, הכול")
def _house_style() -> None:
    hs = srt.house_style
    assert hs("אבל - אבל אני...") == "אבל... אבל אני..."
    assert hs("למה?! למה - למה עזבת?") == "למה?! למה... למה עזבת?"
    # מקף בין מילים שונות אינו גמגום
    assert hs("מה שלומך - טוב") == "מה שלומך - טוב"
    assert hs("הכל בסדר.") == "הכול בסדר."
    assert hs("והכל שקט, אחרי הכל.") == "והכול שקט, אחרי הכול."
    assert hs("הכלב נבח.") == "הכלב נבח."
    assert hs("-כן.\n-לא.") == "- כן.\n- לא."
    assert hs("-אתה יכול, אה...\nאני לא יכול.") == "- אתה יכול, אה...\nאני לא יכול."
    # שני דוברים בשורה אחת — tidy_dialogue מפצל, house_style לא נוגע
    assert hs("- היי. - שלום.") == "- היי. - שלום."
    assert hs("") == ""


@check("מעבר מגדר הפנייה רץ כברירת מחדל")
def _addressee_runs_by_default() -> None:
    import importlib
    import os as _os
    saved = _os.environ.pop("ADDRESSEE_ALWAYS", None)
    try:
        from zovexsub import config as _cfg
        assert importlib.reload(_cfg).ADDRESSEE_ALWAYS == 1
    finally:
        if saved is not None:
            _os.environ["ADDRESSEE_ALWAYS"] = saved


@check("כתוביות שבתוך הקובץ נבחרות נכון, ונשלפות באמת")
def _embedded_subtitles_are_used() -> None:
    import shutil as _sh
    import subprocess
    import tempfile
    from zovexsub import media

    streams = [
        {"index": 0, "language": "fre", "forced": True, "sdh": False},
        {"index": 1, "language": "eng", "forced": False, "sdh": True},
        {"index": 2, "language": "eng", "forced": False, "sdh": False},
    ]
    # רגילה לפני SDH, ו-forced אינה נבחרת אף פעם
    assert media.best_subtitle(streams)["index"] == 2
    assert media.best_subtitle(streams[:2])["index"] == 1
    assert media.best_subtitle(streams[:1]) is None
    # עברית קודמת לכל: אין מה לתרגם
    hebrew = streams + [{"index": 3, "language": "heb", "forced": False,
                         "sdh": False}]
    assert media.best_subtitle(hebrew)["index"] == 3

    if not _sh.which("ffmpeg"):
        return
    folder = Path(tempfile.mkdtemp())
    try:
        (folder / "en.srt").write_text(
            "1\n00:00:01,000 --> 00:00:03,000\n[door creaks]\n\n"
            "2\n00:00:03,500 --> 00:00:05,000\nBELA: Hello there.\n\n",
            encoding="utf-8")
        made = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
             "color=c=black:s=160x90:d=6", "-i", str(folder / "en.srt"),
             "-t", "6", "-c:v", "libx264", "-preset", "ultrafast",
             "-c:s", "srt", "-metadata:s:s:0", "language=eng",
             "-metadata:s:s:0", "title=English SDH",
             str(folder / "t.mkv")], capture_output=True)
        if made.returncode != 0:
            return

        async def go():
            found = await media.subtitle_streams(folder / "t.mkv")
            best = media.best_subtitle(found)
            out = await media.extract_subtitle(
                folder / "t.mkv", best["index"], folder / "out.srt")
            return found, srt.parse(srt.read_subtitle(out))

        found, cues = asyncio.run(go())
        assert len(found) == 1 and found[0]["sdh"], found
        assert [c.text for c in cues] == ["[door creaks]",
                                          "BELA: Hello there."], cues
        srt.strip_sdh(cues)
        assert [c.text for c in cues] == ["Hello there."], cues
    finally:
        _sh.rmtree(folder, ignore_errors=True)


@check("בודק האיות מסמן רק מילים חד-פעמיות, והתיקון אינו רשאי לנסח מחדש")
def _spelling_pass_is_narrow() -> None:
    from zovexsub import gemini, hebrew, spelling
    from zovexsub.stt import Segment

    lines = ["אני יכולה לסייום, בבקשה?", "ראסל בא", "ראסל הלך",
             "הוא בפיג'מה", "כן"]
    asked = spelling.candidates(lines, known="בבקשה")
    # מילה שחוזרת היא שם ואינה נשאלת, וגם מילה מוכרת מראש או עם גרש
    assert "לסייום" in asked and asked["לסייום"] == [0], asked
    assert "ראסל" not in asked and "בבקשה" not in asked, asked
    assert not any("פיג" in word for word in asked), asked

    # תיקון של מילה מתקבל; ניסוח מחדש נדחה
    assert hebrew._small_fix("אני יכולה לסייום, בבקשה?",
                             "אני יכולה לסיים, בבקשה?", ["לסייום"])
    assert not hebrew._small_fix("אני יכולה לסייום, בבקשה?",
                                 "אפשר לגמור עם זה כבר עכשיו?", ["לסייום"])
    assert not hebrew._small_fix("אני יכולה לסייום", "אני יכולה לסייום",
                                 ["לסייום"])

    segs = [Segment(index=i, start=0, end=1, text="src")
            for i in range(len(lines))]
    was_suspects, was_ask = spelling.suspects, gemini.ask_json

    async def marked(_lines, known=""):
        return {0: ["לסייום"], 1: ["ראסל"]}

    async def fake(system, prompt, schema=None, temperature=0.0, **_kw):
        assert "מסומן: לסייום" in prompt, prompt
        return {"lines": [
            {"i": 0, "he": "אני יכולה לסיים, בבקשה?"},
            {"i": 1, "he": "משהו אחר לגמרי שהמודל המציא"},
            {"i": 4, "he": "שורה שלא סומנה"}]}

    spelling.suspects, gemini.ask_json = marked, fake
    try:
        out = asyncio.run(hebrew.repair_spelling(segs, list(lines)))
    finally:
        spelling.suspects, gemini.ask_json = was_suspects, was_ask
    assert out[0] == "אני יכולה לסיים, בבקשה?", out
    assert out[1] == "ראסל בא" and out[4] == "כן", out

    # ובלי מילון השלב מדלג ולא מפיל את התרגום
    was = config.SPELL_DICT
    config.SPELL_DICT = "/nonexistent/he_IL"
    try:
        assert not spelling.available()
        assert asyncio.run(spelling.suspects(lines)) == {}
    finally:
        config.SPELL_DICT = was


@check("חלונות שנכשלו בגלל מכסה מקבלים סבב הצלה, וחצי סרט אינו נשלח")
def _failed_windows_are_rescued() -> None:
    import re as _re
    from zovexsub import gemini, hebrew
    from zovexsub.stt import Segment

    segs = [Segment(index=i, start=i, end=i + 1, text=f"line {i}")
            for i in range(40)]
    saved = (gemini.ask_json, hebrew.WINDOW, config.TRANSLATE_WINDOW_REST,
             config.TRANSLATE_RESCUE_REST, config.TRANSLATE_WINDOW_TRIES,
             config.TRANSLATE_RESCUE_ROUNDS)
    state = {"down": True}

    async def fake(system, prompt, schema=None, temperature=0.0, **_kw):
        asked = sorted({int(n) for n in _re.findall(r"\[(\d+)\] line", prompt)})
        # המכסה "נגמרת" לחצי השני של הסרט, עד שסבב ההצלה מתחיל
        if state["down"] and asked and asked[-1] >= 20:
            return {"lines": []}
        return {"lines": [{"i": i, "he": f"שורה {i}"} for i in asked]}

    async def watch(note, fraction):
        if "סבב" in note:
            state["down"] = False

    gemini.ask_json = fake
    # [TEST_NO_REAL_FALLBACK] הבדיקה עוסקת בסבבי ההצלה של ג'ימיני בלבד.
    # בשרת יש מפתחות Groq/OpenRouter ומודל מקומי, וגיבוי אמיתי היה מתרגם
    # את השורות המזויפות ברשת — ואז "חצי סרט לא נשלח" נכשל רק שם
    from zovexsub import cloudllm, localllm
    saved_fb = (cloudllm.providers, localllm.enabled)
    cloudllm.providers = lambda: []
    localllm.enabled = lambda: False
    hebrew.WINDOW = 10
    config.TRANSLATE_WINDOW_REST = 0
    config.TRANSLATE_RESCUE_REST = 0
    config.TRANSLATE_WINDOW_TRIES = 2
    config.TRANSLATE_RESCUE_ROUNDS = 2
    try:
        out = asyncio.run(hebrew._translate_all(segs, "en", "", watch))
        assert all(line.startswith("שורה") for line in out), out

        # ואם המכסה לא חוזרת — לא שולחים חצי סרט אלא הודעה ברורה
        state["down"] = True

        async def blind(note, fraction):
            return None

        try:
            asyncio.run(hebrew._translate_all(segs, "en", "", blind))
            raise AssertionError("חצי סרט לא מתורגם נשלח")
        except RuntimeError as exc:
            assert "לא תורגמו" in str(exc), exc
    finally:
        (gemini.ask_json, hebrew.WINDOW, config.TRANSLATE_WINDOW_REST,
         config.TRANSLATE_RESCUE_REST, config.TRANSLATE_WINDOW_TRIES,
         config.TRANSLATE_RESCUE_ROUNDS) = saved
        cloudllm.providers, localllm.enabled = saved_fb

    from zovexsub import cleanup
    # מילים טורקיות עם אותיות מורחבות נתפסות כשורה שלא תורגמה
    assert cleanup.has_foreign("gülüm yani bunu istemiyor muyuz")
    assert cleanup.has_foreign("değişiklik yok.")


@check("שורה שלא תורגמה בכל שפה הולכת לתרגום, ושאריות ערביות מתוקנות")
def _untranslated_any_language() -> None:
    from zovexsub import cleanup, gemini, hebrew
    from zovexsub.stt import Segment

    # שורה ערבית שלמה: תרגום, לא תיקון אותיות
    assert cleanup.untranslated("إنه أنا . مع من أتحدث؟")
    assert cleanup.untranslated("Hello there")
    assert not cleanup.untranslated("מורכב ומעוצב بدقة.")
    assert not cleanup.untranslated("♪ ♪")
    # גאורגית בתוך מילה עברית נתפסת
    assert cleanup.has_foreign("הבסיס האמריקאי בვალנסיה")
    # תטוויל ערבי בשורה עברית הוא מקף
    fixed, _ = cleanup.clean(["ـ עליך לפנות מזרחה. ـ מזרחה?"])
    assert fixed == ["- עליך לפנות מזרחה. - מזרחה?"], fixed

    segs = [Segment(index=0, start=0, end=1, text="It's me. Who is this?"),
            Segment(index=1, start=1, end=2, text="Intricate, precise.")]
    lines = ["إنه أنا . مع من أتحدث؟", "מורכב ומעוצב بدقة."]
    asked: list[str] = []

    async def fake(system, prompt, schema=None, temperature=0.0, **_kw):
        asked.append(system)
        if "מתרגם" in system:
            return {"lines": [{"i": 0, "he": "זה אני. עם מי אני מדבר?"}]}
        return {"lines": [{"i": 1, "he": "מורכב ומעוצב בדייקנות."}]}

    was = gemini.ask_json
    gemini.ask_json = fake
    try:
        out = asyncio.run(hebrew.repair_foreign(segs, list(lines), [0, 1]))
    finally:
        gemini.ask_json = was
    assert out == ["זה אני. עם מי אני מדבר?", "מורכב ומעוצב בדייקנות."], out
    assert len(asked) == 2 and any("מתרגם" in s for s in asked), asked


@check("עצירת הורדה הורגת גם את תהליכי הבן של המוריד")
def _stop_kills_download_tree() -> None:
    import os
    import signal
    import time as _t
    from zovexsub import fetch

    source = Path("zovexsub/fetch.py").read_text(encoding="utf-8")
    assert "start_new_session=True" in source
    assert "kill_tree(proc)" in source

    async def go():
        # הורה שמפעיל בן ארוך — בדיוק כמו yt-dlp שמפעיל ffmpeg
        proc = await asyncio.create_subprocess_exec(
            "sh", "-c", "sleep 60 & echo $!; wait",
            stdout=asyncio.subprocess.PIPE, start_new_session=True)
        child = int((await proc.stdout.readline()).decode().strip())
        fetch.kill_tree(proc)
        await proc.wait()
        return child

    child = asyncio.run(go())
    _t.sleep(0.2)
    try:
        os.kill(child, 0)
        alive = True
    except ProcessLookupError:
        alive = False
    if alive:
        try:
            with open(f"/proc/{child}/stat") as fh:
                alive = fh.read().split()[2] != "Z"
        except OSError:
            alive = False
    assert not alive, "תהליך הבן נשאר חי אחרי העצירה"


@check("למידה בזמן מת: רק בשקט, תוך תקרה, ונעצרת בשגיאה")
def _idle_learning_is_polite() -> None:
    import tempfile
    from zovexsub import gemini, idle, memory, studio

    was = (config.MEMORY_PATH, config.IDLE_QUIET, config.IDLE_DAILY,
           config.IDLE_LEARN, gemini.ask_json, gemini.waiting_for_key)
    folder = tempfile.mkdtemp()
    config.MEMORY_PATH = str(Path(folder) / "memory.jsonl")
    config.IDLE_QUIET, config.IDLE_DAILY, config.IDLE_LEARN = 10, 2, 1
    gemini.waiting_for_key = lambda: 0
    idle._state.update(busy_at=0.0, pause_until=0.0, day="", done_today=0)
    calls: list[str] = []

    async def fake(system, prompt, schema=None, temperature=0.0, **_kw):
        calls.append(prompt)
        rows = [l for l in prompt.splitlines() if l.startswith("[")]
        return {"lines": [{"i": i, "en": f"English line {i} here"}
                          for i in range(len(rows))]}

    gemini.ask_json = fake
    try:
        cues = [srt.Cue(index=i + 1, start=i, end=i + 1,
                        text=f"שורת אולפן מספר {i} כאן") for i in range(36)]
        studio.add_style(cues, "studio.srt")
        assert len(idle.pending()) == 3

        # עבודה רצה: לא נוגעים במודל
        assert asyncio.run(idle.tick(True)) == 0 and not calls
        # מיד אחרי עבודה: עוד לא שקט
        assert asyncio.run(idle.tick(False)) == 0 and not calls

        idle._state["busy_at"] = -10_000.0
        assert asyncio.run(idle.tick(False)) == 12
        bank = memory.load()
        assert bank[0]["src"].startswith("English"), bank[0]
        assert bank[0]["he"].startswith("שורת אולפן"), bank[0]
        assert bank[0]["from"].startswith("חזרה:"), bank[0]
        assert len(idle.pending()) == 2   # הקטע נרשם ולא יילמד שוב

        # התקרה היומית
        asyncio.run(idle.tick(False))
        assert asyncio.run(idle.tick(False)) == 0 and len(calls) == 2

        # שגיאה מהמודל עוצרת את הלמידה
        idle._state.update(day="", done_today=0)

        async def broken(*a, **k):
            raise gemini.GeminiError("429")

        gemini.ask_json = broken
        assert asyncio.run(idle.tick(False)) == 0
        gemini.ask_json = fake
        assert asyncio.run(idle.tick(False)) == 0 and len(calls) == 2
        assert len(idle.pending()) == 1
    finally:
        (config.MEMORY_PATH, config.IDLE_QUIET, config.IDLE_DAILY,
         config.IDLE_LEARN, gemini.ask_json, gemini.waiting_for_key) = was
        shutil.rmtree(folder, ignore_errors=True)


@check("הורדה בלבד: רק למנהל, ורק בקישור")
def _raw_download_is_owner_only() -> None:
    from zovexsub import botmenu

    was = config.BOT_OWNER
    config.BOT_OWNER = 8658294616
    try:
        def has_raw(chat, link):
            _, keys = botmenu.source_screen(chat, link=link)
            return any(data == "src:raw" for row in keys for _, data in row)

        assert has_raw(8658294616, True)
        assert not has_raw(8658294616, False)     # קובץ שנשלח: אין הורדה
        assert not has_raw(1179463907, True)      # מורשה אחר: לא רואה
    finally:
        config.BOT_OWNER = was
    source = Path("zovexsub/botmenu.py").read_text(encoding="utf-8")
    # וגם לחיצה מזויפת נחסמת, לא רק הכפתור מוסתר
    assert 'if choice.source in ("raw", "dub"):\n            who, _, _ = _who(query)' \
        in source


@check("העלאה שנכשלה מהחשבון הרגיל עוברת ל-Premium")
def _lite_failure_falls_back() -> None:
    from zovexsub import botapi, botjob

    tried: list[str] = []
    was = (botapi.uploader, botapi.premium, botjob._relay_with)

    async def relay(user, which, *rest):
        tried.append(which)
        return which == "Premium"

    botapi.uploader = lambda size, premium: ("LITE", "רגיל")
    botapi.premium = lambda: "PREMIUM"
    botjob._relay_with = relay
    try:
        import tempfile
        f = Path(tempfile.mktemp())
        f.write_bytes(b"x" * 10)
        ok = asyncio.run(botjob._relay_video(1, f, {}, {}, None, None))
        f.unlink()
    finally:
        botapi.uploader, botapi.premium, botjob._relay_with = was
    assert ok and tried == ["רגיל", "Premium"], tried


@check("קובץ שירד בלי שמע יורד שוב עם וידאו ושמע בנפרד")
def _silent_download_is_retried() -> None:
    source = Path("zovexsub/fetch.py").read_text(encoding="utf-8")
    assert "if not await media.audio_tracks(got)" in source
    assert 'bv*[height<={height.group(1)}]+ba/bv*+ba' in source


@check("אחרי 403 ההורדה מנסה כותרות אחרות לפני שהיא מוותרת")
def _forbidden_tries_header_ladder() -> None:
    import tempfile
    from zovexsub import fetch

    tried: list[str] = []
    was = fetch._ytdlp_once

    async def once(url, work, on_progress=None, fmt="", mode="origin"):
        tried.append(mode)
        if mode != "kan":
            raise fetch.FetchError("HTTP Error 403: Forbidden")
        return Path(work) / "source.mp4"

    fetch._ytdlp_once = once
    try:
        work = Path(tempfile.mkdtemp())
        got = asyncio.run(fetch._ytdlp(
            "https://r.il.cdn-redge.media/x/playlist.m3u8", work))
        assert got.name == "source.mp4" and tried == ["origin", "bare",
                                                     "kan"], tried
        # שגיאה שאינה 403 אינה מנסה שוב
        tried.clear()

        async def other(url, work, on_progress=None, fmt="", mode="origin"):
            tried.append(mode)
            raise fetch.FetchError("Private video")

        fetch._ytdlp_once = other
        try:
            asyncio.run(fetch._ytdlp("https://e.com/a.m3u8", work))
        except fetch.FetchError:
            pass
        assert tried == ["origin"], tried
        # וביוטיוב אין סולם — שם הכותרות חלק מזרימת האימות
        tried.clear()
        fetch._ytdlp_once = once
        try:
            asyncio.run(fetch._ytdlp("https://youtu.be/x", work))
        except fetch.FetchError:
            pass
        assert tried == ["origin"], tried
        shutil.rmtree(work, ignore_errors=True)
    finally:
        fetch._ytdlp_once = was


@check("פרוקסי לאתרים מסוימים בלבד, ו-aria2c אינו רץ דרך SOCKS")
def _proxy_scoped_to_hosts() -> None:
    from zovexsub import fetch

    was = (config.FETCH_PROXY, config.FETCH_PROXY_HOSTS, config.FETCH_ARIA2)
    try:
        config.FETCH_PROXY = "socks5://127.0.0.1:1080"
        config.FETCH_PROXY_HOSTS = ["cdn-redge.media"]
        config.FETCH_ARIA2 = "on"
        kan = ("https://n-121-11.il.cdn-redge.media/webcache/x/"
               "playlist.m3u8")
        assert fetch.proxied(kan)
        assert "--proxy" in fetch._browser_args(kan)
        assert not fetch.proxied("https://www.youtube.com/watch?v=x")
        assert "--proxy" not in fetch._browser_args("https://youtu.be/x")
        assert not fetch.proxied("https://evil-cdn-redge.media.com/x")
        assert fetch._aria2_args(kan) == []
        # וגם דרך הפרוקסי של חו"ל, שאינו FETCH_PROXY
        assert fetch._aria2_args("https://youtu.be/x",
                                 "socks5://127.0.0.1:25345") == []
        # בלי רשימה: הכל דרך הפרוקסי, כמו קודם
        config.FETCH_PROXY_HOSTS = []
        assert fetch.proxied("https://youtu.be/x")
    finally:
        (config.FETCH_PROXY, config.FETCH_PROXY_HOSTS,
         config.FETCH_ARIA2) = was


@check("סרטון חסום בישראל יורד שוב דרך הפרוקסי של חו\"ל")
def _geo_blocked_retries_abroad() -> None:
    import tempfile
    from zovexsub import fetch

    used: list[str] = []
    was = (fetch._ytdlp_once, config.FETCH_PROXY_GEO)

    async def once(url, work, on_progress=None, fmt="", mode="origin",
                   proxy="", cookies_ok=True):
        used.append(proxy)
        # בחו"ל בלי העוגיות של החשבון הישראלי
        assert not proxy or not cookies_ok
        if not proxy:
            raise fetch.FetchError(fetch._explain(
                "ERROR: The uploader has not made this video available "
                "in your country", url))
        return Path(work) / "source.mp4"

    fetch._ytdlp_once = once
    work = Path(tempfile.mkdtemp())
    try:
        config.FETCH_PROXY_GEO = "socks5://127.0.0.1:25345"
        got = asyncio.run(fetch._ytdlp("https://youtu.be/AvhXk8j-Vh4", work))
        assert got.name == "source.mp4"
        assert used == ["", "socks5://127.0.0.1:25345"], used
        # בלי פרוקסי של חו"ל: נכשל עם הסבר, בלי ניסיון נוסף
        used.clear()
        config.FETCH_PROXY_GEO = ""
        try:
            asyncio.run(fetch._ytdlp("https://youtu.be/AvhXk8j-Vh4", work))
            raise AssertionError("לא נכשל")
        except fetch.FetchError as exc:
            assert "FETCH_PROXY_GEO" in str(exc), exc
        assert used == [""], used
        # והפרוקסי של חו"ל מגיע ל-yt-dlp רק כשמבקשים אותו
        assert "socks5://x:1" in fetch._browser_args(
            "https://youtu.be/x", proxy="socks5://x:1")
    finally:
        fetch._ytdlp_once, config.FETCH_PROXY_GEO = was
        shutil.rmtree(work, ignore_errors=True)


@check("בקשה איטית מקבלת בקשת גיבוי, והראשונה שחוזרת זוכה")
def _hedged_request_cuts_the_tail() -> None:
    import time as _time
    from zovexsub import hebrew

    calls = {"n": 0}

    async def slow_then_fast():
        calls["n"] += 1
        if calls["n"] == 1:
            await asyncio.sleep(5)      # החלון התקוע
            return "slow"
        await asyncio.sleep(0.05)
        return "fast"

    began = _time.monotonic()
    got = asyncio.run(hebrew._hedged(slow_then_fast, 0.1, 3.0, "בדיקה"))
    assert got == "fast" and calls["n"] == 2, (got, calls)
    assert _time.monotonic() - began < 1.0

    # בקשה מהירה אינה שולחת גיבוי
    calls["n"] = 0

    async def quick():
        calls["n"] += 1
        return "ok"

    assert asyncio.run(hebrew._hedged(quick, 0.5, 3.0)) == "ok"
    assert calls["n"] == 1

    # כשל של הראשונה כשהגיבוי עוד רץ אינו מפיל
    calls["n"] = 0

    async def fail_then_ok():
        calls["n"] += 1
        if calls["n"] == 1:
            await asyncio.sleep(0.2)
            raise RuntimeError("נפל")
        await asyncio.sleep(0.3)
        return "ok"

    assert asyncio.run(hebrew._hedged(fail_then_ok, 0.05, 3.0)) == "ok"

    # ושתיהן תקועות: תקרת הזמן הכוללת נשמרת
    async def stuck():
        await asyncio.sleep(10)

    began = _time.monotonic()
    try:
        asyncio.run(hebrew._hedged(stuck, 0.1, 0.4))
        raise AssertionError("לא נעצר")
    except asyncio.TimeoutError:
        pass
    assert _time.monotonic() - began < 1.5


@check("יישור מזהה שורה מומצאת: מילה שלא נשמעת מקבלת ציון נמוך ונמחקת")
def _():
    import numpy as np
    from zovexsub import align
    # שלוש "אותיות" ו-blank. בפריימים 0-5 נשמעת אות 1, אחריהם רק שקט
    lp = np.full((12, 4), -12.0)
    lp[:6, 1] = -0.1
    lp[6:, 0] = -0.1
    path = [1, 1, 1, 1, 1, 1, 3, 3, 3, 3, 3, 3]
    scores = align._word_scores(lp, [1, 2], ["a", "b"], path)
    assert scores[0] > -1 and scores[1] < -10, scores
    assert not align.invented([-0.2, -0.5, -1.0])
    assert align.invented([-9.0, -11.0, -7.0])
    # קצרה: רף מחמיר, כדי לא למחוק מילה אמיתית בקצה החלון
    assert not align.invented([-6.0])
    assert align.invented([-10.0])
    src = inspect.getsource(pipeline.run)
    assert "if s.text.strip()" in src and "move=guarded or not verify_only" in src


@check("טורנט: magnet וקובץ מזוהים, הסרטון הגדול נבחר והנלווים נאספים")
def _():
    import tempfile
    from zovexsub import torrent, botmenu, botjob
    assert torrent.is_torrent("magnet:?xt=urn:btih:abc")
    assert torrent.is_torrent("torrent:/x/y.torrent")
    assert not torrent.is_torrent("https://youtu.be/x")
    assert torrent.find_magnet("קח magnet:?xt=urn:btih:ab&dn=a b") == "magnet:?xt=urn:btih:ab&dn=a"
    got = torrent.parse("[#2089b0 120MiB/1.2GiB(10%) CN:30 SD:5 DL:5.2MiB ETA:3m20s]")
    assert got[0] == 120 * 1024 ** 2 and got[3] == 200 and got[4] == 5, got
    folder = Path(tempfile.mkdtemp())
    (folder / "Film").mkdir()
    (folder / "Film" / "film.mkv").write_bytes(b"x" * 3000)
    (folder / "Film" / "sample.mkv").write_bytes(b"x" * 100)
    (folder / "Film" / "film.he.srt").write_text("1")
    (folder / "Film" / "poster.jpg").write_bytes(b"j")
    (folder / "Film" / "film.mkv.aria2").write_bytes(b"a")
    video, extras = torrent.pick(folder)
    assert video.name == "film.mkv", video
    assert [p.name for p in extras] == ["film.he.srt", "poster.jpg"], extras
    # בלי שיתוף אחרי הסיום, ורק למנהל
    assert '"--seed-time=0"' in inspect.getsource(torrent.download)
    assert "_is_owner(message)" in inspect.getsource(botmenu._incoming)
    assert "_send_extras" in inspect.getsource(botjob._from_link)


@check("עצור מבטל את כל העבודות בצ'אט, גם צריבה ישנה שעבודה חדשה נרשמה אחריה")
def _():
    from zovexsub import botjob, localbot
    said = []

    async def fake_say(chat, text, **kw):
        said.append(text)
        return {}

    async def scenario():
        old_say = localbot.say
        localbot.say = fake_say
        try:
            async def job(chat):
                botjob.claim(chat)
                try:
                    await asyncio.sleep(30)
                finally:
                    botjob.release(chat)

            burn = asyncio.create_task(job(77))
            await asyncio.sleep(0.01)
            fresh = asyncio.create_task(job(77))
            await asyncio.sleep(0.01)
            assert botjob.busy()
            await botjob.stop(77)
            await asyncio.sleep(0.01)
            assert burn.cancelled() and fresh.cancelled(), (burn, fresh)
            assert not botjob.busy()
        finally:
            localbot.say = old_say

    import tempfile
    saved = config.WORK_DIR
    config.WORK_DIR = Path(tempfile.mkdtemp())
    try:
        asyncio.run(scenario())
    finally:
        config.WORK_DIR = saved
    assert "נעצרו 2" in said[-1], said


@check("החלפת שמע: כפתור רק למנהל, קובץ שמע מזוהה, והעבודה ממתינה לו")
def _():
    from zovexsub import botmenu, botjob, allowlist
    saved = allowlist.owner
    allowlist.owner = lambda: 8658294616
    try:
        def has_dub(chat, link):
            _, keys = botmenu.source_screen(chat, link=link)
            return any(data == "src:dub" for row in keys for _, data in row)
        assert has_dub(8658294616, True) and has_dub(8658294616, False)
        assert not has_dub(1179463907, True)
    finally:
        allowlist.owner = saved
    assert botmenu.audio_of({"audio": {"file_id": "a", "file_name": "x.mp3"}})[0] == "a"
    assert botmenu.audio_of({"document": {"file_id": "b", "file_name": "dub.M4A"}})[0] == "b"
    assert botmenu.audio_of({"document": {"file_id": "c", "mime_type": "audio/flac"}})[0] == "c"
    assert botmenu.audio_of({"document": {"file_id": "d", "file_name": "film.mkv"}}) == ("", "")
    body = inspect.getsource(botjob._dub)
    assert "replace_audio" in body and "DUB_WAIT" in body
    assert "on_wanting_audio(chat)" in inspect.getsource(botmenu._incoming)


@check("שידור חי מתוזמן: פענוח תאריך ושעה, שמירה בקובץ, פקודות רק למנהל")
def _():
    import tempfile
    from datetime import datetime
    from zovexsub import record, botmenu
    now = datetime(2026, 11, 21, 12, 0, tzinfo=record.ZONE)
    assert record.parse_when("3/12", "21:00", now) == datetime(2026, 12, 3, 21, 0, tzinfo=record.ZONE)
    assert record.parse_when("מחר", "08:30", now).day == 22
    assert record.parse_when("2/1", "20:00", now).year == 2027    # עבר — השנה הבאה
    assert record.parse_when("03/12/2026", "21:00", now).month == 12
    for bad in (("32/13", "21:00"), ("3/12", "25:99"), ("אתמול", "21:00")):
        try:
            record.parse_when(*bad, now)
            raise AssertionError(bad)
        except ValueError:
            pass
    saved = config.RECORD_STORE
    config.RECORD_STORE = str(Path(tempfile.mkdtemp()) / "rec.json")
    try:
        item = record.add(1, "https://x/live.m3u8", now, 100)
        assert record.load()[0]["minutes"] == 100      # שורד הפעלה מחדש: בקובץ
        record.ask_cover(1, item["id"])
        assert record.wanting_cover(1)
        assert record.set_cover(1, Path("/tmp/p.jpg")) and not record.wanting_cover(1)
        assert record.load()[0]["cover"] == "/tmp/p.jpg"
        assert record.remove(item["id"]) and record.load() == []
    finally:
        config.RECORD_STORE = saved
    src = inspect.getsource(botmenu._owner_command)
    assert '"/record"' in src and "allowlist.owner()" in src


@check("שידור חי: הורדה לפי חתיכות משלימה אחורה, חתיכה חסרה לא עוצרת, yt-dlp תקוע מופעל מחדש")
def _():
    import asyncio as _aio
    import http.server
    import tempfile
    import threading
    import time as _time
    from datetime import datetime, timezone
    from zovexsub import record
    t0 = _time.time() - 3600                      # שעה אחורה: אין המתנה
    stamp = datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    playlist = ("#EXTM3U\n#EXT-X-PROGRAM-DATE-TIME:" + stamp + "\n#EXT-X-TARGETDURATION:4\n"
                "#EXTINF:4,\nfragment.ts?bitrate=5&startTime=1000000\n"
                "#EXTINF:4,\nfragment.ts?bitrate=5&startTime=1004000\n")
    line = record.timeline(playlist, "https://cdn/x/live.livx/playlist.m3u8?bitrate=5")
    assert line["step"] == 4000 and line["first"] == 1000000
    assert abs(line["wall"] - int(t0)) < 1
    assert record.fragment_url(line, 1008000) == \
        "https://cdn/x/live.livx/fragment.ts?bitrate=5&startTime=1008000"
    assert record.timeline("#EXTM3U\n#EXTINF:4,\nseg1.ts\n", "https://a/b") is None

    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if "playlist" in self.path:
                body = playlist.encode()
            else:
                n = int(self.path.split("startTime=")[1])
                asked.append(n)
                if n == 1012000:                  # חתיכה שהשרת איבד
                    self.send_response(404)
                    self.end_headers()
                    return
                body = b"F%d;" % n
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pause, record._RETRY_PAUSE = record._RETRY_PAUSE, 0
    try:
        out = Path(tempfile.mkdtemp()) / "rec-v"
        url = f"http://127.0.0.1:{server.server_port}/live/playlist.m3u8?bitrate=5"
        ok = _aio.run(record._grab_fragments(url, out, int(t0) + 1.5, int(t0) + 21))
        assert ok
        data = out.read_bytes().decode()
        # מתחיל בחתיכה שמכסה את רגע ההתחלה, ברצף, בלי כפילויות
        assert data == "F1000000;F1004000;F1008000;F1016000;F1020000;", data
        assert asked.count(1012000) == 8          # ניסה שוב ושוב, ואז המשיך
    finally:
        record._RETRY_PAUSE = pause
        server.shutdown()

    # חלקים מהפעלות מחדש מחוברים לפי הסדר, לא לפי הגודל
    d = Path(tempfile.mkdtemp())
    for name, size in (("rec-v", 50), ("rec-v.p2", 10), ("rec-v.p1", 99),
                       ("rec-v.joined.ts", 500), ("rec-a", 5)):
        (d / name).write_bytes(b"x" * size)
    assert [p.name for p in record._parts(d / "rec-v")] == ["rec-v", "rec-v.p1", "rec-v.p2"]

    # yt-dlp שנתקע: הקובץ מפסיק לגדול, השומר הורג ומפעיל מחדש לחלק חדש
    from zovexsub import fetch
    script = Path(tempfile.mkdtemp()) / "fake.sh"
    script.write_text('#!/bin/sh\nfor a; do out="$a"; done\n'
                      'while [ "$1" != "-o" ]; do shift; done; out="$2"\n'
                      'echo data > "$out"; sleep 60\n')
    script.chmod(0o755)
    saved = (fetch._command, fetch._browser_args, config.RECORD_STALL_SECONDS)
    fetch._command = lambda: [str(script)]
    fetch._browser_args = lambda *a: []
    config.RECORD_STALL_SECONDS = 1
    try:
        out = Path(tempfile.mkdtemp()) / "rec-v"
        began = _time.monotonic()
        _aio.run(record._grab("https://kan/live", "5", out, 34))
        assert _time.monotonic() - began < 45
        names = [p.name for p in record._parts(out)]
        assert names[:2] == ["rec-v", "rec-v.p1"], names
    finally:
        fetch._command, fetch._browser_args, config.RECORD_STALL_SECONDS = saved
    src = inspect.getsource(record.record)
    assert "_grab_any" in src and "_join_parts" in src


@check("/cut: טווחי פרסומות נחתכים בלי קידוד, הקרדיט חוזר כשהפתיחה נחתכה, כיתוב נכון")
def _():
    import tempfile
    from zovexsub import botjob, botmenu
    assert botjob.parse_clock("1:36:23") == 5783 and botjob.parse_clock("27:19") == 1639
    assert botjob.parse_clock("סוף") == float("inf")
    path, cuts, cap = botjob.parse_cut(
        "/opt/x/kan 11.mp4 0:00-1:00 27:19-30:19 49:06-52:26 1:36:23-סוף | כאן 11")
    assert path == "/opt/x/kan 11.mp4" and cap == "כאן 11" and len(cuts) == 4
    keep = botjob.keep_ranges(cuts, 6244)
    assert keep == [(60, 1639), (1819, 2946), (3146, 5783)], keep
    assert botjob.keep_ranges([(10, 20), (15, 30)], 60) == [(0, 10), (30, 60)]
    for bad in ("/x.mp4", "/x.mp4 5:00-4:00", "0:00-1:00"):
        try:
            botjob.parse_cut(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    assert botjob.default_caption(Path("/a/source.he.mp4")).startswith("🔥")
    assert botjob.default_caption(Path("/a/kan11-clean.mp4")) == "🎬"
    # חיתוך אמיתי: 12 שניות, מוציאים 0-2 ו-6-8 → נשארות 8 שניות
    d = Path(tempfile.mkdtemp())
    src = d / "live.mp4"
    media_run = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                 "testsrc=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=f=440",
                 "-t", "12", "-c:v", "libx264", "-g", "25", "-c:a", "aac", "-shortest", str(src)]
    import subprocess
    subprocess.run(media_run, check=True)
    said, sent = [], []

    async def say(chat, text, **k):
        said.append(text)
        return {"message_id": 1}

    async def send(chat, raw):
        sent.append(raw)

    class Quiet:
        def __init__(self, *a):
            pass

        async def show(self, text, **k):
            said.append(text)

    saved = (botjob.localbot.say, botjob.send_file, botjob.Screen, config.CREDIT_TEXT)
    botjob.localbot.say, botjob.send_file, botjob.Screen = say, send, Quiet
    config.CREDIT_TEXT = ""
    try:
        asyncio.run(botjob.cut_file(5, f"{src} 0:00-0:02 0:06-0:08 | בדיקה"))
    finally:
        botjob.localbot.say, botjob.send_file, botjob.Screen, config.CREDIT_TEXT = saved
    out = d / "live.cut.mp4"
    assert out.is_file(), said
    import json as _json
    length = float(_json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(out)],
        capture_output=True, text=True).stdout)["format"]["duration"])
    assert 7.0 < length < 9.5, length
    assert sent == [f"{out} | בדיקה"], sent
    assert src.is_file()                              # המקור לא נוגע
    assert '"/cut"' in inspect.getsource(botmenu._owner_command)


@check("בדיקות בקוד: שם אחד בצורה אחת, מילון לסדרה, פיסוק, ושורות חשודות")
def _():
    import tempfile
    from types import SimpleNamespace
    from zovexsub import qa_checks as q, hebrew, pipeline
    src = ["I saw Jake yesterday.", "Tell Jake I said hi.", "Where is Jake now?",
           "Jake! Come here.", "I am fine.", "You are fine.", "Is Jake okay?"]
    he = ["ראיתי את ג'ייק אתמול.", "תגיד לג'ק שאמרתי שלום.", "איפה ג'ייק עכשיו?",
          "ג'ייק! בוא הנה.", "אני בסדר.", "את בסדר.", "ג'ייק בסדר?"]
    forms, fixes = q.name_forms(src, he)
    assert forms == {"Jake": "ג'ייק"} and fixes == {"ג'ק": "ג'ייק"}, (forms, fixes)
    out, changed = q.apply_fixes(he, fixes)
    assert out[1] == "תגיד לג'ייק שאמרתי שלום." and changed == [1]
    # מילים רגילות לא נוגעות, גם כשהן דומות זו לזו
    assert out[4:6] == he[4:6]
    # פרק קודם קבע "ג'ק" — הוא גובר, והרוב מתיישר אליו
    forms, fixes = q.name_forms(src, he, pinned={"Jake": "ג'ק"})
    assert forms["Jake"] == "ג'ק" and fixes.get("ג'ייק") == "ג'ק"
    assert q.english_names(["Hello there.", "The end."]) == {}
    assert q.tidy_punctuation("שלום  ,מה  נשמע ?") == "שלום, מה נשמע?"
    assert q.tidy_punctuation("...אני לא יודע!!!") == "...אני לא יודע!"
    assert q.tidy_punctuation("- כן.\n- לא ..") == "- כן.\n- לא..."
    saved = config.SERIES_NAMES_FILE
    config.SERIES_NAMES_FILE = str(Path(tempfile.mkdtemp()) / "series.json")
    try:
        assert q.series_note("Avatar Seven Havens") == ""
        q.remember_series("Avatar Seven Havens.", {"Jake": "ג'ייק"})
        q.remember_series("Avatar Seven Havens", {"Jake": "ג'ק", "Ana": "אנה"})
        assert q.series_names("avatar seven havens") == {"Jake": "ג'ייק", "Ana": "אנה"}
        assert "Jake = ג'ייק" in q.series_note("Avatar.Seven.Havens")
        segs = [SimpleNamespace(text=t_) for t_ in src]
        assert hebrew.consistent_names(segs, he, "Avatar Seven Havens")[1] == \
            "תגיד לג'ייק שאמרתי שלום."
    finally:
        config.SERIES_NAMES_FILE = saved
    cues = [SimpleNamespace(start=1, end=3, text="שלום לכולם"),
            SimpleNamespace(start=4, end=4.5, text="משפט ארוך מאוד שאי אפשר לקרוא בחצי שנייה"),
            SimpleNamespace(start=6, end=8, text="ok fine")]
    found = q.suspects(cues)
    assert [f[0] for f in found] == [6, 4], found
    assert "0:00:06" in q.format_suspects(found)
    assert "suspects" in pipeline.Result.__dataclass_fields__
    assert "series_note" in inspect.getsource(hebrew.build_hebrew)


@check("טיקטוק דרך פרוקסי מתנדנד: 403 חולף מקבל עוד סבב אחרי הפסקה, 404 לא")
def _():
    import tempfile
    from zovexsub import fetch
    calls = []

    async def ladder(url, work, on_progress=None, fmt=""):
        calls.append(url)
        if len(calls) < 2:
            raise fetch.FetchError("האתר חוסם את הבקשה (403), גם דרך הפרוקסי")
        return work / "source.mp4"

    saved = (fetch._ytdlp_ladder, fetch.PROXY_PAUSE, config.FETCH_PROXY,
             config.FETCH_PROXY_HOSTS)
    fetch._ytdlp_ladder, fetch.PROXY_PAUSE = ladder, 0
    config.FETCH_PROXY, config.FETCH_PROXY_HOSTS = "socks5://127.0.0.1:1", ["tiktok.com"]
    try:
        w = Path(tempfile.mkdtemp())
        got = asyncio.run(fetch._ytdlp("https://vt.tiktok.com/x/", w))
        assert got.name == "source.mp4" and len(calls) == 2
        calls.clear()

        async def gone(url, work, on_progress=None, fmt=""):
            calls.append(url)
            raise fetch.FetchError("HTTP Error 404: Not Found")
        fetch._ytdlp_ladder = gone
        try:
            asyncio.run(fetch._ytdlp("https://vt.tiktok.com/x/", w))
            raise AssertionError("404 עבר")
        except fetch.FetchError:
            pass
        assert len(calls) == 1                    # 404 אינו נדנוד — אין סבב נוסף
        calls.clear()
        fetch._ytdlp_ladder = ladder
        calls.append("x")                         # כאילו כבר נכשל פעם
        try:
            asyncio.run(fetch._ytdlp("https://example.com/v.mp4", w))
        except fetch.FetchError:
            pass
    finally:
        (fetch._ytdlp_ladder, fetch.PROXY_PAUSE, config.FETCH_PROXY,
         config.FETCH_PROXY_HOSTS) = saved


@check("תור צריבה: סרטים נצרבים אחד אחרי השני, כל אחד עם התמונה שלו, ותור מלא נעצר ב-10")
def _():
    import tempfile
    from types import SimpleNamespace
    from zovexsub import botjob
    order, said = [], []

    async def say(chat, text, **k):
        said.append(text)
        return {"message_id": 1}

    async def fake_now(chat_id, source, srt_path, work, choice, poster=None, full=None):
        order.append(("start", source.name, poster.name if poster else None))
        await asyncio.sleep(0.05)
        order.append(("end", source.name))

    d = Path(tempfile.mkdtemp())
    saved = (botjob.localbot.say, botjob._burn_now, botjob._gate, config.BOT_BURN_JOBS)
    botjob.localbot.say, botjob._burn_now, botjob._gate = say, fake_now, None
    config.BOT_BURN_JOBS = 1
    try:
        async def scenario():
            jobs = []
            for n in range(3):
                pic = d / f"c{n}" / "thumb.jpg"
                pic.parent.mkdir()
                pic.write_bytes(b"x")
                botjob._cover[7] = pic             # התמונה של הסרט הזה
                jobs.append(asyncio.create_task(botjob._burn(
                    7, d / f"movie{n}.mkv", d / "s.srt", d / f"w{n}",
                    SimpleNamespace())))
                await asyncio.sleep(0)             # הנעילה קורית מיד
            await asyncio.gather(*jobs)
        asyncio.run(scenario())
    finally:
        botjob.localbot.say, botjob._burn_now, botjob._gate, config.BOT_BURN_JOBS = saved
    starts = [o for o in order if o[0] == "start"]
    # לפי הסדר, אחת בכל פעם, וכל סרט עם התמונה שנשלחה איתו
    assert [o[1] for o in order] == ["movie0.mkv", "movie0.mkv", "movie1.mkv",
                                     "movie1.mkv", "movie2.mkv", "movie2.mkv"], order
    assert all(o[2] == "thumb.jpg" for o in starts)
    assert sum("בתור לצריבה" in t_ for t_ in said) == 2
    # סרט חדש לפני שהקודם קיבל את הכתוביות — נעצר עם הסבר, לא מתערבב
    botjob._waiting[8] = None
    said.clear()
    botjob.localbot.say = say
    try:
        asyncio.run(botjob.run(SimpleNamespace(chat_id=8)))
        assert said and "קובץ הכתוביות" in said[0]
        botjob._forget_inputs(8)
        assert botjob._pending_input(8) == ""
    finally:
        botjob.localbot.say = saved[0]
    assert config.BOT_QUEUE_MAX == 10 and "BOT_QUEUE_MAX" in inspect.getsource(botjob.run)


@check("תקרת גודל למנהל: עד 1/2/3/4GB, הקובץ לא עובר את התקרה, ורק המנהל נשאל")
def _():
    import subprocess
    import tempfile
    from types import SimpleNamespace
    from zovexsub import botmenu, botjob, allowlist
    # 4000MB על שעתיים: כ-4.4Mbps לווידאו אחרי השמע
    kbps = media.target_cap(7200, 4000)
    assert 4000 < kbps < 4500, kbps
    assert media.target_cap(0, 4000) == 0 and media.target_cap(60, 1) == 300
    d = Path(tempfile.mkdtemp())
    src = d / "noise.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=gray:s=640x360:r=25,noise=alls=80:allf=t+u",
                    "-t", "10", "-c:v", "libx264", "-crf", "10", str(src)], check=True)
    settings = asyncio.run(media._settings_for(src, 10, 360, "cap:1:quality"))
    assert settings["target_mb"] == 1 and settings["codec"] == "libx265"
    assert config.PROFILES["quality"].get("target_mb") is None    # המקור לא נוגע
    args = media._encoder_args(settings, 2, 10.0, src)
    assert "-maxrate" in args
    out = d / "capped.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src), "-an"]
                   + args + [str(out)], check=True)
    # רעש טהור ב-CRF 20 היה יוצא כמה מגה; עם התקרה — מתחת ל-1MB
    assert out.stat().st_size < 1.05 * 1024 ** 2, out.stat().st_size
    # השאלה מוצגת רק למנהל
    limit_step = next(i for i, s in enumerate(botmenu.STEPS) if s[2] == "limit")
    owner = allowlist.owner()
    saved = allowlist.owner
    allowlist.owner = lambda: 8658294616
    try:
        assert botmenu._applies(limit_step, botmenu.Choice(chat_id=8658294616))
        assert not botmenu._applies(limit_step, botmenu.Choice(chat_id=1179463907))
    finally:
        allowlist.owner = saved
    assert owner is None or isinstance(owner, int)
    src_text = inspect.getsource(botjob._burn_now)
    assert 'f"cap:{int(limit) * 1000}' in src_text


@check("[FILL_CAP] מקור כבד עם תקרה ממלא אותה ולא יוצא בחצי, ומקור קל נשאר כמו שהוא")
def _():
    import subprocess
    import tempfile
    src = Path(tempfile.mkdtemp()) / "heavy.mkv"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=25", "-t", "64", "-c:v", "libx264",
                    "-preset", "ultrafast", "-b:v", "3M", str(src)], check=True)
    real, rate = media.source_video_kbps, [0]

    async def fake(video, duration=0.0):
        return rate[0]
    media.source_video_kbps = fake
    # ההגדרות נקבעות כאן: בשרת ה-.env שונה, והבדיקה נפלה רק שם
    kept = {k: getattr(config, k) for k in (
        "MATCH_SOURCE", "BURN_MAX_HEIGHT", "UPLOAD_LIMIT_MB", "UPLOAD_CEILING_MB")}
    config.MATCH_SOURCE, config.BURN_MAX_HEIGHT = True, 1080
    config.UPLOAD_LIMIT_MB, config.UPLOAD_CEILING_MB = 0, 3800

    def pick(kbps, height=1080, profile="cap:4000:quality", seconds=7200):
        rate[0] = kbps
        return asyncio.run(media._settings_for(src, seconds, height, profile))
    try:
        # 13GB על שעתיים: כ-15Mbps. הפלט אמור לצאת קרוב ל-4GB ולא לעבור
        top = media.target_cap(7200, 4000)
        heavy = pick(15000)
        assert heavy["video_kbps"] == top and heavy["codec"] == "libx265"
        size = (top + 320) * 1000 / 8 * 7200 / 1024 ** 2
        assert 3600 < size < 4000, size
        # מקור 4K שמוקטן ל-1080p עדיין מנצל את התקרה שנבחרה
        assert pick(15000, 2160)["video_kbps"] == top
        # בלי תקרה ההקטנה ממשיכה להוריד את הקצב
        assert pick(15000, 2160, "quality")["video_kbps"] < 4000
        # מקור קל מהתקרה לא מתנפח אליה
        assert pick(3000)["video_kbps"] == 3000
        # הבסיס שנבחר נשמר, והקצב מגיע למקודד בלי maxrate שחונק אותו
        quick = pick(15000, profile="cap:2000:fast")
        assert quick["codec"] == "libx264"
        assert quick["video_kbps"] == media.target_cap(7200, 2000)
        args = media._encoder_args(heavy, 2, 7200.0, src)
        assert "-crf" not in args and args.count("-maxrate") == 1
        assert args[args.index("-b:v") + 1] == f"{top}k"
        # תקרת העלאה כללית ב-.env לא מקטינה תקרה שנבחרה לסרט, אבל כן חלה בלעדיה
        config.UPLOAD_LIMIT_MB = config.UPLOAD_CEILING_MB = 1900
        assert pick(15000)["video_kbps"] == top
        assert pick(15000, profile="quality")["video_kbps"] == (
            media.target_cap(7200, 1900))
        config.UPLOAD_LIMIT_MB = 0
        # קצב מקור לא ידוע: חוזרים ל-CRF עם התקרה, כמו קודם
        assert pick(0)["target_mb"] == 4000
    finally:
        media.source_video_kbps = real
        for k, v in kept.items():
            setattr(config, k, v)


@check("בדיקה אחרונה: שורות עם אותיות זרות מתוקנות ב-Groq, ותיקון לא נקי נדחה")
def _():
    import json as _json
    import sys, types
    from zovexsub import groqfix, hebrew
    sent = {}

    class Answer:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": _json.dumps({"lines": [
                {"i": 3, "he": "אני לא יורה באף אחד, לא משנה כמה הם."},
                {"i": 7, "he": "עדיין ערבית لعنة"},      # לא נקי — נדחה
            ]})}}]}

    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, headers=None, json=None):
            sent["model"] = json["model"]
            return Answer()

    fake = types.ModuleType("httpx"); fake.AsyncClient = Client
    saved_mod = sys.modules.get("httpx"); sys.modules["httpx"] = fake
    saved_keys, saved_on = config.GROQ_API_KEYS, config.GROQ_FIX
    config.GROQ_API_KEYS, config.GROQ_FIX = ["k"], True
    try:
        out = asyncio.run(groqfix.fix([(3, "src", "אני לא יורה באף אחד, بغض النظر"),
                                       (7, "src", "لعنة.")]))
    finally:
        config.GROQ_API_KEYS, config.GROQ_FIX = saved_keys, saved_on
        if saved_mod is not None:
            sys.modules["httpx"] = saved_mod
        else:
            sys.modules.pop("httpx", None)
    assert out == {3: "אני לא יורה באף אחד, לא משנה כמה הם."}, out
    assert sent["model"] == config.GROQ_FIX_MODELS[0]
    body = inspect.getsource(hebrew.build_hebrew)
    assert body.index("groqfix.fix") < body.index("repair_spelling(")


@check("הגהת Groq: כל השורות נבדקות, תיקון נקודתי מתקבל וניסוח מחדש נדחה")
def _():
    import json as _json
    import sys, types
    from zovexsub import groqfix
    asked = []

    class Answer:
        status_code = 200
        def __init__(self, rows): self.rows = rows
        def raise_for_status(self): pass
        def json(self):
            return {"choices": [{"message": {"content": _json.dumps({"lines": self.rows})}}]}

    class Client:
        def __init__(self, **kw): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, headers=None, json=None):
            asked.append(json["messages"][1]["content"].count("עברית:"))
            return Answer([{"i": 0, "he": "תביא גם מטאטא ויעה."},
                           {"i": 1, "he": "בוא נלך, זה הולך להיות פשוט נהדר ומדהים."}])

    fake = types.ModuleType("httpx"); fake.AsyncClient = Client
    saved_mod = sys.modules.get("httpx"); sys.modules["httpx"] = fake
    saved = (config.GROQ_API_KEYS, config.GROQ_FIX, config.GROQ_PROOFREAD, config.GROQ_PROOF_BATCH)
    config.GROQ_API_KEYS, config.GROQ_FIX, config.GROQ_PROOFREAD, config.GROQ_PROOF_BATCH = ["k"], True, True, 20
    lines = ["תביא גם מטאטן ויעה.", "יאללה, זה יהיה מעולה."] + ["שורה תקינה."] * 40
    try:
        out = asyncio.run(groqfix.proofread(lines, ["src"] * len(lines)))
    finally:
        config.GROQ_API_KEYS, config.GROQ_FIX, config.GROQ_PROOFREAD, config.GROQ_PROOF_BATCH = saved
        if saved_mod is not None:
            sys.modules["httpx"] = saved_mod
        else:
            sys.modules.pop("httpx", None)
    assert out == {0: "תביא גם מטאטא ויעה."}, out
    assert sum(asked) == len(lines) and len(asked) == 3, asked    # כל השורות, במנות


@check("מילה שמערבבת כתבים נתפסת (משה%gosh, סבahat), ומקף/אחוז/שמות תקינים")
def _():
    from zovexsub import cleanup
    for broken in ("משה%gosh בא", "סבahat, את יכולה?", "אitה! זהו זה.", "הייתי ב#מסיבה"):
        assert cleanup.has_foreign(broken), broken
    for fine in ("ה-CIA מעסיקה אותם", "סוכנים ב-FBI", "OK, בסדר", "זה 100% נכון",
                 "שם: Bela", "מי מורח מיונז על נקניקייה?"):
        assert not cleanup.mixed_word(fine), fine


@check("ZIP כתוביות בכמה שפות: מקור אנגלית, גרסאות מוצמדות לפי זמן ומופיעות בפרומפט")
def _():
    import tempfile, zipfile
    from zovexsub import multisub, srt, hebrew
    from zovexsub.stt import Segment
    root = Path(tempfile.mkdtemp())
    files = {
        "Movie.en.srt": "1\n00:00:01,000 --> 00:00:03,000\nAre you ready?\n",
        "Movie.French.srt": "1\n00:00:01,100 --> 00:00:03,100\nTu es prête ?\n",
        "Movie_ara.srt": "1\n00:00:00,900 --> 00:00:02,900\nهل أنتِ مستعدة؟\n",
        "../evil.srt": "1\n00:00:01,000 --> 00:00:02,000\nhack\n",
    }
    bundle = root / "b.zip"
    with zipfile.ZipFile(bundle, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    target = root / "w" / "given.srt"
    target.parent.mkdir()
    summary = multisub.unpack(bundle, target)
    assert summary["*"] == "en" and "fr" in summary and "ar" in summary, summary
    assert not (root / "evil.srt").exists()          # אין יציאה מהתיקייה
    cues = srt.parse(srt.read_subtitle(target))
    segs = [Segment(index=i, start=c.start, end=c.end, text=c.text)
            for i, c in enumerate(cues)]
    multisub.attach(segs, target)
    listing = hebrew._numbered(segs)
    assert "fr: Tu es prête" in listing and "ar:" in listing, listing
    moved = root / "w2" / "given.srt"
    moved.parent.mkdir()
    target.replace(moved)
    multisub.move(target, moved)
    assert multisub.refs_dir(moved).is_dir()


@check("כללי סגנון מכל הקורפוס: נבנים פעם אחת, נשמרים, ומגיעים לפרומפט התרגום")
def _():
    import tempfile
    from zovexsub import idiom, gemini
    saved_path, saved_ask, saved_cmp = config.MEMORY_PATH, gemini.ask_json, idiom.cached_compare
    config.MEMORY_PATH = str(Path(tempfile.mkdtemp()) / "memory.jsonl")
    idiom.cached_compare = lambda: {"ours": [{"gram": "אני הולכת ל"}],
                                    "studio": [{"gram": "אני אנקה"}]}
    asked = {}

    async def fake(system, prompt, **kw):
        asked["prompt"] = prompt
        return {"rules": [{"avoid": "אני הולכת לנקות", "use": "אני אנקה",
                           "when": "פעולה מיידית", "example": "אני אנקה את זה."},
                          "שבור", {"avoid": "x", "use": "x"}]}
    gemini.ask_json = fake
    try:
        assert idiom.rules_stale()
        assert asyncio.run(idiom.build_rules()) == 1
        assert not idiom.rules_stale()                 # לא נבנה שוב בלי שינוי
        text = idiom.guide()
        assert "במקום \"אני הולכת לנקות\" ← \"אני אנקה\"" in text, text
        assert "אני הולכת ל" in asked["prompt"]
    finally:
        config.MEMORY_PATH, gemini.ask_json, idiom.cached_compare = saved_path, saved_ask, saved_cmp


@check("מגדר ודאי מפולנית/רוסית, שמות דוברים מ-SDH, ופולנית נבחרת ראשונה")
def _():
    import tempfile, zipfile
    from zovexsub import multisub, srt, hebrew
    from zovexsub.stt import Segment
    assert multisub.speaker_tag("[mom] He had just slipped") == "mom"
    assert multisub.speaker_tag("[sister 1] Wait, you") == "sister 1"
    assert multisub.speaker_tag("MITT: Come on") == "Mitt"
    for sound in ("[exhales] You sure", "[in Spanish] Hola", "[breathes deeply]",
                  "- [sisters and mom laughing]"):
        assert multisub.speaker_tag(sound) == "", sound
    hint = multisub.gender_hint
    assert hint({"pl": "Nie poszedłeś z nią?"}) == "פונים אל: זכר"
    assert hint({"pl": "Wiesz, co? Jesteś powolna."}) == "פונים אל: נקבה"
    assert hint({"pl": "Nie nosiłem warkoczyków."}) == "הדובר: זכר"
    assert hint({"pl": "Byłam tam. Jesteś na miejscu?"}) == "הדובר: נקבה"
    assert hint({"ru": "Ты сделала это?"}) == "פונים אל: נקבה"
    assert hint({"pl": "Masz dzieci?"}) == ""
    assert hint({"pl": "Zrobiłeś? / Zrobiłaś?"}) == ""     # סותר — בלי רמז
    root = Path(tempfile.mkdtemp())
    line = "{n}\n00:00:{a:02d},000 --> 00:00:{b:02d},000\n{t}\n\n"
    def make(rows):
        return "".join(line.format(n=i + 1, a=i * 2, b=i * 2 + 2, t=t)
                       for i, t in enumerate(rows))
    en = ["Hey, buddy."] * 3 + ["You lose."] * 3
    files = {"M_eng.srt": make(en),
             "M_eng_SDH.srt": make(["[Jay] Hey, buddy."] * 3 + ["[mom] You lose."] * 3),
             "M_fre.srt": make(["Hé, mon amie."] * 3 + ["T'as perdu."] * 3),
             "M_spa.srt": make(["Hola, amiguita."] * 6), "M_ita.srt": make(["Ehi."] * 6),
             "M_por.srt": make(["Olá, amigo."] * 6), "M_ger.srt": make(["Hey."] * 6),
             "M_pol.srt": make(["Cześć, kolego."] * 3 + ["Przegrałaś."] * 3)}
    bundle = root / "b.zip"
    with zipfile.ZipFile(bundle, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    target = root / "given.srt"
    summary = multisub.unpack(bundle, target)
    assert summary["*"] == "en" and "pl" in summary and summary.get("who") == 6, summary
    cues = srt.parse(srt.read_subtitle(target))
    segs = [Segment(index=i, start=c.start, end=c.end, text=c.text)
            for i, c in enumerate(cues)]
    multisub.attach(segs, target)
    assert segs[4].refs.get("who") == "mom" and segs[0].refs.get("who") == "Jay"
    assert segs[4].refs.get("מגדר") == "פונים אל: נקבה", segs[4].refs
    listing = hebrew._numbered(segs)
    assert "מגדר: פונים אל: נקבה" in listing and "who: mom" in listing
    assert "מין דקדוקי" in hebrew.REFS_NOTE and "buddy" in hebrew.TRANSLATE_SYSTEM


@check("רצועות כתוביות נוספות בתוך MKV הופכות לגרסאות — בלי ZIP")
def _():
    import shutil, subprocess, tempfile
    from zovexsub import multisub, media, srt
    if not shutil.which("ffmpeg"):
        return
    root = Path(tempfile.mkdtemp())
    rows = lambda t: "".join(f"{i+1}\n00:00:{i:02d},000 --> 00:00:{i:02d},800\n{t}\n\n"
                             for i in range(40))
    tracks = {"eng": "You did it.", "pol": "Zrobiłaś to.", "fre": "Tu l'as fait.",
              "jpn": "やった", "eng_sdh": "[mom] You did it."}
    args = ["ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i",
            "color=black:s=64x64:d=41"]
    for name, text in tracks.items():
        path = root / f"{name}.srt"
        path.write_text(rows(text), encoding="utf-8")
        args += ["-i", str(path)]
    args += ["-map", "0:v"]
    for n in range(len(tracks)):
        args += ["-map", f"{n + 1}:s"]
    for n, name in enumerate(tracks):
        args += [f"-metadata:s:s:{n}", f"language={name[:3]}"]
    args += ["-disposition:s:4", "hearing_impaired", "-c:v", "libx264",
             "-c:s", "srt", str(root / "m.mkv")]
    subprocess.run(args, check=True, capture_output=True)
    streams = asyncio.run(media.subtitle_streams(root / "m.mkv"))
    best = media.best_subtitle(streams)
    assert best["language"] == "eng" and not best["sdh"], streams
    given = root / "embedded.srt"
    got = asyncio.run(multisub.from_streams(root / "m.mkv", streams, best, given))
    assert got[0] == "pl" and "fr" in got and "who" in got and "ja" not in got, got
    folder = multisub.refs_dir(given)
    assert "Zrobiłaś" in srt.read_subtitle(folder / "pl.srt")
    assert "mom" in srt.read_subtitle(folder / "who.srt")
    assert not (folder / "sdh.tmp.srt").exists()


@check("צריבה שומרת צבעים: מקור 10 ביט/HDR יוצא 10 ביט עם תגי הצבע, 8 ביט נשאר 8")
def _():
    import shutil, subprocess, tempfile
    from zovexsub import media
    assert config.AUDIO_BITRATE == "256k" or os.getenv("AUDIO_BITRATE")
    if not shutil.which("ffmpeg"):
        return
    root = Path(tempfile.mkdtemp())
    deep, plain = root / "d.mkv", root / "p.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=160x120:d=1", "-pix_fmt", "yuv420p10le",
                    "-c:v", "libx265", "-x265-params", "log-level=error",
                    "-color_primaries", "bt2020", "-color_trc", "smpte2084",
                    "-colorspace", "bt2020nc", str(deep)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=160x120:d=1", "-pix_fmt", "yuv420p",
                    "-c:v", "libx264", str(plain)], check=True)
    for path in (deep, plain):
        asyncio.run(media._remember_colors(path))
    args = media._encoder_args(config.PROFILES["balanced"], 1, 1, deep)
    assert "yuv420p10le" in args and "smpte2084" in args, args
    args = media._encoder_args(config.PROFILES["balanced"], 1, 1, plain)
    assert args[args.index("-pix_fmt") + 1] == "yuv420p", args


@check("אורך משובש בכותרת (8:20 במקום 1:46) מתוקן בלי קידוד, לפי ספירת פריימים")
def _():
    import shutil, subprocess, tempfile
    from zovexsub import media, botmenu
    if not shutil.which("ffmpeg"):
        return
    root = Path(tempfile.mkdtemp())
    bad, fixed = root / "bad.mp4", root / "fixed.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=160x120:r=24:d=4", "-f", "lavfi", "-i",
                    "sine=d=30", "-c:v", "libx264", "-c:a", "aac", str(bad)],
                   check=True)
    listed = float(asyncio.run(media.probe(bad))["format"]["duration"])
    assert listed > 25, listed                      # הכותרת "מתארכת"
    real = asyncio.run(media.real_length(bad))
    assert abs(real - 4) < 0.1, real
    assert asyncio.run(media.repair_length(bad, fixed))
    got = float(asyncio.run(media.probe(fixed))["format"]["duration"])
    assert abs(got - 4) < 0.3, got
    assert hasattr(botmenu, "on_sendfile")


@check("מגדר מהקול: תווית לכל שורה, הצבעה לדובר, רמז נמען רק מהמגדר השני, ושקט כשלא בטוח")
def _():
    import inspect
    from zovexsub import voicegender as vg, config, hebrew, pipeline
    from zovexsub.stt import Segment
    sure = config.VOICE_GENDER_SURE
    assert vg.verdict(0.99) == vg.FEMALE and vg.verdict(0.01) == vg.MALE
    assert vg.verdict(0.6) == "" and vg.verdict(None) == ""
    assert vg.verdict(sure) == vg.FEMALE and vg.verdict(1 - sure) == vg.MALE
    # שורה קצרה לא נמדדת; שורה ארוכה נחתכת לאמצע שלה
    assert vg.window(10.0, 10.5) is None
    lo, hi = vg.window(0.0, 30.0)
    assert abs((hi - lo) - config.VOICE_GENDER_MAX_SECONDS) < 1e-6 and lo > 10
    seg = lambda i, a, b, who="": Segment(index=i, start=a, end=b, text="x", speaker=who)
    # גבר שואל, אישה עונה, גבר עונה לה; שורה רחוקה לא נחשבת תגובה
    segs = [seg(0, 0, 2, "A"), seg(1, 2.5, 4, "B"), seg(2, 4.5, 6, "A"),
            seg(3, 30, 32, "A")]
    probs = [0.02, 0.98, 0.03, 0.01]
    hints = vg.addressee_hints(segs, probs)
    assert hints == {0: vg.FEMALE, 1: vg.MALE, 2: vg.FEMALE}, hints
    # שכן מאותו מגדר — אין רמז (אולי אותו אדם שממשיך)
    assert vg.addressee_hints(segs[:1] + [seg(1, 2.2, 3, "C")], [0.02, 0.03]) == {}
    # שורה לא בטוחה לא מקבלת תווית, ולא נותנת רמז לשכנים
    assert vg.addressee_hints(segs[:2], [0.02, 0.6]) == {}
    voiced, hinted = vg.tag(segs, probs)
    assert (voiced, hinted) == (4, 3)
    assert segs[1].refs[vg.VOICE_KEY] == vg.FEMALE
    assert segs[1].refs[vg.ADDRESSEE_KEY] == vg.MALE
    assert vg.ADDRESSEE_KEY not in segs[3].refs
    # הצבעה לדובר: הסכמה רחבה מכריעה, תווית חלוקה (שתי דמויות) נשארת פתוחה
    many = [seg(i, i * 3, i * 3 + 2, "A" if i < 5 else "B") for i in range(10)]
    votes = [0.02, 0.03, 0.01, 0.04, 0.02, 0.98, 0.02, 0.97, 0.03, 0.96]
    assert vg.per_speaker(many, votes) == {"A": "זכר"}, vg.per_speaker(many, votes)
    # המתרגם מקבל הסבר על התוויות, והמסלול הראשי מעביר את המדידה הלאה
    assert "↳ קול" in hebrew.REFS_NOTE and "נמען משוער" in hebrew.REFS_NOTE
    assert "↳ קול: אישה" in hebrew._numbered(segs[1:2])
    main_src = inspect.getsource(pipeline)
    assert "voicegender.label(audio, transcript.segments, work)" in main_src
    assert "measured=measured, research=research, footage=footage)" in main_src
    assert "voicegender.label(audio_path, segments, work)" in main_src


@check("מגדר מהקול: בלי קובץ המודל — לא זמין, ולא מפיל עבודה")
def _():
    import asyncio, tempfile
    from zovexsub import voicegender as vg, config
    from zovexsub.stt import Segment
    old = config.VOICE_GENDER_MODEL
    config.VOICE_GENDER_MODEL = "/nonexistent/model.onnx"
    try:
        assert not vg.available()
        segs = [Segment(index=0, start=0, end=2, text="x")]
        got = asyncio.run(vg.label(Path("/nonexistent.flac"), segs,
                                   Path(tempfile.mkdtemp())))
        assert got == {} and segs[0].refs == {}
    finally:
        config.VOICE_GENDER_MODEL = old


@check("update.sh מוריד את מודל המגדר מכתובת נעוצה ובודק חתימה")
def _():
    text = (Path(__file__).resolve().parents[1] / "update.sh").read_text(encoding="utf-8")
    assert "ecapa_gender.onnx" in text and "sha256sum -c" in text
    assert "resolve/8aedeb1a" in text


@check("חקר ברקע: מתחיל לפני היישור, מספרי השורות בו מתוקנים, וכשל חוזר לחקר רגיל")
def _():
    import asyncio, inspect
    from zovexsub import hebrew, pipeline, config, media
    # שורה 412 הפכה ל-430 אחרי השלמת דיבור חסר; טווחים וסוגריים מתוקנים גם הם
    notes = "משורה 412 ואילך הוא פונה לאישה. שורות 10-12 בלשון רבים. [7] שם"
    moved = {7: 7, 10: 11, 12: 14, 412: 430}
    got = hebrew.renumber(notes, moved)
    assert "משורה 430" in got and "שורות 11-14" in got and "[7]" in got, got
    # שורה שנמחקה (הזיה) — ממופה לשורה שאחריה
    assert "שורה 431" in hebrew.renumber("שורה 9 שם", {8: 430, 10: 431})
    assert hebrew.renumber("שורה 5", {}) == "שורה 5"
    # build_hebrew מקבל חקר מוכן; חקר שנכשל — חוקר מחדש
    sig = inspect.signature(hebrew.build_hebrew).parameters
    assert "research" in sig
    body = inspect.getsource(hebrew.build_hebrew)
    assert "חוקר מחדש" in body and "research_notes(numbered" in body
    # המסלול הראשי: החקר נוצר מיד אחרי התמלול ולפני היישור, חיתוכי
    # הצילום נסרקים במקביל לתמלול, ומשימות רקע מבוטלות בכשל
    flow = inspect.getsource(pipeline.run)
    assert flow.index("research = asyncio.create_task") < flow.index("align.refine(")
    assert flow.index("media.scene_cuts(source") < flow.index("gemini_stt.transcribe(")
    assert "cuts = await cuts_task" in flow and "task.cancel()" in flow
    assert "_renumbered(research, moved)" in flow
    given = inspect.getsource(pipeline.translate_given)
    assert given.index("research_notes(") < given.index("gemini_stt.transcribe(")
    assert "research=research, footage=footage)" in given
    assert "for task in (research, footage)" in given and "task.cancel()" in given
    assert config.RESEARCH_EARLY_BUDGET > config.RESEARCH_BUDGET
    # תקרה שהועברה גוברת על ברירת המחדל
    assert "budget = budget or config.RESEARCH_BUDGET" in inspect.getsource(hebrew.research_notes)
    # ffmpeg של חיתוכי הצילום נהרג כשהעבודה מבוטלת, ורץ בעדיפות נמוכה
    cuts_src = inspect.getsource(media.scene_cuts)
    assert "CancelledError" in cuts_src and "proc.kill()" in cuts_src
    assert "_nice_prefix()" in cuts_src


@check("_renumbered: ממתין לחקר ומתקן מספרים רק כשהשורות באמת זזו")
def _():
    import asyncio
    from zovexsub import pipeline

    async def go(moved):
        async def notes():
            return "משורה 3 פונה לאישה"
        return await pipeline._renumbered(asyncio.ensure_future(notes()), moved)
    assert asyncio.run(go({3: 3, 4: 4})) == "משורה 3 פונה לאישה"
    assert asyncio.run(go({3: 5})) == "משורה 5 פונה לאישה"


@check("ניהול מפתחות מהבוט: הוספה בלי הפעלה מחדש, .env נכתב, מחיקה, הסתרה, ומחיקת ההודעה")
def _():
    import asyncio, tempfile
    from zovexsub import keyadmin, keypool, config, botmenu
    gem, groq = "AIza" + "x" * 35, "gsk_" + "y" * 40
    assert keyadmin.detect(gem) == "gemini" and keyadmin.detect(groq) == "groq"
    assert keyadmin.detect("hello") == "" and keyadmin.mask(gem) == "AIzaxx…xxxx"
    # הפורמט החדש של AI Studio — AQ.
    new_gem = "AQ.Ab8RN6" + "z" * 40
    assert keyadmin.detect(new_gem) == "gemini"
    assert keyadmin.split_keys(f"/addkey {new_gem}") == [new_gem]
    assert keyadmin.detect("AQ.") == ""
    assert keyadmin.split_keys(f"{gem}, {gem}\n{groq} junk") == [gem, groq]
    root = Path(tempfile.mkdtemp())
    env = root / ".env"
    env.write_text('BOT_TOKEN=abc\nGEMINI_API_KEYS=AIzaOLD' + "o" * 32 + '\nGROQ_API_KEYS="gsk_a' + "a" * 35 + ',\ngsk_b' + "b" * 35 + '"\nX=1\n', encoding="utf-8")
    old_env, old_gem, old_groq = keyadmin.ENV_FILE, list(config.GEMINI_API_KEYS), list(config.GROQ_API_KEYS)
    keyadmin.ENV_FILE = env
    config.GEMINI_API_KEYS[:] = ["AIzaOLD" + "o" * 32]
    config.GROQ_API_KEYS[:] = ["gsk_a" + "a" * 35, "gsk_b" + "b" * 35]
    pool = keypool.KeyPool("gemini-test", config.GEMINI_API_KEYS)
    sent: list[str] = []
    deleted: list[int] = []

    async def say(chat, text, **_):
        sent.append(text)

    async def delete(chat, message_id):
        deleted.append(message_id)

    async def fake_probe(provider, key):
        return ("bad", "פסול") if key.endswith("zzzz") else ("ok", "עובד")
    real_probe = keyadmin.probe
    keyadmin.probe = fake_probe
    try:
        bad = "AIza" + "q" * 31 + "zzzz"
        asyncio.run(keyadmin.handle("/addkey", f"/addkey {gem} {bad} {groq}",
                                    1, 77, say, delete))
        assert deleted == [77]                       # ההודעה עם המפתח נמחקה
        assert gem in config.GEMINI_API_KEYS and bad not in config.GEMINI_API_KEYS
        assert groq in config.GROQ_API_KEYS
        assert gem in pool._keys                     # המאגר החי קיבל אותו מיד
        text = env.read_text(encoding="utf-8")
        assert f"GEMINI_API_KEYS=AIzaOLD{'o' * 32},{gem}" in text
        assert text.count("GROQ_API_KEYS=") == 1 and "gsk_b" in text and groq in text
        assert "BOT_TOKEN=abc" in text and "X=1" in text   # שאר הקובץ לא נגע
        assert gem not in sent[-1] and "AIzaxx…" in sent[-1]   # מוסתר בתשובה
        # כפילות לא נוספת שוב
        assert keyadmin.add([gem]) == ([], [gem])
        # מחיקה לפי מספר; המפתח האחרון מוגן
        asyncio.run(keyadmin.handle("/delkey", "/delkey gemini 1", 1, 78, say, delete))
        assert config.GEMINI_API_KEYS == [gem] and pool._keys == [gem]
        try:
            keyadmin.remove("gemini", 1)
            assert False, "המפתח האחרון נמחק"
        except ValueError:
            pass
        asyncio.run(keyadmin.handle("/keys", "/keys", 1, 79, say, delete))
        assert "ג'ימיני" in sent[-1] and gem not in sent[-1]
        # הפקודות מחוברות לתפריט המנהל
        src = inspect.getsource(botmenu._owner_command)
        assert "keyadmin.handle" in src and "deleteMessage" in src
        assert "/admin" in src and "addkey" in botmenu.ADMIN_MENU
    finally:
        keyadmin.probe = real_probe
        keyadmin.ENV_FILE = old_env
        config.GEMINI_API_KEYS[:] = old_gem
        config.GROQ_API_KEYS[:] = old_groq


@check("שורה בלי עברית עם מילה זרה אחת (¿No? ¿Lo olvidaron?) נתפסת כזרה ונשלחת לתרגום")
def _():
    from zovexsub import cleanup, qa_checks
    assert cleanup.has_foreign("¿No? ¿Lo olvidaron?")
    assert cleanup.foreign_lines(["שלום", "¿No? ¿Lo olvidaron?"]) == [1]
    assert not cleanup.has_foreign("זה ה-FBI, OK?")       # שם/מותג בשורה עברית
    assert not cleanup.has_foreign("שלום Bela")

    class C:
        start, end, text = 0.0, 3.0, "Çok güzel"
    assert "שפה זרה" in qa_checks.suspects([C()])[0][1]


@check("איחוד שמות לא מוחק מילת יחס (למוצב/במוצב/שמוצב), ו-Uh נתפס כלא מתורגם")
def _():
    from zovexsub import cleanup, qa_checks as q
    src = ["You will arrive on anchor nine. Outpost seven.",
           "It said Outpost two was clear.", "You are going to Outpost nine?",
           "Go to Outpost nine.", "Anything to report at Outpost seven?",
           "Jake is here.", "I saw Jake today", "Where is Jake?"]
    he = ["את תגיעי לעוגן 9. מוצב 7.", "היה כתוב שמוצב 2 נקי.",
          "את הולכת למוצב 9?", "סע למוצב 9.", "יש משהו לדווח במוצב 7?",
          "ג׳ייק כאן.", "ראיתי את ג׳ייק היום", "איפה לג׳יק?"]
    forms, fixes = q.name_forms(src, he)
    assert forms["Outpost"] == "מוצב", forms
    out = q.apply_fixes(he, fixes)[0]
    assert out[1:5] == he[1:5], out          # מילות היחס נשארו
    assert out[7] == "איפה לג׳ייק?", out     # כתיב שגוי עדיין מתוקן
    assert cleanup.has_foreign("Uh...") and cleanup.has_foreign("Um")
    assert not cleanup.has_foreign("OK.") and not cleanup.has_foreign("אה...")


@check("SDH: [Luna over device] מזוהה כלונה, מגדר דמות מתווית+קול, ושורת שיר חוזרת מתורגמת אותו דבר")
def _():
    from zovexsub import multisub, voicegender as vg, qa_checks as q
    assert multisub.speaker_tag("[Luna over device] Raven, where?") == "Luna"
    assert multisub.speaker_tag("[Raven whispers] Luna.") == "Raven"
    assert multisub.speaker_tag("[man 4 mutters] Move!") == "man 4"
    assert multisub.speaker_tag("[exhales] You sure") == ""

    class S:
        def __init__(self, who, voice):
            self.refs = {"who": who, vg.VOICE_KEY: voice}
    segs = [S("Luna", vg.FEMALE), S("Raven", vg.FEMALE), S("Raven", vg.FEMALE),
            S("Kayden", vg.MALE), S("Mixed", vg.MALE), S("Mixed", vg.FEMALE),
            S("woman", vg.FEMALE), S("Raven / Chloe", vg.MALE)]
    cast = vg.cast_genders(segs)
    assert cast == {"Luna": "נקבה", "Raven": "נקבה", "Kayden": "זכר"}, cast
    assert "Luna — נקבה" in vg.cast_note(cast) and vg.cast_note({}) == ""

    src = ["♪ No one makes me feel ♪", "-♪ Way ♪ -I'm glad", "♪ No one makes me feel ♪"]
    he = ["♪ איש לא גורם לי להרגיש ♪", "שמחה שבאת", "♪ אף אחד אינו גורם לי להרגיש ♪"]
    out, n = q.same_lyrics(src, he)
    assert n == 1 and out[2] == he[0] and out[1] == he[1]


@check("פרוקסי שנפל (Socks5Error Host unreachable): ניסיון אחרון ישיר, והסבר ברור")
def _():
    import asyncio, tempfile
    from pathlib import Path
    from zovexsub import fetch, config
    err = ("ERROR: [generic] playlist: Unable to download webpage: ('[Errno 4] "
           "Host unreachable', Socks5Error(4, 'Host unreachable'))")
    assert fetch._proxy_down(err) and fetch._flaky(err)
    assert fetch._browser_args("https://a.com/x.m3u8", proxy=fetch.DIRECT)[:2] == ["--proxy", ""]
    seen = []
    old = (fetch._ytdlp_once, config.FETCH_PROXY, config.FETCH_PROXY_HOSTS, fetch.PROXY_PAUSE)

    async def once(url, work, on_progress=None, fmt="", mode="origin", proxy=""):
        seen.append(proxy)
        if proxy != fetch.DIRECT:
            raise fetch.FetchError(err)
        return work / "source.mp4"
    try:
        fetch._ytdlp_once = once
        config.FETCH_PROXY, config.FETCH_PROXY_HOSTS = "socks5://127.0.0.1:40000", []
        fetch.PROXY_PAUSE = 0
        got = asyncio.run(fetch._ytdlp("https://a.com/x.m3u8", Path(tempfile.mkdtemp())))
    finally:
        fetch._ytdlp_once, config.FETCH_PROXY, config.FETCH_PROXY_HOSTS, fetch.PROXY_PAUSE = old
    assert got.name == "source.mp4" and seen[-1] == fetch.DIRECT, seen
    assert "warp-cli" in fetch._explain(err)


@check("תרגום שנכשל באמצע: מה שתורגם נשמר כטיוטה מחוץ לתיקיית העבודה ונשלח")
def _():
    import asyncio, tempfile
    from pathlib import Path
    from zovexsub import hebrew, pipeline, botjob, config, srt, localbot
    exc = hebrew.PartialTranslation(["שלום", "Hello"], [1], "73% לא תורגמו")
    assert isinstance(exc, RuntimeError) and "73%" in str(exc)
    old_dir = config.WORK_DIR
    try:
        config.WORK_DIR = Path(tempfile.mkdtemp())
        cues = [srt.Cue(index=1, start=0.0, end=1.0, text="שלום"),
                srt.Cue(index=2, start=1.0, end=2.0, text="Hello")]
        draft = pipeline.save_draft(Path("/x/Movie.mkv"), cues)
        assert draft.parent == config.WORK_DIR / "drafts"
        assert "שלום" in draft.read_text(encoding="utf-8")
        exc.draft = draft
        sent = []

        async def say(chat, text, **kw):
            sent.append(text); return {}

        async def call(method, **kw):
            sent.append(method); return {}
        old = (localbot.say, localbot.call, localbot._to_container, localbot.clear_outbox)
        localbot.say, localbot.call = say, call
        localbot._to_container = lambda p: str(p)
        localbot.clear_outbox = lambda name: None
        try:
            asyncio.run(botjob.send_draft(1, exc))
            asyncio.run(botjob.send_draft(1, RuntimeError("בלי טיוטה")))
        finally:
            localbot.say, localbot.call, localbot._to_container, localbot.clear_outbox = old
        assert sent[1] == "sendDocument" and "1 שורות" in sent[0] and len(sent) == 2, sent
    finally:
        config.WORK_DIR = old_dir


@check("מפתח של פרויקט מושעה (401 ACCOUNT_STATE_INVALID): מדלגים למפתח הבא; כולם פסולים — הודעה ברורה")
def _():
    import asyncio
    from zovexsub import gemini, config
    dead_body = ('{"error":{"code":401,"message":"The bound service account is deleted '
                 'or disabled.","status":"UNAUTHENTICATED","details":[{"reason":'
                 '"ACCOUNT_STATE_INVALID"}]}}')

    class R:
        def __init__(self, code, text):
            self.status_code, self.text = code, text
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

    class Web:
        def __init__(self, good):
            self.good, self.used = good, []
        async def post(self, url, headers, json, timeout):
            key = headers["x-goog-api-key"]
            self.used.append(key)
            return R(200, "") if key in self.good else R(401, dead_body)

    old = (config.GEMINI_API_KEYS[:], gemini.client, gemini._resolve,
           dict(gemini._revoked))
    keys = ["AQ.dead-key-000000000000", "AQ.good-key-111111111111"]
    try:
        config.GEMINI_API_KEYS[:] = keys
        gemini._pool.replace_keys(keys)
        gemini._revoked.clear()

        async def resolve(m):
            return m
        gemini._resolve = resolve
        web = Web({keys[1]})

        async def client():
            return web
        gemini.client = client
        for _ in range(3):
            asyncio.run(gemini._chain_once("m", {}))
        assert keys[0] in web.used, web.used
        assert gemini._is_revoked(keys[0]) and not gemini._is_revoked(keys[1])
        gemini._pool._until.clear()

        web.good = set()
        gemini._revoked.clear()
        try:
            asyncio.run(gemini._chain_once("m", {}))
            raise AssertionError("היה צריך להיכשל")
        except gemini.GeminiError as exc:
            assert "/testkeys" in str(exc), exc
    finally:
        config.GEMINI_API_KEYS[:] = old[0]
        gemini._pool.replace_keys(old[0])
        gemini.client, gemini._resolve = old[1], old[2]
        gemini._revoked.clear(); gemini._revoked.update(old[3])


@check("מודל מקומי: מתרגם רק את מה שג'ימיני לא תרגם, מנקה תגיות, ואנגלית שחזרה נשארת כנכשלת")
def _():
    import asyncio
    from zovexsub import hebrew, localllm, config
    from zovexsub.stt import Segment
    assert localllm.parse("1. שלום\n2) מה\n7. מחוץ", 2) == {1: "שלום", 2: "מה"}
    assert localllm.clean("IDs please", "[שוטר] תעודות") == "תעודות"
    assert localllm.clean("[sighs]", "[נאנחת]") == "[נאנחת]"
    segs = [Segment(index=i, start=i, end=i + 1, text=t) for i, t in
            enumerate(["Hi", "I'm serious", "Run", "Okay"])]
    out = ["היי", "", "Run", "בסדר"]
    failed = [2]
    seen = []

    async def fake(lines, language, guide="", before=None, after=None):
        seen.append(list(lines))
        return ["אני רצינית", "Run"][:len(lines)]
    released = []

    async def yes():
        return True

    async def rel():
        released.append(1)
    # [TEST_NO_REAL_FALLBACK] בשרת יש מפתחות OpenRouter/Groq אמיתיים, והם
    # תרגמו את שורות הבדיקה לפני שהמודל המקומי המדומה קיבל אותן
    from zovexsub import cloudllm
    old = (localllm.translate, localllm.ensure, localllm.release,
           config.LOCAL_LLM_URL, cloudllm.providers)
    try:
        localllm.translate, localllm.ensure, localllm.release = fake, yes, rel
        config.LOCAL_LLM_URL = "http://x"
        cloudllm.providers = lambda: []
        n = asyncio.run(hebrew._local_rescue(segs, "אנגלית", "", out, failed))
    finally:
        (localllm.translate, localllm.ensure, localllm.release,
         config.LOCAL_LLM_URL, cloudllm.providers) = old
    assert seen == [["I'm serious", "Run"]], seen
    assert n == 1 and out[1] == "אני רצינית" and out[2] == "Run" and failed == [2]
    assert released == [1], "השירות לא כובה בסוף"
    # יישור: הד מקור שזז שורה — הקטע נחצה עד שכל שורה במקומה
    assert localllm.aligned("biological archives,", "biological archives")
    assert not localllm.aligned("biological archives,", "-our scientists have")
    calls = []

    async def ask(lines, language, guide, before, after):
        calls.append(len(lines))
        if len(lines) > 1:
            return [lines[0] and "א"] + [None] * (len(lines) - 1)
        return ["ת:" + lines[0]]
    old_ask = localllm._ask
    try:
        localllm._ask = ask
        res = asyncio.run(localllm.translate(["a", "b", "c", "d"], "אנגלית"))
    finally:
        localllm._ask = old_ask
    assert res == ["ת:a", "ת:b", "ת:c", "ת:d"], res
    # כבוי כברירת מחדל — שום קריאת רשת
    if not config.LOCAL_LLM_URL:
        assert not localllm.available()


@check("גיבוי בענן: OpenRouter ראשון, מכסה ← הספק הבא, סימון מגדר לכל שורה, הד מקור מגן מהזזה")
def _():
    import asyncio
    from zovexsub import hebrew, cloudllm, config, keyadmin
    from zovexsub.stt import Segment
    assert keyadmin.detect("sk-or-v1-" + "a" * 64) == "openrouter"
    reply = ('{"lines":[{"i":1,"src":"I\'m serious.","he":"{קול: אישה} אני רצינית."},'
             '{"i":2,"src":"Strap in.","he":"[נ→נ] תתחגרי."},'
             '{"i":3,"src":"something else","he":"זז"}]}')
    assert cloudllm.parse(reply, ["I'm serious.", "Strap in.", "Okay."]) == \
        ["אני רצינית.", "תתחגרי.", ""]
    seg = Segment(index=0, start=0, end=1, text="x")
    seg.refs = {"who": "Luna", "קול": "אישה", "נמען משוער": "גבר"}
    assert cloudllm.mark(seg) == "דובר: Luna; קול: אישה; נמען: גבר"
    segs = [Segment(index=i, start=i, end=i + 1, text=t)
            for i, t in enumerate(["Hi", "I'm serious", "Run", "Okay"])]
    out, failed, calls = ["היי", "", "Run", "בסדר"], [2], []

    async def fake(provider, lines, marks, language, guide="", before=None, after=None):
        calls.append(provider.name)
        if provider.name.startswith("OpenRouter"):
            raise cloudllm.Quota("429")
        return ["אני רצינית", "רוצי"]
    old = (cloudllm.translate, config.OPENROUTER_API_KEYS, config.GROQ_API_KEYS,
           config.GROQ_TRANSLATE_MODEL, dict(cloudllm._rest))
    try:
        cloudllm.translate = fake
        config.OPENROUTER_API_KEYS = ["sk-or-x"]
        config.GROQ_API_KEYS = ["gsk_x"]
        config.GROQ_TRANSLATE_MODEL = "qwen/q"
        cloudllm._rest.clear()
        n = asyncio.run(hebrew._local_rescue(segs, "אנגלית", "", out, failed))
    finally:
        (cloudllm.translate, config.OPENROUTER_API_KEYS, config.GROQ_API_KEYS,
         config.GROQ_TRANSLATE_MODEL) = old[:4]
        cloudllm._rest.clear(); cloudllm._rest.update(old[4])
    assert calls[0].startswith("OpenRouter") and calls[-1].startswith("Groq"), calls
    assert len(calls) == len(config.OPENROUTER_MODELS) + 1, calls
    assert n == 2 and out[1:3] == ["אני רצינית", "רוצי"] and failed == [], (out, failed)


@check("איחוד שמות לא מכפיל אותיות שימוש: ההמפקד, בבפורטלנד, וווולטר")
def _():
    from zovexsub import qa_checks
    src = ["I'm sorry, Commandant.", "Yes, Commandant.", "Uh, yes, Commandant.",
           "Do you like it here? In Portland.", "We live in Portland.",
           "Cab for Lord Walter?", "You're Lord Walter?", "Lord Walter?"]
    he = ["אני מצטער, המפקד.", "כן, המפקד.", "אה, כן, המפקד.",
          "את אוהבת את זה כאן? בפורטלנד.", "אנחנו גרים בפורטלנד.",
          "מונית ללורד וולטר?", "אתה לורד וולטר?", "לורד וולטר?"]
    forms, fixes = qa_checks.name_forms(src, he)
    out, changed = qa_checks.apply_fixes(he, fixes)
    assert changed == [], (fixes, [out[i] for i in changed])
    assert qa_checks.apply_fixes(["ההמפקד אמר"], {"מפקד": "המפקד"})[0] != ["ההההמפקד אמר"]
    assert qa_checks.apply_fixes(["כן, המפקד."], {"מפקד": "המפקד"})[0] == ["כן, המפקד."]


@check("טורקית: פנייה ודאית (kızım/oğlum/abla/Bey/Hanım), טבלת שמות, ושום ניחוש על אזכור")
def _():
    from zovexsub import turkish as t, hebrew
    from zovexsub.stt import Segment
    F, M = t.FEMALE, t.MALE
    cases = {"Kızım, gel buraya.": F, "Ne yapıyorsun, oğlum?": M, "Anne!": F,
             "Hayır anne.": F, "Tamam abla.": F, "Abi! Dur!": M,
             "Fikret Bey, hoş geldiniz.": M, "İyi misin, Nisan Hanım?": F,
             # אזכור ולא פנייה — שותקים
             "Kızım geldi.": "", "Benim annem.": "", "Baba geldi mi?": "",
             "Nisan Hanım geldi.": "", "Canım, gel.": "",
             # שני דוברים באותה כתובית, שני מגדרים — לא מנחשים
             "Gel, kızım. - Tamam baba.": ""}
    for text, want in cases.items():
        assert t.addressee(text) == want, (text, t.addressee(text))
    assert t.lower("IŞIK İYİ") == "ışık iyi"
    assert t.name_genders(["Fikret Bey geliyor.", "Nisan Hanımı gördüm",
                           "Fikret Beyciğim"]) == {"Fikret": M, "Nisan": F}
    assert t.looks_turkish(["Ne yapıyorsun, kızım? Bu çok güzel değil mi? "
                            "Ben de geliyorum. Evet, tamam, hayır şey"] * 5)
    assert not t.looks_turkish(["What are you doing? I don't know."] * 20)
    segs = [Segment(index=i, start=i, end=i + 1, text=x) for i, x in enumerate(
        ["Neslihan Hanım geldi.", "Neslihan, içeri gir.", "Kızım geldi."])]
    tagged, names = t.attach(segs)
    assert tagged == 1 and segs[1].refs["מגדר"] == "פונים אל: נקבה"
    assert names == {"Neslihan": F} and "Neslihan=נקבה" in t.notes_for(names)
    # פולנית/רוסית שכבר הכריעו את הנמען — לא נדרסות
    segs[0].refs["מגדר"] = "פונים אל: זכר"
    segs[0].text = "Anne!"
    t.attach(segs[:1])
    assert segs[0].refs["מגדר"] == "פונים אל: זכר"
    body = inspect.getsource(hebrew.build_hebrew)
    assert "turkish.attach(segments)" in body and "turkish.notes_for" in body
    assert "טורקית" in hebrew.REFS_NOTE


@check("קישור t.me: מוצא את החשבון שרואה, מעביר אם מותר ומוריד+מעלה אם מוגן")
def _tglink_flow():
    import asyncio
    from types import SimpleNamespace as NS
    from zovexsub import tglink, botapi, localbot, fastio, botjob

    assert tglink.parse("https://t.me/c/4202951229/97822") == (-1004202951229, 97822)
    assert tglink.parse("t.me/c/4202951229/5/97822") == (-1004202951229, 97822)
    assert tglink.parse("https://t.me/joinchat/x/1") is None
    assert tglink.allowed(8658294616) and not tglink.allowed(123)

    log = []

    class Client:
        def __init__(self, name, sees, locked):
            self.name, self.sees, self.locked = name, sees, locked
        async def get_entity(self, ref):
            if not self.sees:
                raise ValueError("not a member")
            return NS(title="קבוצה", noforwards=self.locked)
        async def get_dialogs(self, limit=None):
            return []
        async def get_messages(self, entity, ids):
            return NS(id=ids, noforwards=False, media=True, video=True, photo=None,
                      message="כיתוב", file=NS(name="v.mp4", ext=".mp4",
                                              size=10, mime_type="video/mp4"))
        async def forward_messages(self, where, message):
            log.append(("fwd", self.name))
            return NS(id=555)

    saved = (botapi._premium, botapi._lite, localbot.say, localbot.forward,
             localbot.edit, fastio.download, botjob.send_file, botapi.storage)
    async def say(chat, text, **k):
        return {"message_id": 1}
    async def edit(*a, **k):
        pass
    async def forward(to, frm, mid):
        log.append(("bot-fwd", mid))
    async def download(client, message, dst, on_progress=None):
        log.append(("dl", client.name)); dst.write_bytes(b"x")
    async def send_file(chat, raw):
        log.append(("send", raw.split("|")[1]))
    async def storage(client):
        return "STORE"
    try:
        localbot.say, localbot.edit, localbot.forward = say, edit, forward
        fastio.download, botjob.send_file, botapi.storage = download, send_file, storage
        # Premium לא חבר, הרגיל כן; הצ'אט פתוח — העברה, בלי הורדה
        botapi._premium, botapi._lite = Client("P", False, False), Client("L", True, False)
        asyncio.run(tglink.handle(8658294616, "https://t.me/c/42/7"))
        assert log == [("fwd", "L"), ("bot-fwd", 555)], log
        # צ'אט מוגבל להעברה — מוריד בחשבון שרואה, ומעלה עם הכיתוב
        log.clear()
        botapi._premium, botapi._lite = Client("P", True, True), Client("L", True, True)
        asyncio.run(tglink.handle(8658294616, "https://t.me/c/42/7"))
        assert log == [("dl", "P"), ("send", "כיתוב")], log
    finally:
        (botapi._premium, botapi._lite, localbot.say, localbot.forward,
         localbot.edit, fastio.download, botjob.send_file, botapi.storage) = saved


@check("קיצור שורות מהירות: רק מה שלא נקרא בזמן, שומר מספרים ועברית, וחוזר על כשל")
def _():
    import asyncio
    from zovexsub import hebrew, gemini, config
    from zovexsub.stt import Segment
    segs = [Segment(index=0, start=0.0, end=1.0, text="My daughter, my child"),
            Segment(index=1, start=1.0, end=4.0, text="ok"),
            Segment(index=2, start=10.0, end=11.0, text="x"),
            Segment(index=3, start=13.0, end=14.0, text="y")]
    lines = ["בתי, ילדתי, איך הייתי עוזבת אותך?", "טוב.",
             "יש לי 3 ילדים בבית שמחכים לי", "קצר"]
    marked = hebrew.too_fast(segs, lines)
    assert 0 in marked and 1 not in marked and 3 not in marked
    # שורה 2: עד השורה הבאה יש 3 שניות — 28 תווים נקראים בזמן הזה
    assert 2 not in marked
    real = gemini.ask_json

    async def fake(system, prompt, **kw):
        return {"lines": [{"i": 0, "he": "ילדתי, איך הייתי עוזבת אותך?"}]}
    gemini.ask_json = fake
    try:
        out = asyncio.run(hebrew.condense(segs, list(lines)))
        assert out[0] == "ילדתי, איך הייתי עוזבת אותך?" and out[1:] == lines[1:]

        async def lost(system, prompt, **kw):     # מספר שאבד — נדחה
            return {"lines": [{"i": 0, "he": "ילדתי, 5"}]}
        gemini.ask_json = lost
        assert asyncio.run(hebrew.condense(segs, list(lines)))[0] == lines[0]

        async def boom(system, prompt, **kw):
            raise gemini.GeminiError("x")
        gemini.ask_json = boom
        assert asyncio.run(hebrew.condense(segs, list(lines))) == lines
    finally:
        gemini.ask_json = real
    assert "condense(segments, lines, notes, on_step)" in inspect.getsource(
        hebrew.build_hebrew)


def _swarm_world(size: int, plans: dict):
    """חשבונות מדומים. plans: שם ← פונקציה(מספר בקשה) שמחזירה בייטים,
    זורקת, או ממתינה לפני התשובה."""
    import os as _os
    from types import SimpleNamespace
    from telethon.tl import types
    from zovexsub import swarm
    truth = _os.urandom(size)
    served = {name: 0 for name in plans}

    class Sender:
        def __init__(self, name):
            self.name = name

        async def _answer(self, req):
            await plans[self.name](served[self.name])
            served[self.name] += 1
            return SimpleNamespace(bytes=truth[req.offset:req.offset + req.limit])

        def send(self, req):
            return asyncio.ensure_future(self._answer(req))

        async def disconnect(self):
            pass

    async def opener(client, dc, count, *, media_ok=False, on_open=None):
        out = [Sender(client.name) for _ in range(count)]
        for sender in out:
            on_open(sender)
        return out

    def source(name, doc_id=7, note=None):
        doc = types.Document(id=doc_id, access_hash=hash(name) % 1000,
                             file_reference=name.encode(), date=None,
                             mime_type="video/mp4", size=size, dc_id=2,
                             attributes=[])
        client = SimpleNamespace(name=name, session=SimpleNamespace(dc_id=2))
        return swarm.Source(client, types.MessageMediaDocument(document=doc),
                            name, note)
    return truth, served, opener, source


@check("הורדה מכמה חשבונות: מוגבל, מת ותקוע לא מעכבים את השאר, והקובץ זהה בית לבית")
def _():
    # [ACCOUNTS]
    from zovexsub import fastio, swarm

    class Rested:
        rests, moves = [], []

        def resting(self, seconds, premium):
            self.rests.append((seconds, premium))

        def moved(self, got, spent):
            self.moves.append(got)

    async def good(n):
        await asyncio.sleep(0.01)

    async def limited(n):
        await asyncio.sleep(0.01)
        if n >= 2:
            raise RuntimeError("RPCError 420: FLOOD_PREMIUM_WAIT_50 (caused by GetFile)")

    async def dead(n):
        raise ConnectionError("נפל")

    async def stuck(n):
        await asyncio.sleep(600)

    size = 40 * 1024 * 1024 + 12345
    truth, served, opener, source = _swarm_world(size, {
        "a": good, "b": good, "slow": limited, "dead": dead, "stuck": stuck})
    was = (fastio._open_senders, config.TG_SWARM_STEAL)
    fastio._open_senders, config.TG_SWARM_STEAL = opener, 0.3
    dst = Path(tempfile.mkdtemp()) / "x.mp4"
    note = Rested()
    try:
        began = time.monotonic()
        shares = asyncio.run(swarm.download(
            [source("a"), source("b"), source("slow", note=note),
             source("dead"), source("stuck")], dst, size))
        assert dst.read_bytes() == truth, "הקובץ אינו זהה למקור"
        assert time.monotonic() - began < 15, "חשבון תקוע עיכב את ההורדה"
        assert shares["a"] and shares["b"] and not shares["dead"]
        assert not shares["stuck"] and sum(shares.values()) == size, shares
        assert note.rests == [(51.0, True)], note.rests
        assert not fastio._ledger_path(dst).exists()
    finally:
        fastio._open_senders, config.TG_SWARM_STEAL = was


@check("הורדה מכמה חשבונות שנכשלה משאירה את החלקים, והבאה ממשיכה מהם")
def _():
    # [ACCOUNTS]
    from zovexsub import fastio, swarm
    size = 40 * 1024 * 1024
    phase = {"broken": True}

    async def flaky(n):
        await asyncio.sleep(0.001)
        if phase["broken"] and n >= 10:
            raise RuntimeError("FLOOD_WAIT_9999")
    truth, served, opener, source = _swarm_world(size, {"a": flaky, "b": flaky})
    was = fastio._open_senders
    fastio._open_senders = opener
    dst = Path(tempfile.mkdtemp()) / "x.mp4"
    try:
        try:
            asyncio.run(swarm.download([source("a"), source("b")], dst, size))
            assert False, "הסתיים בלי שגיאה"
        except RuntimeError as exc:
            assert "האטה את כל החשבונות" in str(exc), exc
        first = sum(served.values())
        assert first and fastio._ledger_path(dst).exists()
        phase["broken"] = False
        asyncio.run(swarm.download([source("a"), source("b")], dst, size))
        assert dst.read_bytes() == truth
        assert sum(served.values()) == -(-size // fastio._parts(size)), served
        # קובץ אחר לעולם לא מתערבב
        mixed = [source("a"), source("b", doc_id=8)]
        assert [s.name for s in swarm.matching(mixed)] == ["a"]
    finally:
        fastio._open_senders = was


@check("חיבור חשבון מהבוט: מנהל בלבד, קוד בכפתורים, סיסמה נמחקת, והסשן לא נחשף")
def _():
    # [ACCOUNTS]
    from types import SimpleNamespace
    from telethon import errors
    from zovexsub import accounts, allowlist, botapi, botmenu, localbot
    secret, boss, log_ = "SESSION-SECRET", 500, []
    shown: list[str] = []
    calls: list[tuple] = []

    class Session:
        def save(self):
            return secret

    class Client:
        live = 0

        def __init__(self):
            self.session, self.signed = Session(), False
            self.up = False

        async def connect(self):
            self.up = True

        async def disconnect(self):
            self.up = False

        def is_connected(self):
            return self.up

        async def get_me(self):
            return SimpleNamespace(id=900, first_name="<דני>", username=None,
                                   premium=False)

        async def send_code_request(self, phone):
            log_.append(("phone", phone))
            return SimpleNamespace(phone_code_hash="h", type=type(
                "SentCodeTypeApp", (), {"length": 5})())

        async def sign_in(self, phone=None, code=None, *, password=None,
                          phone_code_hash=None):
            if password is None:
                log_.append(("code", code))
                if code != "80351":
                    raise errors.PhoneCodeInvalidError(None)
                raise errors.SessionPasswordNeededError(None)
            log_.append(("password", password))

        async def log_out(self):
            log_.append(("logout",))
            return True

    async def fake_edit(chat, mid, text, *, buttons="", quiet=False):
        shown.append(text + buttons)
        return {}

    async def fake_say(chat, text, *, buttons="", reply_to=0):
        shown.append(text + buttons)
        return {"message_id": 50}

    async def fake_call(method, read=0, **fields):
        calls.append((method, fields))
        return {}

    async def fake_storage(client):
        return "peer" if client is not None else None

    async def settle():
        for _ in range(200):
            await asyncio.sleep(0)
            if len(accounts._tasks) <= (1 if accounts._login else 0):
                return

    def msg(text, mid, who=boss):
        return {"text": text, "message_id": mid, "from": {"id": who},
                "chat": {"id": who}}

    was = (accounts.PATH, accounts._client, localbot.edit, localbot.say,
           localbot.call, botapi.storage, config.BOT_OWNER, config.STORAGE_CHAT)
    accounts.PATH = Path(tempfile.mkdtemp()) / "accounts.json"
    accounts._client = lambda session="", updates=False: Client()
    localbot.edit, localbot.say, localbot.call = fake_edit, fake_say, fake_call
    botapi.storage = fake_storage
    config.BOT_OWNER, config.STORAGE_CHAT = boss, "-100123"
    accounts._extra.clear()

    async def scene():
        # זר: לא תפריט, לא לחיצה, לא הודעה
        assert not await botmenu._owner_command(msg("/accounts", 1, who=7))
        await accounts.press(7, 7, 50, "acc:add")
        await accounts.press(boss, -100, 50, "acc:add")      # בקבוצה — לא
        await settle()
        assert accounts._login is None and not shown
        assert not await accounts.take_text(msg("+972529876543", 2))

        assert await botmenu._owner_command(msg("/accounts", 3))
        await accounts.press(boss, boss, 50, "acc:add")
        await settle()
        assert accounts._login is not None
        # קישור באמצע אינו נבלע, ומישהו אחר אינו נקלט
        assert not await accounts.take_text(msg("https://x.com/a", 4))
        assert not await accounts.take_text(msg("+972529876543", 5, who=7))
        assert await accounts.take_text(msg("052-987 6543", 6))
        await settle()
        assert ("phone", "+972529876543") in log_
        for digit in "99999":
            await accounts.press(boss, boss, 50, f"acc:d:{digit}")
        await settle()
        assert "הקוד לא נכון" in shown[-1]
        for digit in "809x351":
            await accounts.press(boss, boss, 50, f"acc:d:{digit}")
        await settle()
        assert ("code", "80351") in log_, log_
        assert accounts._login.stage == "password"
        assert await accounts.take_text(msg("hunter2", 8))
        await settle()
        assert ("password", "hunter2") in log_
        assert accounts._login is None and accounts.ready()
        gone = [f["message_id"] for m, f in calls if m == "deleteMessage"]
        assert gone == [6, 8], gone                  # הטלפון והסיסמה נמחקו
        assert accounts.PATH.stat().st_mode & 0o777 == 0o600
        everything = "".join(shown)
        for hidden in (secret, "hunter2", "+972529876543", "80351"):
            assert hidden not in everything, "סוד הוצג בצ'אט"
        assert secret not in repr(accounts._extra[900])
        assert "&lt;דני&gt;" in shown[-1]
        # שורד הפעלה מחדש
        accounts._extra.clear()
        await accounts.start()
        assert accounts._extra[900].session == secret and accounts.ready()
        await accounts.press(boss, boss, 50, "acc:flip:900")
        await settle()
        assert not accounts.ready()
        await accounts.press(boss, boss, 50, "acc:drop:900")
        await settle()
        assert not accounts._extra and ("logout",) in log_
        assert secret not in accounts.PATH.read_text()
        # ביטול באמצע סוגר, וקובץ פגום אינו נדרס
        await accounts.press(boss, boss, 50, "acc:add")
        await settle()
        await accounts.press(boss, boss, 50, "acc:cancel")
        await settle()
        assert accounts._login is None
        accounts.PATH.write_text("{broken")
        accounts.load()
        assert accounts.PATH.with_suffix(".bad").read_text() == "{broken"
        for task in list(accounts._tasks):
            task.cancel()
    try:
        asyncio.run(scene())
        assert "accounts" in dict(botmenu.OWNER_COMMANDS)
        assert "/accounts" in botmenu.ADMIN_MENU
        ignored = (Path(__file__).resolve().parents[1] / ".gitignore").read_text()
        assert "accounts.json" in ignored, "הסשנים עלולים להיכנס לגיט"
    finally:
        (accounts.PATH, accounts._client, localbot.edit, localbot.say,
         localbot.call, botapi.storage, config.BOT_OWNER,
         config.STORAGE_CHAT) = was
        accounts._extra.clear()
        accounts._login = None


@check("פתיחת חיבורים הדרגתית: כל חיבור עובד מיד, וכשל באמצע לא סוגר את הקודמים")
def _():
    # [ACCOUNTS]
    from types import SimpleNamespace
    from zovexsub import fastio
    made, closed, seen = [], [], []

    class FakeSender:
        def __init__(self, key, loggers=None):
            self.auth_key = key

        async def connect(self, conn):
            if len(made) == 3:
                raise ConnectionError("נדחה")
            made.append(self)

        async def disconnect(self):
            closed.append(self)

    class Client:
        _log = _proxy = None
        session = SimpleNamespace(dc_id=2, auth_key=b"k")

        async def _get_dc(self, dc):
            return SimpleNamespace(id=2, ip_address="x", port=443)

        def _connection(self, *a, **k):
            return None
    was = fastio.MTProtoSender
    fastio.MTProtoSender = FakeSender
    try:
        got = asyncio.run(fastio._open_senders(Client(), 2, 6, on_open=seen.append))
        assert got == seen == made and len(got) == 3 and not closed
        made.clear()
        try:                       # בלי on_open ההתנהגות הקודמת נשמרת
            asyncio.run(fastio._open_senders(Client(), 2, 6))
            assert False
        except ConnectionError:
            assert len(closed) == 3
    finally:
        fastio.MTProtoSender = was


@check("סרט צרוב נמחק רק אחרי שנמסר: כשל, הפעלה מחדש, שליחה חוזרת ועצירה")
def _():
    # [UNSENT]
    from types import SimpleNamespace
    from zovexsub import allowlist, botjob, localbot, unsent
    root = Path(tempfile.mkdtemp())
    said, relays, state = [], [], {"mode": "fail"}

    async def say(chat, text, *, buttons="", reply_to=0):
        said.append((chat, text, buttons))
        return {"message_id": 1}

    async def edit(chat, mid, text, *, buttons="", quiet=False):
        said.append((chat, text, buttons))
        return {}

    async def burn(source, srt_, dst, **k):
        dst.write_bytes(b"film" * 1000)

    async def probe(path):
        return {"format": {"duration": "10"}, "streams": []}

    async def poster(path, work):
        return None

    async def length(path):
        return 10.0

    async def relay(chat, dst, *a, caption="", full_cover=None, **k):
        relays.append((dst.read_bytes()[:4], caption, full_cover))
        if state["mode"] == "hang":
            await asyncio.sleep(60)
        return state["mode"] == "ok"

    async def video(*a, **k):
        raise RuntimeError("גם הבוט לא זמין")

    async def screen_(chat, work, text, buttons=""):
        return SimpleNamespace(buttons="", show=lambda *a, **k: asyncio.sleep(0))

    async def sharpen(*a):
        pass

    def left():
        return [p for p in Path(config.UNSENT_DIR).glob("*/*.mp4")]

    choice = SimpleNamespace(size="קטן", font="", look="", speed="", limit="")
    was = (config.UNSENT_DIR, config.WORK_DIR, config.BOT_OWNER, localbot.say,
           localbot.edit, localbot.send_video, media.burn, media.probe,
           media.poster, media.real_length, media.thumb_from_image,
           botjob._relay_video, botjob._job_screen, botjob._sharpen_cover)
    config.UNSENT_DIR, config.WORK_DIR = str(root / "unsent"), root / "work"
    config.BOT_OWNER = 500
    localbot.say, localbot.edit, localbot.send_video = say, edit, video
    media.burn, media.probe, media.poster = burn, probe, poster
    media.real_length = length

    async def thumb(path, work):
        return path
    media.thumb_from_image = thumb
    (botjob._relay_video, botjob._job_screen, botjob._sharpen_cover) = (
        relay, screen_, sharpen)

    def work(name):
        folder = config.WORK_DIR / name
        folder.mkdir(parents=True)
        (folder / "source.mkv").write_bytes(b"x")
        return folder

    async def scene():
        # ההעלאה נכשלה: תיקיית העבודה נמחקת, הסרט והפוסטר נשארים
        one = work("a" * 10)
        pic = one / "pic" / "full.jpg"
        pic.parent.mkdir()
        pic.write_bytes(b"jpg")
        botjob._names[str(one)] = "סרט | בדיקה"
        await botjob._burn_now(77, one / "source.mkv", one / "s.srt", one,
                               choice, pic, pic)
        assert not one.exists() and len(left()) == 1
        key = left()[0].parent.name
        assert (left()[0].parent / "cover.jpg").is_file()
        assert "לא נמחק" in said[-1][1] and f"uns:send:{key}" in said[-1][2]
        # זר לא שולח ולא מוחק; בעל הסרט כן. כשל חוזר משאיר אותו
        await unsent.press(9, 9, 1, f"uns:drop:{key}", botjob.send_file)
        assert len(left()) == 1
        await unsent.press(77, 77, 1, f"uns:send:{key}", botjob.send_file)
        assert len(left()) == 1 and "עדיין שמור" in said[-1][1]
        state["mode"] = "ok"
        await unsent.press(77, 77, 1, f"uns:send:{key}", botjob.send_file)
        assert not left() and "נשלח" in said[-1][1]
        assert relays[-1][0] == b"film" and "סרט | בדיקה" in relays[-1][1]
        assert relays[-1][2] and relays[-1][2].name == "cover.jpg"
        # הצלחה רגילה לא משאירה כלום
        two = work("b" * 10)
        await botjob._burn_now(77, two / "source.mkv", two / "s.srt", two, choice)
        assert not left() and not two.exists()
        # הבוט ירד באמצע ההעלאה: הסרט נשאר, ובעלייה נשלחת הודעה אחת
        state["mode"] = "hang"
        three = work("c" * 10)
        task = asyncio.create_task(botjob._burn_now(
            77, three / "source.mkv", three / "s.srt", three, choice))
        while len(relays) < 5:
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert len(left()) == 1
        unsent._busy.clear()                      # תהליך חדש
        said.clear()
        await unsent.announce()
        await unsent.announce()
        assert len(said) == 1 and said[0][0] == 77, said
        key = left()[0].parent.name
        await unsent.press(500, 500, 1, f"uns:ask:{key}", botjob.send_file)
        assert len(left()) == 1
        await unsent.press(500, 500, 1, f"uns:drop:{key}", botjob.send_file)
        assert not left()
        # אבל "עצור" של המשתמש כן מוחק
        four = work("d" * 10)
        task = asyncio.create_task(botjob._burn_now(
            77, four / "source.mkv", four / "s.srt", four, choice))
        while len(relays) < 6:
            await asyncio.sleep(0.01)
        await botjob.stop(77)
        await asyncio.gather(task, return_exceptions=True)
        assert not left()
        for bad in ("../work", "", "zz"):
            assert unsent._folder(bad) is None
    try:
        asyncio.run(asyncio.wait_for(scene(), 30))
    finally:
        (config.UNSENT_DIR, config.WORK_DIR, config.BOT_OWNER, localbot.say,
         localbot.edit, localbot.send_video, media.burn, media.probe,
         media.poster, media.real_length, media.thumb_from_image,
         botjob._relay_video, botjob._job_screen, botjob._sharpen_cover) = was


@check("חשבון שמעלה ואינו בערוץ האחסון: מצורף לבד, בלי הרשאה לא מעלה לשווא, והמנהל מוזהר מראש")
def _():
    # [ADMIT]
    from types import SimpleNamespace
    from telethon import errors
    from zovexsub import accounts, botapi, botjob, localbot
    inside, posts, said, sent = set(), set(), [], []

    class Client:
        def __init__(self, name, uid):
            self.name, self.uid = name, uid

        async def get_me(self):
            return SimpleNamespace(id=self.uid, first_name=self.name,
                                   username=None, premium=True)

        async def get_entity(self, where):
            return SimpleNamespace(broadcast=True)

        async def get_permissions(self, where, who):
            return SimpleNamespace(is_creator=False,
                                   post_messages=self.name in posts)

        async def __call__(self, request):
            assert request.hash == "AbC-1"
            inside.add(self.name)

        def is_connected(self):
            return True

    async def storage(client):
        return "peer" if client.name in inside else None

    async def call(method, read=0, **fields):
        assert method == "createChatInviteLink" and fields["member_limit"] == 1
        if state["bot"]:
            return {"invite_link": "https://t.me/+AbC-1"}
        raise RuntimeError("not enough rights")

    async def say(chat, text, **k):
        said.append((chat, text))
        return {}

    async def upload(user, dst, on_progress=None):
        sent.append(user.name)
        raise RuntimeError("די")
    state = {"bot": False}
    main, spare = Client("main", 1), Client("spare", 2)
    film = Path(tempfile.mkdtemp()) / "x.mp4"
    film.write_bytes(b"x")
    was = (botapi.storage, botapi._premium, botapi._lite, localbot.call,
           localbot.say, config.STORAGE_CHAT, config.BOT_OWNER,
           botjob.fastio.upload, accounts._warned_at)
    botapi.storage, botapi._premium, botapi._lite = storage, main, None
    localbot.call, localbot.say = call, say
    config.STORAGE_CHAT, config.BOT_OWNER = "-100123", 500
    botjob.fastio.upload = upload
    accounts._warned_at = float("-inf")
    accounts._fixed.clear()
    accounts._extra.clear()
    screen = SimpleNamespace(show=lambda *a, **k: asyncio.sleep(0))

    def relay():
        return asyncio.run(botjob._relay_video(1, film, {}, {}, None, screen))
    try:
        # הבוט לא יכול להזמין: אזהרה אחת למנהל, עם שם ומזהה
        asyncio.run(accounts.check_delivery())
        asyncio.run(accounts.check_delivery())
        assert len(said) == 1 and said[0][0] == 500, said
        assert "main" in said[0][1] and "לא נמצא בערוץ" in said[0][1]
        assert not relay() and not sent
        # יכול להזמין: נכנס לבד, אבל חבר רגיל אינו מפרסם ולכן לא מעלים
        state["bot"] = True
        assert "בלי הרשאה" in asyncio.run(accounts.check_delivery())
        assert "main" in inside and not relay() and not sent
        assert "לא מעלה" in accounts._line(accounts._fixed[id(main)])
        # חשבון Premium נוסף שכן יכול — מעלה במקומו
        accounts._extra[2] = accounts.Account(
            id=2, name="spare", premium=True, client=spare, joined=True)
        inside.add("spare")
        posts.add("spare")
        assert asyncio.run(accounts.check_delivery()) == ""
        relay()
        assert sent == ["spare"], sent
        posts.add("main")
        assert asyncio.run(accounts.check_delivery()) == ""
        sent.clear()
        relay()
        assert sent == ["main", "spare"]
        # [REAL_PREMIUM] הראשי בלי מנוי: Premium האמיתי קודם, וקובץ
        # שטלגרם תדחה ממנו לא נשלח דרכו בכלל
        fixed = accounts._fixed[id(main)]
        fixed.premium = False
        order = lambda size: [n for _, n in asyncio.run(
            accounts.upload_order(main, "Premium", size))]
        assert order(10) == ["spare", "Premium"]
        assert order(config.LITE_UPLOAD_MAX + 1) == ["spare"]
        assert asyncio.run(accounts.check_delivery()) == ""
        assert accounts._uploads == "spare"
        posts.discard("main")
        asyncio.run(accounts.check_delivery())
        assert "✅" in accounts._line(fixed)      # מוריד בלבד — זו לא תקלה
        # החשבון הנוסף נבדק בעצמו, ולא מוצג כמי שמחוץ לערוץ בלי ששאלנו
        second = Client("second", 3)
        botapi._lite = second
        inside.add("second")
        asyncio.run(accounts._fixed_accounts())
        extra = accounts._fixed[id(second)]
        assert "עוד לא נבדק" in accounts._line(extra)
        asyncio.run(accounts.check_fixed())
        assert "✅" in accounts._line(extra) or "מוריד" in accounts._line(extra)
        assert "לא בערוץ" not in accounts._line(extra) and extra.joined
        posts.clear()
        assert "בלי Premium" in asyncio.run(accounts.check_delivery())
    finally:
        (botapi.storage, botapi._premium, botapi._lite, localbot.call,
         localbot.say, config.STORAGE_CHAT, config.BOT_OWNER,
         botjob.fastio.upload, accounts._warned_at) = was
        accounts._fixed.clear()
        accounts._extra.clear()


@check("שם הקובץ: רק המנהל נשאל, מקורי/קבוע/אישי בלי רווחים, והסיומת לא משתנה")
def _():
    # [NAMING]
    from types import SimpleNamespace
    from zovexsub import botjob, botmenu, fetch, localbot, naming
    root = Path(tempfile.mkdtemp())
    said, sent = [], []
    boss = 500

    async def say(chat, text, *, buttons="", reply_to=0):
        said.append((chat, text, buttons))
        return {"message_id": len(said)}

    async def edit(chat, mid, text, *, buttons="", quiet=False):
        said.append((chat, text, buttons))
        return {}

    async def tap(*a, **k):
        pass

    async def burn(source, srt_, dst, **k):
        dst.write_bytes(b"film" * 1000)

    async def probe(path):
        return {"format": {"duration": "10"}, "streams": []}

    async def poster(path, work):
        return None

    async def relay(chat, dst, *a, caption="", full_cover=None, **k):
        assert dst.is_file()
        sent.append((dst.name, caption))
        return True

    async def screen_(chat, work, text, buttons=""):
        return show
    show = SimpleNamespace(buttons="", show=lambda *a, **k: asyncio.sleep(0))
    choice = SimpleNamespace(size="קטן", font="", look="", speed="", limit="")
    was = (config.UNSENT_DIR, config.WORK_DIR, config.BOT_OWNER,
           config.NAME_ASK_WAIT, localbot.say, localbot.edit, localbot.tap,
           media.burn, media.probe, media.poster, botjob._relay_video,
           botjob._job_screen, naming._open)
    config.UNSENT_DIR, config.WORK_DIR = str(root / "unsent"), root / "work"
    config.BOT_OWNER = boss
    localbot.say, localbot.edit, localbot.tap = say, edit, tap
    media.burn, media.probe, media.poster = burn, probe, poster
    botjob._relay_video, botjob._job_screen = relay, screen_
    naming._open = {}

    def work(name):
        folder = config.WORK_DIR / (name * 10)
        folder.mkdir(parents=True)
        (folder / "source.mkv").write_bytes(b"x")
        return folder

    async def press(action, folder, who=boss):
        await botmenu._press({"id": "1", "data": f"nam:{action}:{folder.name}",
                              "from": {"id": who},
                              "message": {"message_id": 1, "chat": {"id": who}}})

    async def write(text, who=boss):
        return await naming.take_text(
            {"text": text, "from": {"id": who}, "chat": {"id": who}})

    async def finish(folder, chat=boss):
        await botjob._burn_now(chat, folder / "source.mkv", folder / "s.srt",
                               folder, choice)
        assert not list(Path(config.UNSENT_DIR).glob("*")), "נשאר סרט"
        return sent[-1]

    async def scene():
        # משתמש אחר לא נשאל, והקובץ שלו כמו תמיד
        one = work("a")
        await naming.offer(77, one, "Film.mkv", "source.he.mp4")
        assert not said and not naming._open
        assert (await finish(one, 77))[0] == "source.he.mp4"
        # שם מקורי, עם רווחים ונקודות, בסיומת של הקובץ שנמסר
        two = work("b")
        await naming.offer(boss, two, "My.Film S01E02.mkv", "source.he.mp4")
        assert "My.Film S01E02" in said[-1][1] and "אי אפשר רווחים" in said[-1][1]
        assert "source.he.mp4" in said[-1][2] and "nam:custom:" in said[-1][2]
        await press("original", two)
        name, caption = await finish(two)
        assert name == "My.Film S01E02.mp4" and "My.Film S01E02" in caption
        # השם הקבוע
        three = work("c")
        await naming.offer(boss, three, "Film.mkv", "source.he.mp4")
        await press("default", three)
        assert (await finish(three))[0] == "source.he.mp4"
        # שם אישי: רווח נדחה עם הסבר, פקודה וקישור אינם שם, ואפשר לשנות
        four, other = work("d"), work("e")
        await naming.offer(boss, four, "video.mp4", "source.he.mp4")
        assert "nam:original" not in said[-1][2], "הוצע שם מומצא"
        await naming.offer(boss, other, "Other.mkv", "source.he.mp4")
        assert not await write("סתם")
        await press("custom", other)
        await press("custom", four)
        assert "אי אפשר רווחים" in said[-1][1]
        assert not await write("/status") and not await write("https://a.b/c")
        assert not await write("שם", who=9)
        assert await write("הסרט שלי") and "הסרט_שלי" in said[-1][1]
        assert not naming._open[str(four)].done.is_set()
        assert await write("../הסרט_שלי|2.mp4")
        await press("back", four)
        assert not naming._open[str(four)].done.is_set()
        await press("custom", four)
        assert await write("הסרט_שלי.mkv")
        assert (await finish(four))[0] == "הסרט_שלי.mp4"
        assert not naming._open[str(other)].done.is_set(), "השם הגיע לסרט הלא נכון"
        # הורדה בלי צריבה מחכה לתשובה, והסיומת נשארת mkv
        naming.note_origin(other, "From Link.mkv")
        await naming.offer(boss, other, "link.mp4", "source.mkv")
        job = asyncio.create_task(botjob._deliver_raw(
            boss, other / "source.mkv", other, show))
        await asyncio.sleep(0.05)
        before = len(sent)
        assert not job.done()
        await press("original", other)
        await job
        assert len(sent) == before + 1 and sent[-1][0] == "From Link.mkv"
        # בלי תשובה עולים בשם המקורי, ולחיצה מאוחרת לא עושה כלום
        config.NAME_ASK_WAIT = 0
        six = work("f")
        await naming.offer(boss, six, "Late.mkv", "source.he.mp4")
        assert (await finish(six))[0] == "Late.mp4"
        await press("default", six)
        assert "כבר נשלח" in said[-1][1]
        # עצירה סוגרת את השאלה
        seven = work("g")
        await naming.offer(boss, seven, "X.mkv", "source.he.mp4")
        botjob._forget_job(seven)
        assert not naming._open
    try:
        asyncio.run(asyncio.wait_for(scene(), 30))
        assert naming.clean("a/../b.mp4") == "a .. b"
        assert naming.clean("..") == "" and naming.clean("א" * 300) == "א" * 90
        assert "naming.offer" in inspect.getsource(botjob.run)
        assert "--print-to-file" in inspect.getsource(fetch._ytdlp_once)
        # הבוט מוסר נתיב מקודד, כי השרת מפענח אותו
        saved = (config.BOT_API_DATA, config.BOT_API_INSIDE)
        config.BOT_API_DATA, config.BOT_API_INSIDE = str(root / "api"), "/var/x"
        try:
            odd = root / "א 50%.mp4"
            odd.write_bytes(b"x")
            from urllib.parse import unquote
            uri = localbot._to_container(odd)
            assert " " not in uri and unquote(uri).endswith("/א 50%.mp4"), uri
            localbot.clear_outbox(odd)
        finally:
            config.BOT_API_DATA, config.BOT_API_INSIDE = saved
    finally:
        (config.UNSENT_DIR, config.WORK_DIR, config.BOT_OWNER,
         config.NAME_ASK_WAIT, localbot.say, localbot.edit, localbot.tap,
         media.burn, media.probe, media.poster, botjob._relay_video,
         botjob._job_screen, naming._open) = was
        shutil.rmtree(root, ignore_errors=True)


@check("השאר 4K: רק המנהל נשאל ורק על סרט גדול, הבחירה לסרט אחד, והזיכרון מוגן")
def _():
    # [KEEP_4K]
    from types import SimpleNamespace
    from zovexsub import botjob, botmenu, fullsize, localbot, naming
    root = Path(tempfile.mkdtemp())
    said, burns = [], []
    boss, size = 500, {"w": 3840, "h": 1600}

    async def say(chat, text, *, buttons="", reply_to=0):
        said.append((chat, text, buttons))
        return {"message_id": len(said)}

    async def edit(chat, mid, text, *, buttons="", quiet=False):
        said.append((chat, text, buttons))
        return {}

    async def tap(*a, **k):
        pass

    async def burn(source, srt_, dst, *, profile="", **k):
        burns.append((media.max_height(), profile, media._full_size_burns))
        dst.write_bytes(b"film")

    async def probe(path):
        return {"format": {"duration": "10"}, "streams": [
            {"codec_type": "video", "width": size["w"], "height": size["h"]}]}

    async def poster(path, work):
        return None

    async def relay(*a, **k):
        return True

    async def screen_(chat, work, text, buttons=""):
        return SimpleNamespace(buttons="", show=lambda *a, **k: asyncio.sleep(0))
    choice = SimpleNamespace(size="קטן", font="", look="", speed="", limit="",
                             chat_id=boss)
    was = (config.UNSENT_DIR, config.WORK_DIR, config.BOT_OWNER,
           config.KEEP_ASK_WAIT, config.UPLOAD_CEILING_MB, localbot.say,
           localbot.edit, localbot.tap, media.burn, media.probe, media.poster,
           botjob._relay_video, botjob._job_screen, fullsize._open,
           botmenu._permitted)
    config.UNSENT_DIR, config.WORK_DIR = str(root / "unsent"), root / "work"
    config.BOT_OWNER, config.KEEP_ASK_WAIT = boss, 900
    localbot.say, localbot.edit, localbot.tap = say, edit, tap
    media.burn, media.probe, media.poster = burn, probe, poster
    botjob._relay_video, botjob._job_screen = relay, screen_
    fullsize._open = {}

    async def allowed(*a):
        return True
    botmenu._permitted = allowed

    def work(name):
        folder = config.WORK_DIR / (name * 10)
        folder.mkdir(parents=True)
        (folder / "source.mkv").write_bytes(b"x" * 100)
        return folder

    async def press(pick, folder, who=boss):
        await botmenu._press({"id": "1", "data": f"k4:{pick}:{folder.name}",
                              "from": {"id": who},
                              "message": {"message_id": 1, "chat": {"id": who}}})

    async def go(folder, chat=boss):
        await botjob._burn(chat, folder / "source.mkv", folder / "s.srt",
                           folder, choice)
        return burns[-1]

    async def scene():
        botjob._gate = None
        # אחר לא נשאל ומוקטן כרגיל; גם המנהל לא נשאל על 1080p
        one = work("a")
        assert await fullsize.offer(77, one, one / "source.mkv") == ""
        size.update(w=1920, h=1080)
        note = await fullsize.offer(boss, one, one / "source.mkv")
        assert not said and not fullsize._open
        # המנהל רואה בשאלת השם למה לא נשאל על 4K
        assert "1920×1080" in note and "ולא 4K" in note
        await naming.offer(boss, one, "Film.mkv", "source.he.mp4", note)
        assert note in said.pop()[1]
        naming._open.clear()
        size.update(w=0, h=0)
        assert "לא הצלחתי" in await fullsize.offer(boss, one, one / "source.mkv")
        assert not said and not fullsize._open
        assert await go(one, 77) == (config.BURN_MAX_HEIGHT, "", 0)
        size.update(w=3840, h=1600)
        # הצריבה מחכה לבחירה; לחיצה של אחר, גם של מנהל משתמשים, לא נחשבת
        two = work("b")
        await fullsize.offer(boss, two, two / "source.mkv")
        assert "4K (3840×1600)" in said[-1][1] and "k4:keep:" in said[-1][2]
        job = asyncio.create_task(go(two))
        await asyncio.sleep(0.05)
        await press("keep", two, who=77)
        await asyncio.sleep(0.05)
        assert not job.done() and not fullsize._open[str(two)].pick
        assert not botjob._burn_gate().locked(), "ההמתנה תופסת את התור"
        await press("keep", two)
        assert await job == (0, "", 1)
        assert media.max_height() == config.BURN_MAX_HEIGHT
        assert media._full_size_burns == 0
        # הבחירה לא עוברת לסרט הבא
        three = work("c")
        await fullsize.offer(boss, three, three / "source.mkv")
        await press("keep", three)
        await press("back", three)
        await press("small", three)
        assert (await go(three))[0] == config.BURN_MAX_HEIGHT
        # מקור מעל תקרת טלגרם: מוצע רק עם הגבלת גודל
        config.UPLOAD_CEILING_MB = 0
        four = work("d")
        await fullsize.offer(boss, four, four / "source.mkv")
        assert "k4:capped:" in said[-1][2] and "k4:keep:" not in said[-1][2]
        await press("capped", four)
        assert (await go(four))[:2] == (0, "cap:4000:quality")
        # בלי תשובה מקטינים, ולחיצה מאוחרת לא עושה כלום
        config.KEEP_ASK_WAIT = 0
        five = work("e")
        await fullsize.offer(boss, five, five / "source.mkv")
        assert (await go(five))[0] == config.BURN_MAX_HEIGHT
        await press("keep", five)
        assert "אי אפשר לשנות" in said[-1][1] and not fullsize._open
    try:
        asyncio.run(asyncio.wait_for(scene(), 30))
        style = media.Style()
        assert "scale=" in media._video_filters(Path("a.srt"), None, style)
        with media.full_size():
            assert "scale=" not in media._video_filters(Path("a.srt"), None, style)
            heavy = media._memory_cap(10 ** 6)
        assert heavy <= media._memory_cap(10 ** 6) // 5, "אין הגנת זיכרון ל-4K"
    finally:
        (config.UNSENT_DIR, config.WORK_DIR, config.BOT_OWNER,
         config.KEEP_ASK_WAIT, config.UPLOAD_CEILING_MB, localbot.say,
         localbot.edit, localbot.tap, media.burn, media.probe, media.poster,
         botjob._relay_video, botjob._job_screen, fullsize._open,
         botmenu._permitted) = was
        botjob._gate = None
        shutil.rmtree(root, ignore_errors=True)


@check("מנהל ראשי אחד: שום תפקיד, מינוי או חשבון מחובר לא הופך אחר למנהל")
def _():
    from zovexsub import allowlist, bot, botmenu, localbot
    said = []

    async def say(chat, text, **k):
        said.append((chat, text))
        return {"message_id": 1}

    async def call(*a, **k):
        return {}
    was = (config.BOT_OWNER, allowlist.PATH, localbot.say, localbot.call)
    config.BOT_OWNER = 500
    allowlist.PATH = Path(tempfile.mkdtemp()) / "allow.json"
    localbot.say, localbot.call = say, call

    def msg(who, text):
        return {"from": {"id": who}, "chat": {"id": who}, "text": text}

    async def scene():
        for command in ("/manager 77", "/approve 88", "/role 99 מלא"):
            assert await botmenu._people_command(msg(500, command))
        assert allowlist.owner() == 500 and allowlist.managers() == {77}
        for who in (77, 88, 99, 1179463907):
            assert not botmenu._is_owner(msg(who, "x")) and not bot._is_boss(who)
            for command in ("/admin", "/accounts", "/keys", "/sendfile /x",
                            "/unsent"):
                assert not await botmenu._owner_command(msg(who, command))
            # גם מנהל משתמשים לא ממנה מנהלים, ולא את עצמו
            assert not await botmenu._people_command(msg(who, f"/manager {who}"))
            assert not await botmenu._people_command(msg(who, "/manager 5"))
        assert allowlist.managers() == {77} and allowlist.owner() == 500
        # ומנהל משתמשים לא יכול להסיר או להגביל את המנהל הראשי
        await botmenu._people_command(msg(77, "/remove 500"))
        await botmenu._people_command(msg(77, "/role 500 הורדה"))
        assert "רק המנהל הראשי" in said[-1][1]
        assert allowlist.permitted(500) and not allowlist.download_only(500)
        assert bot._is_boss(500)
        # בלי BOT_OWNER אין מנהל בכלל, ולא "כולם מנהלים"
        config.BOT_OWNER = 0
        assert not bot._is_boss(0) and not bot._is_boss(77)
        assert not botmenu._is_owner(msg(0, "x"))
    try:
        asyncio.run(scene())
    finally:
        config.BOT_OWNER, allowlist.PATH, localbot.say, localbot.call = was


@check("[ROUTES] רשימת איכויות: כל הדרכים בבת אחת, הדרך שעבדה נזכרת, ושלוש שאלות הן קריאה אחת")
def _():
    import http.server
    import json
    import os
    import threading
    from zovexsub import links
    master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=1280x720\n"
              "a.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=9,RESOLUTION=1920x1080\n"
              "b.m3u8\n")
    seen = []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen.append((self.path, self.headers.get("Referer") or ""))
            code, body = 200, ""
            if self.path.startswith("/locked"):
                # כמו הרשת של TvDiziler: מסרבת דווקא למי ששולח Referer
                code = 403 if self.headers.get("Referer") else 200
                body = master
            elif self.path.startswith("/dead"):
                code = 403
            elif self.path == "/ep-7-bolum-izle":
                body = ('<html><meta property="og:title" content="G&ouml;n&uuml;l '
                        'Dağı 7.Bölüm izle | TvDiziler.tv">'
                        '<div data-hhs="/vid/ply/x"></div></html>')
            elif self.path == "/tube-izle":
                body = '<html><i data-hhs="/player/git.php?id=1"></i></html>'
            elif self.path == "/dizi/show":
                body = "<html>רשימת פרקים</html>"
            elif self.path == "/vid/ply/x":
                body = f'jw.setup({{file:"{root}/locked/m.m3u8?tag=2"}})'
            elif self.path.startswith("/player/"):
                body = ('<iframe src="https://www.youtube.com/embed/'
                        'OvCBxUT6dz4?rel=0"></iframe>')
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}"
    was = (links._known.copy(), links._pages.copy(), links.is_page,
           fetch._command, config.FETCH_PROXY, config.FETCH_PROXY_HOSTS,
           config.FETCH_PROXY_GEO, config.FETCH_COOKIES, os.environ.get("no_proxy"))
    box = Path(tempfile.mkdtemp())
    count = box / "count"
    fake = box / "ytdlp"
    fake.write_text(f"#!/bin/sh\necho \"$@\" >> {count}\ncat <<'J'\n" + json.dumps(
        {"formats": [{"height": 1080, "vcodec": "avc1"},
                     {"height": 720, "vcodec": "avc1"}]}) + "\nJ\n")
    fake.chmod(0o755)
    os.environ["no_proxy"] = "127.0.0.1"
    try:
        fetch._command = lambda: [str(fake)]
        config.FETCH_PROXY = config.FETCH_PROXY_GEO = config.FETCH_COOKIES = ""
        config.FETCH_PROXY_HOSTS = []
        url = root + "/locked/a.m3u8"

        async def ask(link):
            return await asyncio.gather(fetch.heights(link),
                                        fetch.audio_options(link),
                                        fetch.subtitle_tracks(link))
        assert asyncio.run(ask(url)) == [[1080, 720], [], []]
        runs = count.read_text().splitlines()
        assert len(runs) == 1, runs                  # קריאה אחת ולא שלוש
        assert "--referer" not in runs[0], runs      # ובדרך שנפתחה
        assert "player_client" in runs[0]            # אותם דגלים כמו בהורדה
        assert links.known(url).mode == "bare"
        assert fetch.why_no_info(url) == ""
        # yt-dlp נכשל אבל הרשימה נקראה: האיכויות עדיין ידועות
        fake.write_text("#!/bin/sh\necho nope >&2\nexit 1\n")
        assert asyncio.run(fetch.heights(root + "/locked/b.m3u8")) == [1080, 720]
        # חסום בכל הדרכים: ריק, עם סיבה שמוצגת למשתמש
        links._known.clear()
        dead = root + "/dead/a.m3u8"
        assert asyncio.run(fetch.heights(dead)) == []
        assert "403" in fetch.why_no_info(dead)
        from zovexsub import botmenu
        assert "403" in botmenu._why_no_list(dead)
        assert "איכות אחת" in botmenu._why_no_list(root + "/other")

        # TvDiziler: דף ← נגן ← וידאו, עם השם
        assert links.is_page("https://tvdiziler.tv/a") and links.is_page(
            "https://www.tvdiziler.com/a")
        assert not links.is_page("https://tvdiziler.tv.evil.com/a")
        assert not links.is_page("https://nottvdiziler.tv/a")
        links.is_page = lambda u: u.startswith(root)
        page = root + "/ep-7-bolum-izle"
        assert asyncio.run(links.resolve(page)) == root + "/locked/m.m3u8?tag=2"
        assert links.title_of(page) == "Gönül Dağı 7. Bölüm", links.title_of(page)
        assert ("/vid/ply/x", page) in seen          # הנגן דורש את הדף כ-Referer
        assert asyncio.run(links.resolve(root + "/tube-izle")) == (
            "https://www.youtube.com/watch?v=OvCBxUT6dz4")
        try:
            asyncio.run(links.resolve(root + "/dizi/show"))
            raise AssertionError("דף סדרה עבר")
        except links.PageError as exc:
            assert "פרק" in str(exc)
    finally:
        links._known.clear()
        links._pages.clear()
        links._known.update(was[0])
        links._pages.update(was[1])
        (links.is_page, fetch._command, config.FETCH_PROXY,
         config.FETCH_PROXY_HOSTS, config.FETCH_PROXY_GEO,
         config.FETCH_COOKIES) = was[2:8]
        if was[8] is None:
            os.environ.pop("no_proxy", None)
        else:
            os.environ["no_proxy"] = was[8]
        server.shutdown()
        shutil.rmtree(box, ignore_errors=True)


@check("[NOW] דף פרק של NOW: הכתובת והווידאו מאותה יציאה, ודף רשימה אינו פרק")
def _():
    import json
    from zovexsub import links
    warp = "socks5://127.0.0.1:1"
    was = (links._get, links._known.copy(), links._pages.copy(),
           config.FETCH_PROXY, config.FETCH_PROXY_HOSTS, config.FETCH_PROXY_GEO)
    base = "https://www.nowtv.com.tr/Sahtekarlar/"
    page = ('<html><meta property="og:title" content="Sahtekarlar Dizisi 1 '
            'Bölüm | NOW"/><div data-video-id="128911"></div></html>')
    asked, state = [], {"home": False, "answer": None, "blocked": ()}

    async def get(url, route, referer="", timeout=0, form=""):
        exit_ = route.proxy
        if "/ajax/stream" in url:
            asked.append((exit_, form, referer))
            if exit_ in state["blocked"]:
                return 403, ""
            return 200, state["answer"] or json.dumps(
                {"code": 200, "video_url": f"https://cdn.x/a.m3u8?ip={exit_}"})
        if "cdn.x" in url:
            # חתום לפי מי שביקש, כמו באתר האמיתי
            good = url.endswith("ip=" + exit_)
            return (200, "#EXTM3U\n") if good else (403, "")
        return 200, ("<html>NOW</html>" if state["home"] else page)

    def refused(link):
        links._pages.clear()
        try:
            asyncio.run(links.resolve(link))
        except links.PageError as exc:
            return str(exc)
        raise AssertionError(f"עבר: {link}")
    try:
        links._get = get
        links._known.clear()
        links._pages.clear()
        config.FETCH_PROXY, config.FETCH_PROXY_GEO = warp, ""
        # האתר ברשימת הפרוקסי ושרת הווידאו לא: ברירת המחדל שלהם שונה
        config.FETCH_PROXY_HOSTS = ["nowtv.com.tr"]
        assert links.is_page(base + "bolum/1")
        assert not links.is_page("https://nowtv.com.tr.evil.com/a/bolum/1")
        assert not links.is_page("https://notnowtv.com.tr/a/bolum/1")
        video = asyncio.run(links.resolve(base + "bolum/1"))
        assert video.endswith("ip=" + warp), video
        assert links.known(video) == links.Route("bare", warp)
        assert links.page_of(video) == base + "bolum/1"
        assert asked == [(warp, "video_id=128911", base + "bolum/1")], asked
        assert links.title_of(base + "bolum/1") == "Sahtekarlar 1. Bölüm"
        # הדף שותק פעמיים ואז עונה: לא מוותרים אחרי פעם אחת
        links._pages.clear()
        links.PAGE_PAUSE, quiet = 0, [2]
        find = links.find

        async def shy(*args, **kw):
            if quiet[0]:
                quiet[0] -= 1
                return None, "", "אין חיבור לשרת"
            return await find(*args, **kw)
        links.find = shy
        try:
            assert asyncio.run(links.resolve(base + "bolum/1"))
            quiet[0] = 9
            assert "לא עונה" in refused(base + "bolum/1") and quiet[0] == 6
        finally:
            links.find, links.PAGE_PAUSE = find, 4.0
        # יציאה שהאתר חוסם: עוברים לבאה, ושוב שתי הבקשות יחד
        assert links._exits(base, links.DIRECT)[0] == links.DIRECT
        links._pages.clear()
        links._known.clear()
        state["blocked"] = (warp,)
        video = asyncio.run(links.resolve(base + "bolum/1"))
        assert links.known(video) == links.Route("bare", links.DIRECT), video
        # דף רשימה מחזיק נגן עם סרטון אחר, ופרק שאינו קיים מופנה לדף הבית
        asked.clear()
        assert "פרק" in refused(base + "bolumler") and not asked
        state["home"] = True
        assert "פרק" in refused(base + "bolum/999") and not asked
        state["home"] = False
        for answer in ('{"code":404}', "[]", "<html>", '{"video_url":null}'):
            state["answer"] = answer
            assert "NOW" in refused(base + "bolum/1"), answer
    finally:
        links._get = was[0]
        for store, old in ((links._known, was[1]), (links._pages, was[2])):
            store.clear()
            store.update(old)
        (config.FETCH_PROXY, config.FETCH_PROXY_HOSTS,
         config.FETCH_PROXY_GEO) = was[3:]


@check("[PACE] הקצב והזמן שנותר בהורדה מסכימים, ותקיעה נראית מיד")
def _():
    from zovexsub import botjob
    clock, real = [1000.0], botjob.time.monotonic
    mb = 1048576
    try:
        botjob.time.monotonic = lambda: clock[0]
        pace, done = botjob.Pace(), 0.0
        for _step in range(240):                    # 4 דקות ב-3MB/s
            clock[0] += 1
            done += 3 * mb
            speed, left = pace.add(done, 2516 * mb)
        assert abs(speed / mb - 3) < 0.05, speed
        assert abs(left - (2516 * mb - done) / speed) < 1, left
        for _step in range(35):                     # נתקע
            clock[0] += 1
            speed, left = pace.add(done, 2516 * mb)
        assert speed < 0.1 * mb and left == 0, (speed, left)
        # קובץ השמע מתחיל מאפס: לא קצב שלילי
        clock[0] += 1
        assert pace.add(1 * mb, 50 * mb) == (0.0, 0.0)
        clock[0] += 2
        assert pace.add(5 * mb, 50 * mb)[0] == 2 * mb
    finally:
        botjob.time.monotonic = real


@check("[SEGMENTS] שתי יציאות יחד, כתובת שמתה או נתקעה באמצע, והסרט זהה למקור")
def _():
    import collections
    import http.server
    import os
    import subprocess
    import threading
    from zovexsub import links, segments
    box = Path(tempfile.mkdtemp())
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=160x90:r=25:d=60", "-f", "lavfi", "-i",
                    "sine=d=60", "-c:v", "libx264", "-preset", "ultrafast",
                    "-g", "25", "-c:a", "aac", "-f", "hls", "-hls_time", "1",
                    "-hls_list_size", "0", str(box / "a.m3u8")], check=True)
    used, turns = collections.Counter(), collections.Counter()
    free, dead, notes = threading.Event(), {"always": False}, []

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            _, token, name = self.path.split("/")
            data = (box / name).read_bytes()
            if name.endswith(".ts"):
                used[token] += 1
                time.sleep(0.05)
                # a1 מסורבת אחרי 10 מקטעים, b1 משתתקת באמצע מקטע אחרי 5
                if dead["always"] or (token == "a1" and used[token] > 10):
                    self.send_response(403)
                    self.end_headers()
                    return
                if token == "b1" and used[token] > 5:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    try:
                        self.wfile.write(data[:500])
                        self.wfile.flush()
                    except OSError:
                        return
                    free.wait(20)
                    return
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}"
    names = ("FETCH_PROXY", "FETCH_PROXY_GEO", "FETCH_COOKIES", "COBALT_URL",
             "FETCH_PAGE_CONNECTIONS")
    was = {n: getattr(config, n) for n in names}
    knobs = ("RENEW_PAUSE", "GIVE_UP", "CRAWL_SECONDS", "TICK")
    turned = {n: getattr(segments, n) for n in knobs}
    keep = (links.resolve, links.sources, links.open_page,
            dict(links._origin),
            {k: os.environ.get(k) for k in ("no_proxy", "NO_PROXY")})
    page = "https://www.nowtv.com.tr/X/bolum/1"

    async def sources(url):
        return ["a", "b", "never"]

    async def open_page(url, way):
        assert url == page
        turns[way] += 1
        if way == "never":              # כמו NOW ישירות מהשרת: לא עונה לעולם
            raise links.PageError("אין חיבור לשרת")
        link = f"{root}/{way}{turns[way]}/a.m3u8"
        return link, links.Route("bare", links.DIRECT), (box / "a.m3u8").read_text()

    async def resolve(url):
        return links._keep(url, root + "/x/a.m3u8", "X 1. Bölüm")

    async def note(done, total, eta, text=""):
        notes.append((done, total))

    def frames(path, stream):
        out = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-map", stream, "-f",
             "framemd5", "-"], capture_output=True, text=True, check=True).stdout
        return [x.split(",")[-1].strip() for x in out.splitlines()
                if x[:1] != "#"]

    def run(name, fmt="best"):
        work = box / name
        work.mkdir()
        return asyncio.run(fetch.download(page, work, note, fmt))
    try:
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1"
        for n in names[:4]:
            setattr(config, n, "")
        config.FETCH_PAGE_CONNECTIONS = 4
        segments.RENEW_PAUSE, segments.CRAWL_SECONDS = 0.05, 2
        segments.TICK = 0.2
        links.resolve, links.sources, links.open_page = (
            resolve, sources, open_page)
        got = run("w")
        for stream in ("0:v", "0:a"):
            assert frames(got, stream) == frames(box / "a.m3u8", stream), stream
        # המקטעים שנתקעו אצל b הושלמו, אצלו או אצל a, וכל קבוצת סירובים
        # הייתה חידוש אחד ולא אחד לכל עובד
        assert used["a1"] and used["a2"] and used["b1"], used
        assert turns["a"] <= 3 and turns["b"] <= 3, turns
        assert notes and notes[-1][0] <= notes[-1][1], notes[-1:]
        assert not list((box / "w" / "segments").iterdir())
        # רק היציאה הנתקעת קיימת: אין מי שיעזור, והיא חייבת להתחדש בעצמה
        turns.clear()
        used.clear()

        async def alone(url):
            return ["b"]
        links.sources = alone
        got = run("w1")
        assert frames(got, "0:v") == frames(box / "a.m3u8", "0:v")
        assert turns["b"] == 2 and used["b2"], (turns, used)
        # עצירה של המשתמש: לא נשאר curl שממשיך להוריד
        turns.clear()
        used.clear()

        async def stopped():
            work = box / "w3"
            work.mkdir()
            job = asyncio.ensure_future(fetch.download(page, work, None, "best"))
            await asyncio.sleep(0.8)
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            assert job.cancelled()
        asyncio.run(stopped())
        left = subprocess.run(["pgrep", "-f", root], capture_output=True).stdout
        assert not left.strip(), left
        # אתר שמסרב תמיד: שגיאה, ולא לולאה או קובץ חלקי
        links.sources = sources
        dead["always"], segments.GIVE_UP = True, 1.5
        try:
            run("w2")
            raise AssertionError("הורדה חסרה עברה")
        except fetch.FetchError as exc:
            assert "0 מתוך" in str(exc), exc
        assert not (box / "w2" / "source.mp4").exists()
    finally:
        free.set()
        for n, v in was.items():
            setattr(config, n, v)
        for n, v in turned.items():
            setattr(segments, n, v)
        links.resolve, links.sources, links.open_page = keep[:3]
        links._origin.clear()
        links._origin.update(keep[3])
        for k, v in keep[4].items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})
        server.shutdown()
        shutil.rmtree(box, ignore_errors=True)


@check("[HOME] האינטרנט של המשתמש: יציאה ל-NOW רק כשהחיבור פתוח")
def _():
    import socket
    from zovexsub import links
    page, was = "https://www.nowtv.com.tr/X/bolum/1", config.FETCH_PROXY_HOME
    door = socket.create_server(("127.0.0.1", 0))
    home = f"socks5h://127.0.0.1:{door.getsockname()[1]}"
    try:
        config.FETCH_PROXY_HOME = home
        assert home in asyncio.run(links.sources(page))
        assert links.Route("origin", home) in links.routes(page)
        assert not any(r.proxy == home for r in links.routes("https://c.x/a"))
        assert links._named(home) == "האינטרנט שלך"
        links.remember("https://c.x/a.m3u8", links.Route("bare", home))
        assert links.known("https://c.x/a.m3u8").proxy == home
        door.close()
        assert home not in asyncio.run(links.sources(page))
        assert links.known("https://c.x/a.m3u8") is None
    finally:
        door.close()
        config.FETCH_PROXY_HOME = was
        links._known.clear()


@check("[HOME] הסים נותק באמצע: הבוט מחכה, ממשיך מאותו מקום, ואז מסיים")
def _():
    from zovexsub import links, segments
    box = Path(tempfile.mkdtemp())
    phone = {"up": True}
    asked, notes, most = [], [], [0]
    names = ("FETCH_PROXY_HOME", "FETCH_HOME_CONNECTIONS", "FETCH_HOME_WAIT")
    was = {n: getattr(config, n) for n in names}
    knobs = {n: getattr(segments, n)
             for n in ("RENEW_PAUSE", "RENEW_LONGEST", "GIVE_UP", "TICK")}
    keep = [(links, n, getattr(links, n))
            for n in ("sources", "open_page", "_extra")]
    keep += [(segments.Exit, "fetch", segments.Exit.fetch),
             (segments, "_join", segments._join),
             (media, "duration_seconds", media.duration_seconds)]
    flying = [0]

    async def sources(url):
        return ["home"]

    async def open_page(url, way):
        if not phone["up"]:
            raise links.PageError("אין חיבור לשרת")
        body = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n" + "".join(
            f"#EXTINF:1.0,\n{i}.ts\n" for i in range(40)) + "#EXT-X-ENDLIST\n"
        return "http://x/a.m3u8", links.Route("bare", "home"), body

    async def part(self, index, copy):
        flying[0] += 1
        most[0] = max(most[0], flying[0])
        await asyncio.sleep(0.01)
        flying[0] -= 1
        if len(self.job.done) >= 15 and not notes_down:
            phone["up"] = False
            notes_down.append(1)
            asyncio.get_running_loop().call_later(
                1.2, lambda: phone.update(up=True))
        if not phone["up"]:
            return False, "החיבור נקטע"
        asked.append(index)
        self.job.done[index] = 10
        self.job.gained = time.monotonic()
        return True, ""
    notes_down: list[int] = []

    async def note(done, total, eta, text=""):
        notes.append(text)

    async def join(job, target):
        target.write_bytes(b"x")

    async def length(path):
        return 40.0
    try:
        config.FETCH_PROXY_HOME = "home"
        config.FETCH_HOME_CONNECTIONS, config.FETCH_HOME_WAIT = 3, 30
        segments.RENEW_PAUSE = segments.RENEW_LONGEST = 0.1
        segments.GIVE_UP, segments.TICK = 0.5, 0.05     # הניתוק ארוך מזה
        links.sources, links.open_page = sources, open_page
        links._extra = lambda: ["home"] if phone["up"] else []
        segments.Exit.fetch, segments._join = part, join
        media.duration_seconds = length
        got = asyncio.run(segments.download("https://n/bolum/1", box, note))
        assert got and got.exists()
        assert len(set(asked)) == 40 and len(asked) <= 43, len(asked)
        assert any("הטלפון נותק" in n for n in notes), set(notes)
        assert most[0] <= 3, most
        # ובלי הטלפון הסבלנות נשארת קצרה
        phone["up"], config.FETCH_PROXY_HOME = True, "other"
        notes_down.clear()
        (box / "b").mkdir()
        try:
            asyncio.run(segments.download("https://n/bolum/1", box / "b", note))
            raise AssertionError("לא ויתר")
        except fetch.FetchError as exc:
            assert "הפסיק למסור" in str(exc), exc
    finally:
        for n, v in was.items():
            setattr(config, n, v)
        for n, v in knobs.items():
            setattr(segments, n, v)
        for place, n, v in keep:
            setattr(place, n, v)
        shutil.rmtree(box, ignore_errors=True)


@check("[EXITS] מדידת יציאות: מהירה נשמרת, חסומה לא, ושאר ה-.env לא משתנה")
def _():
    import contextlib
    import http.server
    import io
    import os
    import threading
    import exits
    from zovexsub import links, segments
    box = Path(tempfile.mkdtemp())
    blob = b"\x47" + b"x" * 200_000

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            time.sleep(0.02)
            try:
                self.send_response(200)
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                self.wfile.write(blob)
            except OSError:
                pass

        def log_message(self, *a):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_port}"
    page = "https://www.nowtv.com.tr/X/bolum/1"
    body = ("#EXTM3U\n" + "".join(f"#EXTINF:1,\n{i}.ts\n" for i in range(5000))
            + "#EXT-X-ENDLIST\n")

    async def open_page(url, way):
        if way != "http://h:1":
            raise links.PageError("אין חיבור לשרת")
        return root + "/a.m3u8", links.Route("bare", links.DIRECT), body

    async def nothing(*a, **k):
        return 200, "loc=TR"

    async def resolve(url):
        return url

    async def stage(url):
        return "x"
    kept = []
    keep = (links.open_page, links._again, links.resolve, exits.stage,
            exits.save, exits.SECONDS, sys.argv, config.FETCH_PROXY_EXTRA,
            {k: os.environ.get(k) for k in ("no_proxy", "NO_PROXY")})
    try:
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1"
        links.open_page, links._again, links.resolve = open_page, nothing, resolve
        exits.stage, exits.SECONDS = stage, 0.5
        exits.save = lambda path, good: kept.extend(good)
        sys.argv = ["exits.py", page, "--try", "http://h:1,http://h:2", "--save"]
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            assert asyncio.run(exits.main()) == 0
        assert kept == ["http://h:1"], said.getvalue()
        assert "יציאה נוספת 1 [TR]: 4 חיבורים" in said.getvalue(), said.getvalue()
        assert "יציאה נוספת 2 [TR]: ❌ אין חיבור" in said.getvalue()
        # הדף לא נפתח: שורה לכל יציאה, ושום דבר לא נשמר
        kept.clear()

        async def shut(url):
            raise links.PageError("לא נפתח")

        async def got(url, route, *a, **k):
            return (200 if route.proxy == "http://h:2" else 0), ""
        real, links.resolve, links._get = links._get, shut, got
        said = io.StringIO()
        try:
            with contextlib.redirect_stdout(said):
                assert asyncio.run(exits.main()) == 1
        finally:
            links._get = real
        assert "יציאה נוספת 1 [TR]: NOW ענה 0 מתוך 4" in said.getvalue(), said.getvalue()
        assert "יציאה נוספת 2 [TR]: NOW ענה 4 מתוך 4" in said.getvalue()
        assert not kept
        env = box / ".env"
        env.write_text("A=1\nFETCH_PROXY_EXTRA=old\nB=2\n", encoding="utf-8")
        keep[4](env, ["http://h:1", "http://h:3"])
        assert env.read_text() == "A=1\nB=2\nFETCH_PROXY_EXTRA=http://h:1,http://h:3\n"
        keep[4](env, [])
        assert env.read_text() == "A=1\nB=2\n"
    finally:
        (links.open_page, links._again, links.resolve, exits.stage, exits.save,
         exits.SECONDS, sys.argv, config.FETCH_PROXY_EXTRA) = keep[:8]
        for k, v in keep[8].items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})
        server.shutdown()
        shutil.rmtree(box, ignore_errors=True)


@check("[SEGMENTS] האיכות שנבחרה, מה נשאר ל-yt-dlp, והיציאות של NOW")
def _():
    from zovexsub import links, segments
    master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=8,RESOLUTION=640x360\nl.m3u8\n"
              "#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=1,BANDWIDTH=28,"
              "RESOLUTION=1920x1080\nh.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=17,RESOLUTION=1280x720\nm.m3u8\n")
    base = "https://c.x/d/p.m3u8?t=1"
    for fmt, name in (("best", "h"), (fetch.format_for("720"), "m"),
                      (fetch.format_for("1080"), "h"), ("b[height<=144]", "l")):
        assert segments.pick(master, base, fmt) == f"https://c.x/d/{name}.m3u8", fmt
    plain = "#EXTM3U\n#EXTINF:10.5, no\na.ts\n#EXTINF:2,\nb.ts\n#EXT-X-ENDLIST\n"
    assert segments.pick(plain, base, "") == ""
    assert segments.parts_of(plain, base) == (
        ["https://c.x/d/a.ts", "https://c.x/d/b.ts"], [10.5, 2.0])
    for bad in (plain.replace("#EXT-X-ENDLIST", ""),
                '#EXT-X-KEY:METHOD=AES-128,URI="k"\n' + plain,
                '#EXT-X-MAP:URI="i.mp4"\n' + plain):
        try:
            segments.parts_of(bad, base)
            raise AssertionError(bad)
        except segments.Unsupported:
            pass
    warp, abroad = "socks5://127.0.0.1:1", "http://127.0.0.1:2"
    was = config.FETCH_PROXY, config.FETCH_PROXY_GEO, config.FETCH_PROXY_HOSTS
    saved = dict(links._pages), dict(links._known)
    page = "https://www.nowtv.com.tr/X/bolum/1"
    try:
        links._pages.clear()
        links._known.clear()
        config.FETCH_PROXY, config.FETCH_PROXY_GEO = warp, abroad
        config.FETCH_PROXY_HOSTS = ["other.com"]
        assert asyncio.run(links.sources(page)) == [
            links.DIRECT, warp, abroad]
        # יציאות נוספות: רק ל-NOW, והכתובת שלהן לא מגיעה ללוג
        config.FETCH_PROXY_EXTRA = ["http://u:secret@h:1", "http://h:2"]
        try:
            assert asyncio.run(links.sources(page))[-2:] == ["http://u:secret@h:1",
                                                             "http://h:2"]
            assert links.Route("origin", "http://h:2") in links.routes(page)
            assert not any("h:2" in r.proxy for r in links.routes("https://c.x/a"))
            assert links._named("http://u:secret@h:1") == "יציאה נוספת 1"
        finally:
            config.FETCH_PROXY_EXTRA = []
        assert asyncio.run(links.sources("https://tvdiziler.tv/a")) == [""]
        # פניה שנפלה חוזרת, ותשובה של סירוב לא
        real, codes = links._get, [0, 0, 200, 403]

        async def shaky(url, route, **kw):
            return codes.pop(0), "x"
        links._get = shaky
        try:
            assert asyncio.run(links._again("u", links.Route()))[0] == 200
            assert asyncio.run(links._again("u", links.Route()))[0] == 403
        finally:
            links._get = real
    finally:
        (config.FETCH_PROXY, config.FETCH_PROXY_GEO,
         config.FETCH_PROXY_HOSTS) = was
        for store, old in zip((links._pages, links._known), saved):
            store.clear()
            store.update(old)


@check("[ROUTES] הדרך הבאה לפי התקלה, והורדה שנחסמה עוברת לפרוקסי גם מחוץ לרשימה")
def _():
    from zovexsub import links
    R = links.Route
    was = (config.FETCH_PROXY, config.FETCH_PROXY_HOSTS, config.FETCH_PROXY_GEO,
           fetch._ytdlp_once, fetch.PROXY_PAUSE, links._known.copy())
    warp, abroad = "socks5://127.0.0.1:1", "http://u:secret@127.0.0.1:2"
    tried = []

    async def once(url, work, on_progress=None, fmt="", mode="origin", proxy="",
                   cookies_ok=True):
        tried.append((mode, proxy))
        if proxy != warp:
            raise fetch.FetchError("HTTP Error 403: Forbidden")
        return Path(work) / "source.mp4"
    try:
        links._known.clear()
        config.FETCH_PROXY, config.FETCH_PROXY_GEO = warp, abroad
        config.FETCH_PROXY_HOSTS = ["cdn-redge.media"]
        site, tube = "https://site.com/v", "https://youtu.be/x"
        step = fetch._next_route
        assert step(site, "HTTP Error 403", [R()]) == R("bare")
        assert step(site, "403", [R(m) for m in links.MODES]) == R("origin", warp)
        # יוטיוב שחוסמת את השרת: יציאה אחרת, לא כותרות אחרות
        assert step(tube, "Sign in to confirm you're not a bot", [R()]
                    ) == R("origin", warp)
        assert step(tube, "not available in your country", [R()]
                    ) == R("origin", abroad)
        assert step("https://r.cdn-redge.media/x", "Socks5Error", [R()]
                    ) == R("origin", links.DIRECT)
        assert step(site, "Unsupported URL", [R()]) is None
        # הסיסמה שבכתובת הפרוקסי אינה מגיעה ללוג או למשתמש
        assert "secret" not in links._named(abroad)
        config.FETCH_PROXY = abroad
        assert "secret" not in fetch._explain("HTTP Error 403: Forbidden", site)
        config.FETCH_PROXY = warp
        fetch._ytdlp_once, fetch.PROXY_PAUSE = once, 0
        got = asyncio.run(fetch._ytdlp(site, Path("/nowhere")))
        assert got.name == "source.mp4" and tried == [
            ("origin", ""), ("bare", ""), ("kan", ""), ("origin", warp)], tried
        # דרך שכבר הוכחה: ישר אליה
        tried.clear()
        links.remember(site, R("bare", warp))
        asyncio.run(fetch._ytdlp(site, Path("/nowhere")))
        assert tried == [("bare", warp)], tried
        # הפרוקסי הוחלף ב-.env: הדרך הישנה נשכחת
        config.FETCH_PROXY = "socks5://127.0.0.1:9"
        assert links.known(site) is None
    finally:
        (config.FETCH_PROXY, config.FETCH_PROXY_HOSTS, config.FETCH_PROXY_GEO,
         fetch._ytdlp_once, fetch.PROXY_PAUSE) = was[:5]
        links._known.clear()
        links._known.update(was[5])


@check("[FROZEN] סרט שחסרות בו תמונות נעצר מיד עם הסיבה, וסרט תקין ומקור בקצב משתנה עוברים")
def _():
    import asyncio, os, re, subprocess, tempfile
    from pathlib import Path
    from zovexsub import config, fastio, media
    work = Path(tempfile.mkdtemp())
    sh = lambda *a: subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)
    good, vfr, bad = work / "good.mp4", work / "vfr.mkv", work / "bad.mp4"
    x264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-g", "25"]
    noise = "testsrc2=size=320x180:rate=25:duration=40,noise=alls=20:allf=t"
    sh("-f", "lavfi", "-i", noise, "-f", "lavfi", "-i",
       "sine=duration=40", *x264, "-c:a", "aac", str(good))
    # חצי מהתמונות נזרקו בלי לכווץ את הזמן: כך נראה צילום מסך תקין
    sh("-i", str(good), "-vf", "select='not(mod(n,2))'", "-vsync", "vfr",
       *x264, "-c:a", "copy", str(vfr))
    # 40% מהקובץ מעולם לא נכתב, כמו הורדה חסרה
    data = bytearray(good.read_bytes())
    begin, count = len(data) // 4, int(len(data) * 0.4)
    data[begin:begin + count] = bytes(count)
    bad.write_bytes(data)
    srt = work / "s.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nשלום\n", encoding="utf-8")
    keep = (config.BURN_PARALLEL_MIN_MINUTES, config.burn_chunks,
            config.BURN_CODEC, config.BURN_PRESET)
    runs = []
    real = media._burn_single

    async def single(*a, **k):
        runs.append("single")
        return await real(*a, **k)

    async def refused(chunks):
        config.burn_chunks = lambda _: chunks
        out = work / f"bad{chunks}" / "o.mp4"
        out.parent.mkdir()
        try:
            await media.burn(bad, srt, out)
        except media.FrozenPicture as exc:
            return str(exc)
        return ""

    async def go():
        for name, src in (("g", good), ("v", vfr)):
            config.burn_chunks = lambda _: 4
            out = work / name / "o.mp4"
            out.parent.mkdir()
            await media.burn(src, srt, out)
            assert out.stat().st_size, name
        assert not runs, "סרט תקין נפל למסלול היחיד"
        said = await refused(4)
        assert "קפואה" in said and "ירד חסר" in said, said
        assert not runs, "על מקור פגום אין טעם לצרוב שוב מהתחלה"
        said = await refused(1)
        assert "קפואה" in said, said
        # קטע שנכשל אינו נשאר כאילו הוא גמור. הניסיון השני דילג עליו
        fails = []
        run = media._run_progress

        async def broken(cmd, *a, **k):
            counts = await run(cmd, *a, **k)
            if "-an" in cmd and not fails:
                fails.append(Path(cmd[-1]))
                raise media.FFmpegError("Conversion failed!")
            return counts

        config.burn_chunks = lambda _: 4
        media._run_progress = broken
        made = []
        try:
            out = work / "again" / "o.mp4"
            out.parent.mkdir()
            log = media.log.info
            media.log.info = lambda t, *a: (made.append(t % a if a else t),
                                            log(t, *a))[1]
            await media.burn(good, srt, out)
        finally:
            media._run_progress = run
            media.log.info = log
        index = int(re.search(r"(\d+)\.mp4$", fails[0].name).group(1)) + 1
        assert not any(f"קטע {index}/4 כבר קיים" in x for x in made), made
        assert any(f"קטע {index}/4 הסתיים" in x for x in made), made

    config.BURN_PARALLEL_MIN_MINUTES = 0
    config.BURN_CODEC, config.BURN_PRESET = "libx264", "ultrafast"
    media._burn_single = single
    try:
        asyncio.run(go())
    finally:
        media._burn_single = real
        (config.BURN_PARALLEL_MIN_MINUTES, config.burn_chunks,
         config.BURN_CODEC, config.BURN_PRESET) = keep
    # כתיבה חלקית לדיסק מושלמת, ולא מסומנת כאילו הכול נכתב
    whole = os.pwrite
    handle = os.open(work / "w", os.O_CREAT | os.O_RDWR)
    try:
        os.pwrite = lambda h, b, at: whole(h, bytes(b)[:7], at)
        fastio.write_all(handle, bytes(range(100)), 5)
    finally:
        os.pwrite = whole
    assert os.pread(handle, 100, 5) == bytes(range(100))
    os.close(handle)


@check("[CHAPTERS] סרט עם פרקים יוצא שלם, ותמונה שנגמרת לפני הקול לא עוברת")
def _():
    import json, os, subprocess, tempfile
    from zovexsub import localbot, media
    work = Path(tempfile.mkdtemp())
    sh = lambda *a: subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)
    # הפרק האחרון נגמר מעט אחרי הסרט, כמו בקובץ ששבר את הצריבה
    (work / "ch.txt").write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=9000\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=9000\nEND=20600\n")
    film, srt, out = work / "film.mkv", work / "s.srt", work / "o" / "o.mp4"
    sh("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=20",
       "-f", "lavfi", "-i", "sine=duration=20", "-i", str(work / "ch.txt"),
       "-map", "0:v", "-map", "1:a", "-map_chapters", "2", "-c:v", "libx264",
       "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(film))
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nשלום\n", encoding="utf-8")
    out.parent.mkdir()
    keep = (config.BURN_PARALLEL_MIN_MINUTES, config.burn_chunks,
            config.BURN_CODEC, config.BURN_PRESET, media.log.warning)
    said = []
    config.BURN_PARALLEL_MIN_MINUTES, config.burn_chunks = 0, lambda _: 4
    config.BURN_CODEC, config.BURN_PRESET = "libx264", "ultrafast"
    media.log.warning = lambda t, *a: said.append(t % a if a else t)
    try:
        asyncio.run(media.burn(film, srt, out))
    finally:
        (config.BURN_PARALLEL_MIN_MINUTES, config.burn_chunks,
         config.BURN_CODEC, config.BURN_PRESET, media.log.warning) = keep
    assert not any("לא עברה" in x or "נכשל" in x for x in said), said
    info = asyncio.run(media.probe(out))
    video = next(x for x in info["streams"] if x["codec_type"] == "video")
    assert abs(int(video["nb_frames"]) - 500) <= 2, video["nb_frames"]
    # חמש שניות תמונה ועשרים שניות קול: זה מה שנשלח למשתמש
    short = work / "short.mp4"
    sh("-t", "5", "-i", str(film), "-i", str(film), "-map", "0:v", "-map",
       "1:a", "-map_chapters", "-1", "-c", "copy", str(short))
    try:
        asyncio.run(media._verify(short, 20.0, 25.0))
        raise AssertionError("תמונה שנגמרת באמצע עברה")
    except media.FFmpegError as exc:
        assert "התמונה נגמרת" in str(exc), exc
    # התמונה שמונחת לשרת הטלגרם נקראת גם למשתמש אחר
    was = config.BOT_API_DATA
    cover = work / "full.jpg"
    cover.write_bytes(b"x")
    cover.chmod(0o600)
    try:
        config.BOT_API_DATA = str(work / "data")
        localbot._to_container(cover)
        staged = localbot._staged[str(cover)][-1]
        assert staged.stat().st_mode & 0o004, oct(staged.stat().st_mode)
        localbot.clear_outbox(cover)
    finally:
        config.BOT_API_DATA = was


_PC_HOME: list[Path] = []


def _pc_home() -> Path:
    """החבילה של השרת גדולה (כל הגופנים), אז היא נפרסת פעם אחת לכל הריצה."""
    import atexit
    if not _PC_HOME:
        _PC_HOME.append(Path(tempfile.mkdtemp(prefix="pc-home-")))
        atexit.register(shutil.rmtree, _PC_HOME[0], ignore_errors=True)
    return _PC_HOME[0]


def _pc_world(during=None, token="", worker=True):
    """צורב סרט קצר פעמיים, בלי המחשב ואיתו, ומחזיר מה קרה.

    המחשב הוא pc_worker.py האמיתי בתהליך נפרד, מול הפורט האמיתי"""
    import socket
    from zovexsub import pcfarm
    box = Path(tempfile.mkdtemp())
    film, srt = box / "film.mkv", box / "s.srt"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
         "testsrc2=s=640x360:r=24000/1001:d=24", "-f", "lavfi", "-i",
         "sine=d=24", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48",
         "-c:a", "aac", str(film)], check=True)
    srt.write_text("".join(
        f"{i + 1}\n00:00:{i * 2:02d},100 --> 00:00:{i * 2 + 1:02d},900\n"
        f"שלום, זו שורה {i + 1}!\n\n" for i in range(12)), encoding="utf-8")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    wanted = {"BURN_PARALLEL_MIN_MINUTES": 0, "burn_chunks": lambda _: 8,
              "BURN_CODEC": "libx265", "BURN_PRESET": "ultrafast",
              # הצריבה מעדכנת את מספר המקומות לפי הליבות. ב-18 ליבות כל
              # הקטעים התחילו בשרת מיד, ולמחשב לא נשאר מה לקחת
              "burn_slots": lambda _: 1,
              "PC_PORT": port, "PC_LOST": 6.0,
              "PC_TOKEN_FILE": str(box / "token")}
    was = {n: getattr(config, n) for n in wanted}
    keep = (media._pool, pcfarm._token, media.log.warning, pcfarm.log.warning,
            pcfarm.log.info)
    # לשרת יש הגדרת גופנים אישית, ובמחשב אין אותה: היא חייבת לעבור
    taste = box / "home/.config/fontconfig/fonts.conf"
    taste.parent.mkdir(parents=True)
    taste.write_text(
        '<fontconfig><match target="pattern"><test name="family"><string>Noto '
        'Sans Hebrew</string></test><edit name="family" mode="assign" binding='
        '"strong"><string>DejaVu Serif</string></edit></match></fontconfig>')
    os.utime(taste, (1, 1))
    # והשרת הוא אובונטו 22 מול מחשב עם 24: סדר עדיפויות אחר ב-‎/etc/fonts
    rules = box / "etc-fonts"
    if Path("/etc/fonts/conf.d").is_dir():
        shutil.copytree("/etc/fonts", rules)
        latin = rules / "conf.d/60-latin.conf"
        latin.write_text(
            "<fontconfig><alias><family>sans-serif</family><prefer><family>"
            "Liberation Mono</family><family>DejaVu Sans Mono</family>"
            "</prefer></alias></fontconfig>")
        os.utime(latin, (1, 1))
    home, bundles = os.environ.get("HOME"), pcfarm.BUNDLES
    paths = os.environ.get("FONTCONFIG_PATH")
    said, crew, told = [], [], {}

    def hear(text, *args):
        said.append(text % args if args else text)

    def pictures(path):
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-f",
             "framemd5", "-"], capture_output=True, text=True).stdout

    async def go():
        for name in ("alone", "both"):
            media._pool = media.CorePool(1)
            (box / name).mkdir()
            out = box / name / "out.mp4"
            if name == "both":
                await pcfarm.start()
                if worker:
                    crew.append(subprocess.Popen(
                        [sys.executable, str(pcfarm.WORKER)],
                        stdout=(box / "pc.log").open("w"),
                        stderr=subprocess.STDOUT, start_new_session=True,
                        env={**{k: v for k, v in os.environ.items()
                                if k != "FONTCONFIG_PATH"},
                             "ZOVEX_PC_PORT": str(port),
                             "HOME": str(box), "LANG": "ja_JP.UTF-8",
                             "ZOVEX_PC_TOKEN": token or pcfarm.token(),
                             "ZOVEX_PC_HOME": str(_pc_home()),
                             "ZOVEX_PC_SLOTS": "2"}))
                    if not token:       # מחכים שיהיה מוכן, כדי שהמדידה יציבה
                        for _ in range(1500):
                            if "מוכן" in (box / "pc.log").read_text():
                                break
                            await asyncio.sleep(0.1)
                side = asyncio.create_task(during(pcfarm, crew)) \
                    if during else None
            await media.burn(film, srt, out)
            told[name] = pictures(out)
        if side:
            side.cancel()
        told["left"] = (len(pcfarm._burns), len(pcfarm._offers))
        await pcfarm.stop()
    try:
        for name, value in wanted.items():
            setattr(config, name, value)
        pcfarm._token = ""
        os.environ["HOME"] = str(box / "home")
        if rules.is_dir():
            os.environ["FONTCONFIG_PATH"] = str(rules)
        pcfarm.BUNDLES = _pc_home() / "server"
        media.log.warning = pcfarm.log.warning = pcfarm.log.info = hear
        asyncio.run(go())
        for one in crew:
            if one.poll() is None:
                one.send_signal(signal.SIGTERM)
                one.wait(20)
        told["log"] = (box / "pc.log").read_text() if crew else ""
        told["home"] = sorted(p.name for p in (_pc_home() / "work").glob("*"))
        told["mode"] = Path(config.PC_TOKEN_FILE).stat().st_mode & 0o777
    finally:
        for one in crew:
            if one.poll() is None:
                one.kill()
        for name, value in was.items():
            setattr(config, name, value)
        (media._pool, pcfarm._token, media.log.warning, pcfarm.log.warning,
         pcfarm.log.info) = keep
        pcfarm.BUNDLES = bundles
        os.environ.pop("HOME")
        if home is not None:
            os.environ["HOME"] = home
        os.environ.pop("FONTCONFIG_PATH", None)
        if paths is not None:
            os.environ["FONTCONFIG_PATH"] = paths
        shutil.rmtree(box, ignore_errors=True)
    done = re.search(r"המחשב צרב (\d+)", "\n".join(said))
    told["by_pc"], told["said"] = int(done.group(1)) if done else 0, said
    return told


def _pc_first(enough):
    """מחזיק את המקום היחיד בשרת עד שהמחשב הספיק, כדי שהמירוץ ביניהם לא
    יקבע אם הבדיקה עוברת"""
    async def hold(farm, crew):
        async with media._pool.job() as mine, media._pool.slot(mine):
            until = time.monotonic() + 60
            while not enough(farm) and time.monotonic() < until:
                await asyncio.sleep(0.05)
    return hold


@check("[PC] המחשב בבית צורב חלק מהקטעים, והסרט יוצא זהה עד התמונה האחרונה")
def _():
    got = _pc_world(_pc_first(
        lambda farm: any(b.by_pc >= 2 for b in farm._burns.values())))
    assert got["by_pc"] >= 2, (got["by_pc"], got["said"], got["log"])
    assert got["both"].count("\n") > 500 and got["both"] == got["alone"]
    assert any("התחבר, והכתב יוצא זהה" in x for x in got["said"]), got["said"]
    assert "זהים לשרת" in got["log"] and "⚠" not in got["log"], got["log"]
    assert got["left"] == (0, 0) and got["mode"] == 0o600, got
    assert not got["home"], got["home"]             # לא נשאר כלום במחשב
    assert not any("נכשל" in x or "חוזר לשרת" in x for x in got["said"]), got


@check("[PC] המחשב נעלם באמצע קטע: השרת משלים אותו והסרט יוצא זהה")
def _():
    pulled = []

    async def pull_the_plug(farm, crew):
        def busy(_):
            return any(o.held for o in farm._offers.values())
        await _pc_first(busy)(farm, crew)
        if busy(farm):
            os.killpg(crew[0].pid, signal.SIGKILL)
            pulled.append(1)
    got = _pc_world(pull_the_plug)
    assert pulled, got["said"]
    assert got["both"].count("\n") > 500 and got["both"] == got["alone"], \
        got["said"]


@check("[PC] ההעלאה נקטעת והמחשב עדיין מחובר: הקטע חוזר מיד, לא אחרי דקות")
def _():
    from zovexsub import pcfarm
    keep, cut = pcfarm._body, []

    async def broken(reader, headers, sink):
        if "chunked" in headers.get("transfer-encoding", "") and not cut:
            cut.append(time.monotonic())
            sink(await reader.read(1000))
            raise ConnectionError("נקטע")
        return await keep(reader, headers, sink)
    pcfarm._body = broken
    try:
        got = _pc_world(_pc_first(
            lambda farm: any(b.by_pc >= 2 for b in farm._burns.values())))
    finally:
        pcfarm._body = keep
    assert cut and time.monotonic() - cut[0] < 60, got["said"]
    assert got["by_pc"] >= 2 and got["both"] == got["alone"], got["said"]


@check("[PC] מחשב שמוציא כתב אחר, קטע חתוך או סיסמה שגויה לא נכנסים לסרט")
def _():
    from zovexsub import pcfarm
    seen = []
    keep = pcfarm._done

    async def other_font(name, said):
        if said.get("lines") and name not in pcfarm._greeting:
            seen.append(name)
            said = {**said, "lines": ["0" * 32, *said["lines"][1:]],
                    "fonts": ["(Suez One, 700, 0) -> Other", *said["fonts"]]}
        await keep(name, said)

    async def cut_short(name, said):
        offer = pcfarm._offers.get(name)
        if offer and said.get("ok"):
            seen.append(name)
            raw = offer.draft.with_name(f"pc-{name}.part")
            raw.write_bytes(raw.read_bytes()[:-500])
        await keep(name, said)
    try:
        for trick, words in ((other_font, "תוצאה אחרת"),
                             (cut_short, "חוזר לשרת")):
            seen.clear()
            pcfarm._done = trick
            got = _pc_world(_pc_first(lambda farm: seen))
            assert seen and got["by_pc"] == 0, (trick.__name__, got["said"])
            assert any(words in x for x in got["said"]), got["said"]
            if trick is other_font:     # וכתוב מה שונה, ולא רק ששונה
                assert any("בשורות 1 מתוך 8" in x and "Other" in x
                           for x in got["said"]), got["said"]
            assert got["both"] == got["alone"]
    finally:
        pcfarm._done = keep
    got = _pc_world(token="f" * 48)
    assert got["by_pc"] == 0 and got["both"] == got["alone"]


@check("[PC] המחשב לא מריץ כל דבר, והמפתח שלו מגיע רק לפורט הזה")
def _():
    import importlib.util
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("pcw", root / "pc_worker.py")
    pc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pc)
    pc.allowed(["-vf", "scale=-2:'min(1080,ih)':flags=lanczos,subtitles="
                "'piece.srt':fontsdir='fonts':force_style='FontName=Suez One,"
                "PrimaryColour=&H00FFFFFF'", "pipe:1"])
    for bad in (["-i", "/etc/passwd", "pipe:1"], ["-y", "/tmp/x"],
                ["-vf", "movie=secret.mp4", "pipe:1"], ["-an"],
                ["-i", "http://1.2.3.4/x", "pipe:1"], ["x", "pipe:3", "pipe:1"]):
        try:
            pc.allowed(bad)
            raise AssertionError(f"עבר: {bad}")
        except ValueError:
            pass
    box = Path(tempfile.mkdtemp())
    # גופן בתיקייה נסתרת: סריקה רגילה מדלגת עליו, ולכן התיקייה רשומה בשמה
    (box / "b/fonts-system/root/.fonts").mkdir(parents=True)
    (box / "b/etc/conf.d").mkdir(parents=True)
    (box / "b/etc/fonts.conf").write_text(
        "<fontconfig><dir>/usr/share/fonts</dir><dir>~/.fonts</dir>"
        "<include>conf.d</include></fontconfig>")
    (box / "b/etc/conf.d/9.conf").write_text(
        "<fontconfig><dir> /opt/f </dir></fontconfig>")
    pc.fix_fonts(str(box / "b"), "/p")
    made = (box / "b/etc/fonts.conf").read_text()
    assert re.findall("<dir>(.*?)</dir>", made) == [
        "/p/fonts-system/usr/share/fonts", "/p/fonts-system/root/.fonts",
        "/p/fonts-system"] and "<include>/p/etc/conf.d</include>" in made, made
    assert "<dir>/p/fonts-system/opt/f</dir>" in (
        box / "b/etc/conf.d/9.conf").read_text()
    keys = box / "keys"
    keys.write_text("ssh-rsa AAAA owner")           # בלי סוף שורה
    env = {**os.environ, "ZOVEX_KEYS": str(keys)}
    try:
        for name, want in (("ssh-ed25519 AAAAB3 zovex-pc", 0),
                           ("ssh-ed25519 AAAAB3 zovex-pc", 0),
                           ('ssh-ed25519 AAAA"; rm zovex-pc', 2)):
            ran = subprocess.run(["bash", str(root / "pc-door.sh"), "--add",
                                  "18091", name], env=env, capture_output=True)
            assert ran.returncode == want, ran
        rows = keys.read_text().splitlines()
        assert rows[0] == "ssh-rsa AAAA owner" and len(rows) == 2, rows
        assert rows[1].startswith(
            'restrict,port-forwarding,permitopen="127.0.0.1:18091",'
            'permitlisten="127.0.0.1:1",command="bash '), rows[1]
    finally:
        shutil.rmtree(box, ignore_errors=True)


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        started = time.monotonic()
        _isolate()
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ✗ {name}\n      {type(exc).__name__}: {exc}")
        else:
            print(f"  ✓ {name}  ({time.monotonic() - started:.2f}ש)")
    total = len(CHECKS)
    print(f"\n{total - failed}/{total} עברו" + (f" · {failed} נכשלו" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
