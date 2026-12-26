"""ניהול חשבונות ההורדה מתוך הבוט, למנהל בלבד.

טלגרם מגבילה מהירות לכל חשבון בנפרד, ולכן כל חשבון שמוסיפים כאן הוא
עוד נתיב הורדה: swarm מחלק ביניהם את החלקים של אותו קובץ.

חיבור חשבון: מספר טלפון ← קוד ← סיסמת אימות דו־שלבי אם יש. הקוד מוקש
בכפתורים ולא נכתב כהודעה, כי טלגרם מבטלת קוד שנשלח בתוך צ'אט. הודעות
עם מספר הטלפון ועם הסיסמה נמחקות מיד.

הסשנים נשמרים ב-accounts.json (הרשאות 0600, מחוץ לגיט). הם לא מוצגים
ולא נכתבים ללוג: מי שמחזיק סשן מחזיק את החשבון.

חשבון שנוסף משמש להורדה בלבד. ההעלאה נשארת ב-Premium: חשבון רגיל נמדד
ב-1.2MB/s בהעלאה, וחבר רגיל בערוץ האחסון ממילא אינו רשאי לפרסם בו.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from telethon.tl import functions

from . import allowlist, botapi, config, localbot, swarm

log = logging.getLogger(__name__)

PATH = Path(config.__file__).resolve().parent.parent / "accounts.json"
LOGIN_TTL = 300          # שניות עד שחיבור שננטש באמצע מתבטל
VIEW_TIMEOUT = 15        # חשבון שלא ענה עד אז לא מעכב את ההורדה


@dataclass
class Account:
    id: int
    name: str
    phone: str = ""                 # מוסתר, לתצוגה בלבד
    session: str = field(default="", repr=False)
    enabled: bool = True
    premium: bool = False
    # מכאן — מצב חי, לא נשמר
    client: object = field(default=None, repr=False)
    status: str = "עוד לא התחבר"
    joined: bool = False
    checked: bool = True            # False = עוד לא שאלנו אם הוא בערוץ
    posts: bool = True              # רשאי להעלות לערוץ האחסון
    rest_until: float = 0.0
    last_mb: float = 0.0
    last_rate: float = 0.0

    def resting(self, seconds: float, premium: bool) -> None:
        self.rest_until = max(self.rest_until, time.monotonic() + seconds)

    def moved(self, got: int, spent: float) -> None:
        self.last_mb = got / 1048576
        self.last_rate = self.last_mb / max(0.1, spent)


_extra: dict[int, Account] = {}
# הראשי והרגיל מה-.env. הם לא מנוהלים כאן, רק מוצגים ומשתתפים
_fixed: dict[int, Account] = {}
_tasks: set = set()


# ---------------------------------------------------------------- קובץ
def load() -> None:
    try:
        rows = json.loads(PATH.read_text(encoding="utf-8"))
        found = {int(r["id"]): Account(
            id=int(r["id"]), name=str(r.get("name") or r["id"]),
            phone=str(r.get("phone") or ""), session=str(r["session"]),
            enabled=bool(r.get("enabled", True)),
            premium=bool(r.get("premium"))) for r in rows}
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # שומרים בצד: השמירה הבאה הייתה דורסת סשנים שאולי ניתנים להצלה
        log.error("accounts.json לא נקרא (%s) — נשמר בצד", type(exc).__name__)
        try:
            PATH.replace(PATH.with_suffix(".bad"))
        except OSError:
            pass
        return
    _extra.clear()
    _extra.update(found)


def _save() -> None:
    rows = [{"id": a.id, "name": a.name, "phone": a.phone,
             "session": a.session, "enabled": a.enabled,
             "premium": a.premium} for a in _extra.values()]
    tmp = PATH.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    # נוצר מראש ב-0600, כדי שלא יהיה רגע שבו הסשן קריא לאחרים
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    tmp.replace(PATH)


# ---------------------------------------------------------------- חיבור
def _client(session: str = "", *, updates: bool = False) -> TelegramClient:
    return TelegramClient(StringSession(session), config.TG_API_ID,
                          config.TG_API_HASH, receive_updates=updates,
                          device_model="ZovexSub", app_version="1.0")


async def _quit(client) -> None:
    if client is None:
        return
    botapi._storage.pop(id(client), None)
    try:
        await asyncio.wait_for(client.disconnect(), 10)
    except Exception as exc:  # noqa: BLE001
        log.debug("ניתוק: %s", exc)


async def _connect(acc: Account) -> bool:
    """מחבר חשבון שמור. כשל נרשם במצב שלו ואינו נזרק."""
    await _quit(acc.client)
    acc.client, acc.joined = None, False
    client = None
    try:
        client = _client(acc.session)
        await asyncio.wait_for(client.connect(), 30)
        me = await asyncio.wait_for(client.get_me(), 30)
        if me is None:
            acc.status = "🔌 נותק מטלגרם — צריך לחבר מחדש"
            await _quit(client)
            return False
    except Exception as exc:  # noqa: BLE001 — חשבון שבור לא מפיל את הבוט
        acc.status = f"❌ לא התחבר ({type(exc).__name__})"
        log.warning("חשבון %s לא התחבר: %s", acc.id, type(exc).__name__)
        await _quit(client)
        return False
    acc.client = client
    acc.premium = bool(getattr(me, "premium", False))
    acc.status = "מחובר"
    await _join(acc)
    log.info("חשבון הורדה מחובר: %s (id=%s) · Premium: %s · ערוץ אחסון: %s",
             acc.name, acc.id, "כן" if acc.premium else "לא",
             "כן" if acc.joined else "לא")
    return True


async def _invite() -> str:
    """קישור הזמנה חד־פעמי לערוץ האחסון, מהחשבון הראשי או מהבוט."""
    main = botapi.premium()
    try:
        where = await botapi.storage(main) if main else None
        if where is not None:
            made = await main(functions.messages.ExportChatInviteRequest(
                peer=where, usage_limit=1, expire_date=int(time.time()) + 3600))
            return made.link
    except Exception as exc:  # noqa: BLE001
        log.info("החשבון הראשי לא יצר הזמנה (%s) — מנסה בבוט",
                 type(exc).__name__)
    made = await localbot.call("createChatInviteLink", read=30.0,
                               chat_id=str(config.STORAGE_CHAT), member_limit=1,
                               expire_date=int(time.time()) + 3600)
    return made.get("invite_link") or ""


async def _join(acc: Account) -> None:
    """מוודא שהחשבון רואה את ערוץ האחסון, ומצרף אותו אם לא."""
    acc.joined = False
    if not config.STORAGE_CHAT or acc.client is None:
        return
    try:
        acc.joined = await botapi.storage(acc.client) is not None
    except Exception as exc:  # noqa: BLE001 — עוד לא חבר: מצרפים
        log.info("חשבון %s עוד לא בערוץ (%s)", acc.id, type(exc).__name__)
    if acc.joined:
        return
    try:
        name = str(config.STORAGE_CHAT)
        if name.lstrip("-").isdigit():
            found = re.search(r"(?:\+|joinchat/)([\w-]+)", await _invite())
            if not found:
                raise RuntimeError("לא נוצר קישור הזמנה")
            await acc.client(functions.messages.ImportChatInviteRequest(
                found.group(1)))
        else:
            await acc.client(functions.channels.JoinChannelRequest(name))
    except errors.UserAlreadyParticipantError:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("חשבון %s לא צורף לערוץ האחסון (%s: %s)", acc.id,
                    type(exc).__name__, exc)
        return
    try:
        acc.joined = await botapi.storage(acc.client) is not None
    except Exception as exc:  # noqa: BLE001
        log.warning("ערוץ האחסון לא נפתר לחשבון %s: %s", acc.id, exc)


async def admit(client) -> bool:
    """[ADMIT] מוודא שחשבון קבוע (מה-.env) בערוץ האחסון, ומצרף אותו אם לא.

    נמדד אצל המשתמש: החשבון שמעלה הוחלף, החדש לא היה בערוץ, וכל סרט מעל
    2GB נכשל בסוף הצריבה בלי שאף אחד ידע מראש
    """
    if client is None:
        return False
    probe = Account(id=0, name="ראשי", client=client)
    await _join(probe)
    return probe.joined


async def can_post(client) -> bool:
    """האם החשבון רשאי לפרסם בערוץ האחסון. נבדק לפני שמעלים ג'יגות לשווא."""
    try:
        where = await botapi.storage(client)
        if where is None:
            return False
        chat = await client.get_entity(where)
        if not getattr(chat, "broadcast", False):
            return True                          # בקבוצה כל חבר כותב
        mine = await client.get_permissions(where, "me")
        return bool(mine.is_creator or mine.post_messages)
    except (errors.UserNotParticipantError, errors.ChannelPrivateError,
            errors.ChatAdminRequiredError):
        return False
    except Exception as exc:  # noqa: BLE001 — ספק: שההעלאה עצמה תכריע
        log.info("הרשאת הפרסום לא נבדקה (%s)", type(exc).__name__)
        return True


def spares(client=None) -> list[Account]:
    """חשבונות Premium נוספים שיכולים להעלות כשהראשי לא יכול. חשבון רגיל
    אינו עוזר: התקרה שלו זהה לזו של הבוט, והבוט מהיר ממנו"""
    return [a for a in _live()
            if a.premium and a.joined and a.client is not client]


async def upload_order(user, which: str, size: int) -> list[tuple]:
    """[(חשבון, שם)] לפי הסדר שבו מנסים להעלות.

    [REAL_PREMIUM] "הראשי" הוא תפקיד, לא מנוי. נמדד אצל המשתמש: הסשן הראשי
    הוחלף בחשבון בלי Premium, והבוט המשיך להעלות דרכו כאילו יש לו. מי שיש
    לו מנוי בפועל קודם; בלי מנוי מנסים רק קובץ שטלגרם בכלל תקבל ממנו
    """
    extra = [(a.client, a.name) for a in spares(user)]
    try:
        mine = next((a for a in await _fixed_accounts() if a.client is user), None)
    except Exception as exc:  # noqa: BLE001
        log.info("המנוי של החשבון הראשי לא נבדק: %s", exc)
        mine = None
    if mine is None or mine.premium:
        return [(user, which), *extra]
    if extra and size > config.LITE_UPLOAD_MAX:
        return extra
    return [*extra, (user, which)]


async def check_fixed() -> None:
    """בודק באמת אם החשבונות הקבועים בערוץ האחסון.

    נמדד אצל המשתמש: החשבון הנוסף הוצג "לא בערוץ האחסון" כשהוא מנהל שם,
    פשוט כי איש לא שאל. רק הראשי נבדק
    """
    async def one(acc: Account) -> None:
        acc.joined = await admit(acc.client)
        acc.posts = acc.joined and await can_post(acc.client)
        acc.checked = True
    await asyncio.gather(*(one(a) for a in await _fixed_accounts()),
                         return_exceptions=True)


_warned_at = float("-inf")
_uploads = ""                       # שם החשבון שיעלה, לתצוגה


async def check_delivery(force: bool = False) -> str:
    """בודק שיש חשבון שיכול להעלות סרט גדול, ומזהיר את המנהל אם אין.

    נקרא בעלייה ולפני כל צריבה. מחזיר את הבעיה, או ריק כשהכול תקין
    """
    global _warned_at, _uploads
    main = botapi.premium()
    if main is None or not config.STORAGE_CHAT:
        return ""
    known = next(iter(await _fixed_accounts()), None)
    inside = await admit(main)
    posts = inside and await can_post(main)
    if known is not None:
        known.joined, known.posts, known.checked = inside, posts, True
    paid = known is None or known.premium
    if posts and paid:
        _uploads = known.name if known else ""
        return ""
    for acc in spares(main):
        acc.posts = await can_post(acc.client)
        if acc.posts:
            _uploads = acc.name
            return ""
    _uploads = ""
    name = localbot.escape(known.name if known else "הראשי")
    text = (f"⚠️ <b>סרט מעל 2GB לא יישלח כרגע</b>\n\nהחשבון <b>{name}</b> "
            f"(מזהה <code>{known.id if known else '?'}</code>) "
            + ("הוא בלי Premium, וטלגרם מגבילה אותו ל־2GB." if not paid else
               "נמצא בערוץ האחסון, אבל בלי הרשאה לפרסם בו."
               if inside else "לא נמצא בערוץ האחסון.")
            + "\n\nבערוץ האחסון: מנהלים ← הוספת מנהל ← "
            + ("החשבון הזה" if paid else "חשבון Premium שמחובר ב־/accounts")
            + ", עם הרשאת <b>פרסום הודעות</b>. אין צורך להפעיל את הבוט מחדש.\n\n"
              "סרטים שייצרבו בינתיים יישמרו, ואפשר לשלוח אותם אחר כך "
              "מ־/unsent")
    log.error("אין חשבון שיכול להעלות לערוץ האחסון (בערוץ: %s, מפרסם: %s)",
              inside, posts)
    owner = allowlist.owner()
    if owner and (force or time.monotonic() - _warned_at > 3600):
        _warned_at = time.monotonic()
        await localbot.say(owner, text)
    return text


async def start() -> None:
    """מחבר את כל החשבונות השמורים. רץ ברקע, הבוט לא מחכה לו."""
    load()
    await asyncio.gather(*(_connect(a) for a in _extra.values() if a.enabled),
                         return_exceptions=True)
    try:
        await check_fixed()
        await check_delivery()
    except Exception as exc:  # noqa: BLE001 — בדיקה, לא תנאי לעלייה
        log.warning("בדיקת ערוץ האחסון נכשלה: %s", exc)


# ---------------------------------------------------------------- הורדה
async def _fixed_accounts() -> list[Account]:
    out = []
    for client, which in ((botapi.premium(), "ראשי"), (botapi.lite(), "נוסף")):
        if client is None:
            continue
        known = _fixed.get(id(client))
        if known is None:
            me = await client.get_me()
            known = Account(id=me.id, name=f"{_name_of(me)} ({which})",
                            premium=bool(getattr(me, "premium", False)),
                            phone=mask(f"+{getattr(me, 'phone', '') or ''}"),
                            client=client, status="מחובר", checked=False)
            _fixed[id(client)] = known
        known.joined = known.joined or id(client) in botapi._storage
        if known.id not in {a.id for a in out}:
            out.append(known)
    return out


def _live() -> list[Account]:
    return [a for a in _extra.values() if a.enabled and a.client is not None]


def ready() -> bool:
    """האם יש חשבון נוסף שיכול לעזור בהורדה מערוץ האחסון."""
    return any(a.joined for a in _live())


async def views(fetch) -> list[swarm.Source]:
    """ההודעה כפי שכל חשבון רואה אותה. ‏fetch(client) מחזיר הודעה או None.

    כל חשבון חייב לקרוא אותה בעצמו: ההרשאה לקובץ היא לכל חשבון בנפרד.
    """
    async def one(acc: Account):
        try:
            if not acc.client.is_connected():
                await asyncio.wait_for(acc.client.connect(), 10)
            message = await asyncio.wait_for(fetch(acc.client), VIEW_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 — חשבון אחד פחות, לא כשל
            log.info("חשבון %s לא משתתף (%s: %s)", acc.id,
                     type(exc).__name__, exc)
            return None
        media = getattr(message, "media", None)
        return swarm.Source(acc.client, media, acc.name, acc) if media else None

    try:
        crew = await _fixed_accounts()
    except Exception as exc:  # noqa: BLE001
        log.info("החשבון הראשי לא ענה: %s", exc)
        crew = []
    seen = {a.id for a in crew}
    crew += [a for a in _live() if a.id not in seen]
    # מי שבהמתנה ארוכה אינו נפתח לחינם
    crew = [a for a in crew if a.rest_until - time.monotonic() < 60]
    found = await asyncio.gather(*(one(a) for a in crew))
    return swarm.matching([s for s in found if s])


async def storage_views(message_id: int) -> list[swarm.Source]:
    async def fetch(client):
        where = await botapi.storage(client)
        return (await client.get_messages(where, ids=message_id)
                if where is not None else None)
    return await views(fetch)


# ---------------------------------------------------------------- תצוגה
def _name_of(me) -> str:
    return (getattr(me, "first_name", "") or getattr(me, "username", "")
            or str(me.id))[:30]


def mask(phone: str) -> str:
    return f"{phone[:4]}…{phone[-3:]}" if len(phone) > 8 else "…"


def _line(acc: Account) -> str:
    wait = acc.rest_until - time.monotonic()
    if not acc.enabled:
        state = "⏸️ מושבת"
    elif acc.client is None:
        state = acc.status
    elif not acc.joined and not acc.checked:
        state = "❔ עוד לא נבדק — לחץ 🔄 בדיקה"
    elif not acc.joined:
        state = "⚠️ לא בערוץ האחסון"
    elif wait > 0:
        state = f"⏳ טלגרם האטה, עוד {wait:.0f} שנ'"
    elif not acc.posts and acc.premium:
        state = "⚠️ מוריד, אבל בלי הרשאת פרסום בערוץ — לא מעלה"
    else:
        state = "✅ מוכן"
    text = (f"{'⭐ ' if acc.premium else ''}<b>{localbot.escape(acc.name)}</b>"
            f"{' · ' + acc.phone if acc.phone else ''}\n   {state}")
    if acc.last_rate:
        text += (f"\n   הורדה אחרונה: {acc.last_mb:.0f}MB · "
                 f"{acc.last_rate:.1f}MB/s")
    return text


async def screen(note: str = "") -> tuple[str, str]:
    try:
        fixed = await _fixed_accounts()
    except Exception:  # noqa: BLE001
        fixed = []
    everyone = fixed + list(_extra.values())
    usable = sum(1 for a in fixed + _live() if a.joined)
    text = ((note + "\n\n" if note else "")
            + f"<b>👤 חשבונות מחוברים</b> — {usable} מתוך {len(everyone)} "
              "מוכנים להורדה\n\n"
            + "\n".join(_line(a) for a in everyone)
            + "\n\nכל קובץ מתחלק בין כל החשבונות המוכנים. ⭐ = Premium.")
    rows = [[(f"⚙️ {a.name}", f"acc:view:{a.id}")] for a in _extra.values()]
    rows.append([("➕ הוספת חשבון", "acc:add"), ("🔄 בדיקה", "acc:check")])
    rows.append([("✖️ סגירה", "acc:close")])
    return text, localbot.keyboard(rows)


def _card(acc: Account, note: str = "") -> tuple[str, str]:
    rows = [[("⏸️ השבתה" if acc.enabled else "▶️ הפעלה", f"acc:flip:{acc.id}"),
             ("🔄 חיבור מחדש", f"acc:again:{acc.id}")],
            [("🗑️ הסרה", f"acc:ask:{acc.id}"), ("↩️ חזרה", "acc:list")]]
    return (note + "\n\n" if note else "") + _line(acc), localbot.keyboard(rows)


async def open_menu(chat) -> None:
    text, buttons = await screen()
    await localbot.say(chat, text, buttons=buttons)


# ---------------------------------------------------------------- התחברות
@dataclass
class _Login:
    chat: int
    message_id: int
    stage: str = "phone"            # phone → code → password
    client: object = field(default=None, repr=False)
    phone: str = field(default="", repr=False)
    hash: str = field(default="", repr=False)
    digits: str = field(default="", repr=False)
    length: int = 5
    where: str = ""
    busy: bool = False
    painting: bool = False
    since: float = field(default_factory=time.monotonic)


_login: _Login | None = None
_CANCEL = localbot.keyboard([[("✖️ ביטול", "acc:cancel")]])


def _spawn(coro) -> None:
    async def free():
        localbot.PUMP.set(False)
        await coro
    task = asyncio.ensure_future(free())
    _tasks.add(task)

    def ended(done) -> None:
        _tasks.discard(done)
        if not done.cancelled() and done.exception():
            log.error("ניהול חשבונות: %s", type(done.exception()).__name__)
    task.add_done_callback(ended)


async def _show(state: _Login, text: str, buttons: str = _CANCEL) -> None:
    await localbot.edit(state.chat, state.message_id, text, buttons=buttons)


async def _end(state: _Login, note: str) -> None:
    """סוגר התחברות. ‏note מוצג מעל רשימת החשבונות."""
    global _login
    client, state.client = state.client, None
    await _quit(client)
    if _login is not state:
        return                      # כבר נסגר; לא דורסים את המסך
    _login = None
    text, buttons = await screen(note)
    await _show(state, text, buttons)


async def _expire(state: _Login) -> None:
    while _login is state:
        left = state.since + LOGIN_TTL - time.monotonic()
        if left <= 0:
            await _end(state, "⌛ החיבור בוטל כי עבר יותר מדי זמן.")
            return
        await asyncio.sleep(left)


async def _begin(chat: int, message_id: int) -> None:
    global _login
    if _login is not None:
        old, _login = _login, None
        await _quit(old.client)
    state = _login = _Login(chat, message_id)
    _spawn(_expire(state))
    await _show(state, "<b>➕ הוספת חשבון</b>\n\n"
                       "שלח את מספר הטלפון של החשבון, למשל "
                       "<code>+972501234567</code>\n\n"
                       "ההודעה עם המספר תימחק מיד.")


def clean_phone(text: str) -> str:
    """מספר בינלאומי, או ריק כשההודעה אינה מספר טלפון."""
    raw = re.sub(r"[\s\-().\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    if re.fullmatch(r"05\d{8}", raw):
        return "+972" + raw[1:]
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    return ("+" + raw.lstrip("+")) if re.fullmatch(r"\+?[1-9]\d{7,14}", raw) \
        else ""


async def take_text(message: dict) -> bool:
    """מספר טלפון או סיסמה שהמנהל שלח באמצע חיבור. מחזיר אם נקלט."""
    state = _login
    who = (message.get("from") or {}).get("id")
    chat = (message.get("chat") or {}).get("id")
    text = message.get("text") or ""
    if (state is None or not who or who != allowlist.owner()
            or chat != state.chat or not text or text.startswith("/acc")):
        return False
    if state.stage == "phone":
        phone = clean_phone(text)
        if not phone or state.busy:
            return False
        await _erase(chat, message.get("message_id") or 0)
        state.busy, state.phone = True, phone
        _spawn(_send_code(state))
        return True
    if state.stage == "password" and not state.busy:
        await _erase(chat, message.get("message_id") or 0)
        state.busy = True
        _spawn(_password(state, text))
        return True
    return False


async def _erase(chat, message_id: int) -> None:
    try:
        await localbot.call("deleteMessage", read=30.0, chat_id=chat,
                            message_id=message_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("ההודעה לא נמחקה: %s", type(exc).__name__)
        await localbot.say(chat, "⚠️ לא הצלחתי למחוק את ההודעה — "
                                 "מחק אותה ידנית")


def _reason(exc: BaseException) -> str:
    if isinstance(exc, errors.FloodWaitError):
        return (f"טלגרם חוסמת ניסיונות חיבור למספר הזה לעוד "
                f"{exc.seconds // 60 + 1} דקות.")
    known = {
        "PhoneNumberInvalidError": "מספר הטלפון לא תקין.",
        "PhoneNumberBannedError": "המספר הזה חסום בטלגרם.",
        "PhoneNumberUnoccupiedError": "אין חשבון טלגרם על המספר הזה.",
        "PhoneCodeExpiredError": "הקוד פג. התחל מחדש כדי לקבל קוד חדש.",
        "TimeoutError": "טלגרם לא ענתה בזמן.",
    }
    return known.get(type(exc).__name__, f"שגיאה: {type(exc).__name__}")


async def _send_code(state: _Login) -> None:
    try:
        await _show(state, "📨 מבקש קוד מטלגרם…")
        state.client = _client(updates=True)
        await asyncio.wait_for(state.client.connect(), 30)
        sent = await asyncio.wait_for(
            state.client.send_code_request(state.phone), 60)
    except Exception as exc:  # noqa: BLE001
        log.warning("בקשת קוד נכשלה: %s", type(exc).__name__)
        await _end(state, f"❌ {_reason(exc)}")
        return
    if _login is not state:         # בוטל בזמן ההמתנה
        await _quit(state.client)
        return
    state.hash = sent.phone_code_hash
    state.length = int(getattr(sent.type, "length", 0) or 5)
    kind = type(sent.type).__name__
    state.where = ("באפליקציית טלגרם של אותו חשבון, בצ'אט Telegram"
                   if kind.endswith("App") else
                   "ב-SMS" if "Sms" in kind else
                   "בשיחת טלפון" if "Call" in kind else "במייל של החשבון"
                   if "Email" in kind else "מטלגרם")
    state.stage, state.busy, state.digits = "code", False, ""
    state.since = time.monotonic()
    await _show(state, *_pad(state))


def _pad(state: _Login, note: str = "") -> tuple[str, str]:
    dots = " ".join("●" if i < len(state.digits) else "○"
                    for i in range(state.length))
    text = ((note + "\n\n" if note else "")
            + f"<b>🔢 הקש את הקוד</b>\n\nהקוד נשלח {state.where}.\n"
              "הקש אותו <b>בכפתורים כאן</b>. אל תכתוב ואל תעביר אותו "
              f"בהודעה — טלגרם מבטלת קוד שנשלח בצ'אט.\n\n{dots}")
    rows = [[(d, f"acc:d:{d}") for d in line] for line in ("123", "456", "789")]
    rows.append([("⌫", "acc:d:x"), ("0", "acc:d:0"), ("✖️", "acc:cancel")])
    return text, localbot.keyboard(rows)


async def _paint(state: _Login) -> None:
    """מצייר את הספרות. הקשות מהירות מתאחדות לעריכה אחת."""
    if state.painting:
        return
    state.painting = True
    try:
        shown = None
        while (_login is state and state.stage == "code" and not state.busy
               and shown != len(state.digits)):
            shown = len(state.digits)
            await _show(state, *_pad(state))
    finally:
        state.painting = False


def _digit(state: _Login, key: str) -> None:
    if state.stage != "code" or state.busy:
        return
    if key == "x":
        state.digits = state.digits[:-1]
    elif key.isdigit() and len(state.digits) < state.length:
        state.digits += key
    if len(state.digits) >= state.length:
        state.busy = True
        _spawn(_submit(state))
    else:
        _spawn(_paint(state))


async def _submit(state: _Login) -> None:
    code, state.digits = state.digits, ""
    client = state.client
    try:
        await _show(state, "🔐 בודק את הקוד…")
        await asyncio.wait_for(client.sign_in(
            state.phone, code, phone_code_hash=state.hash), 60)
    except errors.SessionPasswordNeededError:
        state.stage, state.busy = "password", False
        state.since = time.monotonic()
        await _show(state, "<b>🔒 אימות דו־שלבי</b>\n\nלחשבון הזה יש סיסמה. "
                           "שלח אותה עכשיו — ההודעה תימחק מיד והסיסמה "
                           "לא נשמרת.")
        return
    except errors.PhoneCodeInvalidError:
        state.busy = False
        await _show(state, *_pad(state, "❌ הקוד לא נכון, נסה שוב."))
        return
    except Exception as exc:  # noqa: BLE001
        await _end(state, f"❌ {_reason(exc)}")
        return
    await _finish(state, client)


async def _password(state: _Login, password: str) -> None:
    client = state.client
    try:
        await _show(state, "🔐 בודק את הסיסמה…")
        await asyncio.wait_for(client.sign_in(password=password), 60)
    except errors.PasswordHashInvalidError:
        state.busy = False
        await _show(state, "❌ הסיסמה לא נכונה. שלח אותה שוב.")
        return
    except Exception as exc:  # noqa: BLE001
        await _end(state, f"❌ {_reason(exc)}")
        return
    await _finish(state, client)


async def _finish(state: _Login, client) -> None:
    if _login is not state:
        # בוטל בזמן הבדיקה: לא משאירים בטלגרם חיבור שאיש לא ביקש
        await _revoke(client)
        return
    try:
        me = await client.get_me()
        if me.id in {a.id for a in await _fixed_accounts()}:
            await _revoke(client)
            await _end(state, "ℹ️ החשבון הזה כבר מחובר לבוט דרך השרת.")
            return
        old = _extra.get(me.id)
        acc = Account(id=me.id, name=_name_of(me), phone=mask(state.phone),
                      session=client.session.save(),
                      premium=bool(getattr(me, "premium", False)))
        _extra[me.id] = acc
        _save()
        if old is not None:
            await _quit(old.client)
        await _quit(client)
        state.client = None
        await _show(state, "✅ התחבר. מצרף לערוץ האחסון…", "")
        await _connect(acc)
    except Exception as exc:  # noqa: BLE001
        log.error("סיום החיבור נכשל: %s", type(exc).__name__)
        await _end(state, f"❌ החיבור לא הושלם: {_reason(exc)}")
        return
    name = localbot.escape(acc.name)
    await _end(state, f"✅ <b>{name}</b> נוסף ומשתתף בהורדות."
               if acc.joined else
               f"⚠️ <b>{name}</b> התחבר, אבל לא הצלחתי לצרף אותו לערוץ "
               "האחסון. צרף אותו ידנית לערוץ ולחץ 🔄 בדיקה.")


async def _revoke(client) -> bool:
    """מנתק את הסשן גם בצד של טלגרם."""
    if client is None:
        return False
    try:
        if not client.is_connected():
            await asyncio.wait_for(client.connect(), 15)
        done = bool(await asyncio.wait_for(client.log_out(), 20))
    except Exception as exc:  # noqa: BLE001
        log.info("הסשן לא בוטל מרחוק: %s", type(exc).__name__)
        done = False
    await _quit(client)
    return done


# ---------------------------------------------------------------- כפתורים
async def press(who: int, chat: int, message_id: int, data: str) -> None:
    """לחיצה בתפריט. הבדיקה כאן ולא רק בקורא: זה התפריט שמוסיף חשבונות."""
    if not who or who != allowlist.owner() or chat != who:
        log.warning("לחיצה חסומה בתפריט החשבונות: %s", who)
        return
    _, action, *rest = data.split(":")
    arg = rest[0] if rest else ""
    state = _login

    if action == "d":
        if state is not None and state.message_id == message_id:
            _digit(state, arg)
        return
    if action == "add":
        _spawn(_begin(chat, message_id))
        return
    if action == "cancel":
        if state is not None and state.message_id == message_id:
            _spawn(_end(state, "החיבור בוטל."))
        return
    if action == "close":
        await localbot.edit(chat, message_id, "👤 התפריט נסגר. /accounts לפתיחה")
        return
    if action == "check":
        _spawn(_check(chat, message_id))
        return

    acc = _extra.get(int(arg)) if arg.isdigit() else None
    if acc is None:
        text, buttons = await screen()
    elif action == "flip":
        acc.enabled = not acc.enabled
        _save()
        _spawn(_reload(acc, chat, message_id))
        return
    elif action == "again":
        _spawn(_reload(acc, chat, message_id))
        return
    elif action == "ask":
        text = (f"להסיר את <b>{localbot.escape(acc.name)}</b>?\n\n"
                "הבוט יתנתק מהחשבון וימחק את החיבור השמור. החשבון עצמו "
                "לא נפגע.")
        buttons = localbot.keyboard([[("🗑️ כן, הסר", f"acc:drop:{acc.id}"),
                                      ("↩️ לא", f"acc:view:{acc.id}")]])
    elif action == "drop":
        _spawn(_drop(acc, chat, message_id))
        return
    else:
        text, buttons = _card(acc)
    await localbot.edit(chat, message_id, text, buttons=buttons)


async def _check(chat, message_id: int) -> None:
    await localbot.edit(chat, message_id, "🔄 בודק את כל החשבונות…")

    async def one(acc: Account) -> None:
        # חשבון תקין אינו מנותק בשביל הבדיקה: אולי הוא באמצע הורדה
        try:
            if acc.client is not None and await asyncio.wait_for(
                    acc.client.get_me(), 15):
                await _join(acc)
                return
        except Exception as exc:  # noqa: BLE001
            log.info("בדיקת חשבון %s: %s", acc.id, type(exc).__name__)
        await _connect(acc)
    await asyncio.gather(*(one(a) for a in _extra.values() if a.enabled),
                         return_exceptions=True)
    try:
        await check_fixed()
        problem = await check_delivery()
    except Exception as exc:  # noqa: BLE001
        problem = f"⚠️ בדיקת ערוץ האחסון נכשלה: {type(exc).__name__}"
    text, buttons = await screen(problem or "🔄 נבדק עכשיו" + (
        f"\n📤 מעלה סרטים: <b>{localbot.escape(_uploads)}</b>" if _uploads else ""))
    await localbot.edit(chat, message_id, text, buttons=buttons)


async def _reload(acc: Account, chat, message_id: int) -> None:
    if acc.enabled:
        await localbot.edit(chat, message_id, "🔄 מתחבר…")
        await _connect(acc)
    else:
        await _quit(acc.client)
        acc.client, acc.joined = None, False
    text, buttons = _card(acc)
    await localbot.edit(chat, message_id, text, buttons=buttons)


async def _drop(acc: Account, chat, message_id: int) -> None:
    _extra.pop(acc.id, None)
    _save()
    gone = await _revoke(acc.client or _client(acc.session))
    acc.client = None
    text, buttons = await screen(
        f"🗑️ <b>{localbot.escape(acc.name)}</b> הוסר."
        + ("" if gone else "\nלא הצלחתי לנתק בצד של טלגרם. בחשבון עצמו: "
                           "הגדרות ← מכשירים ← ZovexSub ← ניתוק."))
    await localbot.edit(chat, message_id, text, buttons=buttons)
