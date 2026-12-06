"""טורקית: רמזי מגדר ודאיים מהמקור, ומדריך תעתיק שמות.

למה טורקית מקבלת מודול משלה: הבוט משמש בעיקר לדרמות טורקיות, ולטורקית
אין מין דקדוקי בכלל — לא בפעלים, לא בכינויים ("o" הוא גם הוא וגם היא).
המתרגם צריך לנחש בכל "sen" אם לכתוב "אתה" או "את". אבל לטורקית יש
סימנים אחרים, ודאיים לגמרי, שהמודל מפספס כשהוא קורא שורה-שורה:

1. **תארי כבוד אחרי שם.** "Fikret Bey" — גבר. "Nisan Hanım" — אישה.
   מכל הסרט אוספים טבלה: שם ← מגדר. זה נכנס למסמך ההנחיות כעובדה.

2. **פנייה ישירה (vocative).** "Kızım, ..." (בתי), "..., oğlum" (בני),
   "abla" (אחות גדולה), "abi" (אח גדול), "anne", "baba", "teyze", "amca".
   כשמילה כזאת נאמרת בפתיחה או בסגירה של המשפט, מופרדת בפסיק או
   בסימן קריאה/שאלה — זו פנייה אל הנמען, והמגדר שלו ודאי. באמצע משפט
   ("kızım geldi" — הבת שלי הגיעה) זו אינה פנייה, ולא נוגעים.

3. **תעתיק שמות.** ç=צ', ş=ש, c=ג', ğ שקטה, ı/i/e/ö/ü — כללים קבועים,
   כדי ש-Cemal לא ייצא "קמאל" ו-Neslihan לא ייצא פעם כך ופעם אחרת.
"""
from __future__ import annotations

import re
from collections import Counter

FEMALE, MALE = "נקבה", "זכר"

# פנייה ← מגדר הנמען. רק מילים שהן ודאיות לגבי המגדר. "canım" (יקירי/
# יקירתי), "kardeşim" (אחי/אחותי), "efendim" — ניטרליות, ולכן לא כאן
_ADDRESS = {
    # נקבה
    "kızım": FEMALE, "kızımı": FEMALE, "kız": FEMALE, "kızlar": FEMALE,
    "anne": FEMALE, "anneciğim": FEMALE, "anneme": FEMALE, "annem": FEMALE,
    "abla": FEMALE, "ablacığım": FEMALE, "ablam": FEMALE,
    "teyze": FEMALE, "teyzeciğim": FEMALE, "teyzem": FEMALE,
    "hala": FEMALE, "halacığım": FEMALE, "halam": FEMALE,
    "yenge": FEMALE, "yengem": FEMALE, "yengeciğim": FEMALE,
    "hanım": FEMALE, "hanımım": FEMALE, "hanımefendi": FEMALE,
    "hanımcığım": FEMALE, "bacım": FEMALE, "bacı": FEMALE,
    "nine": FEMALE, "nineciğim": FEMALE, "babaanne": FEMALE,
    "anneanne": FEMALE, "kadın": FEMALE, "karıcığım": FEMALE,
    "gelin": FEMALE, "gelinim": FEMALE, "sultan": FEMALE,
    "kızkardeşim": FEMALE,
    # זכר
    "oğlum": MALE, "oğul": MALE, "oğlumu": MALE,
    "baba": MALE, "babacığım": MALE, "babam": MALE,
    "abi": MALE, "abiciğim": MALE, "abim": MALE, "ağabey": MALE,
    "ağabeyim": MALE, "amca": MALE, "amcacığım": MALE, "amcam": MALE,
    "dayı": MALE, "dayıcığım": MALE, "dayım": MALE,
    "enişte": MALE, "eniştem": MALE, "bey": MALE, "beyim": MALE,
    "beyefendi": MALE, "dede": MALE, "dedeciğim": MALE,
    "paşam": MALE, "paşa": MALE, "ağa": MALE, "ağam": MALE,
    "delikanlı": MALE, "kocacığım": MALE,
    "damat": MALE, "damadım": MALE, "efendi": MALE,
}
# תואר כבוד שבא **אחרי** שם — "Fikret Bey", "Nisan Hanım", "Mert Abi"
_TITLES = {
    "bey": MALE, "beyefendi": MALE, "efendi": MALE, "abi": MALE,
    "ağabey": MALE, "amca": MALE, "dayı": MALE, "ağa": MALE, "paşa": MALE,
    "hanım": FEMALE, "hanımefendi": FEMALE, "abla": FEMALE,
    "teyze": FEMALE, "hala": FEMALE, "yenge": FEMALE, "sultan": FEMALE,
}
# מילות קריאה שלפני פנייה בשורה קצרה: "Hayır anne." / "Tamam abla."
_INTERJ = {"hayır", "evet", "tamam", "hadi", "haydi", "ah", "of", "yok",
           "peki", "bak", "aman", "ay", "eyvah", "lütfen", "sus", "dur",
           "gel", "git", "merhaba", "günaydın", "teşekkürler", "sağol"}

_TURKISH_CHARS = re.compile(r"[ğışçöüĞİŞÇÖÜ]")
_COMMON = {"ve", "bir", "bu", "ne", "değil", "mı", "mi", "ben", "sen",
           "için", "çok", "ama", "var", "yok", "da", "de", "gibi", "şey",
           "neden", "nasıl", "evet", "hayır", "tamam", "biz", "siz", "onu"}
_WORD = re.compile(r"[A-Za-zğışçöüâîûĞİŞÇÖÜÂÎÛ']+")
_NAME_TITLE = re.compile(
    r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşüâîû]{2,})\s+"
    r"(Bey|Beyefendi|Efendi|Abi|Ağabey|Amca|Dayı|Ağa|Paşa|Hanım|Hanımefendi"
    r"|Abla|Teyze|Hala|Yenge|Sultan)"
    r"(?:ciğim|cığım|ım|im|um|üm|cim|cım|a|e|ya|ye|ın|in|ı|i|dan|den|la|le)?\b")


def lower(text: str) -> str:
    """lower של טורקית: I → ı ו-İ → i. ‏str.lower רגיל הופך I ל-i."""
    return text.replace("I", "ı").replace("İ", "i").lower()


def looks_turkish(texts: list[str]) -> bool:
    """האם המקור טורקי — לפי אותיות ייחודיות ומילים נפוצות."""
    sample = " ".join(t for t in texts[:400] if t)
    if not sample:
        return False
    chars = len(_TURKISH_CHARS.findall(sample))
    words = [lower(w) for w in _WORD.findall(sample)]
    common = sum(1 for w in words if w in _COMMON)
    return chars >= 10 and common >= max(5, len(words) * 0.03)


def _clean_word(word: str) -> str:
    return lower(word.strip(" \t'’\"«»“”…-–—.,!?;:()[]"))


def addressee(text: str, names: dict[str, str] | None = None) -> str:
    """מגדר הנמען אם השורה פונה אליו במפורש, אחרת ריק.

    פנייה = מילת פנייה בתחילת משפט ואחריה פסיק/סימן, או בסוף משפט
    ולפניה פסיק. "Kızım, gel." — פנייה. "Kızım geldi." — לא."""
    if not text:
        return ""
    found = set()
    for sentence in re.split(r"(?<=[.!?…])\s+|\n|\s+-\s+", text):
        sentence = sentence.strip(" -–—\"'«»")
        if not sentence:
            continue
        # פתיחה: "Kızım, ..." / "Abla! ..." / "Fikret Bey, ..."
        head = re.match(r"^([^,!?]{1,30}?)\s*[,!?]", sentence)
        # סגירה: "..., oğlum." / "..., Nisan Hanım?"
        tail = re.search(r",\s*([^,]{1,30}?)\s*[.!?…]*$", sentence)
        for part in (head.group(1) if head else "",
                     tail.group(1) if tail else ""):
            gender = _vocative(part, names)
            if gender:
                found.add(gender)
        # שורה שכולה פנייה: "Anne!" / "Hayır anne." / "Fikret Bey."
        # אבל לא "Benim annem." — זה אזכור ולא פנייה
        words = [_clean_word(w) for w in sentence.split() if _clean_word(w)]
        if len(words) == 1 or (len(words) == 2 and (
                words[0] in _INTERJ or words[1] in _TITLES)):
            gender = _vocative(words[-1] if words[0] in _INTERJ
                               else " ".join(words), names)
            if gender:
                found.add(gender)
    return found.pop() if len(found) == 1 else ""


def _vocative(part: str, names: dict[str, str] | None = None) -> str:
    words = [_clean_word(w) for w in part.split() if _clean_word(w)]
    if not words or len(words) > 3:
        return ""
    # "Güzel kızım" / "Fikret Bey" / "Anne" — המילה האחרונה קובעת
    last = words[-1]
    if last in _ADDRESS:
        return _ADDRESS[last]
    if len(words) >= 2 and last in _TITLES:
        return _TITLES[last]
    # שם לבד — "Neslihan, içeri gir." — כשהמגדר שלו ידוע מתואר במקום אחר
    if len(words) == 1 and names:
        return names.get(last, "")
    return ""


def name_genders(texts: list[str]) -> dict[str, str]:
    """שם ← מגדר, מכל "שם + תואר" בסרט. שם שמופיע עם שני המגדרים — מושמט."""
    votes: dict[str, Counter] = {}
    for text in texts:
        for match in _NAME_TITLE.finditer(text or ""):
            name, title = match.group(1), lower(match.group(2))
            gender = _TITLES.get(title, "")
            if gender:
                votes.setdefault(name, Counter())[gender] += 1
    out = {}
    for name, count in votes.items():
        if len(count) == 1:
            out[name] = next(iter(count))
    return out


TRANSLIT_GUIDE = """
## תעתיק שמות טורקיים לעברית (אותו שם — אותו כתיב בכל הסרט)
- שם שיש לו כתיב עברי מקובל (Kemal = כמאל, Ali = עלי, Ayşe = עאישה/איישה,
  Murat = מוראט) — משתמשים בכתיב המקובל.
- אחרת לפי ההגייה הטורקית: ç = צ' (Çağlar = צ'אלאר) · c = ג' (Cemal = ג'מאל)
  · ş = ש (Şükrü = שוקרו) · j = ז' · ğ אינה נהגית (Doğan = דואן)
  · ö ו-ü = ו (Gül = גול, Özlem = אוזלם) · e או a בסוף שם = ה (Defne = דפנה)
- תארים אחרי שם — מגדר ודאי: Bey/Efendi/Abi/Amca/Dayı/Ağa = גבר,
  Hanım/Abla/Teyze/Hala/Yenge/Sultan = אישה. תרגם אותם באותה דרך לאורך
  כל הסרט (למשל תמיד "מר פיקרט" ותמיד "גברת ניסאן").
- פנייה: kızım = "בתי"/"ילדתי" (לאישה), oğlum = "בני" (לגבר), abla — לאישה
  מבוגרת ממנו, abi — לגבר מבוגר ממנו. אם אין מקבילה טבעית: "יקירה"/"יקירי".
"""


def attach(segments: list) -> tuple[int, dict[str, str]]:
    """מצמיד ↳ מגדר לשורות עם פנייה ודאית. מחזיר (כמה, שם ← מגדר).

    בודק גם את הטקסט עצמו (תמלול טורקי) וגם גרסה טורקית מ-ZIP (refs["tr"])"""
    names = name_genders([s.text for s in segments]
                         + [(getattr(s, "refs", None) or {}).get("tr", "")
                            for s in segments])
    known = {lower(name): gender for name, gender in names.items()}
    tagged = 0
    for seg in segments:
        refs = getattr(seg, "refs", None)
        if refs is None:
            continue
        gender = (addressee(seg.text, known)
                  or addressee(refs.get("tr", ""), known))
        if not gender:
            continue
        hint = f"פונים אל: {gender}"
        old = refs.get("מגדר", "")
        if "פונים אל" in old:
            continue                      # פולנית/רוסית כבר הכריעו
        refs["מגדר"] = f"{old}; {hint}" if old else hint
        tagged += 1
    return tagged, names


def notes_for(names: dict[str, str]) -> str:
    """פסקה למסמך ההנחיות: מגדר הדמויות לפי התארים, ומדריך התעתיק."""
    out = TRANSLIT_GUIDE
    if names:
        rows = ", ".join(f"{name}={gender}"
                         for name, gender in sorted(names.items())[:80])
        out = ("\n\n## מגדר דמויות — ודאי, מתוך התארים במקור הטורקי "
               f"(Bey=גבר, Hanım=אישה)\n{rows}\n" + out)
    return out
