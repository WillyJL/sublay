"""Live mode as a long-running service: a tray and the image server that are always up, and a
profile that is loaded, switched and unloaded while it runs."""
import json
import signal
import sys
import threading

from PyQt6 import QtCore, QtWidgets
from PyQt6.QtCore import Qt

from . import config, control, core, gui, image
from .core import log
from .gui import profile_name
from .overlay import Bridge, Overlay, QtSink


class Home:
    """What the user chose: a profile ("" for config.toml alone) with the startup overrides
    when it's the one live mode was started with, listening or paused; or None, nothing loaded."""

    def __init__(self, profile=None, overrides=None, paused=False):
        self.profile = profile
        self.overrides = overrides or {}
        self.paused = paused

    def ident(self):
        return (self.profile, json.dumps(self.overrides, sort_keys=True))


class Service(QtCore.QObject):
    changed = QtCore.pyqtSignal()
    _call = QtCore.pyqtSignal(object)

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
        self.live_paused = False
        self.lock = None
        self.image_users = 0
        self.error = None
        self.overlay = None
        self.bridge = Bridge()
        self.bridge.source.connect(lambda *a: self.overlay and self.overlay.on_source(*a))
        self.bridge.translation.connect(lambda *a: self.overlay and self.overlay.on_translation(*a))
        self.bridge.drop.connect(lambda *a: self.overlay and self.overlay.on_drop(*a))
        self._call.connect(lambda f: f(), Qt.ConnectionType.BlockingQueuedConnection)
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self.thread.start()

    # GUI side

    def set_home(self, profile):
        """profile: a name, "" for config.toml alone, None to unload."""
        with self.cv:
            self.home = Home(profile)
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
            return {"state": self.state, "loading": self.loading, "home": self.home.profile,
                    "paused": self.home.paused, "active": self.cfg["_profile"] if self.cfg else None,
                    "translate": not self._unavailable(), "unavailable": self._unavailable(),
                    "error": self.error, "listening": self.live is not None}

    def _unavailable(self):
        """Why images can't be translated right now, or None. Under cv."""
        if self.state != "on":
            return "loading a profile" if self.state == "loading" else "no profile loaded"
        if not self.engine.server:
            return "translation is disabled in this profile"
        return None

    def quit(self):
        with self.cv:
            self.quitting = True
            self.cv.notify_all()
        # The worker may be stuck in a load; whatever exists now is torn down here, and
        # llama-servers are stopped at exit regardless.
        live, engine = self.live, self.engine
        self.live = self.engine = None
        if live:
            live.stop()
        if engine:
            engine.close()

    # Image requests (any thread)

    def translate_image(self, data):
        with self.cv:
            if why := self._unavailable():
                raise control.Unavailable(why)
            cfg, port = self.cfg, self.engine.server.port
            self.image_users += 1
        try:
            return image.translate_image(data, cfg, port)
        finally:
            with self.cv:
                self.image_users -= 1
                self.cv.notify_all()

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

    def _loop(self):
        while True:
            with self.cv:
                while not self.quitting and self._at_home():
                    self.cv.wait()
                if self.quitting:
                    return
                home = Home(self.home.profile, dict(self.home.overrides), self.home.paused)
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

    def _go(self, home):
        if home.profile is None:
            self._unload()
            return
        if self.live is not None and self.live_ident == home.ident():
            self._pause_live(home.paused)
            return
        cfg = self._home_cfg(home)
        self._stop_live()
        if not self._ensure(cfg, home.profile):
            return
        pipeline = core.Pipeline(cfg, QtSink(self.bridge), live=True, engine=self.engine)
        self._gui(lambda: self._make_overlay(cfg))
        with self.cv:
            self.live, self.live_ident, self.live_paused = pipeline, home.ident(), False
        pipeline.start()
        log(f"listening with {profile_name(home.profile)}")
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
            live, self.live, self.live_ident = self.live, None, None
        live.stop()
        self._gui(self._drop_overlay)

    def _ensure(self, cfg, profile):
        """Loads an engine for cfg unless the loaded one fits; False if given up on (quitting,
        or the user chose something else while it waited for the instance lock)."""
        key = core.engine_key(cfg)
        if self.engine and self.engine.key == key:
            with self.cv:
                self.cfg = cfg
            return True
        self._close_engine()
        with self.cv:
            self.state, self.loading = "loading", profile
            wanted = self.home.ident()
        self.changed.emit()
        if self.lock is None:
            self.lock = core.single_instance(give_up=lambda: self.quitting or self.home.ident() != wanted)
            if self.lock is None:
                with self.cv:
                    self.state, self.loading = "off", None
                return False
        log(f"loading {profile_name(profile)}")
        engine = core.Engine(cfg)
        with self.cv:
            self.engine, self.cfg, self.state, self.loading = engine, cfg, "on", None
        self.changed.emit()
        return True

    def _close_engine(self):
        if self.engine is None:
            return
        with self.cv:
            # New image requests are refused from here; ones underway finish first.
            self.state = "loading"
            self.cv.wait_for(lambda: self.image_users == 0)
            engine, self.engine, self.cfg = self.engine, None, None
        engine.close()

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

    def _make_overlay(self, cfg):
        self._drop_overlay()
        self.overlay = Overlay(cfg)

    def _drop_overlay(self):
        if self.overlay:
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None


def run(base_cfg, home):
    """home: what to load at startup (Home(), nothing, unless a profile or overrides were given)."""
    lock = core.live_instance()  # held until exit
    app = QtWidgets.QApplication(sys.argv)
    # Result windows and the tray come and go; only Quit or a signal ends live mode.
    app.setQuitOnLastWindowClosed(False)
    svc = Service(base_cfg, home)
    windows = gui.Windows()
    server = control.serve(base_cfg, svc.translate_image, lambda data, title, region: windows.translate(
        data, title, svc.translate_image, region), svc.status)
    tray = gui.Tray(base_cfg, windows, svc)  # kept alive for the loop
    svc.start()
    log("running; Ctrl+C to quit")

    signal.signal(signal.SIGINT, lambda *a: app.quit())
    signal.signal(signal.SIGTERM, lambda *a: app.quit())
    # Let the Python interpreter run so signal handlers fire while Qt's loop is idle.
    tick = QtCore.QTimer(interval=200, timeout=lambda: None)
    tick.start()
    try:
        app.exec()
    finally:
        if server:
            server.shutdown()
        svc.quit()
        tray.hide()
        lock.close()
