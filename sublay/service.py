"""Live mode as a long-running service: a tray and the local server that are always up, a
profile that is loaded, switched and unloaded while it runs, and a queue of --video jobs from the
command line that run on its models, switching profile as needed and back after."""

import itertools
import json
import queue
import signal
import sys
import threading
import time

from PyQt6 import QtCore, QtWidgets
from PyQt6.QtCore import Qt

from . import config, control, core, fetch, gui, image, malloc, video
from .core import log
from .gui import profile_name
from .overlay import Bridge, Overlay, QtSink

# Overrides the tray's Options set: about the session, not the profile, so they're kept when
# switching profiles. OVERLAY ones only need the overlay rebuilt, not listening restarted.
OPTIONS = ("split", "source", "screen", "align", "translate", "partial")
OVERLAY = ("screen", "align")
# Toggled in the tray; choosing the profile's own value drops the override.
TOGGLES = ("split", "translate", "partial")
# The tray's model choices: about the profile, so dropped when switching profiles.
MODELS = ("stt", "translator")


class Home:
    """What the user chose: a profile ("" for config.toml alone) with the startup overrides
    when it's the one live mode was started with, listening or paused; or None, nothing loaded."""

    def __init__(self, profile=None, overrides=None, paused=False):
        self.profile = profile
        self.overrides = overrides or {}
        self.paused = paused

    def ident(self, overlay=True):
        ov = self.overrides if overlay else {k: v for k, v in self.overrides.items() if k not in OVERLAY}
        return (self.profile, json.dumps(ov, sort_keys=True))


class Job:
    """A --video run for a client; what it logs goes to the client through out."""

    ids = itertools.count(1)

    def __init__(self, req):
        self.id = next(self.ids)
        self.profile = req.get("profile") or ""
        overrides = {
            k: req.get(k) for k in ("stt", "stt_context", "stt_vocabulary", "translator", "no_translate", "split")
        }
        try:
            self.cfg = config.apply(config.load(self.profile or None), overrides)
        except SystemExit as e:
            raise ValueError(str(e.code)) from None
        self.cfg["_profile"] = self.profile
        self.key = core.engine_key(self.cfg)
        self.media, self.output = req["media"], req.get("output")
        self.subs, self.subs_track, self.subs_format = (
            req.get("subs") or "file",
            req.get("subs_track"),
            req.get("subs_format"),
        )
        self.chapters = req.get("chapters")
        if req.get("chapters_context") is not None:
            self.cfg["video"]["chapters_context"] = req["chapters_context"]
        self.out = queue.Queue()
        self.cancel = threading.Event()

    def say(self, line):
        self.out.put({"log": line})

    def progress(self, frac, text, left):
        self.out.put({"progress": [frac, text, left]})

    def finish(self, error=None):
        self.out.put({"done": True, "error": error})


def _missing_models(cfg):
    """{"stt": [keys], "translator": [keys]} of the models to choose from whose files aren't
    downloaded. Translators served by a llama-server elsewhere are never downloaded."""

    def missing(models):
        return [k for k, m in models.items() if not fetch.path(m).exists()]

    remote = cfg["translate"]["server"].get("url")
    return {"stt": missing(cfg["stt"]["models"]), "translator": [] if remote else missing(cfg["translate"]["models"])}


class Service(QtCore.QObject):
    changed = QtCore.pyqtSignal()  # ty: ignore[missing-argument]
    _call = QtCore.pyqtSignal(object)  # ty: ignore[missing-argument]

    def __init__(self, base_cfg, home):
        super().__init__()
        self.base_cfg = base_cfg
        self.cv = threading.Condition()
        self.home = home
        self.quitting = False
        # Worker-thread state (read under cv elsewhere).
        self.state = "off"  # off | loading | on
        self.loading = None  # profile being loaded, for the tooltip
        self.engine = None
        self.cfg = None  # the config the loaded engine was made from; image requests use it
        self.live = None  # the listening Pipeline on the engine, and what it was built for
        self.live_ident = None
        self.live_audio = None  # live_ident without the overlay's options
        self.live_paused = False
        self.lock = None
        self.jobs = []  # queued, oldest first
        self.job = None  # running
        # Jobs that run before a switch: those for the loaded models queued while no job for other
        # models waited. Later ones go after the switch, so no job waits forever.
        self.batch = set()
        self.grace = base_cfg["live"]["grace_secs"]
        # While set (a time.monotonic()), the last job's models stay loaded and listening paused.
        self.grace_until = None
        self.image_users = 0
        self.home_cache = (None, None)
        self.error = None
        self.overlay = None
        self.bridge = Bridge()
        self.bridge.source.connect(lambda *a: self.overlay and self.overlay.on_source(*a))
        self.bridge.translation.connect(lambda *a: self.overlay and self.overlay.on_translation(*a))
        self.bridge.drop.connect(lambda *a: self.overlay and self.overlay.on_drop(*a))
        self._call.connect(lambda f: f(), Qt.ConnectionType.BlockingQueuedConnection)
        self.worker = threading.Thread(target=self._loop, daemon=True)
        fetch.listeners.append(self.changed.emit)

    def start(self):
        self.worker.start()

    # GUI side

    def set_home(self, profile, paused=False):
        """profile: a name, "" for config.toml alone, None to unload."""
        with self.cv:
            options = {k: v for k, v in self.home.overrides.items() if k in OPTIONS}
            self.home = Home(profile, options, paused)
            self.error = None
            self.cv.notify_all()
        if profile is not None:
            config.save_last_profile(profile)
        self.changed.emit()

    def toggle_pause(self):
        with self.cv:
            if self.home.profile is None:
                return
            self.home.paused = not self.home.paused
            self.cv.notify_all()
        log("paused" if self.home.paused else "listening again")
        self.changed.emit()

    def set_option(self, key, value):
        """One of OPTIONS or MODELS, for what the user chose and what they choose after it; None, or a
        toggle set to the profile's own value, goes back to each profile's own value."""
        with self.cv:
            home = Home(self.home.profile, dict(self.home.overrides))
        if home.profile is None:
            return
        if key in TOGGLES and value == self._own(home).get(key):
            value = None
        with self.cv:
            if self.home.profile is None:
                return
            if value is None:
                self.home.overrides.pop(key, None)
            else:
                self.home.overrides[key] = value
            self.cv.notify_all()
        log(f"option {key}: {'profile default' if value is None else value}")
        self.changed.emit()

    def reset_options(self):
        with self.cv:
            if self.home.profile is None:
                return
            for k in OPTIONS + MODELS:
                self.home.overrides.pop(k, None)
            self.cv.notify_all()
        log("options reset to the profile's")
        self.changed.emit()

    def options(self):
        """What the tray's options are for what the user chose, or None with nothing chosen.
        "default" has the profile's own values, "set" the options overridden, "missing" the
        models among the choices that would be downloaded if chosen."""
        with self.cv:
            cfg = self._home_config()
            home = Home(self.home.profile, dict(self.home.overrides))
        if cfg is None:
            return None
        return {
            **_option_values(cfg),
            "file": bool(cfg["audio"].get("file")),
            "set": [k for k in OPTIONS + MODELS if k in home.overrides],
            "stt_models": [k for k in cfg["stt"]["models"] if k != cfg["vad"]["model"]],
            "translators": list(cfg["translate"]["models"]),
            "default": self._own(home) or _option_values(cfg),
            "missing": _missing_models(cfg),
        }

    def _own(self, home):
        """The profile's own values of the options: with the startup overrides, not the tray's. {} if
        it doesn't load."""
        try:
            return _option_values(
                self._home_cfg(
                    Home(home.profile, {k: v for k, v in home.overrides.items() if k not in OPTIONS + MODELS})
                )
            )
        except SystemExit:
            return {}

    def reset(self):
        with self.cv:
            live = self.live
        if live:
            live.reset()
            if self.overlay:
                self.overlay.clear()
            log("reset")

    def status(self):
        with self.cv:
            return {
                "state": self.state,
                "loading": self.loading,
                "home": self.home.profile,
                "paused": self.home.paused,
                "active": self.cfg["_profile"] if self.cfg else None,
                "foreign": self._foreign(),
                "busy": self.job is not None or self.grace_until is not None,
                "settling": self._settling(),
                "translate": not self._unavailable(),
                "unavailable": self._unavailable(),
                "error": self.error,
                "live": self.live is not None,
                "download": fetch.current,
                "listening": self.live is not None and not self.live_paused,
                "job": self.job.profile if self.job else None,
                "queued": len(self.jobs),
            }

    # Jobs (HTTP threads)

    def submit(self, req):
        """Queues a --video job (ValueError for a bad request) and returns it."""
        job = Job(req)
        with self.cv:
            if self.quitting:
                raise ValueError("live mode is quitting")
            ahead = len(self.jobs) + (self.job is not None)
            loaded = self.engine.key if self.engine else None
            if job.key == loaded and all(j.key == loaded for j in self.jobs):
                self.batch.add(job.id)
            self.jobs.append(job)
            self.cv.notify_all()
        if ahead:
            job.say(f"queued, {ahead} ahead")
        log(f"video job {job.id}: {job.media} ({profile_name(job.profile)})")
        self.changed.emit()
        return job

    def drop(self, job):
        """The client went away: unqueue the job, or stop it if it's running."""
        job.cancel.set()
        with self.cv:
            if job in self.jobs:
                self.jobs.remove(job)
                log(f"video job {job.id} dropped")
        self.changed.emit()

    def _unavailable(self):
        """Why images can't be translated right now, or None. Under cv."""
        if self.state != "on":
            return "loading a profile" if self.state == "loading" else "no profile loaded"
        if self._foreign() or (self.job is not None and self.job.profile != self.home.profile):
            return "busy with a video job on another profile"
        assert self.engine is not None
        if not self.engine.server:
            return "translation is disabled in this profile"
        return None

    def _home_config(self):
        """The config of what the user chose (None for nothing), cached. Under cv."""
        ident = self.home.ident()
        if self.home_cache[0] != ident:
            cfg = None
            if self.home.profile is not None:
                try:
                    cfg = self._home_cfg(self.home)
                except SystemExit:
                    pass
            self.home_cache = (ident, cfg)
        return self.home_cache[1]

    def _settling(self):
        """Whether the worker is still getting to what the user chose, with no job in the way. Under cv."""
        return self.job is None and self.grace_until is None and not self._at_home()

    def _foreign(self):
        """Whether the loaded models are a job's rather than those of what the user chose. Under cv."""
        if self.state != "on":
            return False
        home = self._home_config()
        assert self.engine is not None
        return home is None or core.engine_key(home) != self.engine.key

    def quit(self):
        with self.cv:
            self.quitting = True
            jobs, self.jobs = self.jobs + [self.job] * (self.job is not None), []
            self.cv.notify_all()
        for job in jobs:
            job.cancel.set()
            job.finish("live mode quit")
        # The worker may be stuck in a load; whatever exists now is torn down here, and
        # llama-servers are stopped at exit regardless.
        live, engine = self.live, self.engine
        self.live = self.engine = None
        if live:
            live.stop()
        if engine:
            engine.close()

    # Image requests (any thread)

    def translate_image(self, data, inpaint=None, progress=None):
        with self.cv:
            if why := self._unavailable():
                raise control.Unavailable(why)
            # The user's profile, not a job's: the models are the same, other settings may not be.
            assert self.engine is not None and self.engine.server is not None
            cfg, endpoint = self._home_config(), self.engine.server.endpoint
            if inpaint:
                cfg = {**cfg, "image": {**cfg["image"], "inpaint": inpaint}}
            self.image_users += 1
        try:
            return image.translate_image(data, cfg, endpoint, progress)
        finally:
            with self.cv:
                self.image_users -= 1
                self.cv.notify_all()
            malloc.trim()

    # Worker

    def _gui(self, f):
        """Runs f on the GUI thread and waits for it."""
        if not self.quitting:
            self._call.emit(f)

    def _home_cfg(self, home):
        cfg = config.apply(config.load(home.profile or None), home.overrides)
        cfg["_profile"] = home.profile
        return cfg

    def _at_home(self):
        h = self.home
        if h.profile is None:
            return self.engine is None
        return self.live is not None and self.live_ident == h.ident() and self.live_paused == h.paused

    def _pick(self):
        """The next job, preferring the loaded models within the batch. Under cv."""
        loaded = self.engine.key if self.engine else None
        job = next((j for j in self.jobs if j.key == loaded and j.id in self.batch), None)
        if job is None:
            # Switching: the batch is every queued job for the models switched to.
            job = self.jobs[0]
            self.batch = {j.id for j in self.jobs if j.key == job.key}
        self.jobs.remove(job)
        self.batch.discard(job.id)
        return job

    def _loop(self):
        grace_home = None
        while True:
            with self.cv:
                while not self.quitting and not self.jobs:
                    if self.grace_until is not None:
                        # Kept for more jobs a while; a choice made in the tray meanwhile ends it.
                        left = self.grace_until - time.monotonic()
                        if left > 0 and self._home_state() == grace_home:
                            self.cv.wait(left)
                            continue
                        self.grace_until = None
                        self.changed.emit()
                    if not self._at_home():
                        break
                    self.cv.wait()
                if self.quitting:
                    return
                job = self._pick() if self.jobs else None
                if job:
                    self.job = job
                    self.grace_until = None
                home = Home(self.home.profile, dict(self.home.overrides), self.home.paused)
            if job:
                self._run_job(job)
                with self.cv:
                    self.job = None
                    idle = not self.jobs
                    # Even on the user's own models (unless already listening alongside the job):
                    # listening would start just to stop for the next job.
                    if idle and self.grace > 0:
                        self.grace_until = time.monotonic() + self.grace
                        grace_home = self._home_state()
                self.changed.emit()
                continue
            try:
                self._go(home)
            except BaseException as e:
                msg = getattr(e, "code", None) if isinstance(e, SystemExit) else (str(e) or type(e).__name__)
                log(f"couldn't load {profile_name(home.profile)}: {msg}")
                with self.cv:
                    if self.home.ident() == home.ident():
                        self.home = Home()
                    self.error = f"couldn't load {profile_name(home.profile)}: {msg}"
                self._unload()
            self.changed.emit()

    def _go(self, home, cfg=None):
        if home.profile is None:
            self._unload()
            return
        if self.live is not None and self.live_ident == home.ident():
            self._pause_live(home.paused)
            return
        cfg = cfg or self._home_cfg(home)
        if self.live is not None and self.live_audio == home.ident(overlay=False):
            paused = self.live_paused
            self._gui(lambda: self._make_overlay(cfg, paused))
            with self.cv:
                self.live_ident = home.ident()
            self._pause_live(home.paused)
            return
        self._stop_live()
        wanted = home.ident()
        if not self._ensure(cfg, home.profile, lambda: self.home.ident() != wanted):
            return
        pipeline = core.Pipeline(cfg, QtSink(self.bridge), live=True, engine=self.engine)
        self._gui(lambda: self._make_overlay(cfg))
        if home.paused:
            pipeline.pause(True)
            self._gui(lambda: self.overlay and self.overlay.set_paused(True))
        with self.cv:
            self.live, self.live_ident, self.live_paused = pipeline, home.ident(), home.paused
            self.live_audio = home.ident(overlay=False)
        pipeline.start()
        log(f"{'loaded, paused,' if home.paused else 'listening'} with {profile_name(home.profile)}")
        if cfg["overlay"]["ready_secs"] and not home.paused:
            via = f" + {cfg['translate']['model']}" if cfg["translate"]["enabled"] else ""
            text = f"sublay: {profile_name(home.profile)} ({cfg['stt']['model']}{via})"
            self._gui(lambda: self.overlay and self.overlay.status(text, cfg["overlay"]["ready_secs"]))
        self._pause_live(home.paused)

    def _pause_live(self, paused):
        if self.live is None or self.live_paused == paused:
            return
        self.live.pause(paused)
        self._gui(lambda: self.overlay and self.overlay.set_paused(paused))
        with self.cv:
            self.live_paused = paused

    def _stop_live(self):
        if self.live is None:
            return
        with self.cv:
            live, self.live, self.live_ident, self.live_audio = self.live, None, None, None
        live.stop()
        self._gui(self._drop_overlay)

    def _ensure(self, cfg, profile, give_up):
        """Loads an engine for cfg unless the loaded one fits; False if give_up() while it
        waited for the instance lock or downloaded what it needs."""
        key = core.engine_key(cfg)
        if self.engine and self.engine.key == key:
            with self.cv:
                self.cfg = cfg
            return True
        self._stop_live()
        self._close_engine()
        with self.cv:
            self.state, self.loading = "loading", profile
        self.changed.emit()
        stop = lambda: self.quitting or give_up()
        try:
            if self.lock is None:
                self.lock = core.single_instance(give_up=stop)
                if self.lock is None:
                    with self.cv:
                        self.state, self.loading = "off", None
                    return False
            log(f"loading {profile_name(profile)}")
            engine = core.Engine(cfg, stop)
        except fetch.Cancelled:
            with self.cv:
                self.state, self.loading = "off", None
            return False
        except BaseException:
            with self.cv:
                self.state, self.loading = "off", None
            raise
        with self.cv:
            self.engine, self.cfg, self.state, self.loading = engine, cfg, "on", None
        self.changed.emit()
        return True

    def _run_job(self, job):
        """Runs on the job's models, on its own thread, while this one keeps listening going
        alongside it when what the user chose is the job's profile, and paused otherwise."""
        core.log_taps.append(job.say)
        core.progress_taps.append(job.progress)
        try:
            if job.cancel.is_set() or not self._ensure(job.cfg, job.profile, job.cancel.is_set):
                raise SystemExit("cancelled")
            log(f"video job {job.id} running on {profile_name(job.profile)}")
            result = []

            def work():
                try:
                    video.run(
                        job.cfg,
                        job.subs,
                        job.media,
                        job.output,
                        job.subs_track,
                        job.subs_format,
                        job.chapters,
                        engine=self.engine,
                        cancel=job.cancel,
                    )
                    error = None
                except BaseException as e:
                    error = _job_error(e)
                finally:
                    with self.cv:
                        result.append(error)
                        self.cv.notify_all()

            threading.Thread(target=work, daemon=True).start()
            self._follow_home(job, result)
            error = result[0]
        except BaseException as e:
            error = _job_error(e)
        finally:
            core.log_taps.remove(job.say)
            core.progress_taps.remove(job.progress)
        log(f"video job {job.id} {'failed: ' + error if error else 'done'}")
        job.finish(error)
        malloc.trim()

    def _follow_home(self, job, result):
        """Until the job is done (result filled): listens as the user chose when that's the job's
        profile on its models, so they're shared; pauses listening otherwise."""
        seen = None
        while True:
            with self.cv:
                self.cv.wait_for(lambda: result or (not self.quitting and self._home_state() != seen))  # noqa: B023
                if result:
                    return
                seen = self._home_state()
                home = Home(self.home.profile, dict(self.home.overrides), self.home.paused)
                # The cached config the check was made on, so a profile edited meanwhile can't
                # have _go switch models under the job.
                cfg = self._home_config()
                share = home.profile == job.profile and not self._foreign()
            if share:
                try:
                    self._go(home, cfg)
                except BaseException as e:
                    msg = getattr(e, "code", None) if isinstance(e, SystemExit) else (str(e) or type(e).__name__)
                    log(f"couldn't listen with {profile_name(home.profile)}: {msg}")
                    with self.cv:
                        self.error = f"couldn't listen with {profile_name(home.profile)}: {msg}"
                    self._stop_live()
            else:
                self._pause_live(True)
            self.changed.emit()

    def _home_state(self):
        return self.home.ident() + (self.home.paused,)

    def _close_engine(self):
        if self.engine is None:
            return
        with self.cv:
            # New image requests are refused from here; ones underway finish first.
            self.state = "loading"
            self.cv.wait_for(lambda: self.image_users == 0)
            engine, self.engine, self.cfg = self.engine, None, None
        engine.close()
        image.release()
        malloc.trim()

    def _unload(self):
        self._stop_live()
        self._close_engine()
        if self.lock:
            self.lock.close()
            self.lock = None
        with self.cv:
            was = self.state
            self.state, self.loading = "off", None
        if was != "off":
            log("unloaded")

    # GUI thread, via _gui

    def _make_overlay(self, cfg, paused=False):
        self._drop_overlay()
        self.overlay = Overlay(cfg)
        if paused:
            self.overlay.set_paused(True)

    def _drop_overlay(self):
        if self.overlay:
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None


def _option_values(cfg):
    return {
        "split": bool(cfg["audio"].get("split_channels")),
        "source": cfg["audio"]["source"],
        "screen": cfg["overlay"]["screen"],
        "align": cfg["overlay"]["align"],
        "translate": bool(cfg["translate"]["enabled"]),
        "partial": bool(cfg["translate"]["partial"]),
        "stt": cfg["stt"]["model"],
        "translator": cfg["translate"]["model"],
    }


def _job_error(e):
    if isinstance(e, SystemExit):
        return e.code if isinstance(e.code, str) else f"exit {e.code}" if e.code else None
    return str(e) or type(e).__name__


def run(base_cfg, home):
    """home: what to load at startup (Home(), nothing, unless a profile or overrides were given)."""
    lock = core.live_instance()  # held until exit
    app = QtWidgets.QApplication(sys.argv)
    gui.setup(app)
    # Result windows and the tray come and go; only Quit or a signal ends live mode.
    app.setQuitOnLastWindowClosed(False)
    svc = Service(base_cfg, home)
    windows = gui.Windows(base_cfg["image"]["progress_secs"])
    server = control.serve(
        base_cfg,
        svc.translate_image,
        lambda data, title, region, inpaint: windows.translate(
            data, title, lambda d, progress: svc.translate_image(d, inpaint, progress), region
        ),
        svc.status,
        svc.submit,
        svc.drop,
    )
    tray = gui.Tray(base_cfg, windows, svc)  # kept alive for the loop
    svc.start()
    log("running; Ctrl+C to quit")

    signal.signal(signal.SIGINT, lambda *a: app.quit())
    signal.signal(signal.SIGTERM, lambda *a: app.quit())
    # Let the Python interpreter run so signal handlers fire while Qt's loop is idle.
    tick = QtCore.QTimer()
    tick.timeout.connect(lambda: None)
    tick.start(200)
    try:
        app.exec()
    finally:
        if server:
            server.shutdown()
        svc.quit()
        tray.hide()
        lock.close()
