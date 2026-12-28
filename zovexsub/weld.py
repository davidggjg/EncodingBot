"""[EARLY_UPLOAD] הרכבת הסרט תוך כדי הצריבה, קטע אחרי קטע.

ההרכבה הרגילה מתחילה כשכל הקטעים גמורים. כאן כל קטע שהסתיים, לפי הסדר,
נכנס מיד לקובץ הסופי דרך צינור אחד, ולכן הקובץ גדל לאורך הצריבה ואפשר
להעלות אותו (earlyup). שום דבר לא מקודד מחדש.

* כל קטע עובר ל-MPEG-TS עם היסט זמן מדויק (index*span), כך שציר הזמן רציף
  ואינו נשען על ניחוש של ffmpeg בתפר.
* moov_size שומר מקום לאינדקס בתחילת הקובץ. faststart היה כותב מחדש את כל
  הקובץ בסוף, וכל מה שכבר עלה לטלגרם היה נעשה שגוי.

כישלון כאן אינו כישלון של הצריבה: הקטעים על הדיסק, וההרכבה הרגילה רצה.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

# היסט קבוע, כדי שחותמות הפענוח של הפריימים הראשונים לא יהיו שליליות
BASE = 10.0
BLOCK = 256 * 1024


def reserve_for(duration: float, fps: float) -> int:
    """כמה מקום לשמור לאינדקס: חסם עליון לכל פריים ולכל חבילת שמע."""
    return int(duration * (fps or 60) * 32 + duration * 50 * 24 + 512 * 1024)


class Weld:
    def __init__(self, video: Path, out: Path, segments: int, span: float,
                 duration: float, fps: float, codec: str, audio: list[str],
                 track: int, early, left) -> None:
        self.video, self.out, self.segments = video, out, segments
        self.span, self.duration, self.fps = span, duration, fps
        self.codec, self.audio, self.track = codec, audio, track
        self.early = early
        self.left = left                 # () → שניות משוערות לסוף הצריבה
        self.reserved = reserve_for(duration, fps)
        self.pieces: list[asyncio.Future] = [
            asyncio.get_running_loop().create_future()
            for _ in range(segments)]
        self.proc = None
        self.tail: list[str] = []
        self.task = asyncio.create_task(self._run())

    def ready(self, index: int, piece: Path) -> None:
        if not self.pieces[index].done():
            self.pieces[index].set_result(piece)

    async def finish(self, timeout: float) -> bool:
        """ממתין לסוף ההרכבה. False: להרכיב בדרך הרגילה."""
        try:
            await asyncio.wait_for(self.task, timeout)
            return True
        except asyncio.CancelledError:
            await self.abort("העבודה נעצרה")
            raise
        except Exception as exc:  # noqa: BLE001
            await self.abort(f"{type(exc).__name__}: {exc}")
            return False

    async def abort(self, why: str) -> None:
        log.info("ההרכבה תוך כדי הופסקה (%s)", why[:300])
        self.early.cancel("ההרכבה תוך כדי הופסקה")
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.out.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    async def _run(self) -> None:
        from . import media
        try:
            first = await self.pieces[0]
            info = await media.probe(first)
            stream = next(s for s in info["streams"]
                          if s.get("codec_type") == "video")
            # בלי התג המקורי (hvc1) מכשירי אפל לא מנגנים HEVC
            tag = str(stream.get("codec_tag_string") or "")
            base = str(stream.get("time_base") or "").partition("/")[2]
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-y",
                   "-f", "mpegts", "-i", "pipe:0", "-i", str(self.video),
                   "-map", "0:v:0", "-map", f"1:a:{max(0, self.track)}?",
                   "-c:v", "copy"] + self.audio
            if tag.isalnum():
                cmd += ["-tag:v", tag]
            if base.isdigit() and int(base) > 1:
                # אותה יחידת זמן כמו בקטעים: אורך כל פריים נשאר מדויק
                cmd += ["-video_track_timescale", base]
            cmd += ["-moov_size", str(self.reserved), "-shortest",
                    str(self.out)]
            self.proc = await asyncio.create_subprocess_exec(
                *(media._nice_prefix() + cmd), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE)
            try:
                await self._all(self._drain(), self._feed(media))
            except (BrokenPipeError, ConnectionResetError):
                # ffmpeg נסגר באמצע. הסיבה אצלו, ולא בצינור
                await self._all(self._drain())
                raise media.FFmpegError("\n".join(self.tail[-8:])
                                        or "ffmpeg נסגר באמצע") from None
            if await self.proc.wait() != 0:
                raise media.FFmpegError("\n".join(self.tail[-8:])
                                        or f"exit {self.proc.returncode}")
        finally:
            await _kill(self.proc)

    @staticmethod
    async def _all(*coros) -> None:
        jobs = [asyncio.ensure_future(c) for c in coros]
        try:
            await asyncio.gather(*jobs)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    async def _drain(self) -> None:
        async for raw in self.proc.stderr:
            self.tail.append(raw.decode("utf-8", "replace").rstrip())
            del self.tail[:-40]

    async def _feed(self, media) -> None:
        for index, slot in enumerate(self.pieces):
            piece = await slot
            await self._pour(media, index, piece)
            self._maybe_upload(index + 1)
        self.proc.stdin.close()

    async def _pour(self, media, index: int, piece: Path) -> None:
        """קטע אחד אל תוך הצינור, בלי קובץ ביניים."""
        bridge = ("hevc_mp4toannexb" if "265" in self.codec
                  or "hevc" in self.codec else "h264_mp4toannexb")
        source = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(piece),
            "-map", "0:v:0", "-c", "copy", "-bsf:v", bridge,
            "-muxdelay", "0", "-muxpreload", "0",
            "-output_ts_offset", f"{BASE + index * self.span:.6f}",
            "-mpegts_flags", "+initial_discontinuity",
            "-f", "mpegts", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            while block := await source.stdout.read(BLOCK):
                self.proc.stdin.write(block)
                await self.proc.stdin.drain()
            if await source.wait() != 0:
                raise media.FFmpegError(f"קטע {index + 1} לא עבר להרכבה")
        finally:
            await _kill(source)

    def _maybe_upload(self, done: int) -> None:
        """מתחיל להעלות כשיש מה, ורק קרוב מספיק לסוף הצריבה."""
        if self.early.task is not None or self.early.failed:
            return
        if self.left() > config.EARLY_UPLOAD_WINDOW * 60:
            return
        try:
            size = self.out.stat().st_size
        except OSError:
            return
        body = size - self.reserved
        if body < 8 * 1024 * 1024:
            return
        self.early.open(self.out, self.reserved,
                        self.reserved + body * self.segments / done)


async def _kill(proc) -> None:
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()


def start(video: Path, dst: Path, segments: int, span: float, duration: float,
          fps: float, codec: str, audio: list[str], track: int, early,
          done) -> Weld | None:
    """מתחיל הרכבה ברקע, או None כשהצריבה הזאת לא מתאימה לה.

    ‏done() מחזירה כמה מהסרט כבר נצרב, מ-0 עד 1
    """
    codec = (codec or "").lower()
    if early is None or fps <= 0 or not any(
            name in codec for name in ("264", "265", "hevc")):
        return None
    began = time.monotonic()

    def left() -> float:
        part = done()
        if part <= 0:
            return float("inf")
        spent = time.monotonic() - began
        return spent / min(1.0, part) - spent

    return Weld(video, dst.with_name(dst.stem + ".live.mp4"), segments, span,
                duration, fps, codec, audio, track, early, left)
