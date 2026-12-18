"""[CREDITS] בחירת קרדיט אישית.

לכל משתמש קרדיט משלו, שנבחר בכפתורים ב-/credit ונשאר עד שהוא בוחר
אחר. הבחירה של אחד אינה משנה לאף אחד אחר. רק המנהל הראשי בוחר תמיד;
אחרים — רק מי שהמנהל התיר (/allowcredit). המנהל יכול גם לקבוע קרדיט
למשתמש אחר (/credit מזהה).

הקרדיטים לבחירה:
  default — ‏CREDIT_TEXT מ-.env (הקרדיט של כולם)
  u<id>   — כל קרדיט אישי מ-USER_CREDITS
  c1, c2… — קרדיטים שהמנהל הוסיף ב-/addcredit
  none    — בלי קרדיט

מי שלא בחר כלום מקבל בדיוק את מה שקיבל קודם: CREDIT_TEXT בצריבה,
ו-USER_CREDITS שלו (אם יש) בהורדה מקישור.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
from pathlib import Path

from . import allowlist, config

log = logging.getLogger(__name__)

PATH = Path(os.getenv("CREDITS_FILE")
            or Path(config.ALLOWLIST_FILE).with_name("credits.json"))
NONE = "none"
BUILTIN = {"mr": "מר XXXX XXXX|ID: 8658294616"}

# הצ'אט שהעבודה הנוכחית רצה בשבילו. נקבע בתחילת העבודה, ועובר
# אוטומטית לכל משימה שנפתחת ממנה — כך הצריבה יודעת של מי הקרדיט בלי
# להעביר אותו דרך כל הפונקציות שבדרך
_who: contextvars.ContextVar[int] = contextvars.ContextVar("credit_who", default=0)
# [CREDIT_PIN] הקרדיט שננעל לעבודה כשהסרט נשלח. החלפת קרדיט ב-/credit
# באמצע אינה נוגעת בעבודות שכבר בדרך — רק בסרטים שנשלחים אחריה
_pinned: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "credit_pinned", default=None)


def _load() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data.setdefault("custom", {})
    data.setdefault("choice", {})
    data.setdefault("choosers", [])
    return data


def _save(data: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PATH)


def presets() -> dict[str, str]:
    """כל הקרדיטים לבחירה, לפי הסדר: ברירת מחדל, אישיים, שנוספו."""
    out: dict[str, str] = {"default": config.CREDIT_TEXT}
    seen = {config.CREDIT_TEXT.strip()}
    for uid, text in config.USER_CREDITS.items():
        if text.strip() and text.strip() not in seen:
            out[f"u{uid}"] = text
            seen.add(text.strip())
    # קרדיטים קבועים, זמינים לבחירה בלי /addcredit
    for key, text in BUILTIN.items():
        if text.strip() not in seen:
            out[key] = text
            seen.add(text.strip())
    for key, text in _load()["custom"].items():
        out[key] = text
    return out


def add(text: str) -> str:
    """מוסיף קרדיט. מחזיר את המפתח שלו (קיים כבר — את הקיים)."""
    text = text.strip()
    data = _load()
    for key, have in presets().items():
        if have.strip() == text:
            return key
    n = 1
    while f"c{n}" in data["custom"]:
        n += 1
    key = f"c{n}"
    data["custom"][key] = text
    _save(data)
    log.info("קרדיט נוסף: %s", key)
    return key


def remove(key: str) -> bool:
    """רק קרדיטים שנוספו ב-/addcredit. מי שבחר אותו חוזר לברירת המחדל."""
    data = _load()
    if data["custom"].pop(key, None) is None:
        return False
    data["choice"] = {u: k for u, k in data["choice"].items() if k != key}
    _save(data)
    return True


def choice_of(user_id) -> str:
    """המפתח שהמשתמש בחר, NONE, או ריק = לא בחר."""
    key = _load()["choice"].get(str(int(user_id or 0)), "")
    if key and key != NONE and key not in presets():
        return ""
    return key


def set_choice(user_id, key: str | None) -> None:
    """key=None או "" — חזרה למה שהיה לפני הבחירה."""
    data = _load()
    uid = str(int(user_id))
    if key:
        data["choice"][uid] = key
    else:
        data["choice"].pop(uid, None)
    _save(data)
    log.info("קרדיט של %s: %s", uid, key or "ברירת מחדל")


def choosers() -> set[int]:
    return {int(x) for x in _load()["choosers"] if str(x).lstrip("-").isdigit()}


def may_choose(user_id) -> bool:
    who = int(user_id or 0)
    return bool(who) and (who == allowlist.owner() or who in choosers())


def allow(user_id, on: bool) -> bool:
    """מתיר/אוסר בחירת קרדיט. מחזיר אם משהו השתנה. מי שנאסר חוזר לברירת המחדל."""
    data = _load()
    have = {str(x) for x in data["choosers"]}
    key = str(int(user_id))
    if on == (key in have):
        return False
    if on:
        have.add(key)
    else:
        have.discard(key)
        data["choice"].pop(key, None)
    data["choosers"] = sorted(have)
    _save(data)
    return True


def text_for_burn(user_id) -> str:
    key = choice_of(user_id) if user_id else ""
    if key == NONE:
        return ""
    if key:
        return presets()[key]
    return config.CREDIT_TEXT


def text_for_download(user_id) -> str:
    """הקרדיט שמוצע אחרי הורדה מקישור. ריק = לא שואלים בכלל.

    השאלה נשאלת רק למי שהייתה לו כבר (USER_CREDITS) — אחרת בחירת קרדיט
    לצריבה הייתה מוסיפה שאלה, והמתנה לתשובה, לכל הורדה. מה שמשתנה
    בבחירה הוא הטקסט שמוצע"""
    base = config.credit_for(user_id)
    if not base:
        return ""
    key = choice_of(user_id) if user_id else ""
    if key == NONE:
        return ""
    if key:
        return presets()[key]
    return base


def current() -> str:
    """הקרדיט לצריבה של העבודה שרצה עכשיו."""
    pinned = _pinned.get()
    if pinned is not None:
        return pinned
    return text_for_burn(_who.get())


def pin(text: str | None) -> None:
    """נועל את הקרדיט של העבודה הנוכחית (None = לפי הבחירה ברגע הצריבה)."""
    _pinned.set(text)


def use(user_id) -> None:
    """קובע את בעל העבודה הנוכחית (עד סוף המשימה הזאת וכל מה שנפתח ממנה)."""
    _who.set(int(user_id or 0))


@contextlib.contextmanager
def using(user_id):
    mark = _who.set(int(user_id or 0))
    try:
        yield
    finally:
        _who.reset(mark)


def label(key: str) -> str:
    """הקרדיט בשורה אחת לכפתור."""
    if key == NONE:
        return "🚫 בלי קרדיט"
    text = presets().get(key, "")
    flat = " · ".join(p.strip() for p in text.split("|") if p.strip())
    return flat if len(flat) <= 40 else flat[:39] + "…"
