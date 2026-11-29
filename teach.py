#!/usr/bin/env python3
"""לימוד מכתוביות אולפן שיושבות בתיקייה על השרת.

    /opt/zovexsub/venv/bin/python bot/teach.py /path/to/folder
    /opt/zovexsub/venv/bin/python bot/teach.py --shelf
    /opt/zovexsub/venv/bin/python bot/teach.py --idiom
    /opt/zovexsub/venv/bin/python bot/teach.py --guide
    /opt/zovexsub/venv/bin/python bot/teach.py --rules   כללי ניסוח מכל הקורפוס, עכשיו

מסלול שורת הפקודה. מהטלפון עדיף לשלוח את הקבצים לבוט עצמו, או
חבילת ZIP אחת — אותו מנוע בדיוק רץ בשני המקרים.
"""
from __future__ import annotations

import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from zovexsub import idiom, learn, memory, studio   # noqa: E402


def _plain(text: str) -> str:
    """מנקה את תגיות ה-HTML של טלגרם מהדיווח, לקריאה בטרמינל."""
    return re.sub(r"</?[a-z]+>", "", text)


def main() -> int:
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(message)s")
    # בלי שורת לוג לכל בקשת רשת — הן הציפו את המסך
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args = [a for a in sys.argv[1:] if a]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    if args[0] == "--idiom":
        # ההשוואה עצמה, עם המספרים. כך אפשר לראות **למה** כלל נכנס
        # למדריך, ולא רק מה נכנס
        print(idiom.report())
        return 0

    if args[0] == "--guide":
        # המדריך כפי שהמודל רואה אותו, ובנייה מחדש
        chars, gender = idiom.build_guide()
        print(idiom.guide() or "מדריך העברית ריק")
        print()
        print(idiom.gender_guide() or "אין עוד דוגמאות פנייה")
        print(f"\n({chars} תווים + {gender} תווים של פנייה)")
        return 0

    if args[0] == "--rules":
        # כללי "במקום X כתוב Y" מכל קבצי האולפן מול כל הפלט שלנו — עכשיו,
        # בלי לחכות לזמן מת. קריאת מודל אחת
        import asyncio
        idiom.build_guide()
        try:
            count = asyncio.run(asyncio.wait_for(idiom.build_rules(), 240))
        except Exception as exc:  # noqa: BLE001
            print(f"❌ לא הצלחתי לבנות עכשיו ({type(exc).__name__}). כנראה כל "
                  "המפתחות במכסה — נסה שוב בעוד כמה דקות. הבוט ינסה גם לבד "
                  "בזמן שאין עבודה.")
            return 1
        print(idiom.rules_text() or "לא נבנו כללים (צריך מספיק שורות משני הצדדים)")
        print(f"\n({count} כללים)")
        return 0

    if args[0] == "--shelf":
        print(f"ספרייה: {learn.shelf()}")
        print(f"זיכרון מובחר: {memory.stats()}")
        print(f"בנק סגנון: {len(studio.load_style())} קטעים")
        print(f"הפלט שלנו להשוואה: {len(idiom.load_ours())} שורות")
        print(f"מדריך העברית: {len(idiom.guide())} תווים")
        return 0

    folder = Path(args[0]).expanduser()
    if not folder.is_dir():
        print(f"אין תיקייה כזאת: {folder}")
        return 2

    report = learn.from_folder(folder)
    print()
    print(_plain(report.text()))
    print()
    print(f"ספרייה: {learn.shelf()} · זיכרון: {memory.stats()} · "
          f"סגנון: {len(studio.load_style())} קטעים")
    return 0 if report.learned else 1


if __name__ == "__main__":
    raise SystemExit(main())
