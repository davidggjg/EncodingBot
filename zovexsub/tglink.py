"""קישור להודעה בטלגרם → ההודעה אצל המשתמש. למורשים בלבד (TGLINK_USERS).

שולחים קישור כמו https://t.me/c/4202951229/97822 (ערוץ/קבוצה פרטיים) או
https://t.me/name/123 (ציבוריים). הבוט בודק איזה מחשבונות המשתמש שלו
(Premium, ואחריו הרגיל) רואה את ההודעה — כלומר חבר בקבוצה — ואז:

- הצ'אט מתיר העברה: החשבון מעביר לערוץ האחסון, והבוט מעביר אליך.
  מיידי, בלי הורדה, גם לקובץ של 4GB.
- הצ'אט מוגבל להעברה (תוכן מוגן): החשבון מוריד לשרת, ומעלה אליך
  באותו מסלול של /sendfile — עם פוסטר ותיקון אורך.

לבוט עצמו אין גישה לקבוצות האלה, ולכן הכול עובר דרך החשבונות.
"""
from __future__ import annotations

import logging
import re
import shutil
import uuid
from pathlib import Path

from telethon.tl import types

from . import accounts, botapi, config, fastio, localbot, swarm

log = logging.getLogger(__name__)

_LINK = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t|telegram)\.me/"
    r"(?:c/(?P<cid>\d+)|(?P<name>[A-Za-z][A-Za-z0-9_]{3,}))"
    r"/(?:\d+/)?(?P<msg>\d+)", re.I)
# נתיבים של t.me שאינם שם ערוץ
_RESERVED = {"joinchat", "addstickers", "addemoji", "share", "proxy", "socks",
             "iv", "s", "boost", "addlist", "login", "setlanguage", "bg",
             "addtheme", "invoice", "contact"}


def parse(text: str) -> tuple[int | str, int] | None:
    """(מזהה צ'אט או שם משתמש, מספר הודעה), או None אם אין קישור כזה.

    t.me/c/4202951229/97822 → (-1004202951229, 97822). קישור לנושא בקבוצת
    פורום (t.me/c/ID/נושא/הודעה) — המספר האחרון הוא ההודעה
    """
    found = _LINK.search(text or "")
    if not found:
        return None
    if found.group("cid"):
        return int("-100" + found.group("cid")), int(found.group("msg"))
    name = found.group("name")
    if name.lower() in _RESERVED:
        return None
    return name, int(found.group("msg"))


def allowed(user_id) -> bool:
    return bool(user_id) and int(user_id) in config.TGLINK_USERS


def _accounts() -> list[tuple[object, str]]:
    out, seen = [], set()
    for client, which in ((botapi.premium(), "Premium"), (botapi.lite(), "רגיל")):
        if client is not None and id(client) not in seen:
            seen.add(id(client))
            out.append((client, which))
    return out


async def _entity(client, ref):
    """הצ'אט כפי שהחשבון הזה רואה אותו. ‏ID מספרי דורש שהחשבון "ראה"
    את הצ'אט בסשן הזה — ואם לא, משיכת הדיאלוגים ממלאת את המטמון"""
    if isinstance(ref, str):
        return await client.get_entity(ref)
    peer = types.PeerChannel(int(str(ref)[4:]))
    try:
        return await client.get_entity(peer)
    except (ValueError, TypeError):
        await client.get_dialogs(limit=None)
        return await client.get_entity(peer)


async def locate(ref, msg_id: int):
    """(חשבון, שם, צ'אט, הודעה) של החשבון הראשון שרואה את ההודעה, או None."""
    for client, which in _accounts():
        try:
            entity = await _entity(client, ref)
            message = await client.get_messages(entity, ids=msg_id)
        except Exception as exc:  # noqa: BLE001 — לא חבר / לא נגיש: הבא בתור
            log.info("קישור טלגרם: חשבון %s לא רואה את %s (%s: %s)",
                     which, ref, type(exc).__name__, exc)
            continue
        if message is not None and not isinstance(message, types.MessageEmpty):
            log.info("קישור טלגרם: %s/%s נמצא בחשבון %s", ref, msg_id, which)
            return client, which, entity, message
        log.info("קישור טלגרם: חשבון %s רואה את %s אבל אין הודעה %s",
                 which, ref, msg_id)
    return None


async def _together(ref, msg_id: int, message, size: int, dst: Path,
                    on_progress) -> bool:
    """[ACCOUNTS] מוריד יחד עם החשבונות הנוספים שחברים באותה קבוצה.

    הם רק מאיצים הודעה שאחד החשבונות הקבועים כבר מצא. הם לא מרחיבים את
    מה שקישור יכול לפתוח: מורשים אחרים לא מקבלים גישה לקבוצות שלהם
    """
    if size < config.TG_SWARM_FROM or not accounts._live():
        return False

    async def fetch(client):
        return await client.get_messages(await _entity(client, ref), ids=msg_id)
    try:
        sources = await accounts.views(fetch)
        same = swarm._identity(message.media)
        sources = [s for s in sources if swarm._identity(s.media) == same]
        if len(sources) < 2:
            return False
        await swarm.download(sources, dst, size, on_progress)
        return True
    except Exception as exc:  # noqa: BLE001 — המסלול הרגיל ממשיך מכאן
        log.warning("הורדה מכמה חשבונות נכשלה (%s: %s) — חשבון יחיד",
                    type(exc).__name__, exc)
        return False


def protected(entity, message) -> bool:
    """צ'אט או הודעה שמוגבלים להעברה ("Restrict saving content")."""
    return bool(getattr(message, "noforwards", False)
                or getattr(entity, "noforwards", False))


def _is_video(message) -> bool:
    if getattr(message, "video", None):
        return True
    mime = str(getattr(getattr(message, "file", None), "mime_type", "") or "")
    return mime.startswith("video/")


async def handle(chat_id, text: str) -> None:
    """מטפל בקישור אחד מההתחלה ועד שההודעה אצל המשתמש."""
    from . import botjob  # מעגלי: botjob מייבא את botmenu שמייבא אותנו

    target = parse(text)
    if target is None:
        return
    ref, msg_id = target
    note = await localbot.say(chat_id, "🔎 מחפש באיזה חשבון נמצאת ההודעה…")
    screen = botjob.Screen(chat_id, note.get("message_id", 0))
    botjob.claim(chat_id)
    work = config.WORK_DIR / f"tglink-{uuid.uuid4().hex[:8]}"
    try:
        if not _accounts():
            raise RuntimeError("אין חשבון משתמש מחובר — אין דרך לקרוא קבוצות")
        found = await locate(ref, msg_id)
        if found is None:
            raise RuntimeError("אף אחד מהחשבונות לא רואה את ההודעה הזאת.\n"
                               "ודא שאחד החשבונות חבר בקבוצה/ערוץ, "
                               "ושמספר ההודעה נכון.")
        client, which, entity, message = found
        title = getattr(entity, "title", "") or getattr(entity, "username", "") or ref
        locked = protected(entity, message)

        if not locked:
            await screen.show(f"📨 נמצא בחשבון {which} ({localbot.escape(str(title))}) "
                              "— מעביר אליך…", force=True)
            try:
                where = await botapi.storage(client)
                if where is None:
                    raise RuntimeError("ערוץ האחסון לא נגיש לחשבון")
                sent = await client.forward_messages(where, message)
                sent = sent[0] if isinstance(sent, list) else sent
                await localbot.forward(chat_id, config.STORAGE_CHAT, sent.id)
                await screen.show("✅ הועבר", force=True)
                return
            except Exception as exc:  # noqa: BLE001 — נופלים להורדה והעלאה
                log.warning("העברה ישירה נכשלה (%s: %s) — מוריד ומעלה",
                            type(exc).__name__, exc)

        if not getattr(message, "media", None) or not getattr(message, "file", None):
            body = (message.message or "").strip()
            if not body:
                raise RuntimeError("בהודעה אין קובץ ואין טקסט")
            await localbot.say(chat_id, localbot.escape(body[:4000]))
            await screen.show("✅ נשלח", force=True)
            return

        work.mkdir(parents=True, exist_ok=True)
        file = message.file
        name = Path(file.name or f"tg_{msg_id}{file.ext or '.bin'}").name
        dst = work / name
        size = int(file.size or 0)
        why = "מוגבל להעברה — " if locked else ""
        await screen.show(f"⬇️ {why}מוריד לשרת בחשבון {which} "
                          f"({size / 1048576:.0f}MB)…", force=True)

        async def on_progress(done, total, note: str = "") -> None:
            pct = done * 100 // max(1, total or size or 1)
            await screen.show(f"⬇️ {why}מוריד בחשבון {which} · "
                              f"{done / 1048576:.0f}/{(total or size) / 1048576:.0f}MB · "
                              f"{pct}%" + (f" · {note}" if note else ""))

        if not await _together(ref, msg_id, message, size, dst, on_progress):
            await fastio.download(client, message, dst, on_progress=on_progress)
        caption = (message.message or "").strip()[:1000]

        if _is_video(message):
            await screen.show("📤 הורד — מעלה אליך…", force=True)
            await botjob.send_file(chat_id, f"{dst}|{caption}")
        else:
            await screen.show("📤 הורד — מעלה אליך…", force=True)
            uploader, _ = botapi.uploader(dst.stat().st_size, botapi.premium())
            uploader = uploader or client
            where = await botapi.storage(uploader)
            if where is None:
                raise RuntimeError("ערוץ האחסון לא נגיש — אין דרך למסור")
            handle_ = await fastio.upload(uploader, dst)
            sent = await uploader.send_file(where, handle_ or str(dst),
                                            caption=caption or None,
                                            force_document=not getattr(message, "photo", None))
            await localbot.forward(chat_id, config.STORAGE_CHAT, sent.id)
        await screen.show("✅ הועלה", force=True)
    except Exception as exc:  # noqa: BLE001
        log.exception("קישור טלגרם נכשל")
        await screen.show(f"❌ {localbot.escape(str(exc))}", force=True)
    finally:
        botjob.release(chat_id)
        shutil.rmtree(work, ignore_errors=True)
