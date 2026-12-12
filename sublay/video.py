"""Offline subtitling: run a media file through the pipeline, then write, embed or burn subtitles."""

import collections
import dataclasses
import glob
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import config, core
from .core import _wide, log

TRACKS = ("translation", "combined", "source")

# ISO 639-1 as the STT reports it -> (ISO 639-2/T for file names and track metadata, name for titles).
# fmt: off
LANGS = {
    "ar": ("ara", "Arabic"), "cs": ("ces", "Czech"), "da": ("dan", "Danish"), "de": ("deu", "German"),
    "el": ("ell", "Greek"), "en": ("eng", "English"), "es": ("spa", "Spanish"), "fi": ("fin", "Finnish"),
    "fr": ("fra", "French"), "he": ("heb", "Hebrew"), "hi": ("hin", "Hindi"), "hu": ("hun", "Hungarian"),
    "id": ("ind", "Indonesian"), "it": ("ita", "Italian"), "ja": ("jpn", "Japanese"), "ko": ("kor", "Korean"),
    "nl": ("nld", "Dutch"), "no": ("nor", "Norwegian"), "pl": ("pol", "Polish"), "pt": ("por", "Portuguese"),
    "ro": ("ron", "Romanian"), "ru": ("rus", "Russian"), "sv": ("swe", "Swedish"), "th": ("tha", "Thai"),
    "tr": ("tur", "Turkish"), "uk": ("ukr", "Ukrainian"), "vi": ("vie", "Vietnamese"), "zh": ("zho", "Chinese"),
}
# fmt: on

MATROSKA = {".mkv", ".mka", ".mks", ".mk3d"}
# Containers whose subtitle codecs can't carry styling, so every track goes in plain.
UNSTYLED = {".mp4": "mov_text", ".m4v": "mov_text", ".mov": "mov_text", ".webm": "webvtt"}
# Subtitle codecs that convert to those; image-based ones (PGS, DVD, DVB) don't.
TEXT_SUBS = {"ass", "ssa", "subrip", "srt", "webvtt", "mov_text", "text", "microdvd", "subviewer"}
# Audio codecs containers other than Matroska hold, and what others are converted to there.
AUDIO_CODECS = {
    **dict.fromkeys((".mp4", ".m4v", ".mov"), ({"aac", "mp3", "alac", "flac", "opus", "ac3", "eac3"}, "aac")),
    ".webm": ({"opus", "vorbis"}, "libopus"),
}
# -o is always a video; these only hold audio.
AUDIO_ONLY = {".mp3", ".m4a", ".m4b", ".aac", ".flac", ".ogg", ".oga", ".opus", ".wav", ".wma", ".mka"}
# A video made for an audio file: its cover art scaled to between these many lines, or black
# at the larger, with this many frames a second (how finely burned-in subtitles are timed).
STILL_HEIGHT = (540, 1080)
STILL_FPS = 10

SOFTWARE = {
    "h264": ["libx264", "-preset", "medium"],
    "hevc": ["libx265", "-preset", "medium", "-x265-params", "log-level=error"],
    "av1": ["libsvtav1", "-preset", "8"],
    "vp9": ["libvpx-vp9", "-row-mt", "1", "-deadline", "good", "-cpu-used", "3"],
    "vp8": ["libvpx", "-deadline", "good", "-cpu-used", "3"],
}
HW_PIX = {"yuv420p", "yuvj420p", "nv12", "yuv420p10le", "p010le"}


@dataclass
class Line:
    start: float
    end: float
    pieces: list | None
    side: int = -1
    src: str = ""
    lang: str = ""
    tr: str = ""


@dataclass
class Cue:
    start: float
    end: float
    side: int
    src: str
    # Translation, or the source itself where there is none (skipped language, not translating).
    tr: str


class Collector(core.Sink):
    """Keeps the lines, reporting progress through duration (seconds, or None if unknown) as
    they're heard and, if translating, translated. With later set, progress is of the whole
    job: later() estimates the seconds still to come after this step, which gets its share of
    the bar by how long it's taking."""

    def __init__(self, duration=None, translating=False):
        self.lines = {}
        self.lock = threading.Lock()
        self.duration, self.translating = duration, translating
        self.heard = self.translated = 0.0
        self.transcribed = False
        self.later = lambda: 0
        self.began = None
        # The share of the bar reported so far, which only grows.
        self.overall = 0.0

    def timing(self, uid, start, end, pieces):
        with self.lock:
            self.lines[uid] = Line(start, end, pieces)
            self.heard = max(self.heard, end)
            self._progress()

    def source(self, side, uid, text, lang, final, draft):
        with self.lock:
            if final and uid in self.lines:
                line = self.lines[uid]
                line.side, line.src, line.lang, line.tr = side, text, lang, ""

    def translation(self, uid, text, final):
        with self.lock:
            if final and uid in self.lines:
                self.lines[uid].tr = text
                self.translated = max(self.translated, self.lines[uid].end)
                self._progress()

    def _progress(self, force=False):
        if not self.duration:
            return
        text = f"{'transcribed ' if self.transcribed else 'transcribing'} {core.clock(self.heard)}"
        if self.translating:
            # Translating ends the step, so it's never shown done.
            text += f", translating {core.clock(self.translated)}"
        frac = min((self.translated if self.translating else self.heard) / self.duration, 1)
        now = time.monotonic()
        self.began = self.began or now
        if frac:
            # This step's whole time, at its pace so far, against that plus what comes later.
            step = (now - self.began) / frac
            later = self.later()
            frac *= step / (step + later) if step + later else 1
        self.overall = max(self.overall, frac)
        core.progress(self.overall, f"{text}, total {core.clock(self.duration)}", force)

    def drop(self, uid):
        with self.lock:
            self.lines.pop(uid, None)

    def done_transcribing(self):
        with self.lock:
            self.transcribed = True
            self._progress(force=True)


def _width(text):
    return sum(2 if _wide(c) else 1 for c in text)


def split_text(text, fracs):
    """Split text at the break nearest to each fraction of its length, preferring sentence ends,
    then commas, then spaces (or any point between wide characters). None if it can't."""
    parts, lo, n = [], 0, len(text)
    for f in fracs:
        best = None
        for i in range(lo + 1, n):
            a, b = text[i - 1], text[i]
            spaced = b == " " or _wide(a) or _wide(b)
            if a in ".!?。！？…♪" and spaced:
                cost = 0.0
            elif a in ",;:、，；：" and spaced:
                cost = 0.03
            elif b == " " or (_wide(a) and _wide(b)):
                cost = 0.06
            else:
                continue
            score = abs(i - f * n) / n + cost
            if best is None or score < best[0]:
                best = (score, i)
        if best is None:
            return None
        part = text[lo : best[1]].strip()
        if not part:
            return None
        parts.append(part)
        lo = best[1]
    last = text[lo:].strip()
    return parts + [last] if last else None


def _cuts(start, end, pieces, n):
    """(time, fraction of the text) for each of n-1 split points. With STT timestamps (absolute
    (start, end, chars) pieces), splits go in the pauses between words/segments, at how far into
    the text the speech has got by then."""
    if pieces:
        total = sum(c for *_, c in pieces) or 1
        bounds, done = [], 0
        for (_, b0, c0), (a1, _, _) in zip(pieces, pieces[1:]):
            done += c0
            bounds.append(((b0 + a1) / 2, done / total, a1 - b0))
        cuts, lo = [], 0
        for k in range(1, n):
            options = range(lo, len(bounds) - (n - 1 - k))
            if not options:
                break
            i = min(options, key=lambda i: abs(bounds[i][1] - k / n) - min(bounds[i][2], 0.5) * 0.2)
            cuts.append(bounds[i][:2])
            lo = i + 1
        if len(cuts) == n - 1:
            return cuts
    return [(start + (end - start) * k / n, k / n) for k in range(1, n)]


def build_cues(lines, s):
    cues = []
    for line in lines:
        start, end = line.start, line.end
        pieces = line.pieces and [(start + a, start + b, c) for a, b, c in line.pieces]
        if pieces:
            # VAD keeps some audio before speech starts.
            start = max(start, min(pieces[0][0] - 0.1, end - s["min_cue_s"]))
        dur = end - start
        tr = line.tr or line.src
        longest = max(_width(tr), _width(line.src))
        n = max(math.ceil(dur / s["max_cue_s"]), math.ceil(longest / s["max_cue_chars"]), 1)
        n = max(1, min(n, int(dur / s["min_cue_s"]), _width(line.src) // s["min_cue_chars"]))
        while n > 1:
            cuts = _cuts(start, end, pieces, n)
            fracs = [f for _, f in cuts]
            src_parts, tr_parts = split_text(line.src, fracs), split_text(tr, fracs)
            if src_parts and tr_parts:
                times = [start] + [t for t, _ in cuts] + [end]
                cues += [Cue(t0, t1, line.side, a, b) for t0, t1, a, b in zip(times, times[1:], src_parts, tr_parts)]
                break
            n -= 1
        else:
            cues.append(Cue(start, end, line.side, line.src, tr))
    cues.sort(key=lambda c: c.start)
    # Let cues linger after speech ends, and last at least min_cue_s, without running into the
    # next cue on the same side.
    by_side = collections.defaultdict(list)
    for c in cues:
        by_side[c.side].append(c)
    for group in by_side.values():
        for c, nxt in zip(group, group[1:] + [None]):
            want = max(c.end + s["linger_s"], c.start + s["min_cue_s"])
            c.end = max(c.end, min(want, nxt.start - 0.05) if nxt else want)
    return cues


def ass_color(spec):
    spec = spec.strip()
    m = re.fullmatch(r"rgba?\(([^)]*)\)", spec)
    if m:
        parts = [p.strip() for p in m[1].split(",")]
        r, g, b = (int(float(x)) for x in parts[:3])
        a = parts[3] if len(parts) > 3 else "255"
        a = round(float(a) * 255) if "." in a else int(a)
    else:
        from PyQt6.QtGui import QColor

        c = QColor(spec)
        if not c.isValid():
            raise SystemExit(f"can't parse color {spec!r}")
        r, g, b, a = c.red(), c.green(), c.blue(), c.alpha()
    return f"&H{255 - a:02X}{b:02X}{g:02X}{r:02X}"


def _ass_time(t):
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def _ass_text(text):
    return text.replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def write_ass(path, cues, track, cfg, size, title, boxes=False):
    """boxes: draw each paragraph's background as one rounded box (for burning, where the
    fonts are known to be the ones libass lays the text out with here) instead of libass's own
    square box per line, which overlap where lines meet and show darker there when translucent."""
    s, o = cfg["video"], cfg["overlay"]
    w, h = size
    # Sizes in [video] are for 1080 lines; libass scales to the actual video.
    res_y = 1080
    res_x = round(res_y * w / h)
    margin = round(res_x * (1 - s["width"]) / 2)
    bg = ass_color(o["background"])
    sizes = {"Source": s["source_size"], "Translation": s["translation_size"]}
    colors = {"Source": o["source_color"], "Translation": o["translation_color"]}

    def ass(styles, events):
        # fmt: off
        return "\n".join([
            "[Script Info]", f"Title: {title}", "ScriptType: v4.00+", f"PlayResX: {res_x}", f"PlayResY: {res_y}",
            "WrapStyle: 0", "ScaledBorderAndShadow: yes", "YCbCr Matrix: None", "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding", *styles, "",
            "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            *events]) + "\n"
        # fmt: on

    def style(name, color, back, border, outline, align=2):
        return (
            f"Style: {name},{o['font']},{sizes.get(name, 20)},{color},&H000000FF,{back},{back},-1,0,0,0,"
            f"100,100,0,0,{border},{outline},0,{align},{margin},{margin},{s['margin_v']},1"
        )

    def paragraphs(c):
        if track == "source":
            return ["Source"], [c.src]
        if track == "translation" or c.tr == c.src:
            return ["Translation"], [c.tr]
        return ["Source", "Translation"], [c.src, c.tr]

    # A blank line this size between paragraphs keeps their boxes apart.
    gap = f"\\N{{\\fs{round(s['source_size'] * 0.35)}\\alpha&HFF&}}\\h" if boxes else ""

    def event(c, layer=0, hidden=()):
        """hidden: the paragraphs to lay out but not show."""
        # Split channels: left speaker in the bottom left of the text area, right in the bottom right.
        an = {-1: "", 0: "{\\an1}", 1: "{\\an3}"}[c.side]
        names, texts = paragraphs(c)
        text = an
        for i, (name, t) in enumerate(zip(names, texts)):
            if i:
                text += f"{gap}\\N{{\\r{name}}}"
            text += ("{\\alpha&HFF&}" if i in hidden else "") + _ass_text(t)
        return f"Dialogue: {layer},{_ass_time(c.start)},{_ass_time(c.end)},{names[0]},,0,0,0,,{text}"

    if not boxes:
        styles = [style(n, ass_color(colors[n]), bg, 3, max(2, round(sizes[n] * 0.15))) for n in sizes]
        Path(path).write_text(ass(styles, [event(c) for c in cues]), encoding="utf-8")
        return
    found = _measure(cues, paragraphs, event, ass, style, (res_x, res_y), Path(path).parent)
    events = []
    for t0, t1, _, (x0, y0, x1, y1) in found:
        # Only widened: line boxes have room above and below the text already, and taller
        # boxes would overlap those of cues libass stacks right on top.
        pad = s["box_padding"]
        events.append(
            f"Dialogue: 0,{_ass_time(t0)},{_ass_time(t1)},Box,,0,0,0,,{{\\pos(0,0)\\p1}}"
            + _rounded(x0 - pad, y0, x1 + pad, y1, s["box_radius"])
        )
    events += [event(c, 1) for c in cues]
    styles = [style(n, ass_color(colors[n]), "&HFF000000", 1, 0) for n in sizes]
    styles.append(style("Box", bg, "&HFF000000", 1, 0, align=7))
    Path(path).write_text(ass(styles, events), encoding="utf-8")


def _measure(cues, paragraphs, event, ass, style, res, tmp):
    """Where libass puts each paragraph: (start, end, style name, (x0, y0, x1, y1) in PlayRes
    pixels) over each stretch of time it stays put. The cues are played one frame for each
    stretch between cue starts and ends, so libass stacks cues that overlap the way it will
    when burning, with only one kind of paragraph (style, split-channel side) shown at a
    time as a white box per line, whose bounds ffmpeg's bbox reports."""
    cs = lambda t: max(0, round(t * 100))
    points = sorted({cs(t) for c in cues for t in (c.start, c.end)})
    at = {p: i for i, p in enumerate(points)}
    white = "&H00FFFFFF"
    kinds = sorted({(c.side == 1, n) for c in cues for n in paragraphs(c)[0]})
    rects = collections.defaultdict(dict)  # frame -> kind -> rect
    for kind in kinds:
        frames = []
        for c in cues:
            names = paragraphs(c)[0]
            # The other paragraphs are laid out too, hidden, so every cue takes its room.
            hidden = [i for i, n in enumerate(names) if (c.side == 1, n) != kind]
            # Frame k shows what's on screen from points[k] to points[k + 1].
            a, b = at[cs(c.start)], at[cs(c.end)]
            frames.append(event(dataclasses.replace(c, start=max(0, a - 0.25), end=b - 0.25), hidden=hidden))
        path = tmp / "measure.ass"
        # An outline of 1 makes libass draw the box around each line: its line height and
        # advance, 1px bigger on every side.
        path.write_text(
            ass([style(n, white, white, 3, 1) for n in ("Source", "Translation")], frames), encoding="utf-8"
        )
        # fmt: off
        r = _run(["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", "-f", "lavfi", "-i",
                  f"color=black:s={res[0]}x{res[1]}:r=1:d={len(points)},format=rgb24,subtitles={path},"
                  "format=gray,bbox", "-f", "null", "-"], capture_output=True, text=True)
        # fmt: on
        if r.returncode:
            raise SystemExit(f"ffmpeg couldn't lay out the subtitles: {r.stderr.strip()[-500:]}")
        for m in re.finditer(r"n:(\d+) .*?x1:(\d+) x2:(\d+) y1:(\d+) y2:(\d+)", r.stderr):
            k, x1, x2, y1, y2 = map(int, m.groups())
            rects[k][kind] = (x1 + 1, y1 + 1, x2, y2)
    found, open_ = [], {}
    for k in range(len(points)):
        now = rects.get(k, {})
        for kind, (start, rect) in list(open_.items()):
            if now.get(kind) != rect:
                found.append((points[start] / 100, points[k] / 100, kind[1], rect))
                del open_[kind]
        for kind, rect in now.items():
            if kind not in open_:
                open_[kind] = (k, rect)
    return sorted(found)


def _rounded(x0, y0, x1, y1, r):
    """An ASS drawing of a rectangle with corners rounded to radius r."""
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    k = r * 0.448  # cubic Bézier handle for a quarter circle: r * (1 - 0.552)
    f = lambda *v: " ".join(f"{round(x, 1):g}" for x in v)
    return (
        f"m {f(x0 + r, y0)} l {f(x1 - r, y0)} b {f(x1 - k, y0, x1, y0 + k, x1, y0 + r)} "
        f"l {f(x1, y1 - r)} b {f(x1, y1 - k, x1 - k, y1, x1 - r, y1)} "
        f"l {f(x0 + r, y1)} b {f(x0 + k, y1, x0, y1 - k, x0, y1 - r)} "
        f"l {f(x0, y0 + r)} b {f(x0, y0 + k, x0 + k, y0, x0 + r, y0)}"
    )


def _srt_time(t):
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def write_srt(path, cues, track):
    out = []
    for i, c in enumerate(cues, 1):
        text = {"source": c.src, "translation": c.tr}.get(track) or (c.tr if c.tr == c.src else f"{c.src}\n{c.tr}")
        out += [str(i), f"{_srt_time(c.start)} --> {_srt_time(c.end)}", text, ""]
    Path(path).write_text("\n".join(out), encoding="utf-8")


def _vtt_time(t):
    return _srt_time(t).replace(",", ".")


def write_vtt(path, cues, track):
    out = ["WEBVTT", ""]
    for c in cues:
        text = {"source": c.src, "translation": c.tr}.get(track) or (c.tr if c.tr == c.src else f"{c.src}\n{c.tr}")
        text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        out += [f"{_vtt_time(c.start)} --> {_vtt_time(c.end)}", text, ""]
    Path(path).write_text("\n".join(out), encoding="utf-8")


# Set while run() works for a client of live mode, which can cancel it: the ffmpeg processes
# started meanwhile are killed then. Live mode runs one job at a time.
_cancel = None
_procs = set()


def _check():
    if _cancel is not None and _cancel.is_set():
        raise SystemExit("cancelled")


def _run(cmd, capture_output=False, text=False, timeout=None):
    """subprocess.run that a cancelled job kills."""
    _check()
    pipe = subprocess.PIPE if capture_output else None
    with subprocess.Popen(cmd, stdout=pipe, stderr=pipe, text=text) as p:
        _procs.add(p)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise
        finally:
            _procs.discard(p)
    _check()
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _span(lo, hi):
    """Reports a step's progress (frac, text) as its part of the job's bar, from lo to hi."""
    return lambda frac, text: core.progress(lo + (hi - lo) * frac, text)


def _ffmpeg(cmd, duration, what, report=core.progress):
    """Runs an ffmpeg command, reporting its progress through duration (seconds, or None if
    unknown) to report(frac, text); returns its exit code. A cancelled job kills it."""
    _check()
    cmd = [cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as p:
        _procs.add(p)
        try:
            assert p.stdout is not None
            for line in p.stdout:
                key, _, value = line.strip().partition("=")
                if key == "out_time_us" and value.isdigit() and duration:
                    at = min(int(value) / 1e6, duration)
                    report(at / duration, f"{what} {core.clock(at)}, total {core.clock(duration)}")
        finally:
            _procs.discard(p)
    _check()
    return p.returncode


def duration(info):
    try:
        return float(info["format"]["duration"]) or None
    except (KeyError, ValueError):
        return None


def probe(path):
    # fmt: off
    r = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-show_chapters", "-of", "json",
              str(path)],
             capture_output=True, text=True)
    # fmt: on
    if r.returncode:
        raise SystemExit(f"ffprobe failed on {path}: {r.stderr.strip()}")
    return json.loads(r.stdout)


def video_stream(info):
    return next(
        (s for s in info["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )


def video_bitrate(info, v):
    if v.get("bit_rate"):
        return int(v["bit_rate"])
    for k, val in v.get("tags", {}).items():
        if k.upper().startswith("BPS") and val.isdigit():
            return int(val)
    fmt = info["format"]
    total = int(fmt.get("bit_rate") or 0) or int(int(fmt["size"]) * 8 / float(fmt["duration"]))
    others = sum(int(s.get("bit_rate") or 0) for s in info["streams"] if s is not v)
    return max(total - others, 100_000)


def _encoders():
    r = _run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return set(re.findall(r"^ \S{6} (\S+)", r.stdout, re.M))


def hw_encoder(cfg, codec, pix_fmt, w, h):
    """First hardware encoder for the source codec that can encode a frame of its size and decodes
    back at that size, as (kind, vaapi device or None, encoder, upload format), or None."""
    b = cfg["video"]["burn"]
    if b["hwaccel"] == "none" or pix_fmt not in HW_PIX:
        return None
    fmt = "p010" if "10" in pix_fmt else "nv12"
    name = {"mpeg2video": "mpeg2"}.get(codec, codec)
    have = _encoders()
    cands = []
    if b["hwaccel"] in ("auto", "vaapi"):
        cands += [("vaapi", d) for d in ([b["device"]] if b["device"] else sorted(glob.glob("/dev/dri/renderD*")))]
    if b["hwaccel"] in ("auto", "nvenc"):
        cands.append(("nvenc", None))
    for kind, dev in cands:
        enc = f"{name}_{kind}"
        if enc not in have:
            continue
        test = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=black:s={w}x{h}:d=0.1"]
        if kind == "vaapi":
            assert dev is not None
            test += ["-vaapi_device", dev, "-vf", f"format={fmt},hwupload"]
        else:
            test += ["-pix_fmt", "p010le" if fmt == "p010" else fmt]
        with tempfile.TemporaryDirectory(prefix="sublay-") as tmp:
            frame = Path(tmp) / "probe.mkv"
            test += ["-c:v", enc, "-frames:v", "1", str(frame)]
            try:
                if _run(test, capture_output=True, timeout=30).returncode:
                    continue
            except subprocess.TimeoutExpired:
                continue
            # radeonsi's av1_vaapi pads to its block size without signalling the crop.
            r = _run(
                ["ffmpeg", "-hide_banner", "-i", str(frame), "-vf", "showinfo", "-f", "null", "-"],
                capture_output=True,
                text=True,
            )
            got = re.search(r" s:(\d+)x(\d+) ", r.stderr)
            if got and (int(got[1]), int(got[2])) == (w, h):
                return kind, dev, enc, fmt
            core.dlog(f"{enc} on {dev} decodes as {got and got[1]}x{got and got[2]}, not {w}x{h}")
    return None


class EncodeError(Exception):
    pass


def _encoder(attempt, codec, pix):
    """(encoder, kind, global args, filter suffix, codec args) for a hw_encoder() result or software."""
    if attempt is None:
        sw = SOFTWARE.get(codec, [codec])
        return sw[0], "software", [], "", ["-c:v", *sw, "-pix_fmt", pix]
    kind, dev, encoder, fmt = attempt
    if kind == "vaapi":
        return encoder, kind, ["-vaapi_device", dev], f",format={fmt},hwupload", ["-c:v", encoder]
    return encoder, kind, [], "", ["-c:v", encoder, "-pix_fmt", pix]


def _quality(encoder, kind):
    """Constant-quality option and the (best, worst) range searched, or None if there isn't one."""
    if kind == "vaapi":
        # av1_vaapi takes 0-255 instead of the usual QP scale.
        return (
            ("-global_quality", 30, 230)
            if encoder.startswith("av1")
            else ("-global_quality", 12, 45)
            if encoder[:4] in ("h264", "hevc")
            else None
        )
    if kind == "nvenc":
        return "-cq", 12, 51
    return {
        "libx264": ("-crf", 12, 40),
        "libx265": ("-crf", 12, 40),
        "libsvtav1": ("-crf", 12, 58),
        "libvpx-vp9": ("-crf", 12, 58),
    }.get(encoder)


def _rate_control(encoder, kind, flag, q):
    if kind == "vaapi":
        return ["-rc_mode", "CQP", flag, str(q)]
    if kind == "nvenc" or encoder == "libvpx-vp9":
        return ["-b:v", "0", flag, str(q)]
    return [flag, str(q)]


def _has_vmaf():
    r = _run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    return " libvmaf " in r.stdout


def burn_size(v, b):
    """Output size: the source's, or upscaled to min_height so small videos get legible subtitles."""
    w, h = v["width"], v["height"]
    if not b["min_height"] or h >= b["min_height"]:
        return w, h
    return round(w * b["min_height"] / h / 2) * 2, round(b["min_height"] / 2) * 2


def _filters(v, ass, size):
    scale = f"scale={size[0]}:{size[1]}:flags=lanczos," if size != (v["width"], v["height"]) else ""
    return f"{scale}subtitles={ass}"


def _references(media, info, v, vf, tmp, b):
    """Short lossless clips of the video with subtitles rendered in, spread over the video."""
    pix = v.get("pix_fmt", "yuv420p")
    dur = float(v.get("duration") or info["format"].get("duration") or 0)
    n, length = b["samples"], b["sample_s"]
    spans = [(None, None)] if dur <= n * length * 2 else [(dur * (i + 0.5) / n - length / 2, length) for i in range(n)]
    refs = []
    for i, (ss, t) in enumerate(spans):
        ref = Path(tmp) / f"ref{i}.mkv"
        # -copyts keeps the original timestamps, which the subtitles filter needs; Matroska
        # can't take them afterwards.
        # fmt: off
        cmd = ["ffmpeg", "-v", "error", "-y", *(["-ss", f"{ss:.3f}", "-copyts"] if ss is not None else []),
               "-i", str(media), *(["-t", str(t)] if t else []), "-map", f"0:{v['index']}",
               "-vf", f"{vf},setpts=PTS-STARTPTS", "-c:v", "ffv1", "-pix_fmt", pix, "-fps_mode", "passthrough", str(ref)]
        # fmt: on
        if _run(cmd).returncode:
            raise SystemExit("ffmpeg failed to cut quality samples")
        refs.append(ref)
    return refs


def _last_line(text):
    return (text.strip().splitlines() or ["no output"])[-1]


def _vmaf(dist, ref):
    # fmt: off
    r = _run(["ffmpeg", "-hide_banner", "-i", str(dist), "-i", str(ref), "-lavfi",
              f"libvmaf=n_threads={os.cpu_count()}", "-f", "null", "-"],
             capture_output=True, text=True)
    # fmt: on
    m = re.search(r"VMAF score: ([\d.]+)", r.stderr)
    if not m:
        raise EncodeError(f"vmaf failed: {_last_line(r.stderr)}")
    return float(m[1])


def _search(refs, enc, quality, target, tmp):
    """The worst quality setting whose mean VMAF over the samples still reaches target."""
    encoder, kind, pre, suffix, args = enc
    flag, lo, hi = quality
    scores = {}

    def score(q):
        total = 0.0
        for i, ref in enumerate(refs):
            dist = Path(tmp) / f"dist{i}.mkv"
            # fmt: off
            cmd = ["ffmpeg", "-v", "error", "-y", *pre, "-i", str(ref), *(["-vf", suffix[1:]] if suffix else []),
                   *args, *_rate_control(encoder, kind, flag, q), "-an", str(dist)]
            # fmt: on
            r = _run(cmd, capture_output=True, text=True)
            if r.returncode:
                raise EncodeError(_last_line(r.stderr))
            total += _vmaf(dist, ref)
        scores[q] = total / len(refs)
        core.dlog(f"{encoder} {flag.lstrip('-')} {q}: vmaf {scores[q]:.2f}")
        return scores[q]

    # Higher settings are worse; find the highest that still passes.
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if score(mid) >= target:
            lo = mid
        else:
            hi = mid - 1
    return lo, scores.get(lo) or score(lo)


def burn(cfg, media, ass, out, info, chapters=None, report=core.progress):
    """chapters: an FFMETADATA file whose chapters replace media's."""
    b = cfg["video"]["burn"]
    v = video_stream(info)
    if not v:
        return _burn_still(media, ass, out, info, chapters, report)
    codec, pix = v["codec_name"], v.get("pix_fmt", "yuv420p")
    rate = video_bitrate(info, v)
    size = burn_size(v, b)
    vf = _filters(v, ass, size)
    if size != (v["width"], v["height"]):
        log(f"upscaling {v['width']}x{v['height']} to {size[0]}x{size[1]}")
    # Without a quality search, more pixels need proportionally more bits.
    target = int(rate * b["bitrate_scale"] * size[0] * size[1] / (v["width"] * v["height"]))
    hw = hw_encoder(cfg, codec, pix, *size)
    sub_maps, sub_codecs, _ = _carried_subs(info, out)
    maps = ["-map", f"0:{v['index']}", "-map", "0:a?", *sub_maps]
    if chapters:
        maps += ["-map_chapters", "1"]
    if out.suffix.lower() in MATROSKA:
        maps += ["-map", "0:t?"]
    # fmt: off
    tail = ["-c:a", "copy", *_carried_audio(info, out), "-c:s", "copy", *sub_codecs, "-fps_mode", "passthrough",
            str(out)]
    # fmt: on
    with tempfile.TemporaryDirectory(prefix="sublay-") as tmp:
        refs = None
        if b["vmaf"] and _has_vmaf():
            log("cutting quality samples")
            refs = _references(media, info, v, vf, tmp, b)
        elif b["vmaf"]:
            log("ffmpeg has no libvmaf, so quality can't be measured; going by bitrate")
        for attempt in ([hw] if hw else []) + [None]:
            enc = _encoder(attempt, codec, pix)
            encoder, kind, pre, suffix, args = enc
            where = f"{encoder}{f' on {attempt[1]}' if attempt and attempt[1] else ''}"
            quality = refs and _quality(encoder, kind)
            try:
                if quality:
                    log(f"finding the {where} setting that reaches VMAF {b['vmaf']}")
                    q, got = _search(refs, enc, quality, b["vmaf"], tmp)
                    rc = _rate_control(encoder, kind, quality[0], q)
                    how = f"{quality[0].lstrip('-')} {q} (VMAF {got:.1f})"
                else:
                    rc = ["-b:v", str(target)]
                    how = f"{target // 1000} kb/s"
            except EncodeError as e:
                if attempt is None:
                    raise SystemExit(f"quality search failed: {e}") from None
                log(f"{where} failed ({e}), trying software")
                continue
            log(f"burning in with {where} at {how}")
            # fmt: off
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *pre, "-i", str(media),
                   *(["-i", str(chapters)] if chapters else []), *maps,
                   "-vf", f"{vf}{suffix}", *args, *rc, *tail]
            # fmt: on
            if _ffmpeg(cmd, duration(info), "burning", report) == 0:
                new = video_bitrate(probe(out), video_stream(probe(out)))
                log(f"video at {new // 1000} kb/s, source {rate // 1000} kb/s")
                return
            if attempt is not None:
                log("hardware encode failed, retrying in software")
    out.unlink(missing_ok=True)
    raise SystemExit("ffmpeg failed to burn in subtitles")


def _carried_audio(info, out):
    """The -c:a arguments that convert media's audio tracks out's container can't hold."""
    allowed, codec = AUDIO_CODECS.get(out.suffix.lower(), (None, None))
    audio = [st for st in info["streams"] if st["codec_type"] == "audio"]
    return [
        arg
        for j, st in enumerate(audio)
        if allowed and st.get("codec_name") not in allowed
        for arg in (f"-c:a:{j}", codec)
    ]


def still_size(info):
    """The size of the video made for an audio file (see STILL_HEIGHT)."""
    lo, hi = STILL_HEIGHT
    cover = next((st for st in info["streams"] if st.get("disposition", {}).get("attached_pic")), None)
    if not cover:
        return round(hi * 16 / 9 / 2) * 2, hi
    w, h = cover["width"], cover["height"]
    height = min(max(h, lo), hi)
    return round(w * height / h / 2) * 2, round(height / 2) * 2


def _still(media, info, out, tmp):
    """For an audio file: (ffmpeg input args, filter to apply, encoder args) that make a video of
    its cover art, or black without one, as long as it."""
    cover = next((st for st in info["streams"] if st.get("disposition", {}).get("attached_pic")), None)
    w, h = still_size(info)
    pic = Path(tmp) / "cover.png"
    # fmt: off
    extract = cover and ["ffmpeg", "-v", "error", "-y", "-i", str(media), "-map", f"0:{cover['index']}",
                         "-frames:v", "1", str(pic)]
    # fmt: on
    if extract and _run(extract).returncode == 0:
        log(f"making the video from the cover art, {w}x{h}")
        source = ["-loop", "1", "-framerate", str(STILL_FPS), "-i", str(pic)]
    else:
        log(f"making the video black, {w}x{h}")
        source = ["-f", "lavfi", "-i", f"color=black:s={w}x{h}:r={STILL_FPS}"]
    vf = f"scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p"
    if out.suffix.lower() == ".webm":
        enc = ["-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-deadline", "realtime", "-cpu-used", "8"]
    else:
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "20"]
    dur = duration(info)
    return source, vf, enc + (["-t", f"{dur:.3f}"] if dur else ["-shortest"])


def _carried_subs(info, out):
    """The -map and -c:s arguments that carry media's subtitle tracks into out, and how many
    there are: converted where out's container can't hold them as they are (MP4/MOV/WebM),
    dropped there if they're images."""
    plain = UNSTYLED.get(out.suffix.lower())
    maps, codecs, n = [], [], 0
    for st in info["streams"]:
        if st["codec_type"] != "subtitle":
            continue
        if plain and st.get("codec_name") not in TEXT_SUBS:
            log(f"dropping subtitle track {st['index']} ({st.get('codec_name')}): {out.suffix} can't hold it")
            continue
        maps += ["-map", f"0:{st['index']}"]
        if plain and st.get("codec_name") != plain:
            codecs += [f"-c:s:{n}", plain]
        n += 1
    return maps, codecs, n


def _burn_still(media, ass, out, info, chapters, report):
    """burn() for an audio file: its still video made with the subtitles drawn in."""
    with tempfile.TemporaryDirectory(prefix="sublay-") as tmp:
        source, vf, enc = _still(media, info, out, tmp)
        sub_maps, sub_codecs, _ = _carried_subs(info, out)
        # fmt: off
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media),
               *(["-i", str(chapters)] if chapters else []), *source,
               *(["-map_chapters", "1"] if chapters else []), "-map", f"{1 + bool(chapters)}:v", "-map", "0:a?", *sub_maps, "-vf", f"{vf},subtitles={ass}", *enc,
               "-c:a", "copy", *_carried_audio(info, out), "-c:s", "copy", *sub_codecs, str(out)]
        # fmt: on
        if _ffmpeg(cmd, duration(info), "burning", report):
            out.unlink(missing_ok=True)
            raise SystemExit("ffmpeg failed to burn in subtitles")


def mux(media, out, info, files=None, langs=None, chapters=None, tmp=None, report=core.progress):
    """Copies media's streams into out, with files ({track: subtitle file}) added as subtitle
    tracks tagged langs[track] = (code, title), and chapters (an FFMETADATA file) replacing
    media's. Subtitles out's container can't hold as they are are converted, or dropped if
    they're images; so are attachments outside Matroska, and audio is converted. An audio file
    gets a video of its cover art or black (made in tmp)."""
    files, langs = files or {}, langs or {}
    suffix = out.suffix.lower()
    plain = UNSTYLED.get(suffix)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(media)]
    for path in files.values():
        cmd += ["-i", str(path)]
    if chapters:
        cmd += ["-i", str(chapters)]
    still = None if video_stream(info) else _still(media, info, out, tmp)
    if still:
        cmd += still[0]
    if chapters:
        cmd += ["-map_chapters", str(len(files) + 1)]
    sub_maps, sub_codecs, kept = _carried_subs(info, out)
    cmd += ["-map", "0", "-map", "-0:s?", "-map", "-0:d?", *sub_maps]
    if still:
        # The cover art is in the picture now, not a stream of its own.
        cmd += ["-map", "-0:v?", "-map", f"{len(files) + bool(chapters) + 1}:v", "-vf", still[1]]
    if suffix not in MATROSKA:
        cmd += ["-map", "-0:t?"]
    for i in range(len(files)):
        cmd += ["-map", f"{i + 1}"]
    cmd += ["-c", "copy", *sub_codecs, *_carried_audio(info, out), *(still[2] if still else [])]
    for j in range(kept if files else 0):
        cmd += [f"-disposition:s:{j}", "-default"]
    for i, track in enumerate(files):
        idx = kept + i
        code, title = langs[track]
        # fmt: off
        cmd += [f"-c:s:{idx}", plain or "ass", f"-metadata:s:s:{idx}", f"language={code}",
                f"-metadata:s:s:{idx}", f"title={title}", f"-metadata:s:s:{idx}", f"handler_name={title}",
                f"-disposition:s:{idx}", "default" if i == 0 else "0"]
        # fmt: on
    cmd.append(str(out))
    if _ffmpeg(cmd, duration(info), "embedding" if files else "copying", report):
        out.unlink(missing_ok=True)
        raise SystemExit(f"ffmpeg failed to write {out}")


def chapters_of(info):
    """The chapters ffprobe found, each with a title ("" if it has none)."""
    return [{**c, "title": c.get("tags", {}).get("title", "")} for c in info.get("chapters", [])]


def write_chapters(path, chapters):
    """An FFMETADATA file of chapters: an input for ffmpeg's -map_chapters, or mpv's
    --chapters-file."""
    out = [";FFMETADATA1"]
    for c in chapters:
        out += ["[CHAPTER]", f"TIMEBASE={c['time_base']}", f"START={c['start']}", f"END={c['end']}"]
        if c["title"]:
            out.append("title=" + re.sub(r"([=;#\\\n])", r"\\\1", c["title"]))
    Path(path).write_text("\n".join(out) + "\n", encoding="utf-8")


SUB_TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->")
SUB_MARKUP = re.compile(r"<[^>]*>|\{[^}]*\}")
SIDECAR_SUBS = (".ass", ".ssa", ".srt", ".vtt")


def _srt_lines(text):
    """(start seconds, text) of each cue in SRT text, markup removed, in order."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        rows = block.strip().split("\n")
        for i, row in enumerate(rows):
            if m := SUB_TIME.match(row):
                h, mi, sec, frac = m.groups()
                text = " ".join(t for r in rows[i + 1 :] if (t := SUB_MARKUP.sub("", r).strip()))
                if text:
                    out.append((int(h) * 3600 + int(mi) * 60 + int(sec) + float(f"0.{frac}"), text))
                break
    return sorted(out)


def existing_subtitles(media, info, skip):
    """(start, text) lines of subtitles that came with media, for context, or []: a file next to
    it named like it (MEDIA.srt, MEDIA.LANG.ass, ...) or a text track in it; the original language
    first (one not in skip), then files, then the default track."""
    skip = set(skip) | {LANGS[c][0] for c in skip if c in LANGS}
    found = []
    for path in sorted(media.parent.iterdir()):
        if path.suffix.lower() in SIDECAR_SUBS and (path.stem == media.stem or path.stem.startswith(f"{media.stem}.")):
            lang = path.stem[len(media.stem) :].rpartition(".")[2]
            found.append(((lang.lower() in skip, 0, 0), path.name, ["-i", str(path)]))
    for st in info["streams"]:
        if st["codec_type"] == "subtitle" and st.get("codec_name") in TEXT_SUBS:
            lang = st.get("tags", {}).get("language", "")
            default = st.get("disposition", {}).get("default", 0)
            found.append(
                (
                    (lang.lower() in skip, 1, -default),
                    f"subtitle track {st['index']}",
                    ["-i", str(media), "-map", f"0:{st['index']}"],
                )
            )
    for _, name, args in sorted(found, key=lambda f: f[0]):
        r = _run(["ffmpeg", "-v", "error", *args, "-f", "srt", "-"], capture_output=True, text=True)
        if r.returncode == 0 and (lines := _srt_lines(r.stdout)):
            log(f"chapter context from {name}")
            return lines
    return []


def chapter_context(chapters, lines, n):
    """The text of the first n lines ((start, text), in order) in each chapter, joined."""
    out = []
    for c in chapters:
        a, b = float(c["start_time"]), float(c["end_time"])
        out.append(" / ".join([t for start, t in lines if a <= start < b][:n]))
    return out


def translate_chapters(cfg, endpoint, chapters, how, lines=(), report=core.progress):
    """chapters with their titles translated where they need it. how: "translation" (just the
    translation) or "combined" ("Translation (Source)"). lines: (start, text) of what's said, in
    order, the first [video] chapters_context of each chapter going to the model as context."""
    skip = set(cfg["translate"]["skip_languages"])
    todo = [i for i, c in enumerate(chapters) if core.wants_translation(c["title"], skip)]
    log(f"translating {len(todo)} chapter title{'s' * (len(todo) != 1)}")
    tr = core.ListTranslator(cfg, endpoint, "chapters", cfg["video"]["chapters_system"], core.SUBTITLE_SLOT)
    n = cfg["video"]["chapters_context"]
    context = None
    if n and lines:
        if tr.takes_context:
            context = chapter_context([chapters[i] for i in todo], lines, n)
        else:
            log("chapter context skipped: the translator has no system prompt to put it in")
    try:
        got = tr.translate(
            [chapters[i]["title"] for i in todo],
            lambda n: report(n / len(todo), f"translating chapters, {n} of {len(todo)}"),
            context,
            "For context only, these are the first lines said in each chapter, "
            "numbered like the titles. Never translate or mention them:",
        )
    except OSError as e:
        log("chapter translation failed:", e)
        return chapters
    out = [dict(c) for c in chapters]
    for i, t in zip(todo, got):
        if t:
            src = chapters[i]["title"]
            out[i]["title"] = t if how == "translation" else f"{t} ({src})"
            log(f"  {src} -> {out[i]['title']}")
    return out


def _runaway(out, first):
    """A translation that ran away instead of ending: much longer than the first pass, or a
    loop over a few words."""
    if first and len(out) > 2.5 * len(first) + 40:
        return True
    words = re.findall(r"\w+", out.lower())
    return len(words) >= 16 and len(set(words)) * 4 < len(words)


# How much longer a line takes to translate in the second pass than in the first (the lookahead
# lengthens the prompt).
REFINE_COST = 1.3
# Seconds per second of media that embedding and burning take, until a run of them is timed.
OUTPUT_PACE = {"embed": 0.01, "burn": 0.5, "still": 0.05}
# Rough seconds a chapter title takes to translate, for sharing out the progress bar.
CHAPTER_SECS = 0.5


def refine(translator, lines, cfg, report=core.progress):
    """Second pass: retranslate every line knowing what comes after it, not just before. The
    context is the first-pass translations, so one bad retranslation can't spread. Progress goes
    to report(frac, text)."""
    n_after, n_before = cfg["video"]["context_after"], cfg["translate"]["context_lines"]
    todo = [l for l in lines if l.src and l.lang not in translator.skip]
    history = []
    log(f"second pass: retranslating {len(todo)} lines with {n_after} lines of lookahead")
    began = time.monotonic()
    for i, line in enumerate(todo):
        _check()
        report(i / len(todo), f"second pass, line {i + 1} of {len(todo)}")
        after = [l.src for l in todo[i + 1 : i + 1 + n_after]]
        try:
            out = translator.translate(line.src, history[-n_before:] if n_before else [], after)
        except OSError as e:
            log("translation failed:", e)
            continue
        first = line.tr
        if out and (_runaway(out, first) or core.bad_translation(line.src, out)):
            core.dlog(f"refined {first!r} ran away, kept: {out[:80]!r}...")
        elif out:
            if out != first:
                core.dlog(f"refined {first!r} -> {out!r}")
            line.tr = out
        if first or line.tr:
            history.append((None, line.src, first or line.tr))
    if todo and translator.final_n:
        core.dlog(
            f"second pass {(time.monotonic() - began) / len(todo):.2f}s a line, "
            f"first pass {translator.final_secs / translator.final_n:.2f}s"
        )


def _lang(code):
    return LANGS.get(code, ("und", code.upper() if code else "Original"))


def run(cfg, mode, media, output, track, fmt=None, chapters=None, engine=None, cancel=None):
    """mode: what --video-subs does; track, fmt, chapters: --video-subs-track, --video-subs-format,
    --video-chapters, or None for the config's. engine: a loaded core.Engine to use instead of
    loading one. cancel: an Event that stops the job as soon as it's set (SystemExit("cancelled"))."""
    global _cancel
    _cancel = cancel
    done = threading.Event()
    running = []
    if cancel is not None:

        def watch():
            while not done.wait(0.2):
                if cancel.is_set():
                    for p in list(_procs):
                        p.kill()
                    for pipeline in running:
                        pipeline.stop()
                    return

        threading.Thread(target=watch, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory(prefix="sublay-") as tmp:
            _run_job(cfg, mode, media, output, track, fmt, chapters, engine, running, Path(tmp))
    finally:
        core.progress(None)
        done.set()
        _cancel = None


def chapters_how(cfg, mode, track, how):
    """What --video-chapters (how, None for the config's) comes to for --video-subs mode and
    --video-subs-track track: "no", "translation" or "combined"."""
    s = cfg["video"]
    how = how or s["chapters"]
    if how != "auto":
        return how
    if not cfg["translate"]["enabled"]:
        return "no"
    return "translation" if mode != "no" and (track or s["subs_track"]) == "translation" else "combined"


def _share(at, this, rest):
    """Where a step taking this seconds ends on a bar at at, with rest seconds after it."""
    return at + (1 - at) * this / (this + rest) if this + rest else 1


def _run_job(cfg, mode, media, output, track, fmt, how, engine, running, tmp):
    media = Path(media)
    if not media.is_file():
        raise SystemExit(f"no such file: {media}")
    s = cfg["video"]
    translating = cfg["translate"]["enabled"]
    info = probe(media)
    v = video_stream(info)
    out = Path(output) if output else None
    # An audio file's video is a still picture: embedded subtitles keep their style in Matroska,
    # burned ones play anywhere in MP4.
    if mode == "embed":
        out = out or media.with_name(f"{media.stem}.subbed{media.suffix if v else '.mkv'}")
        if out.suffix.lower() not in MATROSKA and out.suffix.lower() not in UNSTYLED:
            raise SystemExit(f"can't embed subtitles in {out.suffix or 'that'}; use .mkv, .mp4, .mov or .webm")
    elif mode == "burn":
        out = out or media.with_name(f"{media.stem}.burned{media.suffix if v else '.mp4'}")
    if out and out.suffix.lower() in AUDIO_ONLY:
        raise SystemExit(f"-o is the output video, and {out.suffix} only holds audio")
    if out and not out.parent.is_dir():
        raise SystemExit(f"no such directory: {out.parent}")
    if out and not out.suffix:
        raise SystemExit(f"{out} needs an extension, for the container to write")
    if out and out.resolve() == media.resolve():
        raise SystemExit("output would overwrite the input")

    how = chapters_how(cfg, mode, track, how)
    if how != "no" and not translating:
        raise SystemExit(f"--video-chapters {how} needs translation, which is disabled")
    chapters = chapters_of(info)
    skip = set(cfg["translate"]["skip_languages"])
    if how != "no" and not any(core.wants_translation(c["title"], skip) for c in chapters):
        log("no chapter titles to translate" if chapters else "no chapters")
        how = "no"
    # Translated chapters go into the output video, or next to the input without one.
    sidecar = media.with_name(f"{media.stem}.chapters.txt")
    chapter_secs = CHAPTER_SECS * len(chapters) if how != "no" else 0
    dur = duration(info)
    # Writing a video: burning, copying the input with or without subtitles added, or making one
    # for an audio file.
    step = None if not out else "still" if not v else "burn" if mode == "burn" else "embed"
    output_secs = config.pace(step, OUTPUT_PACE[step]) * dur if step and dur else 0

    chapter_file = None

    def put_chapters(endpoint, at, lines):
        """Translates the chapters on the llama-server at endpoint, with lines ((start, text)) said in
        them as context, as the bar goes from at."""
        nonlocal chapter_file
        end = _share(at, chapter_secs, output_secs)
        new = translate_chapters(cfg, endpoint, chapters, how, lines, _span(at, end))
        chapter_file = tmp / "chapters.txt" if out else sidecar
        write_chapters(chapter_file, new)
        if not out:
            log(f"wrote {sidecar}")
        return end

    if mode == "no":
        if how == "no" and not out:
            raise SystemExit("nothing to do: no subtitles, no chapters to translate and no output video")
        at = 0
        if how != "no":
            # Nothing is transcribed, so the context is whatever subtitles there already are.
            lines = existing_subtitles(media, info, skip) if s["chapters_context"] else []
            server = engine.server if engine else core.LlamaServer(cfg, cfg["translate"]["model"])
            try:
                _check()
                at = put_chapters(server.endpoint, 0, lines)
            finally:
                if not engine:
                    server.stop()
        if out:
            _write_video(mode, cfg, media, out, info, {}, None, chapter_file, step, dur, at, tmp)
        return

    track = track or s["subs_track"] or ("combined" if mode == "burn" else "all")
    if mode == "burn":
        if track == "all":
            raise SystemExit("--video-subs-track all doesn't work with --video-subs burn")
        tracks = ("source" if not translating else track,)
    else:
        tracks = ("source",) if not translating else TRACKS if track == "all" else (track,)
    fmt = fmt or s["subs_format"] or "ass"

    cfg["audio"]["file"] = str(media)
    sink = Collector(duration(info), translating)
    pipeline = core.Pipeline(cfg, sink, live=False, engine=engine)
    running.append(pipeline)
    tr = pipeline.translator if isinstance(pipeline.translator, core.Translator) else None
    refining = tr is not None and s["second_pass"]
    if tr is not None and refining and (tr.m["style"] == "vntl" or not tr.m.get("system")):
        log("second pass skipped: the translator has no system prompt to put lookahead in")
        refining = False

    # Every line again, at the first pass's pace per translation (lines that were joined were
    # translated more than once there), the lines heard so far extrapolated over the file.
    def second_pass():
        if not (tr is not None and refining and sink.heard and sink.duration and tr.final_n):
            return 0
        lines = sum(1 for l in sink.lines.values() if l.src) * sink.duration / sink.heard
        return tr.final_secs / tr.final_n * lines * REFINE_COST

    # One bar for the whole job: each step's share is its expected time.
    sink.later = lambda: second_pass() + chapter_secs + output_secs
    try:
        _check()
        pipeline.start()
        pipeline.wait(sink.done_transcribing)
        _check()
        lines = sorted((l for l in sink.lines.values() if l.src), key=lambda l: l.start)
        at = sink.overall
        if refining and lines:
            end = _share(at, second_pass(), chapter_secs + output_secs)
            refine(tr, lines, cfg, _span(at, end))
            at = end
        _check()
        if how != "no":
            # Chapters are only translated when translating, which needs a server.
            assert pipeline.server is not None
            at = put_chapters(pipeline.server.endpoint, at, [(l.start, l.src) for l in lines])
    finally:
        pipeline.stop()
    _check()
    if not lines:
        if not chapter_file or mode == "burn":
            raise SystemExit("no speech found")
        log("no speech found, so just the chapters")
        if out:
            _write_video(mode, cfg, media, out, info, {}, None, chapter_file, step, dur, at, tmp)
        return

    cues = build_cues(lines, s)
    src_lang = collections.Counter(l.lang for l in lines).most_common(1)[0][0]
    (src_code, src_name), (tr_code, tr_name) = _lang(src_lang), _lang(s["translation_language"])
    langs = {
        "source": (src_code, src_name),
        "translation": (tr_code, tr_name),
        "combined": ("mul", f"{tr_name} + {src_name}"),
    }
    size = (v["width"], v["height"]) if v else still_size(info)

    if mode == "file":
        # Named like video.eng.ass / video.jpn.ass / video.mul.ass, which media servers match to
        # the video by language; after the output video if there is one, else the input.
        if "source" in tracks and "translation" in tracks and src_code == tr_code:
            log(f"source is already {tr_name}, so it's the same as the translation; skipping it")
            tracks = tuple(t for t in tracks if t != "source")
        base = (out or media).with_suffix("")
        for t in tracks:
            path = base.with_name(f"{base.name}.{langs[t][0]}.{fmt}")
            if fmt == "ass":
                write_ass(path, cues, t, cfg, size, langs[t][1])
            else:
                (write_srt if fmt == "srt" else write_vtt)(path, cues, t)
            log(f"wrote {path}")
        if out:
            _write_video(mode, cfg, media, out, info, {}, None, chapter_file, step, dur, at, tmp)
        return
    # Not writing files only, so out is the output video.
    assert out is not None
    styled = mode == "burn" or out.suffix.lower() in MATROSKA
    files = {}
    for t in tracks:
        files[t] = tmp / f"{t}.{'ass' if styled else 'srt'}"
        if styled:
            write_ass(files[t], cues, t, cfg, size, langs[t][1], boxes=mode == "burn")
        else:
            write_srt(files[t], cues, t)
    _write_video(mode, cfg, media, out, info, files, langs, chapter_file, step, dur, at, tmp)


def _write_video(mode, cfg, media, out, info, files, langs, chapters, step, dur, at, tmp):
    """Burns files' one track into media, or copies it with files added, into out; timed for
    the progress bar of the next run."""
    began = time.monotonic()
    if mode == "burn":
        burn(cfg, media, files[next(iter(files))], out, info, chapters, _span(at, 1))
    else:
        mux(media, out, info, files, langs, chapters, tmp, _span(at, 1))
    if dur:
        config.save_pace(step, (time.monotonic() - began) / dur)
    log(f"wrote {out}")
