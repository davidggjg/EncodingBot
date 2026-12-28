"""תרגום גיבוי בענן: OpenRouter (מודלים חינמיים) ו-Groq.

שני הספקים מדברים בפורמט OpenAI. לכל שורה מצורף סימון מגדר מהנתונים
שכבר יש לבוט (דובר מ-SDH, מגדר שנמדד מהקול, נמען משוער) — הרעיון:
מי שמזהה מגדר מסמן, ומודל אחר מתרגם לפי הסימון. נמדד: המודלים מצייתים
לסימון ברוב השורות.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass

import httpx

from . import config, localllm

log = logging.getLogger(__name__)


@dataclass
class Provider:
    name: str        # לתצוגה וללוג
    url: str
    key: str
    model: str


class Quota(RuntimeError):
    """המכסה נגמרה או שהמפתח נדחה — עוברים לספק הבא."""


# ספק שנכשל במכסה נח שעה; מפתח שנדחה — שש שעות
_rest: dict[str, float] = {}

SYSTEM = (
    "אתה מתרגם כתוביות מקצועי לעברית. תרגם כל שורה לעברית טבעית ודבורה, "
    "קצרה כמו כתובית. כל שורה בנפרד — גם כשמשפט נמשך לשורה הבאה, תרגם רק "
    "את החלק שבשורה עצמה. לחלק מהשורות מצורף בסוגריים מסולסלים סימון מגדר "
    "(מי מדבר, מגדר הקול, אל מי פונים) — הוא מחייב בזכר/נקבה. אל תעתיק את "
    "הסימון לתרגום. סוגריים מרובעים במקור הם תיאור קול — תרגם אותם. "
    "החזר רק JSON."
)


def providers() -> list[Provider]:
    out = []
    if config.OPENROUTER_API_KEYS:
        for model in config.OPENROUTER_MODELS:
            out.append(Provider(f"OpenRouter/{model.split('/')[-1]}",
                                "https://openrouter.ai/api/v1/chat/completions",
                                config.OPENROUTER_API_KEYS[0], model))
    for model in (m.strip() for m in config.GROQ_TRANSLATE_MODEL.split(",")):
        if model and config.GROQ_API_KEYS:
            out.append(Provider(f"Groq/{model.split('/')[-1]}",
                                "https://api.groq.com/openai/v1/chat/completions",
                                config.GROQ_API_KEYS[0], model))
    now = time.monotonic()
    return [p for p in out if _rest.get(p.name, 0.0) <= now]


def mark(segment) -> str:
    """סימון המגדר של שורה, מהנתונים שכבר נאספו עליה."""
    refs = getattr(segment, "refs", None) or {}
    parts = []
    if refs.get("who"):
        parts.append(f"דובר: {refs['who']}")
    if refs.get("קול"):
        parts.append(f"קול: {refs['קול']}")
    if refs.get("נמען משוער"):
        parts.append(f"נמען: {refs['נמען משוער']}")
    if refs.get("מגדר"):
        parts.append(str(refs["מגדר"])[:80])
    return "; ".join(parts)


def parse(reply: str, lines: list[str]) -> list[str]:
    """תרגום לכל שורה, או "" כשחסר או שהמודל ענה על שורה אחרת."""
    found = re.search(r"\{.*\}", reply or "", re.S)
    try:
        items = json.loads(found.group(0)).get("lines") or [] if found else []
    except (ValueError, AttributeError):
        items = []
    by_number = {}
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("i"), int):
            by_number.setdefault(item["i"], item)
    out = []
    for k, src in enumerate(lines, 1):
        item = by_number.get(k, {})
        echo = str(item.get("src", ""))
        # ההד הוא העוגן: תרגום שהודבק לשורה הלא נכונה גרוע משורה ריקה
        if not item or (echo and not localllm.aligned(src, echo)):
            out.append("")
            continue
        out.append(localllm.clean(src, re.sub(r"^\s*\{[^}]*\}\s*", "",
                                              str(item.get("he", "")))))
    return out


async def translate(provider: Provider, lines: list[str], marks: list[str],
                    language: str, guide: str = "",
                    before: list[str] | None = None,
                    after: list[str] | None = None) -> list[str]:
    parts = []
    if guide:
        parts.append(f"הנחיות:\n{guide}\n")
    if before:
        parts.append("הקשר קודם (לא לתרגם):\n" + "\n".join(f"- {t}" for t in before) + "\n")
    if after:
        parts.append("הקשר הבא (לא לתרגם):\n" + "\n".join(f"- {t}" for t in after) + "\n")
    parts.append(f"תרגם מ{language} לעברית. החזר JSON: "
                 '{"lines":[{"i":<מספר>,"src":"<שורת המקור כפי שהיא>","he":"<עברית>"}]}'
                 f" — בדיוק {len(lines)} פריטים.")
    parts.append("\n".join(f"{k}. " + (f"{{{m}}} " if m else "") + t
                           for k, (t, m) in enumerate(zip(lines, marks), 1)))
    body = {"model": provider.model, "temperature": 0.2,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": "\n".join(parts)}],
            "response_format": {"type": "json_object"}}
    try:
        async with httpx.AsyncClient(timeout=config.CLOUD_TIMEOUT) as client:
            resp = await client.post(provider.url, json=body, headers={
                "Authorization": f"Bearer {provider.key}"})
    except httpx.HTTPError as exc:
        raise Quota(f"{provider.name}: אין חיבור ({type(exc).__name__})") from exc
    if resp.status_code in (401, 403):
        _rest[provider.name] = time.monotonic() + 6 * 3600
        raise Quota(f"{provider.name}: המפתח נדחה ({resp.status_code})")
    if resp.status_code in (402, 429) or resp.status_code >= 500:
        _rest[provider.name] = time.monotonic() + 3600
        raise Quota(f"{provider.name}: מכסה/עומס ({resp.status_code})")
    if resp.status_code != 200:
        raise Quota(f"{provider.name}: HTTP {resp.status_code} {resp.text[:200]}")
    try:
        reply = resp.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise Quota(f"{provider.name}: תשובה לא תקינה") from exc
    return parse(reply, lines)
