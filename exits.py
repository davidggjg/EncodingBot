"""[EXITS] מודד כמה מהר כל יציאה לרשת מורידה מ-NOW, ושומר את הטובות.

    python exits.py <קישור לפרק>                       רק מודד
    python exits.py <קישור> --try http://127.0.0.1:18081,...  --save

--try: יציאות מועמדות. --save: כותב ל-.env (FETCH_PROXY_EXTRA) את אלה
מתוכן שהורידו מהר מ-GOOD, במקום מה שהיה שם. מוריד מקטעים אמיתיים, כי
יציאה מהירה מול אתר אחר עדיין יכולה להיות חסומה או מואטת ב-NOW.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from zovexsub import config, links, segments

GOOD = 0.3                       # MB/s
SECONDS = 10.0
LANES = (4, 16)                  # האם הרבה חיבורים עוזרים או מזיקים
TRACE = "https://www.cloudflare.com/cdn-cgi/trace"


async def pull(exit_, lanes: int, start: int) -> float:
    """MB/s של יציאה אחת עם כך וכך חיבורים."""
    job = exit_.job
    shutil.rmtree(job.folder, ignore_errors=True)
    job.folder.mkdir(parents=True)
    job.done.clear()

    async def lane(number: int) -> None:
        index = start + number
        while index < len(exit_.urls):
            await exit_.fetch(index, number)
            index += lanes
    tasks = [asyncio.ensure_future(lane(i)) for i in range(lanes)]
    began = time.monotonic()
    try:
        await asyncio.wait(tasks, timeout=SECONDS)
        return job.bytes_now() / 1048576 / (time.monotonic() - began)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def measure(page: str, way: str, box: Path) -> dict:
    result = {"way": way, "land": "", "speeds": [], "why": ""}
    try:
        _, text = await links._again(TRACE, links.Route("bare", way))
        land = re.search(r"^loc=(\w\w)", text, re.M)
        result["land"] = land.group(1) if land else ""
        exit_ = segments.Exit(segments.Job(page, box, ""), way)
        for _ in range(2):
            try:
                await exit_.open()
                break
            except segments.PROBLEMS as exc:
                result["why"] = str(exc) or type(exc).__name__
        if not exit_.urls:
            return result
        result["why"] = ""
        for n, lanes in enumerate(LANES):
            result["speeds"].append(await pull(exit_, lanes, n * 100))
    except (OSError, asyncio.TimeoutError) as exc:
        result["why"] = str(exc) or type(exc).__name__
    return result


async def stage(page: str) -> str:
    """איפה החיבור הישיר נתקע. לפני TLS, זיוף דפדפן אינו יכול לעזור."""
    proc = await asyncio.create_subprocess_exec(
        "curl", "-s", "-o", "/dev/null", "-m", "8", "--noproxy", "*", "-w",
        "%{time_connect} %{time_appconnect} %{http_code}", "--", page,
        stdout=asyncio.subprocess.PIPE)
    out, _ = await proc.communicate()
    connect, tls, code = (out.decode().split() + ["0"] * 3)[:3]
    if code not in ("0", "000"):
        return f"עונה (HTTP {code})"
    if float(tls or 0):
        return "החיבור נפתח ומאובטח, והאתר שותק"
    if float(connect or 0):
        return "החיבור נפתח ונעצר ב-TLS (כאן זיוף דפדפן יכול לעזור)"
    return "חסום לפי ה-IP, עוד לפני שהאתר רואה איזה דפדפן אנחנו"


async def reach(page: str) -> None:
    """הדף לא נפתח באף דרך: מה כן עובד בכל אחת, במקום שגיאה אחת לכולן."""
    async def one(way: str) -> str:
        route = links.Route("origin", way)
        ask = [links._again(TRACE, links.Route("bare", way))]
        ask += [links._get(page, route) for _ in range(4)]
        net, *now = await asyncio.gather(*ask, return_exceptions=True)
        land = (re.search(r"^loc=(\w\w)", net[1], re.M)
                if isinstance(net, tuple) else None)
        codes = [x[0] if isinstance(x, tuple) else 0 for x in now]
        return (f"{links._named(way)} [{land.group(1) if land else 'אין רשת'}]: "
                f"NOW ענה {sum(c == 200 for c in codes)} מתוך {len(codes)}"
                f" (קודים {codes})")
    lines = await asyncio.gather(stage(page), *(
        one(w) for w in links._exits(page)))
    print(f"הדרך הישירה: {lines[0]}")
    print("\n".join(lines[1:]))


def save(path: Path, good: list[str]) -> None:
    lines = (path.read_text(encoding="utf-8").splitlines()
             if path.exists() else [])
    lines = [x for x in lines if not x.startswith("FETCH_PROXY_EXTRA=")]
    if good:
        lines.append("FETCH_PROXY_EXTRA=" + ",".join(good))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main() -> int:
    args = argparse.ArgumentParser()
    args.add_argument("page")
    args.add_argument("--try", dest="extra", default="")
    args.add_argument("--save", action="store_true")
    args = args.parse_args()
    if not links._is_now(args.page):
        print("❌ צריך קישור לפרק של NOW")
        return 2
    fresh = [x for x in args.extra.split(",") if x]
    if fresh:
        config.FETCH_PROXY_EXTRA = fresh
    try:
        await links.resolve(args.page)      # מספר הסרטון, פעם אחת לכולן
    except links.PageError as exc:
        print(f"❌ {exc}")
        await reach(args.page)
        return 1
    ways = links._exits(args.page)
    box = Path(tempfile.mkdtemp(prefix="exits-"))
    try:
        rows, direct = await asyncio.gather(
            asyncio.gather(*(measure(args.page, w, box / str(i))
                             for i, w in enumerate(ways))), stage(args.page))
    finally:
        shutil.rmtree(box, ignore_errors=True)
    print(f"הדרך הישירה: {direct}")
    for row in rows:
        speeds = " · ".join(f"{n} חיבורים {s:.1f}MB/s"
                            for n, s in zip(LANES, row["speeds"]))
        print(f"{links._named(row['way'])} [{row['land'] or 'אין רשת'}]: "
              f"{speeds or '❌ ' + (row['why'] or 'לא נפתח')}")
    if args.save and fresh:
        good = [r["way"] for r in rows if r["way"] in fresh
                and max(r["speeds"], default=0) >= GOOD]
        save(Path(__file__).resolve().parent / ".env", good)
        print("KEEP " + " ".join(good))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
