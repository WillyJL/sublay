"""Audio -> VAD -> STT -> translation pipeline, shared by the live overlay and offline subtitling."""

import atexit
import collections
import fcntl
import http.client
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from . import fetch
from .config import STATE

# Keep game-only Vulkan layers out of the inference processes.
os.environ.update(DISABLE_MANGOHUD="1", DISABLE_LSFGVK="1", DISABLE_LOW_LATENCY_LAYER="1")

import numpy as np

SR = 16000

DEBUG = False
# transcribe_cpp, once load_tc imports it.
tc: Any = None


# Extra receivers of every log line (without the time), e.g. a --video client of live mode.
log_taps = []
# Receivers of progress(frac, text, left): draw_bar, or a --video client of live mode.
progress_taps = []
_out_lock = threading.RLock()
_bar = ""
_progress_at = 0.0
_step_began = None


def log(*a):
    with _out_lock:
        if _bar:
            sys.stdout.write("\r\033[K")
        print(time.strftime("%H:%M:%S"), *a)
        sys.stdout.write(_bar)
        sys.stdout.flush()
    for tap in list(log_taps):
        tap(" ".join(map(str, a)))


def progress(frac, text="", force=False):
    """How far a long step is, frac from 0 to 1, or None once it's over. Taps also get the time
    left in the step, as text, once it can be told. Throttled unless forced."""
    global _progress_at, _step_began
    now = time.monotonic()
    if frac is None:
        _step_began = None
    elif _step_began is None:
        _step_began = now
    if not force and frac is not None and frac < 1 and now - _progress_at < 0.2:
        return
    _progress_at = now
    left = remaining(_step_began, frac) if frac else None
    left = None if left is None else clock(left)
    for tap in list(progress_taps):
        tap(frac, text, left)


def remaining(began, frac):
    """The seconds left at the pace since began (a time.monotonic()) to get to frac; None while
    it's too early to tell."""
    spent = time.monotonic() - began
    if spent < 3 or frac < 0.01:
        return None
    return spent / min(frac, 1) * (1 - min(frac, 1))


def draw_bar(frac, text="", left=None):
    """A progress tap: a bar on the terminal's last line, under the log, gone when frac is None."""
    global _bar
    if not sys.stdout.isatty():
        return
    with _out_lock:
        bar = ""
        if frac is not None:
            n = round(max(0.0, min(frac, 1.0)) * 20)
            bar = f"{'█' * n}{'░' * (20 - n)} {frac:4.0%}"
            bar += f"{f', {left} left' if left else ''}{f' ({text})' if text else ''}"
            bar = bar[: shutil.get_terminal_size().columns - 1]
        if bar != _bar:
            sys.stdout.write(f"\r\033[K{bar}")
            sys.stdout.flush()
            _bar = bar


def clock(secs):
    secs = int(secs)
    return f"{secs // 3600}:{secs // 60 % 60:02}:{secs % 60:02}" if secs >= 3600 else f"{secs // 60}:{secs % 60:02}"


def dlog(*a):
    if DEBUG:
        log("DEBUG", *a)


def _run_dir():
    run_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/sublay-{os.getuid()}"
    os.makedirs(run_dir, mode=0o700, exist_ok=True)
    return run_dir


def live_instance():
    """One live mode at a time. Separate from single_instance(): live mode holds that one only
    while a profile is loaded, so --video and --image can run on their own while it's idle."""
    f = open(os.path.join(_run_dir(), "sublay-live.lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        sys.exit(f"sublay live mode is already running (pid {f.read().strip() or '?'})")
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    return f


def single_instance(give_up=None, image=False):
    """The instance lock, held until the returned file is closed or the process exits (the kernel
    drops it then, so a crash never leaves a stale lock). If another instance holds it: exits, or
    waits when that's a short-lived image translation (image=True marks this one as such), or with
    give_up, waits for it but returns None as soon as give_up() is true."""
    f = open(os.path.join(_run_dir(), "sublay.lock"), "a+")
    waiting = False
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            f.seek(0)
            pid, _, mode = f.read().strip().partition(" ")
            if give_up is None and mode != "image":
                sys.exit(f"sublay is already running (pid {pid or '?'})")
            if not waiting:
                what = "an image translation" if mode == "image" else "the running sublay"
                log(f"waiting for {what} (pid {pid or '?'})")
                waiting = True
            if give_up and give_up():
                f.close()
                return None
            time.sleep(0.5)
    f.truncate(0)
    f.write(f"{os.getpid()} image" if image else str(os.getpid()))
    f.flush()
    return f


def load_tc(verbose):
    global tc
    if verbose:
        import transcribe_cpp
    else:
        # Importing sets up the ggml backends, whose device listing goes straight to stderr
        # before a log callback can be installed.
        saved = os.dup(2)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        try:
            import transcribe_cpp
        finally:
            os.dup2(saved, 2)
            os.close(saved)
            os.close(devnull)
        transcribe_cpp.set_log_callback(lambda level, msg: level == 3 and log("transcribe:", msg.strip()))
    tc = transcribe_cpp


def pick_device(name):
    for d in tc.backends():
        if d.name == name:
            return d
    sys.exit(f"device {name!r} not found; have: {[d.name for d in tc.backends()]}")


class Sink:
    """Where the pipeline reports lines. Called from worker threads."""

    def source(self, side, uid, text, lang, final, draft):
        """side: -1 mixed, 0 left, 1 right."""

    def timing(self, uid, start, end, pieces):
        """Sent right before a final source line. Seconds into the audio; pieces are
        (start, end, chars) relative to start when the STT reports timestamps, else None."""

    def translation(self, uid, text, final):
        pass

    def drop(self, uid):
        pass


@dataclass
class Utterance:
    uid: int
    start: int
    frames: list = field(default_factory=list)
    probs: list = field(default_factory=list)

    def audio(self, n=None):
        return np.concatenate(self.frames[:n])

    def peak(self, n=None):
        return max(self.probs[:n], default=0.0)


class Capture(threading.Thread):
    """System audio -> Silero VAD -> utterances. channel: -1 mixes to mono, 0/1 take left/right.
    realtime: play files at their own pace instead of decoding as fast as possible."""

    def __init__(self, cfg, vad_model, uids, channel=-1, realtime=True):
        super().__init__(daemon=True)
        self.cfg = cfg
        # on_final(uid, audio, start, end, forced, probs), set before the thread starts.
        self.on_final: Callable[..., Any] = lambda *a: None
        self.on_end = lambda: None
        self.uids = uids
        self.channel = channel
        self.realtime = realtime
        self.vad = vad_model.vad_session()
        self.frame = vad_model.vad_info.frame_samples
        ms = self.frame * 1000 / SR
        v = cfg["vad"]
        self.th = v["threshold"]
        self.neg_th = max(self.th - 0.15, 0.01)
        self.silence_frames = int(v["min_silence_ms"] / ms)
        self.min_frames = int(v["min_speech_ms"] / ms)
        self.max_frames = int(v["max_segment_s"] * 1000 / ms)
        self.split_window = int(3000 / ms)
        self.preroll_frames = int(v["preroll_ms"] / ms)
        self.preroll = collections.deque(maxlen=self.preroll_frames)
        self.gate = v.get("gate", True)
        self.min_peak = v.get("min_peak", 0.0)
        # Ungated: leading non-speech longer than this is split into its own line at onset.
        self.lead_max = self.preroll_frames + int(1000 / ms)
        self.agc_max = v["agc_max_gain"]
        self.agc_decay = 0.5 ** (ms / 500)
        self.reset_frames = int(v.get("reset_after_s", 0) * 1000 / ms)
        self.quiet = 0
        self.env = 1e-4
        self.lock = threading.Lock()
        self.current = None
        self.pos = 0
        self.proc = None
        self.listening = threading.Event()
        self.listening.set()
        self.restart = False
        self.stopped = False
        self.forget = False

    def snapshot(self):
        with self.lock:
            u = self.current
            return (u.uid, len(u.frames), u) if u else None

    def _new(self, start, frames=(), probs=()):
        return Utterance(next(self.uids), start, list(frames), list(probs))

    def run(self):
        try:
            self._run()
        finally:
            self.on_end()

    def _run(self):
        channels = 1 if self.channel < 0 else 2
        if self.cfg["audio"].get("file"):
            # fmt: off
            cmd = ["ffmpeg", "-loglevel", "error", *(["-re"] if self.realtime else []),
                   "-i", self.cfg["audio"]["file"], "-f", "f32le", "-ar", str(SR), "-ac", str(channels), "-"]
            # fmt: on
        else:
            cmd = [
                "parec",
                f"--device={self.cfg['audio']['source']}",
                "--format=float32le",
                f"--rate={SR}",
                f"--channels={channels}",
                "--latency-msec=30",
                "--raw",
            ]
        if not self.cfg["audio"].get("file"):
            # Started paused: no parec until listening (the desktop shows a recording indicator).
            self.listening.wait()
            if self.stopped:
                return
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        nbytes = self.frame * 4 * channels
        pending_p = collections.deque()
        pending_a = collections.deque()
        silence = speech = 0
        deaf = False
        while True:
            assert self.proc.stdout is not None
            buf = self.proc.stdout.read(nbytes)
            if len(buf) < nbytes and self.restart:
                # parec stopped by pause(): start it again once listening resumes.
                self.restart = False
                self.proc.wait()
                self._forget()
                pending_a.clear()
                pending_p.clear()
                self.listening.wait()
                if self.stopped:
                    return
                self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
                continue
            if len(buf) < nbytes:
                log("audio capture ended")
                with self.lock:
                    u, self.current = self.current, None
                if u:
                    self.on_final(u.uid, u.audio(), u.start, u.start + len(u.frames), False, u.probs)
                return
            if not self.listening.is_set():
                # A file keeps playing while paused, unheard, so resuming doesn't start it over.
                if not deaf:
                    self._forget()
                    pending_a.clear()
                    pending_p.clear()
                    deaf = True
                continue
            deaf = False
            if self.forget:
                self.forget = False
                self._forget()
                pending_a.clear()
                pending_p.clear()
            a = np.frombuffer(buf, np.float32)
            a = a.copy() if self.channel < 0 else a[self.channel :: 2].copy()
            pending_a.append(a)
            # Silero stops hearing quiet speech after loud audio; normalize what it sees.
            self.env = max(float(np.abs(a).max()), self.env * self.agc_decay, 1e-4)
            gain = min(max(0.3 / self.env, 1.0), self.agc_max)
            probs = self.vad.stream_feed(a * gain).probs
            pending_p.extend(probs)
            # Silero's state can get stuck after loud speech and miss all later quiet speech;
            # starting it over once it has heard nothing for a while snaps it out of that.
            for p in probs:
                self.quiet = self.quiet + 1 if p < 0.05 else 0
            if self.reset_frames and self.quiet >= self.reset_frames:
                self.vad.stream_reset()
                self.quiet = 0
            while pending_p and pending_a:
                a, p = pending_a.popleft(), pending_p.popleft()
                self.pos += 1
                with self.lock:
                    u = self.current
                    if u is None:
                        if p >= self.th or not self.gate:
                            self.current = self._new(
                                self.pos - 1 - len(self.preroll), [*self.preroll, a], [0.0] * len(self.preroll) + [p]
                            )
                            self.preroll.clear()
                            silence, speech = 0, int(p >= self.th)
                        else:
                            self.preroll.append(a)
                        continue
                    u.frames.append(a)
                    u.probs.append(p)
                    onset = not speech and p >= self.th
                    if p < self.neg_th or not (speech or onset):
                        silence += 1
                    else:
                        silence, speech = 0, speech + 1
                    done = discard = None
                    forced = False
                    if onset and len(u.frames) > self.lead_max:
                        cut = len(u.frames) - 1 - self.preroll_frames
                        self.current = self._new(u.start + cut, u.frames[cut:], u.probs[cut:])
                        done = (u, cut)
                    elif speech and silence >= self.silence_frames:
                        keep = len(u.frames) - silence + min(silence, 6)
                        self.current = None if self.gate else self._new(u.start + keep, u.frames[keep:], u.probs[keep:])
                        if speech >= self.min_frames or not self.gate:
                            done = (u, keep)
                        else:
                            discard = u.uid
                        speech = 0
                    elif len(u.frames) >= self.max_frames:
                        tail = u.probs[-self.split_window :]
                        cut = len(u.frames) - len(tail) + int(np.argmin(tail)) + 1
                        rest = len(u.frames) - cut
                        # The cut often lands in a pause, part of which went to the line before.
                        silence = min(silence, rest)
                        speech = rest - silence if speech else 0
                        if self.gate and not speech:
                            self.current = None
                            self.preroll.extend(u.frames[cut:])
                        else:
                            self.current = self._new(u.start + cut, u.frames[cut:], u.probs[cut:])
                        done = (u, cut)
                        forced = True
                if done:
                    u, n = done
                    peak = u.peak(n)
                    dlog(f"line {u.uid} {n * self.frame / SR:.1f}s vad peak {peak:.2f}")
                    if peak < self.min_peak:
                        self.on_final(u.uid, None, 0, 0, False, ())
                    else:
                        self.on_final(u.uid, u.audio(n), u.start, u.start + n, forced, u.probs[:n])
                elif discard is not None:
                    self.on_final(discard, None, 0, 0, False, ())

    def _forget(self):
        """Drop the line being heard and what the VAD remembers, for a fresh start after a pause."""
        with self.lock:
            u, self.current = self.current, None
        if u:
            self.on_final(u.uid, None, 0, 0, False, ())
        self.preroll.clear()
        self.vad.stream_reset()
        self.quiet = 0
        self.env = 1e-4

    def reset(self):
        """_forget() on the capture thread, before the next frame."""
        self.forget = True

    def pause(self, paused):
        """Paused: parec is stopped, so nothing is transcribed and the line being heard is dropped."""
        if not paused:
            self.listening.set()
            return
        self.listening.clear()
        if self.proc and not self.cfg["audio"].get("file"):
            self.restart = True
            self.proc.terminate()

    def stop(self):
        self.stopped = True
        self.listening.set()
        if self.proc:
            self.proc.terminate()


def _chars(text):
    return len(re.sub(r"[\W_]+", "", text))


def _wide(c):
    return unicodedata.east_asian_width(c) in "WF"


def _pieces(r):
    if r.timestamp_kind == "none":
        return None
    p = [(w.t0_ms / 1000, w.t1_ms / 1000, _chars(w.text)) for w in (r.words or r.segments) if w.t1_ms > w.t0_ms]
    return p if len(p) > 1 else None


def _shift(pieces, by, after=0.0):
    return [(a + by, b + by, n) if a >= after else (a, b, n) for a, b, n in pieces]


def _collapse(s, n):
    """Cut runs of a repeated unit (トントントン...) down to n copies."""
    return re.sub(r"(.{1,8}?)\1{%d,}" % n, lambda m: m.group(1) * n, s) if n else s  # noqa: UP031


def bad_translation(src, out):
    """Whether out isn't a translation of src: the model running on or answering as a chatbot
    (far longer than the line), or only symbols (markdown ** copied from its own context)."""
    if len(out) > 4 * len(src) + 60:
        return True
    return not re.search(r"[^\W_]", out) and len(re.findall(r"[^\W_]", src)) >= 2


def _norm(s):
    return re.sub(r"[\W_]+", "", s).lower()


@dataclass
class Heard:
    side: int
    start: float
    end: float
    norm: str
    text: str
    # Loudness every ENV_S seconds from start.
    env: np.ndarray

    ENV_S = 0.1

    def loudness(self, a, b):
        i, j = int((a - self.start) / self.ENV_S), int(np.ceil((b - self.start) / self.ENV_S))
        part = self.env[max(i, 0) : max(j, i + 1)]
        return float(part.mean()) if len(part) else 0.0


class Crosstalk:
    """With split channels each side usually hears the other's speaker too, just quieter, and
    often splits the same speech into lines differently. A line is the same speech when most
    of its text turns up in the other side's lines that are louder where they overlap it;
    only those are kept. Lines of different lengths are compared over the same stretch of
    time, since pauses make a long line's average quieter."""

    def __init__(self, share, sink, translator):
        self.share = share
        self.sink = sink
        self.translator = translator
        self.lock = threading.Lock()
        # Offline, the two sides decode at their own pace and can drift far apart, so keep
        # lines by count rather than by time.
        self.lines = collections.OrderedDict()
        # Lines kept as the copy of something dropped: dropping them too would lose that speech.
        self.kept = set()

    def reset(self):
        with self.lock:
            self.lines.clear()
            self.kept.clear()

    def _across(self, h):
        """Lines from the other side overlapping h, in order."""
        over = [l for l in self.lines.values() if l.side != h.side and min(l.end, h.end) - max(l.start, h.start) > 0.2]
        return sorted(over, key=lambda l: l.start)

    def _echo(self, h):
        """The louder lines h repeats, or None."""
        if not h.norm:
            return None
        louder = []
        for l in self._across(h):
            a, b = max(l.start, h.start), min(l.end, h.end)
            if l.loudness(a, b) > h.loudness(a, b):
                louder.append(l)
        if not louder:
            return None
        joined = "".join(l.norm for l in louder)
        blocks = SequenceMatcher(None, h.norm, joined, autojunk=False).get_matching_blocks()
        return louder if sum(b.size for b in blocks) >= self.share * len(h.norm) else None

    def keep(self, side, uid, start, end, text, audio):
        """False if the line repeats louder ones from the other side. Quieter lines there that
        it (with its own side's lines) repeats are dropped."""
        n = int(Heard.ENV_S * SR)
        frames = audio[: len(audio) // n * n].reshape(-1, n) if len(audio) >= n else audio.reshape(1, -1)
        h = Heard(side, start, end, _norm(text), text, np.sqrt(np.mean(np.square(frames), axis=1)))
        beaten = []
        with self.lock:
            self.lines.pop(uid, None)
            self.lines[uid] = h
            # A line from either side can only turn out to be a copy once the other side's
            # lines covering it are in, which can be this one.
            uids = {id(l): u for u, l in self.lines.items()}
            for x in [h, *self._across(h)]:
                u = uids[id(x)]
                if u in self.kept or (louder := self._echo(x)) is None:
                    continue
                dlog(f"crosstalk: dropping {x.text!r}, quieter copy of {' '.join(l.text for l in louder)!r}")
                del self.lines[u]
                beaten.append(u)
                self.kept.update(uids[id(l)] for l in louder)
            while len(self.lines) > 500:
                self.kept.discard(self.lines.popitem(last=False)[0])
        for u in beaten:
            if u != uid:
                self.translator.drop(u)
                self.sink.drop(u)
        return uid not in beaten


class Transcriber(threading.Thread):
    """partials: re-transcribe the in-progress line every partial_interval_ms. Without them,
    run() returns once the capture has ended and every line is done."""

    def __init__(self, cfg, session, stt_lock, capture, sink, translator, partials=True, crosstalk=None):
        super().__init__(daemon=True)
        self.crosstalk = crosstalk
        self.side = capture.channel
        self.tag = "" if self.side < 0 else "LR"[self.side] + " "
        s = cfg["stt"]
        self.lang = s["models"][s["model"]].get("language") or None
        hints = {"prompt": s["context"], "vocabulary": s["vocabulary"]}
        self.bare_opts = s["models"][s["model"]].get("run", {})
        self.run_opts = {**{k: v for k, v in hints.items() if v}, **self.bare_opts}
        self.leak_ctx = _norm(self.run_opts.get("prompt") or "")
        self.leak_terms = [t for t in map(_norm, self.run_opts.get("vocabulary") or []) if t]
        self.leak_chars = s["leak_min_chars"]
        self.leak_run = s["leak_min_terms"]
        self.hinted = self.run_opts != self.bare_opts
        self.hint_min = s["hint_min_speech_s"]
        self.hint_quiet = (s["hint_quiet_speech_s"], s["hint_quiet_mean_vad"])
        self.interval = s["partial_interval_ms"] / 1000
        self.drop = set(s.get("drop", []))
        ln = cfg["lines"]
        self.drop_re = re.compile(ln["drop_regex"]) if ln["drop_regex"] else None
        self.max_repeats = ln["max_repeats"]
        self.promote_after = ln["promote_after_s"]
        self.merge_gap = ln["merge_gap_s"]
        self.merge_max = ln["merge_max_s"]
        self.sentence_end = tuple(ln["sentence_end"])
        self.short_chars = ln["short_line_chars"]
        self.keep_promoted = ln["keep_promoted"]
        # uid -> (text, lang, frames) of the last partial shown as a promoted (non-draft) line.
        self.promoted = {}
        self.open_endings = tuple(ln["open_translation_endings"])
        self.fs = capture.frame / SR
        # Last shown line: uid, audio, text, start/end (s), open (its translation trails off).
        # Candidate for joining with the next.
        self.prev = None
        self.session = session
        self.stt_lock = stt_lock
        self.capture = capture
        self.sink = sink
        self.translator = translator
        self.partials = partials
        # (uid, audio, start, end, forced, VAD probabilities) tuples; None once the capture has ended.
        self.finals = queue.Queue()
        self.stopping = False
        self.min_partial_frames = int(0.5 * SR / capture.frame)

    def _short(self, text):
        return _chars(text) <= self.short_chars

    def _continues(self, start_s, dur_s, text):
        p = self.prev
        if not (
            p
            and self.merge_gap > 0
            and start_s - p["end"] <= self.merge_gap
            and len(p["audio"]) / SR + dur_s <= self.merge_max
        ):
            return False
        return (
            not p["text"].endswith(self.sentence_end)
            or p["open"]
            or p["forced"]
            or self._short(p["text"])
            or self._short(text)
        )

    def translated(self, uid, text, out):
        p = self.prev
        if p and p["uid"] == uid and p["text"] == text:
            p["open"] = out.rstrip().endswith(self.open_endings)

    def run(self):
        last_partial = (None, 0, 0.0)
        while True:
            try:
                item = self.finals.get(timeout=0.03) if self.partials else self.finals.get()
            except queue.Empty:
                snap = self.capture.snapshot()
                if not snap:
                    continue
                uid, n, u = snap
                puid, pn, pt = last_partial
                if (
                    n < self.min_partial_frames
                    or u.peak(n) < self.capture.min_peak
                    or (uid == puid and (n == pn or time.monotonic() - pt < self.interval))
                ):
                    continue
                last_partial = (uid, n, time.monotonic())
                text, lang, _ = self._run(u.audio(n), u.probs[:n])
                dur = n * self.fs
                draft = dur < self.promote_after or self._continues(u.start * self.fs, dur, text)
                if self.finals.empty() and text:
                    dlog(f"{self.tag}partial {uid} {'draft' if draft else 'shown'} {dur:.1f}s: {text}")
                    self.sink.source(self.side, uid, text, lang, False, draft)
                    if not draft:
                        self.promoted[uid] = (text, lang, n)
                        self.translator.partial(uid, text, lang)
                continue
            if item is None or self.stopping:
                return
            if item == "reset":
                self.prev = None
                self.promoted.clear()
                continue
            self._final(*item)

    def _final(self, uid, audio, start, end, forced, probs):
        kept = self.promoted.pop(uid, None) if self.keep_promoted else None
        if kept and audio is not None and kept[2] * self.capture.frame > len(audio):
            # A forced split moved the end of what was shown into the next line.
            kept = None
        text, lang, pieces = self._run(audio, probs) if audio is not None else ("", "", None)
        if kept and (not text or _chars(text) < _chars(kept[0]) * 0.8 - 2):
            # Already on screen, and decoding the whole utterance at once lost part of it
            # (typically a quiet start before louder speech): keep what was shown and only
            # transcribe the audio that came after it.
            rest = audio[kept[2] * self.capture.frame :] if audio is not None else ()
            rtext = self._run(rest)[0] if len(rest) >= 0.3 * SR else ""
            dlog(f"final {uid} lost shown text, was {kept[0]!r}, got {text!r}, rest {rtext!r}")
            text, lang, pieces = kept[0] + rtext, kept[1], None
        if not text:
            dlog(f"drop {uid}")
            self.sink.drop(uid)
            return
        if audio is None:
            self.sink.source(self.side, uid, text, lang, True, False)
            self.translator.final(uid, text, lang)
            return
        start_s, end_s = start * self.fs, end * self.fs
        line_start = start_s
        if not kept and self._continues(start_s, len(audio) / SR, text):
            # Re-transcribing the joined audio fixes words split at the cut, but the model
            # sometimes invents an ending for it; fall back to gluing the halves if it grew.
            p = self.prev
            assert p is not None
            gap = np.zeros(int(min(start_s - p["end"], 0.3) * SR), np.float32)
            joined = np.concatenate([p["audio"], gap, audio])
            glued = p["text"] + ("" if _wide(p["text"][-1]) or _wide(text[0]) else " ") + text
            probs = [*p["probs"], *probs]
            jtext, _, jpieces = self._run(joined, probs)
            self.sink.drop(uid)
            # Where this line's audio starts, in the joined audio and in real time.
            at, real = (len(p["audio"]) + len(gap)) / SR, start_s - p["start"]
            uid, audio, line_start = p["uid"], joined, p["start"]
            tail = lambda t: re.sub(r"[\W_]+", "", t)[-3:]
            # Shorter usually means an invented ending got fixed, but not if it shrank so much
            # that one of the halves (often a quiet one) went missing.
            ok = (
                jtext
                and _chars(jtext) >= _chars(glued) * 0.8 - 2
                and (
                    len(jtext) <= len(glued) + 2
                    or (tail(jtext) == tail(text) and len(jtext) - len(p["text"]) <= len(text) * 1.5 + 3)
                )
            )
            dlog(f"join {uid}: joined {jtext!r} {'accepted' if ok else 'rejected, glued'} {glued!r}")
            if ok:
                text, pieces = jtext, jpieces and _shift(jpieces, real - at, at)
            else:
                text = glued
                pieces = p["pieces"] and pieces and p["pieces"] + _shift(pieces, real)
        if self.crosstalk and not self.crosstalk.keep(self.side, uid, line_start, end_s, text, audio):
            self.prev = None
            self.translator.drop(uid)
            self.sink.drop(uid)
            return
        # A forced split (max_segment_s) cuts mid-speech, and the STT tends to invent a
        # sentence end for it, so it's always joinable.
        self.prev = {
            "uid": uid,
            "audio": audio,
            "probs": probs,
            "text": text,
            "start": line_start,
            "end": end_s,
            "open": False,
            "forced": forced,
            "pieces": pieces,
        }
        at = "" if self.capture.realtime else f"{int(line_start // 60)}:{line_start % 60:04.1f} "
        log(f"{at}{self.tag}[{lang}] {text}")
        self.sink.timing(uid, line_start, end_s, pieces)
        self.sink.source(self.side, uid, text, lang, True, False)
        self.translator.final(uid, text, lang)

    def _run(self, audio, probs=None):
        try:
            with self.stt_lock:
                hinted = self.hinted and (probs is None or self._hintable(probs))
                r, cut = self._decode(audio, self.run_opts if hinted else self.bare_opts)
                bad = (cut, self._leaks(r.text))
                if hinted and any(bad):
                    bare, bare_cut = self._decode(audio, self.bare_opts)
                    # Ranked: cut off is worse than copying the hints. A tie keeps the hinted
                    # result, so a line that really matches the hints isn't lost.
                    if (bare_cut, self._leaks(bare.text)) < bad:
                        vad = (
                            ""
                            if probs is None
                            else (
                                f" (speech {self._speech(probs):.1f}s, mean vad {np.mean(probs):.2f})"
                                if len(probs)
                                else ""
                            )
                        )
                        dlog(f"{self.tag}hint leak{' (cut off)' * cut}{vad}: {r.text!r} -> {bare.text!r}")
                        r, cut = bare, bare_cut
        except tc.TranscribeError as e:
            log("stt failed:", e)
            return "", "", None
        if cut:
            dlog(f"{self.tag}stt cut off, keeping partial: {r.text!r}")
        # Qwen3-ASR can write out its own special tokens (<|endoftext|><|im_start|>), and
        # what follows them isn't speech; the translator would read them as the end of its chat.
        text = _collapse(r.text.split("<|")[0].strip(), self.max_repeats)
        if text in self.drop or (self.drop_re and self.drop_re.fullmatch(text)):
            text = ""
        # Word timings no longer line up with the text once it's cut short or collapsed.
        pieces = None if cut or text != r.text.strip() else _pieces(r)
        return text, r.language or self.lang or "", pieces

    def _decode(self, audio, opts):
        """Result, and whether it was cut off: models that loop on repeated sounds
        run out of decode budget, and the partial transcript beats losing the line."""
        try:
            return self.session.run(audio, language=self.lang, **opts), False
        except tc.OutputTruncated as e:
            if e.partial_result is None:
                raise
            return e.partial_result, True

    def _speech(self, probs):
        """Seconds the VAD is sure is speech."""
        return sum(p >= self.capture.th for p in probs) * self.fs

    def _hintable(self, probs):
        speech = self._speech(probs)
        if speech < self.hint_min:
            return False
        quiet_s, quiet_vad = self.hint_quiet
        return not (speech < quiet_s and len(probs) and np.mean(probs) < quiet_vad)

    def _leaks(self, text):
        t = _norm(text)
        n = self.leak_chars
        if n and self.leak_ctx and any(t[i : i + n] in self.leak_ctx for i in range(len(t) - n + 1)):
            return True
        k, terms = self.leak_run, self.leak_terms
        return bool(k) and any("".join(terms[i : i + k]) in t for i in range(len(terms) - k + 1))


# Servers started by this process, stopped at exit even if their owner never got to it.
_servers = set()
atexit.register(lambda: [s.stop() for s in list(_servers)])


@dataclass(frozen=True)
class Endpoint:
    """Where a llama-server answers: its base URL, and the API key it wants ("" for none)."""

    url: str
    api_key: str = ""

    def connect(self, timeout):
        u = urllib.parse.urlsplit(self.url)
        if not u.hostname:
            raise ValueError(f"no host in {self.url!r}")
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        return cls(u.hostname, u.port, timeout=timeout)

    def path(self, path):
        return urllib.parse.urlsplit(self.url).path.rstrip("/") + path

    def headers(self, **more):
        return {**({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}), **more}

    def get(self, path, timeout=5):
        """(status, body) of a GET; raises OSError when the server can't be reached."""
        conn = self.connect(timeout)
        try:
            conn.request("GET", self.path(path), headers=self.headers())
            resp = conn.getresponse()
            return resp.status, resp.read()
        except http.client.HTTPException as e:
            raise OSError(str(e)) from None
        finally:
            conn.close()

    def status(self, timeout=1):
        """/health's status: 200 when ready, 503 while loading; None if nothing answers."""
        try:
            return self.get("/health", timeout)[0]
        except OSError:
            return None


class LlamaServer:
    def __init__(self, cfg, key, cancel=None):
        """key: the [translate.models] entry to serve. cancel: stops downloads when it returns
        true (fetch.Cancelled). With [translate.server] url set, it's the server there, which must
        be serving that model; nothing is started or downloaded."""
        srv = cfg["translate"]["server"]
        self.proc = None
        if url := srv.get("url"):
            self.endpoint = Endpoint(url.rstrip("/"), srv.get("api_key", ""))
            self._remote(cancel)
            return
        self.port = srv["port"]
        self.endpoint = Endpoint(f"http://127.0.0.1:{self.port}")
        # With more than one slot, image jobs run beside subtitles instead of queueing behind them.
        self.parallel = max(1, srv.get("parallel", 1))
        if self.healthy():
            log(f"reusing llama-server already on :{self.port}")
            return
        binary = fetch.llama_server(cfg, cancel)
        model = fetch.model(cfg["translate"]["models"][key], key, cancel)
        # The host-RAM prompt cache grows to GBs and barely hits with a sliding context window.
        # fmt: off
        cmd = [str(binary), "-m", str(model), "--host", "127.0.0.1", "--port", str(self.port),
               "--device", srv["device"], "-ngl", str(srv["gpu_layers"]), "-c", str(srv["ctx"]),
               "-np", str(self.parallel), *(["--kv-unified"] if self.parallel > 1 else []),
               "--cache-ram", "0", *srv.get("extra_args", [])]
        # fmt: on
        logf = STATE / "llama-server.log"
        logf.parent.mkdir(parents=True, exist_ok=True)
        self.logf = open(logf, "w")
        self.proc = subprocess.Popen(cmd, stdout=self.logf, stderr=subprocess.STDOUT)
        _servers.add(self)
        log(f"starting llama-server (log: {logf})")
        try:
            while not self.healthy():
                if self.proc.poll() is not None:
                    sys.exit(f"llama-server exited, see {logf}")
                time.sleep(0.5)
        except BaseException:
            self.proc.terminate()
            raise
        log("llama-server ready")

    def _remote(self, cancel):
        """Waits for the server at the URL while it's loading its model."""
        url = self.endpoint.url
        told = False
        while (status := self.endpoint.status(timeout=10)) != 200:
            if status is None:
                raise SystemExit(f"no llama-server answers at {url}")
            if status != 503:
                raise SystemExit(f"llama-server at {url} answered {status}")
            if cancel and cancel():
                raise fetch.Cancelled
            if not told:
                log(f"waiting for llama-server at {url} to load its model")
                told = True
            time.sleep(0.5)
        log(f"using llama-server at {url}")

    def healthy(self):
        return self.endpoint.status() == 200

    def stop(self):
        _servers.discard(self)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# Subtitles keep their own llama-server slot, so its prompt cache survives image jobs.
SUBTITLE_SLOT = 0
# List translations (images, chapters) are cut into requests of at most this many source
# characters, so a page plus the subtitles' prompt fit in the shared context together.
LIST_CHUNK_CHARS = 600


class Translator(threading.Thread):
    def __init__(self, cfg, endpoint, sink):
        super().__init__(daemon=True)
        t = cfg["translate"]
        self.m = t["models"][t["model"]]
        self.do_partial = t["partial"]
        self.skip = set(t["skip_languages"])
        self.history = collections.deque(maxlen=t["context_lines"])
        self.strip_quotes = self.m.get("strip_quotes", t["strip_quotes"])
        self.strip_notes = self.m.get("strip_notes", t["strip_notes"])
        self.unwrap_asterisks = self.m.get("unwrap_asterisks", t["unwrap_asterisks"])
        self.endpoint = endpoint
        self.slot = SUBTITLE_SLOT
        self.sink = sink
        self.cv = threading.Condition()
        self.finals = collections.deque()
        self.pending_partial = None
        self.last_partial_text = None
        self.busy = False
        self.done_uids = set()
        self.dropped = set()
        # Time spent translating final lines, and how many: the pace a second pass can expect.
        self.final_secs, self.final_n = 0.0, 0
        self.stopped = False
        self.on_final_translation: Callable[..., Any] = lambda uid, text, out: None

    def stop(self):
        """Ends the thread once the line in hand, if any, is done."""
        with self.cv:
            self.stopped = True
            self.cv.notify_all()

    def final(self, uid, text, lang):
        with self.cv:
            self.finals.append((uid, text, lang))
            self.done_uids.add(uid)
            self.cv.notify_all()

    def drop(self, uid):
        """Forget a line: unqueue it, take it out of the context, and don't report a
        translation for it that's already underway."""
        with self.cv:
            self.dropped.add(uid)
            self.finals = collections.deque(f for f in self.finals if f[0] != uid)
            self.history = collections.deque((h for h in self.history if h[0] != uid), maxlen=self.history.maxlen)
            self.cv.notify_all()

    def reset(self):
        """Translate from here on without the lines before as context."""
        with self.cv:
            self.history.clear()
            self.pending_partial = None
            self.last_partial_text = None

    def partial(self, uid, text, lang):
        if not self.do_partial:
            return
        with self.cv:
            self.pending_partial = (uid, text, lang)
            self.cv.notify_all()

    def wait_idle(self):
        """Block until every final handed over so far is translated."""
        with self.cv:
            self.cv.wait_for(lambda: self.stopped or (not self.finals and not self.busy))

    def run(self):
        while True:
            with self.cv:
                while not self.finals and not self.pending_partial and not self.stopped:
                    self.cv.wait()
                if self.stopped:
                    return
                if self.finals:
                    job, is_final = self.finals.popleft(), True
                else:
                    job, is_final = self.pending_partial, False
                    self.pending_partial = None
                    assert job is not None
                    if job[0] in self.done_uids or job[1] == self.last_partial_text:
                        continue
                self.busy = True
            try:
                self._job(*job, is_final)
            finally:
                with self.cv:
                    self.busy = False
                    self.cv.notify_all()

    def _job(self, uid, text, lang, is_final):
        if is_final:
            self.history = collections.deque((h for h in self.history if h[0] != uid), maxlen=self.history.maxlen)
        if lang in self.skip:
            # Already in the target language: the line is its own translation.
            self.sink.translation(uid, text, is_final)
            return
        if not is_final:
            self.last_partial_text = text
        abort = None if is_final else (lambda: bool(self.finals))
        began = time.monotonic()
        try:
            out = self._translate(text, abort)
            if is_final and bad_translation(text, out):
                # Kept, it would be in the context of the lines after, which then go the same way.
                dlog(f"bad translation of {text!r}, retrying without context: {out[:80]!r}")
                out = self._translate(text, None, [])
                if bad_translation(text, out):
                    dlog(f"no usable translation of {text!r}: {out[:80]!r}")
                    out = ""
        except OSError as e:
            log("translation failed:", e)
            return
        if is_final:
            self.final_secs += time.monotonic() - began
            self.final_n += 1
        if out is None or uid in self.dropped:
            return
        if not is_final:
            self.sink.translation(uid, out, False)
        else:
            log(f"  -> {out}")
            if out:
                self.history.append((uid, text, out))
            self.sink.translation(uid, out, True)
            self.on_final_translation(uid, text, out)

    QUOTES = {'"': '"', "“": "”", "'": "'", "‘": "’", "「": "」", "『": "』"}
    SOUND = re.compile(r"\s*\*[^*]+\*[.,!?…~]*")

    @classmethod
    def _as_context(cls, en):
        """A translation as the model sees it when translating the lines after it: without the
        sounds in asterisks, or one invented sound at the end of a line becomes the pattern for
        every line after. A line that's only sounds keeps them, as the example for those."""
        bare = cls.SOUND.sub("", en).strip()
        # Dropping a sound off the start leaves the next word lowercase, which the model copies.
        return bare[:1].upper() + bare[1:] if bare else en

    NOTE = re.compile(r"\s*\*?[(（\[［][^()（）\[\]［］]*[)）\]］]\*?")
    STARRED = re.compile(r"\*([^*]+)\*([.,!?…~]*)")
    BOLD = re.compile(r"\*\*([^*]*)(?:\*\*|$)")
    # Turn up in sentences but not in a sound or action (*knock knock*, *sighs*).
    SENTENCE_WORDS = set(
        """i i'm i'll me my you you're you'll your it it's is are was be the a an
        to of in on at for with and but so that this what how just don't can't let's we he she""".split()
    )

    def _clean(self, out):
        # Markdown bold isn't a sound; once in the context, the model wraps every line in it.
        out = self.BOLD.sub(r"\1", out.strip()).strip()
        if self.strip_notes:
            out = self.NOTE.sub("", out).strip()
        if self.strip_quotes and len(out) > 1:
            close = self.QUOTES.get(out[0])
            # Only when the quotes wrap the whole line, not quoted words inside it.
            if close and out.endswith(close) and (out[0] != "'" or out.count("'") == 2):
                out = out[1:-1].strip()
        if self.unwrap_asterisks and (m := self.STARRED.fullmatch(out)):
            # A whole sentence in asterisks. Left alone, it's in the context for the next line
            # and the model starts wrapping everything.
            words = re.findall(r"[a-z']+", m[1].lower().replace("’", "'"))
            if self.SENTENCE_WORDS.intersection(words):
                out = (m[1].strip() + m[2]).strip()
        return out

    def translate(self, text, history, after=()):
        """One-off translation with explicit context: history is (uid, source, translation)
        before the line, after the source lines that follow it (system-prompt models only)."""
        return self._translate(text, None, history, after)

    def _translate(self, text, abort, history=None, after=()):
        """Returns None if aborted."""
        history = self.history if history is None else history
        if self.m["style"] == "vntl":
            prompt = "".join(
                f"<|start_header_id|>Japanese<|end_header_id|>\n\n{ja}<|eot_id|>"
                f"<|start_header_id|>English<|end_header_id|>\n\n{self._as_context(en)}<|eot_id|>"
                for _, ja, en in history
            )
            prompt += (
                f"<|start_header_id|>Japanese<|end_header_id|>\n\n{text}<|eot_id|>"
                "<|start_header_id|>English<|end_header_id|>\n\n"
            )
            out = chat(self.endpoint, self.m, prompt=prompt, stop=["<|eot_id|>"], abort=abort, slot=self.slot)
        else:
            fmt = self.m.get("prompt", "{text}")
            system = self.m.get("system")
            if system and after:
                system += (
                    "\n\nFor context only, these are the lines spoken right after the one you "
                    "translate next. Never translate or mention them:\n" + "\n".join(after)
                )
            msgs = [{"role": "system", "content": system}] if system else []
            for _, src, en in history:
                msgs += [
                    {"role": "user", "content": fmt.format(text=src)},
                    {"role": "assistant", "content": self._as_context(en)},
                ]
            msgs.append({"role": "user", "content": fmt.format(text=text)})
            # Some models append translator's notes after a blank line.
            out = chat(self.endpoint, self.m, msgs, stop=["\n\n"], abort=abort, slot=self.slot)
        return None if out is None else self._clean(out)


def chat(
    endpoint, m, messages=None, prompt=None, max_tokens=200, stop=(), abort=None, slot=-1, timeout=30, on_text=None
):
    """One streamed completion from the llama-server at endpoint for translator model config m: chat messages,
    or a raw prompt for completion-style models. Adds m's sampling (and for chat, request)
    extras. Returns the raw text, or None if abort() turned true while streaming. on_text(text so
    far) is called as it comes in."""
    sampling = dict(m.get("sampling", {}))
    if prompt is not None:
        path = "/completion"
        body = {"prompt": prompt, "n_predict": max_tokens, "stop": list(stop), **sampling}
        pick = lambda d: d.get("content", "")
    else:
        path = "/v1/chat/completions"
        body = {"messages": messages, "max_tokens": max_tokens, "stop": list(stop), **sampling, **m.get("request", {})}
        pick = lambda d: (d.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
    body.update(stream=True, cache_prompt=True, id_slot=slot)
    conn = endpoint.connect(timeout)
    try:
        conn.request(
            "POST", endpoint.path(path), json.dumps(body), endpoint.headers(**{"Content-Type": "application/json"})
        )
        resp = conn.getresponse()
        if resp.status != 200:
            raise OSError(f"llama-server HTTP {resp.status}: {resp.read(500).decode(errors='replace')}")
        out = ""
        for line in resp:
            if abort and abort():
                return None
            line = line.strip()
            if not line.startswith(b"data: ") or line == b"data: [DONE]":
                continue
            out += pick(json.loads(line[6:]))
            if on_text:
                on_text(out)
        return out
    finally:
        conn.close()


def wants_translation(text, skip, ascii_is_english=True):
    """Only text with letters, and not text already in a skipped language (for English: Latin
    letters only, unless ascii_is_english is off; see reads_english)."""
    letters = [c for c in unicodedata.normalize("NFKC", text) if c.isalpha()]
    if not letters:
        return False
    if "en" in skip and ascii_is_english and all(c.isascii() for c in letters):
        return False
    return True


# Common in English, rare as words in other Latin-script languages (no "a", "do", "no", "in").
ENGLISH_WORDS = frozenset(
    """
the and of to is it you that for with this was are be have not on at by from or but they we he
she i my your what all can will just if there their his her has had were been would about which
when out up how don't it's i'm get got like do does did
""".split()
)
ENGLISH_MIN_SHARE = 0.15
ENGLISH_MIN_WORDS = 12


def reads_english(texts):
    """Whether ASCII-only texts, together, read as English rather than another language written
    without accents: enough of their words are common English ones. Too few words to tell
    counts as not English, which only costs translating them."""
    words = re.findall(r"[a-z]+(?:'[a-z]+)?", " ".join(texts).lower())
    if len(words) < ENGLISH_MIN_WORDS:
        return False
    return sum(w in ENGLISH_WORDS for w in words) >= ENGLISH_MIN_SHARE * len(words)


def same_text(a, b):
    """Equal but for case, spacing and punctuation: a translation that echoed its source."""

    def norm(t):
        return "".join(c for c in unicodedata.normalize("NFKC", t).casefold() if c.isalnum())

    return norm(a) == norm(b)


class ListTranslator:
    """Translates short texts (image blocks, chapter titles) as numbered lists, a chunk per
    request, one by one when a list doesn't come back whole. kind names the model's own prompt
    keys (KIND_system, KIND_prompt); system is for models with neither."""

    NUMBERED = re.compile(r"^\s*(\d+)\s*[.)．、:：]\s*(.*)$")
    NUMBERED_START = re.compile(r"^\s*(\d+)\s*[.)．、:：]", re.M)
    EMPHASIS = re.compile(r"(\*{1,2})([^*\n]+?)\1")
    NOTE = re.compile(r"\s*[(（\[](?:(?:TL|translator'?s?|translation)\s*)?notes?\b.*$", re.I)
    BRACKETS = re.compile(r"[()（）\[\]［］【】]")
    TRAILING_GROUP = re.compile(r"(?:\s*[(（\[［][^()（）\[\]［］]*[)）\]］])+\s*$")

    def __init__(self, cfg, endpoint, kind, system, slot):
        t = cfg["translate"]
        self.m = m = t["models"][t["model"]]
        self.endpoint = endpoint
        self.slot = slot
        # For its _clean() and vntl's raw prompt format; never started as a thread.
        self.tr = Translator(cfg, endpoint, Sink())
        self.tr.slot = slot
        # Brackets are part of short texts (【限定】, [第2話], [Part 2]); only explicit notes go.
        self.tr.strip_notes = False
        self.context_lines = t["context_lines"]
        if f"{kind}_prompt" in m:
            self.fmt, self.system = m[f"{kind}_prompt"], m.get(f"{kind}_system")
        elif m.get("prompt") and not m.get("system") and not m.get(f"{kind}_system"):
            # Instruction-in-the-turn models (hymt): their own prompt around the list.
            self.fmt, self.system = m["prompt"], None
        else:
            self.fmt, self.system = "{text}", m.get(f"{kind}_system") or system

    @property
    def takes_context(self):
        """Whether translate() can use context: only in a system prompt."""
        return bool(self.system) and self.m["style"] != "vntl"

    def translate(self, texts, done=lambda n: None, context=None, context_intro=""):
        """Translations of texts, in order ("" where one failed). done(n) is called as the
        first n come back. context: a note for each text ("" for none), put in the system prompt
        after context_intro, numbered like the texts of each request; see takes_context."""
        if self.m["style"] == "vntl":
            return [self._unnote(s, t) for s, t in zip(texts, self._one_by_one(texts, [], done))]
        out, history = [], []
        for chunk in self._chunks(texts):
            notes = context[len(out) : len(out) + len(chunk)] if context and self.takes_context else []
            system = self.system
            if system and any(notes):
                intro = f"\n\n{context_intro}\n" + "\n".join(f"{i}. {n}" for i, n in enumerate(notes, 1) if n)
                system += intro
                dlog("list context:\n" + intro.strip())
            got = self._numbered(chunk, history, system, lambda n: done(len(out) + n))  # noqa: B023
            if got is None:
                dlog(f"numbered list didn't come back whole; {len(chunk)} items one by one")
                got = self._one_by_one(chunk, history, lambda n: done(len(out) + n), self.system)  # noqa: B023
            got = [self._unnote(s, t) for s, t in zip(chunk, got)]
            history = list(zip(chunk, got))
            out += got
            done(len(out))
        return out

    @classmethod
    def _unnote(cls, src, out):
        """out without bracketed groups at its end when src has no brackets at all: the model's
        own asides ("... (likely referring to ...)"). Kept when they're all there is."""
        if cls.BRACKETS.search(src):
            return out
        return cls.TRAILING_GROUP.sub("", out) or out

    @staticmethod
    def _chunks(texts):
        chunk, n = [], 0
        for t in texts:
            if chunk and n + len(t) > LIST_CHUNK_CHARS:
                yield chunk
                chunk, n = [], 0
            chunk.append(t)
            n += len(t)
        if chunk:
            yield chunk

    @staticmethod
    def _listed(texts):
        return "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))

    def _numbered(self, texts, history, system, done):
        msgs = [{"role": "system", "content": system}] if system else []
        if history:
            msgs += [
                {"role": "user", "content": self.fmt.format(text=self._listed([s for s, _ in history]))},
                {"role": "assistant", "content": self._listed([t for _, t in history])},
            ]
        msgs.append({"role": "user", "content": self.fmt.format(text=self._listed(texts))})
        chars = sum(len(t) for t in texts)

        def seen(text):
            # Item k begun means the ones before it are done.
            if nums := [int(m[1]) for m in self.NUMBERED_START.finditer(text)]:
                done(min(max(nums) - 1, len(texts)))

        raw = chat(
            self.endpoint,
            self.m,
            msgs,
            max_tokens=64 + 4 * chars + 8 * len(texts),
            slot=self.slot,
            timeout=120,
            on_text=seen,
        )
        dlog("list translation:\n" + raw)
        got, last = {}, None
        for line in raw.strip().splitlines():
            if m := self.NUMBERED.match(line):
                last = int(m[1])
                got[last] = m[2].strip()
            elif not line.strip():
                # Whatever follows a blank line is a translator's note, not more of the item.
                last = None
            elif last is not None:
                got[last] += " " + line.strip()
        if sorted(got) != list(range(1, len(texts) + 1)) or not all(got.values()):
            return None
        return [self._clean(got[i]) for i in range(1, len(texts) + 1)]

    def _clean(self, out):
        # Markdown emphasis means nothing in an image or a title.
        return self.tr._clean(self.NOTE.sub("", self.EMPHASIS.sub(r"\2", out)))

    def _one_by_one(self, texts, history, done, system=None):
        out = []
        history = [(None, s, t) for s, t in history]
        for text in texts:
            if self.m["style"] == "vntl":
                t = self.tr.translate(text, history[-self.context_lines :])
            else:
                msgs = [{"role": "system", "content": system}] if system else []
                for _, s, tr in history[-self.context_lines :]:
                    msgs += [{"role": "user", "content": self.fmt.format(text=s)}, {"role": "assistant", "content": tr}]
                msgs.append({"role": "user", "content": self.fmt.format(text=text)})
                t = self._clean(
                    chat(
                        self.endpoint,
                        self.m,
                        msgs,
                        max_tokens=64 + 4 * len(text),
                        stop=["\n\n"],
                        slot=self.slot,
                        timeout=120,
                    )
                )
                # The system prompt asks for a numbered list; a lone item may still get a "1.".
                if m := self.NUMBERED.match(t):
                    t = m[2].strip()
            out.append(t)
            history.append((None, text, t))
            done(len(out))
        return out


class NoTranslator:
    skip = ()
    on_final_translation: Callable[..., Any] | None = None

    def final(self, *a):
        pass

    def partial(self, *a):
        pass

    def drop(self, uid):
        pass

    def wait_idle(self):
        pass

    def reset(self):
        pass

    def stop(self):
        pass


def engine_key(cfg):
    """What decides the models an Engine loads: configs with the same key can share one."""
    stt, tr = cfg["stt"], cfg["translate"]
    key = {
        "vad": stt["models"][cfg["vad"]["model"]],
        "stt": stt["models"][stt["model"]],
        "backend": stt["backend"],
        "device": stt["device"],
        "translate": tr["enabled"],
    }
    if tr["enabled"]:
        key.update(translator=tr["models"][tr["model"]], server=tr["server"])
    return json.dumps(key, sort_keys=True)


class Engine:
    """The heavy part: VAD and STT models, and the llama-server when translating. Pipelines run
    on one; several can share it (one at a time on the STT, which has a lock)."""

    def __init__(self, cfg, cancel=None):
        """cancel: stops downloads when it returns true (fetch.Cancelled)."""
        stt = cfg["stt"]
        models = stt["models"]
        self.key = engine_key(cfg)
        self.server = None
        vad = fetch.model(models[cfg["vad"]["model"]], cfg["vad"]["model"], cancel)
        stt_path = fetch.model(models[stt["model"]], stt["model"], cancel)
        self.vad_model = tc.Model(vad, backend="cpu")
        try:
            log(f"loading STT model {stt['model']}")
            self.stt_model = tc.Model(stt_path, backend=stt["backend"], device=pick_device(stt["device"]))
            self.stt_lock = threading.Lock()
            if cfg["translate"]["enabled"]:
                log(f"translator {cfg['translate']['model']}")
                self.server = LlamaServer(cfg, cfg["translate"]["model"], cancel)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.server:
            self.server.stop()
        for m in (getattr(self, "stt_model", None), self.vad_model):
            if m:
                m.close()


class Pipeline:
    """Wires captures -> transcribers -> translator into sink, on engine (or on an Engine of its
    own, closed with the pipeline). live: realtime capture with partials; otherwise wait()
    returns once the input file is done."""

    def __init__(self, cfg, sink, live=True, engine=None):
        self.cfg = cfg
        self.own_engine = engine is None
        self.engine = engine = engine or Engine(cfg)
        self.server = engine.server
        self.captures = []
        self.transcribers = []
        self.translator = NoTranslator()
        self.crosstalk = None
        try:
            if self.server:
                self.translator = Translator(cfg, self.server.endpoint, sink)
                self.translator.start()
            session, stt_lock, uids = engine.stt_model.session(), engine.stt_lock, itertools.count()
            split = cfg["audio"].get("split_channels")
            dedupe = cfg["audio"]["split_dedupe"]
            crosstalk = self.crosstalk = Crosstalk(dedupe, sink, self.translator) if split and dedupe else None
            for channel in (0, 1) if split else (-1,):
                capture = Capture(cfg, engine.vad_model, uids, channel, realtime=live)
                t = Transcriber(
                    cfg, session, stt_lock, capture, sink, self.translator, partials=live, crosstalk=crosstalk
                )
                capture.on_final = lambda *final, q=t.finals: q.put(final)
                capture.on_end = lambda q=t.finals: q.put(None)
                self.captures.append(capture)
                self.transcribers.append(t)
            self.translator.on_final_translation = lambda *a: [t.translated(*a) for t in self.transcribers]
        except BaseException:
            self.stop()
            raise

    def start(self):
        for t in self.transcribers:
            t.start()
        for c in self.captures:
            c.start()

    def pause(self, paused):
        for c in self.captures:
            c.pause(paused)

    def reset(self):
        """Start over as if just launched: the line being heard, the VAD's state, line joining,
        crosstalk matching and the translation context are all forgotten."""
        for c in self.captures:
            c.reset()
        for t in self.transcribers:
            t.finals.put("reset")
        if self.crosstalk:
            self.crosstalk.reset()
        self.translator.reset()

    def wait(self, transcribed=None):
        """transcribed: called once every line is transcribed, before waiting for translations."""
        for t in self.transcribers:
            t.join()
        if transcribed:
            transcribed()
        self.translator.wait_idle()

    def stop(self):
        for c in self.captures:
            c.stop()
        for t in self.transcribers:
            # Lines still queued are dropped, not transcribed.
            t.stopping = True
            t.finals.put(None)
            if t.ident:
                t.join()
        self.translator.stop()
        if self.own_engine:
            self.engine.close()
