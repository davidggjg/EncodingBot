#!/usr/bin/env python3
"""[PC] רץ במחשב הביתי: לוקח קטעים מהבוט, צורב, ומזרים בחזרה.

pc.sh מוריד ומפעיל אותו. משתמש רק ב-Python עצמו וב-ffmpeg שהשרת שולח, וכותב
רק לתיקייה שלו. ffmpeg מקבל אפשרויות קידוד בלבד: נתיב לקובץ במחשב נדחה.
"""
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time

PORT = int(os.environ.get("ZOVEX_PC_PORT", "18091"))
TOKEN = os.environ.get("ZOVEX_PC_TOKEN", "")
HOME = os.environ.get("ZOVEX_PC_HOME") or os.path.expanduser("~/.zovex-pc")
HEAD = {"X-Token": TOKEN}
CORES = os.cpu_count() or 2
SAFE = re.compile(r"[\w\-.,:;=+ ()&%#|'\\@*!?\[\]\u0590-\u05ff]*\Z")

running: dict = {}          # id -> {"proc", "share"}
lock = threading.Lock()
asking = threading.Lock()
over = threading.Event()
leave = [0]
AGAIN = 3                   # pc.sh מביא הכול מחדש ומפעיל שוב
totals = {"pieces": 0, "seconds": 0.0}


def say(text):
    print(time.strftime("%H:%M"), text, flush=True)


def call(method, path, body=None, timeout=60):
    link = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        link.request(method, path, body, HEAD)
        answer = link.getresponse()
        data = answer.read()
        return answer.status, data
    finally:
        link.close()


def slots():
    """כמה קטעים יחד: לפי הליבות ולפי הזיכרון הפנוי."""
    asked = os.environ.get("ZOVEX_PC_SLOTS", "")
    if asked.isdigit() and int(asked) > 0:
        return int(asked)
    return max(1, min(CORES * 3 // 4, int(free_memory() * 0.7 / 0.45)))


def free_memory():
    try:
        with open("/proc/meminfo", encoding="ascii") as info:
            for row in info:
                if row.startswith("MemAvailable"):
                    return int(row.split()[1]) / 1024 ** 2
    except (OSError, ValueError):
        pass
    return 4.0


def bundle():
    """ה-ffmpeg והגופנים של השרת. יורד פעם אחת, ושוב רק כשהשתנה."""
    status, data = call("GET", "/hello", timeout=300)
    if status != 200:
        raise OSError(f"השרת סירב ({status})")
    name = json.loads(data)["bundle"]
    if not re.fullmatch(r"[0-9a-f]{16}", name):
        raise OSError("תשובה לא מוכרת מהשרת")
    place = os.path.join(HOME, name)
    if os.path.isfile(os.path.join(place, "ready")):
        return place
    say("⬇️ מוריד את ffmpeg והגופנים של השרת (פעם אחת)")
    half = place + ".part"
    shutil.rmtree(half, ignore_errors=True)
    os.makedirs(half)
    link = http.client.HTTPConnection("127.0.0.1", PORT, timeout=300)
    link.request("GET", "/bundle", headers=HEAD)
    answer = link.getresponse()
    with tarfile.open(fileobj=answer, mode="r|gz") as tar:
        for item in tar:
            clean = os.path.normpath(item.name)
            if not item.isfile() or clean.startswith(("/", "..")):
                raise OSError("קובץ לא צפוי בחבילה")
            target = os.path.join(half, clean)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as out:
                shutil.copyfileobj(tar.extractfile(item), out)
            os.chmod(target, 0o755 if clean.startswith("ff/") else 0o644)
    link.close()
    fix_fonts(half, place)
    open(os.path.join(half, "ready"), "w").close()
    shutil.rmtree(place, ignore_errors=True)
    os.rename(half, place)
    for old in os.listdir(HOME):
        if re.fullmatch(r"[0-9a-f]{16}", old) and old != name:
            shutil.rmtree(os.path.join(HOME, old), ignore_errors=True)
    return place


def fix_fonts(half, place):
    """כללי הגופנים של השרת, עם התיקיות שבחבילה במקום אלה של המחשב."""
    conf = os.path.join(half, "etc", "fonts.conf")
    os.makedirs(os.path.dirname(conf), exist_ok=True)
    text = "<fontconfig></fontconfig>"
    if os.path.isfile(conf):
        with open(conf, encoding="utf-8") as source:
            text = source.read()
    # אותן תיקיות באותו סדר: הסדר קובע איזה גופן ממלא תו חסר
    text = re.sub(r"<dir>\s*(/[^<]*?)\s*</dir>",
                  lambda m: f"<DIR>{place}/fonts-system{m.group(1)}</DIR>", text)
    text = re.sub(r"<dir[^>]*>.*?</dir>|<cachedir[^>]*>.*?</cachedir>|"
                  r"<include[^>]*>/.*?</include>", "", text, flags=re.S).replace("DIR>", "dir>")
    text = text.replace("</fontconfig>",
                        f"<dir>{place}/fonts-system</dir>"
                        f"<cachedir>{place}/cache</cachedir></fontconfig>")
    with open(conf, "w", encoding="utf-8") as out:
        out.write(text)


def allowed(args):
    """אפשרויות קידוד בלבד. שום ארגומנט לא מצביע על קובץ במחשב."""
    for one in args:
        if not isinstance(one, str) or not SAFE.match(one) \
                or re.search(r"movie|file:|sendcmd|[a-z]+://", one):
            raise ValueError(f"ארגומנט שלא מרשים: {str(one)[:60]}")
    if any(x in args for x in ("-progress", "-report", "-dump_attachment")):
        raise ValueError("אפשרות שלא מרשים")
    outs = [x for x in args if x.startswith("pipe:")]
    if outs != ["pipe:1"] or args[-1] != "pipe:1":
        raise ValueError("פלט לא צפוי")
    return args


def command(place, args):
    tool = os.path.join(place, "ff")
    loader = os.path.join(tool, "lib", "ld-linux-x86-64.so.2")
    first = ["nice", "-n", "10"] if shutil.which("nice") else []
    return first + [loader, "--library-path", os.path.join(tool, "lib"),
                    os.path.join(tool, "ffmpeg"), "-nostdin", "-y"] + args


def prepare(place, job):
    box = os.path.join(HOME, "work", re.sub(r"\W", "", job["id"]))
    shutil.rmtree(box, ignore_errors=True)
    os.makedirs(box)
    os.symlink(os.path.join(place, "fonts-bot"), os.path.join(box, "fonts"))
    for name, text in job["files"].items():
        if not re.fullmatch(r"[a-z]+\.(srt|ass)", name):
            raise ValueError("שם קובץ לא צפוי")
        with open(os.path.join(box, name), "w", encoding="utf-8") as out:
            out.write(text)
    return box


def environment(place):
    kept = {k: v for k, v in os.environ.items()
            if "proxy" not in k.lower() and k != "ZOVEX_PC_TOKEN"}
    kept["FONTCONFIG_FILE"] = os.path.join(place, "etc", "fonts.conf")
    return kept


def probe(place, job):
    """אותן שורות דרך אותו מקודד. השרת משווה את הטביעות לשלו."""
    box = prepare(place, job)
    sums, why = [], ""
    try:
        for args in job["runs"]:
            ran = subprocess.run(
                command(place, ["-v", "error"] + allowed(args)), cwd=box,
                env=environment(place), capture_output=True, timeout=180)
            if ran.returncode or not ran.stdout:
                return {"why": ran.stderr.decode("utf-8", "replace")[-200:]}
            why = ran.stderr.decode("utf-8", "replace")[-200:]
            sums.append(hashlib.sha256(ran.stdout).hexdigest())
        return {"sums": " ".join(sums), "why": why}
    finally:
        shutil.rmtree(box, ignore_errors=True)


def piece(place, job):
    """צורב ומזרים. ההעלאה מתחילה עם התמונה הראשונה ולא אחרי האחרונה."""
    box = prepare(place, job)
    read_end, write_end = os.pipe()
    counts = {"frame": 0, "dup_frames": 0, "drop_frames": 0}
    url = f"http://127.0.0.1:{PORT}{job['video']}"
    if not re.fullmatch(r"/v/[0-9a-f]{16}/video\.?\w*", job["video"]):
        raise ValueError("כתובת לא צפויה")
    args = ["-v", "error", "-nostats", "-progress", f"pipe:{write_end}",
            *allowed(job["args"] + ["pipe:1"])[:-1],
            "-headers", f"X-Token: {TOKEN}\r\n", "-i", url,
            *allowed(job["out"])]
    with open(os.path.join(box, "err"), "wb") as errors:
        proc = subprocess.Popen(
            command(place, args), cwd=box, env=environment(place),
            stdout=subprocess.PIPE, stderr=errors, pass_fds=(write_end,),
            start_new_session=True)
    os.close(write_end)
    with lock:
        running[job["id"]] = {"proc": proc, "share": 0.0}

    def follow():
        with os.fdopen(read_end, encoding="utf-8", errors="replace") as rows:
            for row in rows:
                name, _, value = row.strip().partition("=")
                if name in counts and value.strip().isdigit():
                    counts[name] = int(value)
                elif name == "out_time_us" and value.lstrip("-").isdigit():
                    share = int(value) / 1e6 / max(0.1, job["length"])
                    with lock:
                        if job["id"] in running:
                            running[job["id"]]["share"] = min(1.0, share)
    watcher = threading.Thread(target=follow, daemon=True)
    watcher.start()
    sent = [0]

    def parts():
        while True:
            part = proc.stdout.read1(1 << 18)
            if not part:
                return
            sent[0] += len(part)
            yield part
    why = ""
    link = http.client.HTTPConnection("127.0.0.1", PORT, timeout=120)
    try:
        link.request("POST", f"/give/{job['id']}", parts(), HEAD,
                     encode_chunked=True)
        if link.getresponse().status != 200:
            why = "השרת כבר לא צריך את הקטע"
    except OSError as exc:
        why = f"ההעלאה נקטעה ({exc})"
    finally:
        link.close()
        if why:
            kill(proc)
        code = proc.wait()
        watcher.join(5)
        with lock:
            running.pop(job["id"], None)
    with open(os.path.join(box, "err"), encoding="utf-8",
              errors="replace") as errors:
        said = errors.read()
    if not why and code:
        why = said[-200:] or f"ffmpeg נעצר ({code})"
    elif not why and re.search(r"prematurely|Input/output error|Connection "
                               r"(reset|refused|timed)", said):
        why = "קריאת הסרט דרך הרשת נקטעה"
    shutil.rmtree(box, ignore_errors=True)
    return {"ok": not why, "why": why, "size": sent[0], "counts": counts}


def kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def beats():
    """מדווח שאנחנו חיים, ומפסיק קטעים שהשרת כבר לא צריך."""
    while not over.wait(4):
        with lock:
            shares = {k: round(v["share"], 3) for k, v in running.items()}
        try:
            _, data = call("POST", "/beat", json.dumps({"jobs": shares}), 15)
            for name in json.loads(data or b"{}").get("drop", []):
                with lock:
                    gone = running.get(name)
                if gone:
                    kill(gone["proc"])
        except (OSError, ValueError, http.client.HTTPException):
            continue


def work(place, number):
    while not over.is_set():
        try:
            with asking:        # רק אחד שואל בכל רגע, והשאר מחכים בתור
                heavy = number < max(1, int(free_memory() / 3.2))
                status, data = call("POST", "/take",
                                    json.dumps({"heavy": heavy, "bundle":
                                                os.path.basename(place)}), 60)
            if status == 403:
                leave[0] = AGAIN        # pc.sh יביא סיסמה חדשה
                over.set()
                return
            if status != 200:
                time.sleep(0.5)
                continue
            job = json.loads(data)
            if job["kind"] == "stale":
                say("🔄 השרת עודכן, מוריד ממנו מחדש")
                leave[0] = AGAIN
                over.set()
                return
        except (OSError, ValueError, http.client.HTTPException):
            time.sleep(3)
            continue
        began = time.monotonic()
        try:
            told = probe(place, job) if job["kind"] == "probe" \
                else piece(place, job)
        except Exception as exc:  # noqa: BLE001 — קטע אחד לא מפיל את השאר
            told = {"ok": False, "why": f"{type(exc).__name__}: {exc}"}
        for _ in range(4):
            try:
                call("POST", f"/done/{job['id']}", json.dumps(told), 60)
                break
            except (OSError, http.client.HTTPException):
                time.sleep(2)
        else:
            continue
        if job["kind"] == "probe":
            say("🔤 בדיקת הכתב נשלחה לשרת")
        elif told["ok"]:
            with lock:
                totals["pieces"] += 1
                totals["seconds"] += job["length"]
            say(f"✅ {job['name']} · {told['size'] / 1e6:.0f}MB · "
                f"{(time.monotonic() - began) / 60:.1f} דק' · "
                f"סה\"כ {totals['pieces']} קטעים")
        elif "לא צריך" not in told["why"] and "נקטעה" not in told["why"]:
            say(f"⚠️ {job['name']}: {told['why'][-160:]}")


def main():
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    shutil.rmtree(os.path.join(HOME, "work"), ignore_errors=True)
    while True:
        try:
            place = bundle()
            break
        except (OSError, ValueError, KeyError, tarfile.TarError,
                http.client.HTTPException) as exc:
            say(f"⏳ השרת עוד לא זמין ({exc}), מנסה שוב")
            time.sleep(5)
    count = slots()
    say(f"💻 מוכן: עד {count} קטעים ביחד. מחכה לצריבה (Ctrl+C לסגירה)")
    threading.Thread(target=beats, daemon=True).start()
    crew = [threading.Thread(target=work, args=(place, n), daemon=True)
            for n in range(count)]
    for one in crew:
        one.start()
    try:
        while any(one.is_alive() for one in crew):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        over.set()
        with lock:
            left = [x["proc"] for x in running.values()]
        for proc in left:
            kill(proc)
    return leave[0]


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(
        KeyboardInterrupt()))
    sys.exit(main())
