"""קליינט ל-Gemini: מצב JSON לתרגום, ומצב מחובר-לחיפוש למעבר החקר."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import random
import re
import time

import httpx

from . import config
from .keypool import AllKeysBusy, KeyPool, shared_budget

log = logging.getLogger(__name__)

BASE = "https://generativelanguage.googleapis.com/v1beta/models"
# קירור קצר: הגבלת הקצב של גוגל מתאפסת בתוך שניות, וקירור ארוך
# משבית את כל המפתחות בבת אחת ועוצר את העבודה לדקות
_pool = KeyPool("gemini", config.GEMINI_API_KEYS, cooldown=15.0,
                rpm=config.GEMINI_RPM_PER_KEY,
                shared=shared_budget("gemini", config.GEMINI_RPM_TOTAL))

# שמות מודלים אצל גוגל מתחלפים (2.5-pro הוסר, 3.1 נכנס). במקום לרדוף אחריהם
# בקוד, אנחנו שואלים את ה-API מה זמין ובוחרים את הטוב ביותר, פעם אחת.
_resolved: dict[str, str] = {}
_resolve_lock = asyncio.Lock()
# צמד מפתח-מודל שמיצה מכסה ארוכה. גוגל מגבילה לפי מפתח ולפי מודל
# בנפרד, ולכן קירור המפתח כולו היה פוסל אותו גם במודלים שעדיין פתוחים
_blocked: dict[tuple[str, str], float] = {}
# מעל זה מדובר במכסה יומית ולא בהגבלת קצב לדקה
LONG_WAIT = 120.0
# תקרה להמתנה בין סבבים. בלעדיה מכסה יומית עם retryDelay של שעות
# הייתה משתקת את ההרצה; מכסה כזו מטופלת ב-_blocked, לא בהמתנה
GEMINI_WAIT_CAP = 90.0
# מודל שהשרת שלו עמוס. אין טעם להתעקש עליו כשיש חלופה זמינה
_overloaded: dict[str, float] = {}
OVERLOAD_REST = 90.0


def _retry_delay(payload: str) -> float:
    """כמה זמן גוגל מבקשת להמתין. היא מחזירה את זה במפורש בתשובה."""
    match = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', payload)
    return float(match.group(1)) if match else 0.0


def _until_reset() -> float:
    """שניות עד חצות בשעון קליפורניה — אז המכסה היומית מתאפסת (התיעוד)."""
    import datetime as _dt
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo("America/Los_Angeles")
    except Exception:  # noqa: BLE001 — אין מאגר אזורי זמן על השרת
        zone = _dt.timezone(_dt.timedelta(hours=-8))
    here = _dt.datetime.now(zone)
    return 86400.0 - (here.hour * 3600 + here.minute * 60 + here.second) + 60.0


class GeminiError(RuntimeError):
    """כשל בקריאה. retry_after הוא מה שגוגל ביקשה במפורש, אם ביקשה.

    בלי השדה הזה המתנה על 429 היא ניחוש. גוגל מחזירה RetryInfo עם
    retryDelay בגוף התשובה, והתיעוד הרשמי אומר לכבד אותו
    """

    def __init__(self, *args, retry_after: float = 0.0) -> None:
        super().__init__(*args)
        self.retry_after = retry_after


# לקוח אחד לכל התהליך, ולא אחד לכל קריאה. קודם כל _chain_once פתח
# AsyncClient משלו, כלומר מסירת יד TCP ו-TLS חדשה לכל בקשה — בסרט
# אחד זה 56 קריאות תרגום ועוד עשרות של מגדר ובקרת איכות, כל אחת
# משלמת את הפתיחה מחדש ואף אחת לא מנצלת ריבוב HTTP/2. התיעוד של
# httpx אומר במפורש שהלקוח נועד לחיות לאורך זמן ולא לבקשה בודדת
_client: "httpx.AsyncClient | None" = None
_client_lock = asyncio.Lock()


async def client() -> "httpx.AsyncClient":
    global _client
    if _client is None or _client.is_closed:
        async with _client_lock:
            if _client is None or _client.is_closed:
                limits = httpx.Limits(
                    max_connections=config.GEMINI_CONNECTIONS,
                    max_keepalive_connections=config.GEMINI_CONNECTIONS,
                    keepalive_expiry=60.0)
                _client = httpx.AsyncClient(limits=limits)
    return _client


async def _list_models(key: str) -> list[str]:
    async with httpx.AsyncClient() as client:
        # המפתח בכותרת ולא בכתובת: כתובת נרשמת ללוג (httpx INFO), ונמדד
        # אצל המשתמש — המפתחות הופיעו בלוג בטקסט גלוי
        resp = await client.get(f"{BASE}", params={"pageSize": 200},
                                headers={"x-goog-api-key": key}, timeout=60.0)
    resp.raise_for_status()
    names = []
    for item in resp.json().get("models", []):
        if "generateContent" not in (item.get("supportedGenerationMethods") or []):
            continue
        names.append(str(item.get("name", "")).removeprefix("models/"))
    return names


def _score(name: str, family: str) -> tuple:
    """ככל שהציון גבוה יותר, המודל מועדף."""
    version = re.search(r"(\d+)\.(\d+)", name)
    major, minor = (int(version.group(1)), int(version.group(2))) if version else (0, 0)
    return (
        family in name,                     # pro / flash לפי מה שביקשנו
        "latest" in name,                   # כינוי יציב עדיף על גרסה מוקפאת
        major, minor,
        "preview" not in name and "exp" not in name,
    )


_BAD = ("embedding", "vision", "tts", "image", "audio", "live", "aqa", "learnlm")


async def _resolve(model: str) -> str:
    """מחזיר את שם המודל שבאמת קיים — זה שביקשנו, או החלופה הטובה ביותר."""
    if model in _resolved:
        return _resolved[model]
    async with _resolve_lock:
        if model in _resolved:
            return _resolved[model]
        family = "flash" if "flash" in model else "pro"
        key = await _pool.wait_for_free()
        try:
            names = [n for n in await _list_models(key)
                     if not any(bad in n for bad in _BAD)]
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("לא הצלחתי לקרוא את רשימת המודלים: %s", exc)
            return model
        if model in names:
            _resolved[model] = model
            return model
        if model in config.GEMINI_STRONG_MODELS:
            # שם מפורש ברשימה: אין לו תחליף, פשוט עוברים לבא אחריו.
            # הניחוש שלמטה היה הופך את gemini-helium ל-pro, שאינו חינמי
            log.info("המודל %s אינו בחשבון — מדלגים עליו", model)
            _resolved[model] = ""
            return ""
        candidates = [n for n in names if family in n] or names
        if not candidates:
            return model
        best = max(candidates, key=lambda n: _score(n, family))
        log.warning("המודל %s לא זמין — עובר ל-%s", model, best)
        _resolved[model] = best
        return best


# מודלים שהמפתח חסום מהם לגמרי (למשל pro בתוכנית החינמית, limit: 0)
# מודלים שחסומים לתוכנית הזו לצמיתות ("limit: 0") — אין טעם לנסות שוב
# צמדי (מודל, מפתח) שחסומים בתוכנית. קודם זו הייתה קבוצת שמות מודלים
# בלבד, ומפתח אחד בתוכנית מצומצמת היה פוסל מודל שעובד בכל השאר
# חשבונאות זמן: כמה מתוך השלב באמת עבר בהמתנה למפתח פנוי, לעומת
# המתנה לתשובה של המודל. בלי ההפרדה הזאת אי אפשר לדעת אם המכסות הן
# הצוואר או שהקריאות עצמן פשוט איטיות — וזו בדיוק השאלה הפתוחה
# כמה קריאות ממתינות ברגע זה למפתח פנוי. Tally כבר מפריד בין המתנה
# למכסה להמתנה למודל, אבל רק בסיכום שבסוף — וכשחלון יחיד רץ דקה
# המשתמש רואה מספר אחד ולא יודע אם אנחנו חנוקים או שהמודל פשוט איטי
_waiting_for_key = 0


def waiting_for_key() -> int:
    """כמה קריאות תקועות כרגע בהמתנה למפתח."""
    return _waiting_for_key


class Tally:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.calls = 0
        self.quota_wait = 0.0     # שניות בהמתנה למפתח פנוי
        self.model_wait = 0.0     # שניות בהמתנה לתשובת המודל
        self.rate_limited = 0     # כמה פעמים חזר 429
        self.models: dict[str, int] = {}   # איזה מודל ענה, וכמה פעמים

    def report(self, label: str) -> str:
        if not self.calls:
            return f"{label}: אין קריאות"
        return (f"{label}: {self.calls} קריאות · "
                f"המתנה למפתח {self.quota_wait:.0f}ש · "
                f"המתנה למודל {self.model_wait:.0f}ש · "
                f"429: {self.rate_limited} · "
                + ", ".join(f"{name}×{count}"
                            for name, count in self.models.items()))


tally = Tally()

_dead: set[tuple[str, str]] = set()
# מפתח שגוגל דחתה לגמרי (401/403): פרויקט מושעה, חשבון שירות שנמחק,
# מפתח שבוטל. נמדד אצל המשתמש: "The bound service account is deleted or
# disabled" (ACCOUNT_STATE_INVALID) אחרי השעיית פרויקט — והשגיאה הפילה
# את כל התרגום במקום לדלג למפתח הבא. מפתח כזה יוצא מהסבב לשש שעות
REVOKE_REST = 6 * 3600
_revoked: dict[str, float] = {}


def _is_revoked(key: str) -> bool:
    return _revoked.get(key, 0.0) > time.monotonic()


def _all_revoked() -> bool:
    keys = config.GEMINI_API_KEYS
    return bool(keys) and all(_is_revoked(k) for k in keys)


REVOKED_MESSAGE = ("כל מפתחות ג'ימיני נדחו על ידי גוגל (פרויקט מושעה, מפתח "
                   "שבוטל או חשבון שירות שנמחק). בדוק עם /testkeys, מחק את "
                   "הפסולים עם /delkey והוסף מפתח תקין עם /addkey.")


def _spent(name: str) -> bool:
    """האם כל המפתחות מיצו את המודל הזה **ברגע זה**.

    [STUCK_ON_WEAK] קודם זו הייתה רשימה שהתרוקנה רק כשכל השרשרת נכשלה.
    המודל החלש כמעט תמיד ענה, ולכן היא לא התרוקנה: מכסה יומית שנגמרה
    פעם אחת השאירה את כל התרגומים על flash-lite עד להפעלה מחדש של
    השירות, גם ימים אחרי שהמכסה חזרה. עכשיו זה מחושב לפי השעון
    """
    now = time.monotonic()
    keys = config.GEMINI_API_KEYS
    return bool(keys) and all(
        (name, key) in _dead or _is_revoked(key)
        or _blocked.get((name, key), 0.0) > now
        for key in keys)


def _minute_left(name: str) -> float:
    """כמה שניות עד שהמודל חוזר, אם הוא חסום רק במכסה לדקה. אחרת 0."""
    now = time.monotonic()
    left = [_blocked[(name, key)] - now for key in config.GEMINI_API_KEYS
            if (name, key) not in _dead and _blocked.get((name, key), 0.0) > now]
    return min(left) if left and min(left) <= LONG_WAIT else 0.0


def is_weak(name: str) -> bool:
    """המודל שנשאר לסוף השרשרת: עונה תמיד, ומתרגם גרוע."""
    return bool(name) and "lite" in name


def _chain(model: str) -> list[str]:
    """שרשרת ירידה: המודל שביקשנו, ואחריו החלופות החלשות יותר."""
    options = [model]
    if model in config.GEMINI_STRONG_MODELS:
        options += [name for name in config.GEMINI_STRONG_MODELS if name != model]
        options.append(config.GEMINI_MODEL)
    else:
        options += config.GEMINI_STRONG_MODELS
    options += [config.GEMINI_FALLBACK_MODEL, config.GEMINI_LAST_RESORT_MODEL]
    seen, chain = set(), []
    for name in options:
        if name and name not in seen:
            seen.add(name)
            chain.append(name)
    return chain


def strong_ready() -> bool:
    """האם יש כרגע מודל טוב שהמכסה שלו לא נגמרה."""
    real = [_resolved.get(name, name) for name in _chain(config.GEMINI_MODEL)
            if not is_weak(name)]
    return any(name and not _spent(name) for name in real)


def _transient(message: str) -> bool:
    """האם השגיאה שווה סבב נוסף על כל השרשרת.

    ‏503 הוא "השרת עמוס, נסה שוב" — השגיאה הזמנית ביותר שיש. ובכל
    זאת הוא היה היחיד שלא קיבל סבב נוסף: התנאי בדק אם ההודעה מכילה
    "מכסה לדקה" או "עמוס", וההודעה שנבנית על 5xx היא "HTTP 503"
    בלבד. התוצאה הייתה עבודה שמתה באמצע תרגום של 1602 שורות, אחרי
    שהמשתמש כבר המתין לה חצי שעה
    """
    if "מכסה לדקה" in message or "עמוס" in message:
        return True
    # כל 5xx: עומס, תחזוקה, או כשל זמני בצד של גוגל
    return any(f"HTTP {code}" in message for code in range(500, 600))


async def _call(model: str, body: dict, *, timeout: float = 300.0,
                strong: bool = False, trace: dict | None = None) -> dict:
    """שולח את הבקשה, ויורד למודל הבא כשהנוכחי חסום או עמוס.

    כשכל המודלים חסומים במכסה לדקה, ההרצה לא נכשלת: מכסה כזו מתאפסת
    תוך דקה, ולכן ממתינים ומנסים את כל השרשרת שוב. קודם העבודה כולה
    מתה בגלל המתנה של שישים שניות.
    """
    # strong: מכסה לדקה אינה סיבה לרדת למודל החלש — היא חוזרת תוך דקה.
    # ממתינים לה, ויורדים רק כשהמכסה היומית של המודלים הטובים נגמרה
    better = [name for name in _chain(model) if not is_weak(name)]
    if strong and better and len(better) < len(_chain(model)):
        for attempt in range(1, config.GEMINI_STRONG_ROUNDS + 1):
            try:
                return await _chain_once(model, body, timeout=timeout,
                                         chain=better, trace=trace)
            except GeminiError as exc:
                if _all_revoked():
                    raise
                if not _transient(str(exc)) or attempt == config.GEMINI_STRONG_ROUNDS:
                    log.warning("המודלים הטובים לא זמינים (%s) — יורדים "
                                "למודל החלש", exc)
                    break
                wait = min(getattr(exc, "retry_after", 0.0) or 20.0,
                           GEMINI_WAIT_CAP) * (1.0 + random.random() * 0.4)
                _overloaded.clear()
                await asyncio.sleep(wait)
    for attempt in range(1, config.GEMINI_ROUNDS + 1):
        try:
            return await _chain_once(model, body, timeout=timeout, trace=trace)
        except GeminiError as exc:
            if not _transient(str(exc)) or attempt == config.GEMINI_ROUNDS:
                raise
            _overloaded.clear()
            # קודם ישנו כאן GEMINI_COOLDOWN שניות קבועות, שלא היה להן
            # שום קשר למה שגוגל ביקשה. היא מחזירה retryDelay במפורש —
            # לרוב 10 עד 25 שניות — וההמלצה הרשמית היא לכבד אותו.
            # התוצאה של השינה הקבועה: כל החלונות המקבילים נכנסו לשינה
            # באותו רגע וחזרו ביחד, וזה מה שנראה כ"תקוע על 80 אחוז
            # ואז קופץ עשר". הפיזור המקרי שובר את הצבירה הזאת
            asked = getattr(exc, "retry_after", 0.0)
            wait = min(asked or config.GEMINI_COOLDOWN, GEMINI_WAIT_CAP)
            wait *= 1.0 + random.random() * 0.4
            log.warning("כל המודלים במכסה לדקה — ממתינים %.0f שניות "
                        "(%s · סבב %d/%d)", wait,
                        f"גוגל ביקשה {asked:.0f}" if asked else "ברירת מחדל",
                        attempt, config.GEMINI_ROUNDS)
            await asyncio.sleep(wait)
    raise GeminiError("כל המודלים נכשלו")


async def _chain_once(model: str, body: dict, *, timeout: float = 300.0,
                      chain: list[str] | None = None,
                      trace: dict | None = None) -> dict:
    last_error = "לא ידוע"
    # מודל אחד שחסום רק לדקה מספיק כדי שיהיה טעם לחכות, גם אם האחרון
    # בשרשרת נפל על משהו סופי
    minute_waits: list[float] = []

    if _all_revoked():
        raise GeminiError(REVOKED_MESSAGE)
    original = body
    web = await client()
    chain = chain or _chain(model)
    now = time.monotonic()
    available = [m for m in chain if _overloaded.get(m, 0.0) <= now]
    # לחיפוש מכסה נפרדת וקטנה, משותפת לכל המודלים: אין טעם לעבור את כולם
    searching = bool(body.get("tools"))
    tried: set[str] = set()
    asked = 0
    for wanted in (available or chain):
        name = await _resolve(wanted)
        # שני שמות יכולים להיות אותו מודל (הכינוי latest)
        if not name or name in tried:
            continue
        tried.add(name)
        if _spent(name):
            left = _minute_left(name)
            if left:
                minute_waits.append(left)
            last_error = f"{name}: מכסה {'לדקה' if left else 'יומית'}"
            continue
        if searching and asked >= 2:
            break
        asked += 1
        # עותק לכל מודל: שדה שמודל אחד דחה לא נעלם גם מהבאים אחריו
        body = copy.deepcopy(original)

        # ארבעה ניסיונות קבועים לא הספיקו לסבב על שבעה מפתחות:
        # המודל ננטש לפני שחלקם בכלל נוסו. התקרה גדלה עם המאגר
        attempt, skipped = 0, 0

        def usable(key: str, name: str = name) -> bool:
            return not ((name, key) in _dead or _is_revoked(key)
                        or _blocked.get((name, key), 0.0) > time.monotonic())
        budget = max(4, (1 if searching else 2) * len(config.GEMINI_API_KEYS))
        while attempt < budget:
            global _waiting_for_key
            _waited = time.monotonic()
            _waiting_for_key += 1
            try:
                key = await _pool.wait_for_free(usable=usable)
            except AllKeysBusy:
                # המכסה נגמרה תוך כדי הסבב: הסיבה כבר רשומה, ואסור לכסות
                # אותה ב"עמוס" — זה היה שולח להמתין למכסה יומית
                if not _spent(name):
                    last_error = f"{name}: כל המפתחות עמוסים"
                break
            finally:
                _waiting_for_key -= 1
            tally.quota_wait += time.monotonic() - _waited
            if not usable(key):
                # המפתח הזה מיצה את המודל הזה; ננסה מפתח אחר. דילוג
                # אינו ניסיון — קודם הוא שרף אחד מארבעת הניסיונות
                # בלי לשלוח בקשה, והמודל ננטש אף שהיה מפתח פנוי
                skipped += 1
                if skipped > len(config.GEMINI_API_KEYS):
                    break
                continue
            attempt += 1
            _sent = time.monotonic()
            tally.calls += 1
            try:
                resp = await web.post(
                    f"{BASE}/{name}:generateContent",
                    headers={"x-goog-api-key": key}, json=body,
                    timeout=httpx.Timeout(timeout, connect=30.0),
                )
            except httpx.HTTPError as exc:
                last_error = f"רשת: {exc}"
                await asyncio.sleep(min(2 ** attempt, 15))
                continue

            tally.model_wait += time.monotonic() - _sent

            if resp.status_code == 200:
                _pool.report_ok(key)
                tally.models[name] = tally.models.get(name, 0) + 1
                if trace is not None:
                    trace["model"] = name
                return resp.json()

            text = resp.text[:400]

            if resp.status_code == 429:
                tally.rate_limited += 1
                # "limit: 0" = המודל חסום לתוכנית הזו, לא עומס רגעי
                if re.search(r"limit: 0\b", resp.text):
                    _dead.add((name, key))
                    log.warning("%s חסום עבור %s — מנסה מפתח אחר",
                                name, _pool.mask(key))
                    if all((name, other) in _dead
                           for other in config.GEMINI_API_KEYS):
                        log.warning("%s חסום בכל המפתחות — למודל הבא", name)
                        last_error = f"{name} חסום בתוכנית"
                        break
                    last_error = f"{name} חסום במפתח אחד"
                    continue

                wait = _retry_delay(resp.text)
                if searching:
                    # המכסה שנגמרה היא של החיפוש, לא של המודל עצמו
                    last_error = "מכסת החיפוש"
                    continue
                # גוגל מחזירה גם על מכסה יומית "נסה שוב בעוד 30 שניות".
                # מה שמעיד הוא שם המכסה, ולא זמן ההמתנה
                if "PerDay" in resp.text:
                    wait = max(wait, _until_reset())
                if wait > LONG_WAIT:
                    # מכסה יומית של המפתח הזה במודל הזה. המפתח עצמו
                    # עדיין טוב למודלים אחרים, אז לא מקררים אותו כולו
                    _blocked[(name, key)] = time.monotonic() + wait
                    log.warning("%s מיצה את %s ל-%.0f דקות — מנסה מפתח אחר",
                                _pool.mask(key), name, wait / 60)
                    last_error = f"{name}: מכסה יומית"
                    continue

                # הגבלת קצב לדקה, גם היא של המודל הזה בלבד. קודם המפתח
                # כולו נכנס לקירור, ולא היה אפשר לפנות בו למודל חזק אחר
                _blocked[(name, key)] = time.monotonic() + (wait or 15.0)
                if _pool.shared is not None:
                    _pool.shared.throttle(time.monotonic())
                last_error = f"{name}: מכסה לדקה"
                # קודם ישנו כאן תמיד, גם כשמפתחות אחרים עמדו פנויים.
                # wait_for_free כבר ממתין רק כשאין אף מפתח זמין
                continue

            if resp.status_code >= 500:
                # השרת של המודל עמוס. במקום להתעקש, עוברים למודל
                # הבא ומסמנים את זה כעמוס לזמן קצר
                last_error = f"{name}: HTTP {resp.status_code}"
                if attempt >= 2:
                    _overloaded[name] = time.monotonic() + OVERLOAD_REST
                    log.warning("%s עמוס — מדלגים עליו לדקה וחצי", name)
                    break
                await asyncio.sleep(2)
                continue

            if resp.status_code == 404:
                _resolved.pop(wanted, None)
                refreshed = await _resolve(wanted)
                if refreshed and refreshed != name:
                    name = refreshed
                    continue
                if wanted in config.GEMINI_STRONG_MODELS:
                    _resolved[wanted] = ""      # ברשימה אבל לא נגיש: לא חוזרים
                last_error = f"{name} לא קיים"
                break

            if (resp.status_code == 400 and "thinking" in text.lower()
                    and _drop_thinking(body)):
                # מודל שאינו מכיר את השדה מחזיר 400 "Unknown name".
                # זה לא שווה כשל: מורידים את השדה ושולחים שוב לאותו
                # מודל ואותו מפתח. אותה גישה כמו נפילת ה-cover
                # בשליחת וידאו, ששם הצילה את המסירה
                log.info("%s אינו מכיר thinkingConfig — ממשיכים בלעדיו", name)
                continue

            if resp.status_code == 403 and re.search(r"\bmodel\b", text, re.I):
                # הסירוב הוא למודל הזה, לא למפתח: שאר המודלים פתוחים בו
                _blocked[(name, key)] = time.monotonic() + REVOKE_REST
                last_error = f"{name} אינו פתוח במפתח"
                continue

            if resp.status_code in (401, 403) or (
                    resp.status_code == 400 and "API_KEY" in text.upper()):
                _revoked[key] = time.monotonic() + REVOKE_REST
                # בלי penalize: הוא גם מאט את הקצב המשותף, וזה לא 429
                _pool._until[key] = time.monotonic() + REVOKE_REST
                log.warning("מפתח %s נדחה (%d) — יוצא מהסבב לשש שעות: %s",
                            _pool.mask(key), resp.status_code,
                            " ".join(text.split())[:160])
                if _all_revoked():
                    raise GeminiError(REVOKED_MESSAGE)
                last_error = "מפתח נדחה"
                continue

            # בקשה שמודל אחד דחה (שדה, אורך, וידאו) יכולה להתקבל בבא
            # אחריו. קודם דחייה אחת כאן הפילה את הקריאה כולה
            last_error = f"Gemini HTTP {resp.status_code}: {text}"
            break

        # אם כל המפתחות מיצו את המודל הזה, אין טעם לבדוק אותו שוב
        if _spent(name):
            log.warning("כל המפתחות מיצו את %s כרגע", name)
            left = _minute_left(name)
            if left:
                minute_waits.append(left)

        log.warning("עובר למודל הבא אחרי %s", last_error)

    # ההמתנה שגוגל ביקשה עולה עם הכשל, כדי ש-_call יכבד אותה ולא
    # ינחש מספר קבוע
    if minute_waits and "מכסה לדקה" not in last_error:
        last_error += " (ויש מודל במכסה לדקה)"
    raise GeminiError(f"כל המודלים נכשלו — {last_error}",
                      retry_after=min(minute_waits, default=0.0))


def _text_of(payload: dict) -> str:
    """הטקסט שבתשובה. סובלני לכל מבנה — תשובה חריגה היא ריקה, לא קריסה.

    נמדד אצל המשתמש: "'str' object has no attribute 'get'" הפיל תרגום
    שלם באמצע. תשובה שאינה במבנה הצפוי צריכה להיחשב כישלון של אותה
    בקשה (שתנוסה שוב במפתח אחר), ולא להפיל את כל העבודה
    """
    out = []
    if not isinstance(payload, dict):
        return payload.strip() if isinstance(payload, str) else ""
    for cand in payload.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        content = cand.get("content")
        if not isinstance(content, dict):
            continue
        for part in content.get("parts") or []:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                out.append(part["text"])
            elif isinstance(part, str):
                out.append(part)
    return "".join(out).strip()


def _drop_thinking(body: dict) -> bool:
    """מוציא את thinkingConfig מהבקשה. מחזיר אם היה שם מה להוציא."""
    gen = body.get("generationConfig")
    if isinstance(gen, dict) and "thinkingConfig" in gen:
        gen.pop("thinkingConfig", None)
        return True
    return False


def _video_part(clip: bytes) -> list[dict]:
    """השדות אומתו מול סכמת ה-API הרשמית (discovery v1beta).

    STATIC במפורש: gemini-helium בוחר אחרת בעצמו איך לצפות, ואנחנו צריכים
    שכל שנייה בקטע תיכנס, כי לכל שנייה יש שורה"""
    if not clip:
        return []
    import base64
    return [{"inlineData": {"mimeType": "video/mp4",
                            "data": base64.b64encode(clip).decode()},
             "mediaProcessing": "STATIC"}]


async def ask_json(system: str, user: str, *, schema: dict | None = None,
                   model: str | None = None, temperature: float = 0.2,
                   thinking: str | None = None, strong: bool = False,
                   trace: dict | None = None, clip: bytes = b"") -> object:
    """שאלה שהתשובה שלה חייבת להיות JSON תקין.

    clip: קטע וידאו קצר (mp4) שמצורף לפני השאלה.
    strong: לא לרדת למודל החלש בגלל מכסה לדקה. trace["model"] — מי ענה"""
    gen: dict = {"temperature": temperature, "response_mime_type": "application/json",
                 "maxOutputTokens": 65536}
    if schema:
        gen["response_schema"] = schema
    # רמת החשיבה. נמדד אצל המשתמש: 23 קריאות התאמת מגדר ו-1430 שניות
    # המתנה למודל, כלומר 62 שניות לקריאה — על משימה שכל כולה "קבע אל
    # מי פונים בשורה והחזר JSON". בכל מודלי Flash ו-Pro החשיבה דלוקה
    # כברירת מחדל, ואסימוני החשיבה נספרים כפלט. התיעוד של גוגל ממליץ
    # להנמיך את thinking_level כדי לקצר זמן ועלות, ולא לחתוך את
    # maxOutputTokens — חיתוך כזה מחזיר תשובה קטועה.
    #
    # שם השדה אומת מול ה-SDK הרשמי של גוגל ולא מול בלוג:
    #   GenerateContentConfig.thinking_config -> thinkingConfig
    #   ThinkingConfig.thinking_level         -> thinkingLevel
    #   ThinkingLevel: MINIMAL / LOW / MEDIUM / HIGH
    # רמת חשיבה לכל קריאה, ולא רק גלובלית: מעבר המגדר דורש הסקה
    # (מי מדבר אל מי) ונפגע קשות מחשיבה נמוכה, בעוד שאר הקריאות
    # לא. נמדד על אותו סרט: במעבר ל-3.8-flash עם LOW צורות הזכר
    # עלו מ-52 ל-76 בעוד שתי הדמויות נשים
    level = config.GEMINI_THINKING if thinking is None else thinking
    if level:
        gen["thinkingConfig"] = {"thinkingLevel": level}
    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": _video_part(clip) + [{"text": user}]}],
        "generationConfig": gen,
    }
    for attempt in range(2):
        payload = await _call(model or config.GEMINI_MODEL, body,
                              strong=strong, trace=trace)
        parsed = _loose_json(_text_of(payload))
        if parsed is not None:
            return parsed
        log.warning("התקבל JSON לא תקין, מנסה שוב (%d)", attempt + 1)
    raise GeminiError("לא התקבל JSON תקין מ-Gemini")


# מתי מכסת החיפוש נגמרה לאחרונה. למכסת החיפוש של ג'מיני יש מונה נפרד
# וקטן, וכשהיא אוזלת כל קריאת חקר משלמת את תקרת הזמן המלאה לפני
# שהיא מוותרת ועוברת למסלול המהיר. בשלב עם כמה קריאות זה מצטבר לדקות
# שנשרפות על ניסיון שידוע מראש שייכשל
_search_down_until = 0.0


# שער לקריאות מחוברות-חיפוש בלבד. המפסק למטה נסגר רק אחרי שקריאה
# חוזרת, ובירי מקבילי כולן כבר באוויר עד אז — ואז 65 מתוך 69 חוזרות
# עם 429 אף שהמפסק "עובד". השער מחזיק מעטות באוויר כדי שלכישלון
# הראשון יהיה זמן לסגור אותו בפני השאר
_search_gate = asyncio.Semaphore(max(1, config.SEARCH_PARALLEL))


def _search_usable() -> bool:
    return time.monotonic() >= _search_down_until


def _search_failed(reason: str) -> None:
    global _search_down_until
    _search_down_until = time.monotonic() + config.SEARCH_REST
    log.warning("חיפוש גוגל לא זמין (%s) — מדלגים עליו ל-%.0f דקות",
                reason, config.SEARCH_REST / 60)


async def research(system: str, user: str, *, grounded: bool = True) -> str:
    """מעבר חקר מחובר לחיפוש Google — לשמות, מונחים, ציטוטים ומושגים.

    לחיפוש יש מכסה חינמית נפרדת וקטנה. כשהיא נגמרת אנחנו חוזרים על אותה
    שאלה בלי החיפוש: אימות עובדתי של שמות אובד, אבל מיפוי הדוברים
    והמגדרים — החלק שמחזיק את כל דיוק התרגום — עדיין נוצר.
    """
    base = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"temperature": 0.1, "maxOutputTokens": 8192},
    }
    with_search = {**base, "tools": [{"google_search": {}}]}

    # חיפוש מאט מאוד — המודל יוצא לרשת וממתין. חלק מהמעברים לא צריכים
    # אותו בכלל, ואז מדלגים ישר על הניסיון האיטי
    want_search = grounded and _search_usable()
    attempts = [(with_search, "עם חיפוש")] if want_search else []
    attempts.append((base, "בלי חיפוש"))

    # המעבר הזה לא קריטי לתרגום, ולכן הוא לא מחזיק את התור יותר מדי זמן
    async def run(plan) -> str:
        for body, label in plan:
            try:
                text = _text_of(await asyncio.wait_for(
                    _call(config.GEMINI_MODEL, body),
                    timeout=config.RESEARCH_TIMEOUT))
                if text:
                    return text
                log.warning("החקר %s חזר ריק", label)
            except asyncio.TimeoutError:
                log.warning("החקר %s עבר את תקרת הזמן (%ds)",
                            label, config.RESEARCH_TIMEOUT)
                if body is with_search:
                    _search_failed("תקרת זמן")
            except GeminiError as exc:
                log.warning("החקר %s נכשל: %s", label, exc)
                if body is with_search:
                    _search_failed(str(exc)[:60])
        log.warning("ממשיכים בלי מסמך הנחיות")
        return ""

    if not want_search:
        return await run(attempts)
    async with _search_gate:
        # נבדק שוב בתוך השער: בזמן ההמתנה קריאה אחרת עשויה כבר
        # להיתקל ב-429 ולסגור את המפסק, ואז אין טעם לנסות בכלל
        if not _search_usable():
            log.info("המפסק נסגר בזמן ההמתנה — מדלגים על החיפוש")
            return await run(attempts[1:])
        return await run(attempts)


async def transcribe_audio(path, language_hint: str = "") -> dict | None:
    """תמלול אודיו ב-Gemini, כגיבוי לכישלון של Groq.

    נמדד מול אודיו עם זמנים ידועים: הסטייה כאן היא כשתי עשיריות שנייה,
    לעומת מאית אצל Whisper. לכן זה לא המסלול הראשי אלא רשת ביטחון —
    עדיף תמלול עם תזמון בינוני על פני חור בכתוביות. דיוק התזמונים
    משתפר אחר כך בהקשבה החוזרת ובהצמדה לדיבור.
    """
    import base64
    from pathlib import Path as _Path

    data = _Path(path).read_bytes()
    if len(data) > 18 * 1024 * 1024:
        log.warning("הקטע גדול מדי לתמלול ב-Gemini")
        return None

    hint = f" שפת המקור היא {language_hint}." if language_hint else ""
    body = {
        "contents": [{"role": "user", "parts": [
            {"inline_data": {"mime_type": "audio/flac",
                             "data": base64.b64encode(data).decode()}},
            {"text": "תמלל את האודיו בשפת המקור שלו, בלי לתרגם." + hint +
                     ' החזר JSON: {"segments":[{"start":<שניות>,"end":<שניות>,'
                     '"text":"..."}]} עם חותמות זמן מדויקות ככל האפשר, '
                     "ובלי להמציא טקסט בקטעים שאין בהם דיבור."},
        ]}],
        "generationConfig": {"temperature": 0, "response_mime_type": "application/json"},
    }

    try:
        payload = await _call(config.GEMINI_MODEL, body, timeout=600.0)
    except GeminiError as exc:
        log.warning("התמלול ב-Gemini נכשל: %s", exc)
        return None

    parsed = _loose_json(_text_of(payload))
    items = parsed.get("segments") if isinstance(parsed, dict) else parsed
    segments = []
    for item in items or []:
        if not isinstance(item, dict) or not str(item.get("text", "")).strip():
            continue
        try:
            segments.append({
                "start": float(item["start"]),
                "end": float(item.get("end", item["start"])),
                "text": str(item["text"]).strip(),
            })
        except (KeyError, TypeError, ValueError):
            continue

    if not segments:
        return None
    log.info("Gemini תמלל %d סגמנטים כגיבוי", len(segments))
    return {"segments": segments, "words": [], "language": language_hint or ""}


def _loose_json(raw: str):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    fenced = re.search(r"```(?:json)?\s*(.+?)```", raw, re.S)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except json.JSONDecodeError:
            pass
    for opener, closer in (("[", "]"), ("{", "}")):
        i, j = raw.find(opener), raw.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(raw[i:j + 1])
            except json.JSONDecodeError:
                continue
    return None
