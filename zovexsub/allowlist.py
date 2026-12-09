"""רשימת מורשים שנשמרת לקובץ — נוספים ונמחקים מתוך טלגרם, בלי לגעת ב-.env."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

PATH = Path(config.ALLOWLIST_FILE)


def _load() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"users": {}, "roles": {}}
    if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
        return {"users": {}, "roles": {}}
    if not isinstance(data.get("roles"), dict):
        data["roles"] = {}
    return data


def _save(data: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(PATH)


def is_allowed(user_id: int) -> bool:
    return str(user_id) in _load()["users"]


def add(user_id: int, label: str = "", role: str = "") -> bool:
    """מחזיר True אם זו הוספה חדשה.

    ‏role ריק = גישה מלאה. "download" = הורדה מקישורים בלבד (ופוסטר).
    אישור רגיל מוחק תפקיד מוגבל קודם, כלומר /approve פותח הכול"""
    data = _load()
    key = str(user_id)
    new = key not in data["users"]
    data["users"][key] = label or data["users"].get(key, "")
    if role:
        data["roles"][key] = role
    else:
        data["roles"].pop(key, None)
    _save(data)
    log.info("מורשה: %s (%s)", key, label)
    return new


def remove(user_id: int) -> bool:
    data = _load()
    data["roles"].pop(str(user_id), None)
    if data["users"].pop(str(user_id), None) is None:
        _save(data)
        return False
    _save(data)
    log.info("הוסר: %s", user_id)
    return True


def listing() -> list[tuple[int, str]]:
    out = []
    for key, label in _load()["users"].items():
        try:
            out.append((int(key), label))
        except ValueError:
            continue
    return sorted(out)


def owner() -> int:
    """המנהל הראשי, או 0 כשלא הוגדר."""
    return int(config.BOT_OWNER or 0)


def permitted(user_id: int) -> bool:
    """האם המשתמש הזה רשאי להפעיל את הבוט.

    שלושה מקורות, ובכוונה: המנהל הראשי, רשימה קבועה ב-.env שאפשר
    לזרוע בה את המורשים מראש, והקובץ שנערך מתוך טלגרם ב-/approve.

    השער הזה חסר לגמרי במסלול ה-Bot API: ‏allowlist נבדק רק
    ב-bot.py, כלומר במסלול החשבון, וכשכל העבודה עברה ל-@zooigrmbot
    הבוט נשאר פתוח לכל מי שמצא אותו. נמדד אצל המשתמש: אנשים זרים
    השתמשו בו עד שכיבה של השרת
    """
    who = int(user_id)
    if not who:
        return False
    if who == owner():
        return True
    if who in config.ALLOW_IDS:
        return True
    return is_allowed(who)


DOWNLOAD = "download"


def role(user_id: int) -> str:
    """התפקיד של משתמש מאושר. ריק = גישה מלאה."""
    return str(_load()["roles"].get(str(user_id), ""))


def download_only(user_id: int) -> bool:
    """משתמש שמותר לו רק להוריד מקישור ולשלוח פוסטר — בלי כתוביות,
    בלי צריבה ובלי שום כלי אחר. המנהל אף פעם לא מוגבל"""
    who = int(user_id or 0)
    if not who or who == owner():
        return False
    return role(who) == DOWNLOAD


def full(user_id: int) -> bool:
    """מאושר עם גישה מלאה (לא המנהל — אותו בודקים בנפרד)."""
    return is_allowed(user_id) and not download_only(user_id)
