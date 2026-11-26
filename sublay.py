#!/usr/bin/env -S sh -c 'exec "$(dirname "$0")/.venv/bin/python" "$0" "$@"'
import argparse
import collections
import fcntl
import http.client
import itertools
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("TRANSCRIBE_LIBRARY", str(ROOT / "vendor/transcribe.cpp/build/src/libtranscribe.so"))
os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
# Keep game-only Vulkan layers out of the inference processes.
os.environ.update(DISABLE_MANGOHUD="1", DISABLE_LSFGVK="1", DISABLE_LOW_LATENCY_LAYER="1")

import numpy as np
from PyQt6 import QtCore, QtGui, QtWidgets

import config

SR = 16000


DEBUG = False


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def dlog(*a):
    if DEBUG:
        log("DEBUG", *a)


def pick_device(name):
    for d in tc.backends():
        if d.name == name:
            return d
    sys.exit(f"device {name!r} not found; have: {[d.name for d in tc.backends()]}")


class Bridge(QtCore.QObject):
    # side (-1 mixed, 0 left, 1 right), uid, text, language, final, draft
    source = QtCore.pyqtSignal(int, int, str, str, bool, bool)
    # uid, text, final
    translation = QtCore.pyqtSignal(int, str, bool)
    drop = QtCore.pyqtSignal(int)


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
    """System audio -> Silero VAD -> utterances. channel: -1 mixes to mono, 0/1 take left/right."""

    def __init__(self, cfg, vad_model, uids, channel=-1):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.on_final = None
        self.uids = uids
        self.channel = channel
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
        self.preroll = collections.deque(maxlen=int(v["preroll_ms"] / ms))
        self.gate = v.get("gate", True)
        self.min_peak = v.get("min_peak", 0.0)
        # Ungated: leading non-speech longer than this is split into its own line at onset.
        self.lead_max = self.preroll.maxlen + int(1000 / ms)
        self.agc_max = v["agc_max_gain"]
        self.agc_decay = 0.5 ** (ms / 500)
        self.env = 1e-4
        self.lock = threading.Lock()
        self.current = None
        self.pos = 0
        self.proc = None

    def snapshot(self):
        with self.lock:
            u = self.current
            return (u.uid, len(u.frames), u) if u else None

    def _new(self, start, frames=(), probs=()):
        return Utterance(next(self.uids), start, list(frames), list(probs))

    def run(self):
        channels = 1 if self.channel < 0 else 2
        if self.cfg["audio"].get("file"):
            cmd = ["ffmpeg", "-loglevel", "error", "-re", "-i", self.cfg["audio"]["file"],
                   "-f", "f32le", "-ar", str(SR), "-ac", str(channels), "-"]
        else:
            cmd = ["parec", f"--device={self.cfg['audio']['source']}", "--format=float32le",
                   f"--rate={SR}", f"--channels={channels}", "--latency-msec=30", "--raw"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        nbytes = self.frame * 4 * channels
        pending_p = collections.deque()
        pending_a = collections.deque()
        silence = speech = 0
        while True:
            buf = self.proc.stdout.read(nbytes)
            if len(buf) < nbytes:
                log("audio capture ended")
                with self.lock:
                    u, self.current = self.current, None
                if u:
                    self.on_final(u.uid, u.audio(), u.start, u.start + len(u.frames), False)
                return
            a = np.frombuffer(buf, np.float32)
            a = a.copy() if self.channel < 0 else a[self.channel::2].copy()
            pending_a.append(a)
            # Silero stops hearing quiet speech after loud audio; normalize what it sees.
            self.env = max(float(np.abs(a).max()), self.env * self.agc_decay, 1e-4)
            gain = min(max(0.3 / self.env, 1.0), self.agc_max)
            pending_p.extend(self.vad.stream_feed(a * gain).probs)
            while pending_p and pending_a:
                a, p = pending_a.popleft(), pending_p.popleft()
                self.pos += 1
                with self.lock:
                    u = self.current
                    if u is None:
                        if p >= self.th or not self.gate:
                            self.current = self._new(self.pos - 1 - len(self.preroll), [*self.preroll, a],
                                                     [0.0] * len(self.preroll) + [p])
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
                        cut = len(u.frames) - 1 - self.preroll.maxlen
                        self.current = self._new(u.start + cut, u.frames[cut:], u.probs[cut:])
                        done = (u, cut)
                    elif speech and silence >= self.silence_frames:
                        keep = len(u.frames) - silence + min(silence, 6)
                        self.current = None if self.gate else self._new(u.start + keep, u.frames[keep:],
                                                                         u.probs[keep:])
                        if speech >= self.min_frames or not self.gate:
                            done = (u, keep)
                        else:
                            discard = u.uid
                        speech = 0
                    elif len(u.frames) >= self.max_frames:
                        tail = u.probs[-self.split_window:]
                        cut = len(u.frames) - len(tail) + int(np.argmin(tail)) + 1
                        self.current = self._new(u.start + cut, u.frames[cut:], u.probs[cut:])
                        done = (u, cut)
                        forced = True
                        speech = len(self.current.frames) if speech else 0
                if done:
                    u, n = done
                    peak = u.peak(n)
                    dlog(f"line {u.uid} {n * self.frame / SR:.1f}s vad peak {peak:.2f}")
                    if peak < self.min_peak:
                        self.on_final(u.uid, None, 0, 0, False)
                    else:
                        self.on_final(u.uid, u.audio(n), u.start, u.start + n, forced)
                elif discard is not None:
                    self.on_final(discard, None, 0, 0, False)

    def stop(self):
        if self.proc:
            self.proc.terminate()


def _chars(text):
    return len(re.sub(r"[\W_]+", "", text))


class Transcriber(threading.Thread):
    def __init__(self, cfg, session, stt_lock, capture, bridge, translator):
        super().__init__(daemon=True)
        self.side = capture.channel
        self.tag = "" if self.side < 0 else "LR"[self.side] + " "
        s = cfg["stt"]
        self.lang = s["models"][s["model"]].get("language") or None
        self.run_opts = s["models"][s["model"]].get("run", {})
        self.interval = s["partial_interval_ms"] / 1000
        self.drop = set(s.get("drop", []))
        ln = cfg["lines"]
        self.drop_re = re.compile(ln["drop_regex"]) if ln["drop_regex"] else None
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
        # Last shown line: uid, audio, text, end (s), open (its translation trails off).
        # Candidate for joining with the next.
        self.prev = None
        self.session = session
        self.stt_lock = stt_lock
        self.capture = capture
        self.bridge = bridge
        self.translator = translator
        self.finals = queue.Queue()
        self.min_partial_frames = int(0.5 * SR / capture.frame)

    def _short(self, text):
        return _chars(text) <= self.short_chars

    def _continues(self, start_s, dur_s, text):
        p = self.prev
        if not (p and self.merge_gap > 0 and start_s - p["end"] <= self.merge_gap
                and len(p["audio"]) / SR + dur_s <= self.merge_max):
            return False
        return (not p["text"].endswith(self.sentence_end) or p["open"] or p["forced"]
                or self._short(p["text"]) or self._short(text))

    def translated(self, uid, text, out):
        p = self.prev
        if p and p["uid"] == uid and p["text"] == text:
            p["open"] = out.rstrip().endswith(self.open_endings)

    def run(self):
        last_partial = (None, 0, 0.0)
        while True:
            try:
                uid, audio, start, end, forced = self.finals.get(timeout=0.03)
            except queue.Empty:
                snap = self.capture.snapshot()
                if not snap:
                    continue
                uid, n, u = snap
                puid, pn, pt = last_partial
                if n < self.min_partial_frames or u.peak(n) < self.capture.min_peak or (uid == puid and (n == pn or time.monotonic() - pt < self.interval)):
                    continue
                last_partial = (uid, n, time.monotonic())
                text, lang = self._run(u.audio(n))
                dur = n * self.fs
                draft = dur < self.promote_after or self._continues(u.start * self.fs, dur, text)
                if self.finals.empty() and text:
                    dlog(f"{self.tag}partial {uid} {'draft' if draft else 'shown'} {dur:.1f}s: {text}")
                    self.bridge.source.emit(self.side, uid, text, lang, False, draft)
                    if not draft:
                        self.promoted[uid] = (text, lang, n)
                        self.translator.partial(uid, text, lang)
                continue
            kept = self.promoted.pop(uid, None) if self.keep_promoted else None
            if kept and audio is not None and kept[2] * self.capture.frame > len(audio):
                # A forced split moved the end of what was shown into the next line.
                kept = None
            text, lang = self._run(audio) if audio is not None else ("", "")
            if kept and (not text or _chars(text) < _chars(kept[0]) * 0.8 - 2):
                # Already on screen, and decoding the whole utterance at once lost part of it
                # (typically a quiet start before louder speech): keep what was shown and only
                # transcribe the audio that came after it.
                rest = audio[kept[2] * self.capture.frame:] if audio is not None else ()
                rtext = self._run(rest)[0] if len(rest) >= 0.3 * SR else ""
                dlog(f"final {uid} lost shown text, was {kept[0]!r}, got {text!r}, rest {rtext!r}")
                text, lang = kept[0] + rtext, kept[1]
            if not text:
                dlog(f"drop {uid}")
                self.bridge.drop.emit(uid)
                continue
            if audio is None:
                self.bridge.source.emit(self.side, uid, text, lang, True, False)
                self.translator.final(uid, text, lang)
                continue
            start_s, end_s = start * self.fs, end * self.fs
            if not kept and self._continues(start_s, len(audio) / SR, text):
                # Re-transcribing the joined audio fixes words split at the cut, but the model
                # sometimes invents an ending for it; fall back to gluing the halves if it grew.
                p = self.prev
                gap = np.zeros(int(min(start_s - p["end"], 0.3) * SR), np.float32)
                joined = np.concatenate([p["audio"], gap, audio])
                glued = p["text"] + text
                jtext, _ = self._run(joined)
                self.bridge.drop.emit(uid)
                uid, audio = p["uid"], joined
                tail = lambda t: re.sub(r"[\W_]+", "", t)[-3:]
                # Shorter usually means an invented ending got fixed, but not if it shrank so much
                # that one of the halves (often a quiet one) went missing.
                ok = jtext and _chars(jtext) >= _chars(glued) * 0.8 - 2 and (
                    len(jtext) <= len(glued) + 2
                    or (tail(jtext) == tail(text) and len(jtext) - len(p["text"]) <= len(text) * 1.5 + 3))
                dlog(f"join {uid}: joined {jtext!r} {'accepted' if ok else 'rejected, glued'} {glued!r}")
                text = jtext if ok else glued
            # A forced split (max_segment_s) cuts mid-speech, and the STT tends to invent a
            # sentence end for it, so it's always joinable.
            self.prev = {"uid": uid, "audio": audio, "text": text, "end": end_s, "open": False,
                         "forced": forced}
            log(f"{self.tag}[{lang}] {text}")
            self.bridge.source.emit(self.side, uid, text, lang, True, False)
            self.translator.final(uid, text, lang)

    def _run(self, audio):
        try:
            with self.stt_lock:
                r = self.session.run(audio, language=self.lang, **self.run_opts)
        except tc.TranscribeError as e:
            log("stt failed:", e)
            return "", ""
        text = r.text.strip()
        if text in self.drop or (self.drop_re and self.drop_re.fullmatch(text)):
            text = ""
        return text, r.language or self.lang or ""


class LlamaServer:
    def __init__(self, cfg, model):
        srv = cfg["translate"]["server"]
        self.port = srv["port"]
        if self.healthy():
            log(f"reusing llama-server already on :{self.port}")
            self.proc = None
            return
        cmd = [str(ROOT / "vendor/llama.cpp/build/bin/llama-server"),
               "-m", str(ROOT / model["file"]), "--host", "127.0.0.1", "--port", str(self.port),
               "--device", srv["device"], "-ngl", str(srv["gpu_layers"]), "-c", str(srv["ctx"]),
               "-np", "1", *srv.get("extra_args", [])]
        self.logf = open(ROOT / "llama-server.log", "w")
        self.proc = subprocess.Popen(cmd, stdout=self.logf, stderr=subprocess.STDOUT)
        log("starting llama-server (log: llama-server.log)")
        try:
            while not self.healthy():
                if self.proc.poll() is not None:
                    sys.exit("llama-server exited, see llama-server.log")
                time.sleep(0.5)
        except BaseException:
            self.proc.terminate()
            raise
        log("llama-server ready")

    def healthy(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=1) as r:
                return r.status == 200
        except OSError:
            return False

    def stop(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class Translator(threading.Thread):
    def __init__(self, cfg, port, bridge):
        super().__init__(daemon=True)
        t = cfg["translate"]
        self.m = t["models"][t["model"]]
        self.do_partial = t["partial"]
        self.skip = set(t["skip_languages"])
        self.history = collections.deque(maxlen=t["context_lines"])
        self.strip_quotes = self.m.get("strip_quotes", t["strip_quotes"])
        self.strip_notes = self.m.get("strip_notes", t["strip_notes"])
        self.port = port
        self.bridge = bridge
        self.cv = threading.Condition()
        self.finals = collections.deque()
        self.pending_partial = None
        self.done_uids = set()
        self.on_final_translation = lambda uid, text, out: None

    def final(self, uid, text, lang):
        with self.cv:
            self.finals.append((uid, text, lang))
            self.done_uids.add(uid)
            self.cv.notify()

    def partial(self, uid, text, lang):
        if not self.do_partial:
            return
        with self.cv:
            self.pending_partial = (uid, text, lang)
            self.cv.notify()

    def run(self):
        last_partial_text = None
        while True:
            with self.cv:
                while not self.finals and not self.pending_partial:
                    self.cv.wait()
                if self.finals:
                    job, is_final = self.finals.popleft(), True
                else:
                    job, is_final = self.pending_partial, False
                    self.pending_partial = None
                    if job[0] in self.done_uids or job[1] == last_partial_text:
                        continue
            uid, text, lang = job
            if is_final:
                self.history = collections.deque((h for h in self.history if h[0] != uid),
                                                 maxlen=self.history.maxlen)
            if lang in self.skip:
                if is_final:
                    self.bridge.translation.emit(uid, "", True)
                continue
            if not is_final:
                last_partial_text = text
            abort = None if is_final else (lambda: bool(self.finals))
            try:
                out = self._translate(text, abort)
            except OSError as e:
                log("translation failed:", e)
                continue
            if out is None:
                continue
            if not is_final:
                self.bridge.translation.emit(uid, out, False)
            else:
                log(f"  -> {out}")
                if out:
                    self.history.append((uid, text, out))
                self.bridge.translation.emit(uid, out, True)
                self.on_final_translation(uid, text, out)

    QUOTES = {'"': '"', "“": "”", "'": "'", "‘": "’", "「": "」", "『": "』"}
    NOTE = re.compile(r"\s*\*?[(（\[［][^()（）\[\]［］]*[)）\]］]\*?")

    def _clean(self, out):
        out = out.strip()
        if self.strip_notes:
            out = self.NOTE.sub("", out).strip()
        if self.strip_quotes and len(out) > 1:
            close = self.QUOTES.get(out[0])
            # Only when the quotes wrap the whole line, not quoted words inside it.
            if close and out.endswith(close) and (out[0] != "'" or out.count("'") == 2):
                out = out[1:-1].strip()
        return out

    def _translate(self, text, abort):
        """Returns None if aborted."""
        sampling = dict(self.m.get("sampling", {}))
        if self.m["style"] == "vntl":
            prompt = "".join(
                f"<|start_header_id|>Japanese<|end_header_id|>\n\n{ja}<|eot_id|>"
                f"<|start_header_id|>English<|end_header_id|>\n\n{en}<|eot_id|>"
                for _, ja, en in self.history)
            prompt += (f"<|start_header_id|>Japanese<|end_header_id|>\n\n{text}<|eot_id|>"
                       "<|start_header_id|>English<|end_header_id|>\n\n")
            path = "/completion"
            body = {"prompt": prompt, "n_predict": 200, "stop": ["<|eot_id|>"], **sampling}
            pick = lambda d: d.get("content", "")
        else:
            fmt = self.m.get("prompt", "{text}")
            msgs = [{"role": "system", "content": self.m["system"]}] if self.m.get("system") else []
            for _, src, en in self.history:
                msgs += [{"role": "user", "content": fmt.format(text=src)}, {"role": "assistant", "content": en}]
            msgs.append({"role": "user", "content": fmt.format(text=text)})
            path = "/v1/chat/completions"
            # Some models append translator's notes after a blank line.
            body = {"messages": msgs, "max_tokens": 200, "stop": ["\n\n"], **sampling,
                    **self.m.get("request", {})}
            pick = lambda d: (d.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
        body.update(stream=True, cache_prompt=True)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            resp = conn.getresponse()
            out = ""
            for line in resp:
                if abort and abort():
                    return None
                line = line.strip()
                if not line.startswith(b"data: ") or line == b"data: [DONE]":
                    continue
                out += pick(json.loads(line[6:]))
            return self._clean(out)
        finally:
            conn.close()


class NoTranslator:
    def final(self, *a):
        pass

    def partial(self, *a):
        pass


class Overlay(QtWidgets.QWidget):
    def __init__(self, cfg):
        super().__init__(None, QtCore.Qt.WindowType.FramelessWindowHint
                         | QtCore.Qt.WindowType.WindowStaysOnTopHint
                         | QtCore.Qt.WindowType.Tool
                         | QtCore.Qt.WindowType.X11BypassWindowManagerHint
                         | QtCore.Qt.WindowType.WindowTransparentForInput)
        self.o = o = cfg["overlay"]
        self.translating = cfg["translate"]["enabled"]
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        screens = QtGui.QGuiApplication.screens()
        screen = screens[o["screen"]] if 0 <= o["screen"] < len(screens) else QtGui.QGuiApplication.primaryScreen()
        self.screen_geo = screen.geometry()
        self.setFixedWidth(int(self.screen_geo.width() * o["width"]))
        self.lay = lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        A = QtCore.Qt.AlignmentFlag
        self.aligns = {-1: A.AlignLeft if o["align"] == "left" else A.AlignHCenter, 0: A.AlignLeft, 1: A.AlignRight}
        align = self.aligns[-1]
        self.rows = []
        for i in range(o["history"] + 1):
            scale = 1.0 if i == o["history"] else o["history_scale"]
            src, tr = QtWidgets.QLabel(), QtWidgets.QLabel()
            for lbl, size in ((src, o["source_size"]), (tr, o["translation_size"])):
                lbl.setWordWrap(True)
                lbl.setAlignment(align | QtCore.Qt.AlignmentFlag.AlignVCenter)
                lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
                f = QtGui.QFont(o["font"])
                f.setPixelSize(int(size * scale))
                f.setWeight(QtGui.QFont.Weight.DemiBold)
                lbl.setFont(f)
                lay.addWidget(lbl, alignment=align)
                if lbl is src:
                    lay.addSpacing(o["line_spacing"])
            lay.addSpacing(o["history_spacing"])
            self.rows.append((src, tr, scale))
        self.draft = QtWidgets.QLabel()
        self.draft.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.draft.setAlignment(align | QtCore.Qt.AlignmentFlag.AlignVCenter)
        f = QtGui.QFont(o["font"])
        f.setPixelSize(int(o["source_size"] * o["draft_scale"]))
        self.draft.setFont(f)
        self.draft.setFixedHeight(self.draft.fontMetrics().height() + 8)
        lay.addWidget(self.draft, alignment=align)
        self.lines = collections.OrderedDict()
        self.hide_timer = QtCore.QTimer(self, singleShot=True, timeout=self.hide)
        self.status_text = ""
        self.status_timer = QtCore.QTimer(self, singleShot=True, timeout=lambda: self.status(""))
        self.render()

    def status(self, text, secs=0):
        """Show text in the newest translation row until secs pass or the first line arrives."""
        self.status_text = text
        if secs:
            self.status_timer.start(int(secs * 1000))
        self.render()

    def _align(self, lbl, side):
        """Split channels: left speaker's lines hug the left edge, right speaker's the right."""
        a = self.aligns[side]
        lbl.setAlignment(a | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.lay.setAlignment(lbl, a)

    def _style(self, lbl, text, color, sticky=None, reserve=False):
        """sticky: dict remembering this label's widest width for the current line,
        so boxes only grow while a line is being revised. reserve: keep the row's
        height even when empty so text below/above doesn't jump when it fills in."""
        bg = self.o["background"] if text else "transparent"
        lbl.setStyleSheet(f"color: {color}; background: {bg}; border-radius: 6px; padding: 2px 10px;")
        lbl.setVisible(bool(text) or reserve)
        lbl.setText(text or " ")
        width = min(lbl.fontMetrics().horizontalAdvance(text) + 28, self.width())
        if sticky is not None:
            key = (id(lbl), lbl.font().pixelSize())
            width = sticky[key] = max(width, sticky.get(key, 0))
        lbl.setFixedWidth(width)
        fm = lbl.fontMetrics()
        text_h = fm.boundingRect(QtCore.QRect(0, 0, width - 20, 100000),
                                 QtCore.Qt.TextFlag.TextWordWrap, text or " ").height()
        lbl.setFixedHeight(text_h + 8)

    def render(self):
        shown = [v for v in self.lines.values() if v["src"]]
        draft = shown[-1] if shown and shown[-1]["draft"] else None
        visible = [v for v in shown if not v["draft"]][-len(self.rows):]
        visible = [None] * (len(self.rows) - len(visible)) + visible
        for (src, tr, scale), v in zip(self.rows, visible):
            self._align(src, v["side"] if v else -1)
            self._align(tr, v["side"] if v else -1)
            if v is None:
                self._style(src, "", "")
                self._style(tr, "", "")
                continue
            sticky = v["widths"] if not v["tr_final"] else None
            self._style(src, v["src"], self.o["source_color"] if v["final"] else self.o["partial_color"], sticky)
            self._style(tr, v["tr"], self.o["translation_color"] if v["tr_final"] else self.o["partial_color"],
                        sticky, reserve=self.translating)
        if self.status_text:
            self._style(self.rows[-1][1], self.status_text, self.o["translation_color"])
        # Single line, always reserved, eliding from the left so the newest words stay visible.
        text = draft["src"] if draft else ""
        self._align(self.draft, draft["side"] if draft else -1)
        fm = self.draft.fontMetrics()
        text = fm.elidedText(text, QtCore.Qt.TextElideMode.ElideLeft, self.width() - 28)
        self.draft.setText(text)
        self.draft.setFixedWidth(min(fm.horizontalAdvance(text) + 28, self.width()))
        bg = self.o["background"] if text else "transparent"
        self.draft.setStyleSheet(f"color: {self.o['partial_color']}; background: {bg}; "
                                 "border-radius: 6px; padding: 2px 10px;")
        self.adjustSize()
        g = self.screen_geo
        self.move(g.x() + (g.width() - self.width()) // 2,
                  g.y() + g.height() - self.o["bottom_margin"] - self.height())
        if any(visible) or draft or self.status_text:
            self.show()
            if self.o["hide_after"]:
                self.hide_timer.start(int(self.o["hide_after"] * 1000))

    def line(self, uid, side=-1):
        if uid not in self.lines:
            self.lines[uid] = {"side": side, "src": "", "final": False, "draft": True, "tr": "", "tr_final": False,
                               "widths": {}}
            while len(self.lines) > 20:
                self.lines.popitem(last=False)
        return self.lines[uid]

    def on_source(self, side, uid, text, lang, final, draft):
        self.status_text = ""
        v = self.line(uid, side)
        if v["final"] and not final:
            return
        if final and v["final"] and text != v["src"]:
            # Joined with a continuation: the old translation stays up until the new one lands.
            v["tr_final"] = False
        v["src"], v["final"] = text, final
        v["draft"] = v["draft"] and draft
        self.render()

    def on_translation(self, uid, text, final):
        v = self.line(uid)
        if v["tr_final"]:
            return
        v["tr"], v["tr_final"] = text, final
        self.render()

    def on_drop(self, uid):
        self.lines.pop(uid, None)
        self.render()


def single_instance():
    """Exit if another instance holds the lock. The kernel drops it when the process dies,
    so a crash never leaves a stale lock behind."""
    run_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/sublay-{os.getuid()}"
    os.makedirs(run_dir, mode=0o700, exist_ok=True)
    f = open(os.path.join(run_dir, "sublay.lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        sys.exit(f"sublay is already running (pid {f.read().strip() or '?'})")
    f.truncate(0)
    f.write(str(os.getpid()))
    f.flush()
    return f


def main():
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("-p", "--profile", help="merge profiles/PROFILE.toml over config.toml")
    cfg = config.load(pre.parse_known_args()[0].profile)
    ap = argparse.ArgumentParser(parents=[pre])
    ap.add_argument("--stt", help=f"one of {list(k for k in cfg['stt']['models'] if k != cfg['vad']['model'])}")
    ap.add_argument("--translator", help=f"one of {list(cfg['translate']['models'])}")
    ap.add_argument("--no-translate", action="store_true")
    ap.add_argument("--no-partial", action="store_true", help="don't translate in-progress lines")
    ap.add_argument("--file", help="play a media file through the pipeline instead of system audio")
    ap.add_argument("--split", action="store_true", help="transcribe left and right channels separately")
    ap.add_argument("-v", "--verbose", action="store_true", help="show native logs")
    ap.add_argument("--debug", action="store_true", help="log partials, drops and join decisions")
    args = ap.parse_args()
    lock = single_instance()  # held until exit
    global DEBUG
    DEBUG = args.debug
    if args.stt:
        cfg["stt"]["model"] = args.stt
    if args.translator:
        cfg["translate"]["model"] = args.translator
    if args.no_translate:
        cfg["translate"]["enabled"] = False
    if args.file:
        cfg["audio"]["file"] = args.file
    if args.no_partial:
        cfg["translate"]["partial"] = False
    if args.split:
        cfg["audio"]["split_channels"] = True

    global tc
    if args.verbose:
        import transcribe_cpp as tc
    else:
        # Importing sets up the ggml backends, whose device listing goes straight to stderr
        # before a log callback can be installed.
        saved = os.dup(2)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        try:
            import transcribe_cpp as tc
        finally:
            os.dup2(saved, 2)
            os.close(saved)
            os.close(devnull)
        tc.set_log_callback(lambda level, msg: level == 3 and log("transcribe:", msg.strip()))

    app = QtWidgets.QApplication(sys.argv)
    bridge = Bridge()
    overlay = Overlay(cfg)
    bridge.source.connect(overlay.on_source)
    bridge.translation.connect(overlay.on_translation)
    bridge.drop.connect(overlay.on_drop)

    stt = cfg["stt"]
    models = stt["models"]
    vad_model = tc.Model(ROOT / models[cfg["vad"]["model"]]["file"], backend="cpu")
    log(f"loading STT model {stt['model']}")
    stt_model = tc.Model(ROOT / models[stt["model"]]["file"], backend=stt["backend"],
                         device=pick_device(stt["device"]))

    server = None
    captures = []
    try:
        if cfg["translate"]["enabled"]:
            tm = cfg["translate"]["models"][cfg["translate"]["model"]]
            log(f"translator {cfg['translate']['model']}")
            server = LlamaServer(cfg, tm)
            translator = Translator(cfg, server.port, bridge)
            translator.start()
        else:
            translator = NoTranslator()

        session, stt_lock, uids = stt_model.session(), threading.Lock(), itertools.count()
        transcribers = []
        for channel in (0, 1) if cfg["audio"].get("split_channels") else (-1,):
            capture = Capture(cfg, vad_model, uids, channel)
            transcriber = Transcriber(cfg, session, stt_lock, capture, bridge, translator)
            capture.on_final = lambda *final, q=transcriber.finals: q.put(final)
            captures.append(capture)
            transcribers.append(transcriber)
        translator.on_final_translation = lambda *a: [t.translated(*a) for t in transcribers]
        for t in transcribers:
            t.start()
        for c in captures:
            c.start()
        log("listening; Ctrl+C to quit")
        if cfg["overlay"]["ready_secs"]:
            via = f" → {cfg['translate']['model']}" if cfg["translate"]["enabled"] else ""
            overlay.status(f"sublay listening ({stt['model']}{via})", cfg["overlay"]["ready_secs"])

        signal.signal(signal.SIGINT, lambda *a: app.quit())
        signal.signal(signal.SIGTERM, lambda *a: app.quit())
        # Let the Python interpreter run so signal handlers fire while Qt's loop is idle.
        tick = QtCore.QTimer(interval=200, timeout=lambda: None)
        tick.start()
        app.exec()
    finally:
        for c in captures:
            c.stop()
        if server:
            server.stop()


if __name__ == "__main__":
    main()
