"""Live click-through subtitle overlay."""
import collections
import os
import signal
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6 import QtCore, QtGui, QtWidgets

from . import control, core, gui, image
from .core import log


class Bridge(QtCore.QObject):
    # side (-1 mixed, 0 left, 1 right), uid, text, language, final, draft
    source = QtCore.pyqtSignal(int, int, str, str, bool, bool)
    # uid, text, final
    translation = QtCore.pyqtSignal(int, str, bool)
    drop = QtCore.pyqtSignal(int)


class QtSink(core.Sink):
    """Hands pipeline events to the GUI thread."""

    def __init__(self, bridge):
        self.source = bridge.source.emit
        self.translation = bridge.translation.emit
        self.drop = bridge.drop.emit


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
        self.paused = False
        self.status_timer = QtCore.QTimer(self, singleShot=True, timeout=lambda: self.status(""))
        self.render()

    def set_paused(self, paused):
        """Lines from before the pause (and any still finishing during it) are not shown again."""
        self.paused = paused
        self.clear()

    def clear(self):
        self.lines.clear()
        self.status_text = ""
        if self.paused:
            self.hide()
        else:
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
        if (any(visible) or draft or self.status_text) and not self.paused:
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


def run(cfg):
    app = QtWidgets.QApplication(sys.argv)
    bridge = Bridge()
    overlay = Overlay(cfg)
    bridge.source.connect(overlay.on_source)
    bridge.translation.connect(overlay.on_translation)
    bridge.drop.connect(overlay.on_drop)

    pipeline = core.Pipeline(cfg, QtSink(bridge))
    server = None
    try:
        # Result windows and the tray come and go; only Quit or a signal ends live mode.
        app.setQuitOnLastWindowClosed(False)
        windows = gui.Windows()
        translate = None
        if pipeline.server:
            translate = lambda data: image.translate_image(data, cfg, pipeline.server.port)
        server = control.serve(cfg, translate, lambda data, title, region: windows.translate(
            data, title, translate, region))
        tray = gui.Tray(cfg, windows, translate, overlay, pipeline)  # kept alive for the loop
        pipeline.start()
        log("running; Ctrl+C to quit")
        if cfg["overlay"]["ready_secs"]:
            via = f" + {cfg['translate']['model']}" if cfg["translate"]["enabled"] else ""
            overlay.status(f"sublay running ({cfg['stt']['model']}{via})", cfg["overlay"]["ready_secs"])

        signal.signal(signal.SIGINT, lambda *a: app.quit())
        signal.signal(signal.SIGTERM, lambda *a: app.quit())
        # Let the Python interpreter run so signal handlers fire while Qt's loop is idle.
        tick = QtCore.QTimer(interval=200, timeout=lambda: None)
        tick.start()
        app.exec()
    finally:
        if server:
            server.shutdown()
        pipeline.stop()
