"""Image translation UI: result windows, the tray icon, clipboard images. Qt objects here live on
the GUI thread; other threads go through Windows' signals."""

import dataclasses
import itertools
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import urllib.parse

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6 import QtCore, QtGui, QtSvg, QtWidgets

from . import config, desktop, fetch, image
from .core import log

Qt = QtCore.Qt


_app = None


def app():
    """The QApplication, created if there's none yet."""
    global _app
    if QtWidgets.QApplication.instance() is None:
        _app = QtWidgets.QApplication(["sublay"])
        setup(_app)
    return QtWidgets.QApplication.instance()


def _add(menu, *args):
    """menu.addAction(*args), which PyQt's stubs say may return None."""
    a = menu.addAction(*args)
    assert a is not None
    return a


def setup(qapp):
    qapp.setWindowIcon(QtGui.QIcon(str(config.ICON)))
    qapp.setDesktopFileName("sublay")


def _file_url(text):
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("file://"):
            return urllib.parse.unquote(urllib.parse.urlparse(line).path)
    return None


def _read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def read_clipboard():
    """Image bytes from the clipboard (an image, or a copied image file), or None. Under Wayland
    wl-paste reads it natively; XWayland's clipboard bridge doesn't always carry images."""
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
        run = lambda *a: subprocess.run(["wl-paste", "--no-newline", *a], capture_output=True, timeout=5)
        try:
            types = run("--list-types").stdout.decode(errors="replace").split()
            images = [t for t in types if t.startswith("image/")]
            if images:
                best = "image/png" if "image/png" in images else images[0]
                return run("--type", best).stdout or None
            if "text/uri-list" in types and (path := _file_url(run("--type", "text/uri-list").stdout.decode())):
                return _read(path)
            return None
        except (OSError, subprocess.SubprocessError):
            pass
    md = app().clipboard().mimeData()
    if md is None:
        return None
    if md.hasImage():
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        QtGui.QImage(md.imageData()).save(buf, "PNG")
        return bytes(buf.data())
    for url in md.urls() if md.hasUrls() else ():
        if url.isLocalFile():
            return _read(url.toLocalFile())
    return None


CAPTURE = [["spectacle", "-b", "-f", "-n", "-o", "{out}"], ["grim", "{out}"], ["gnome-screenshot", "-f", "{out}"]]


def capture(cfg):
    """A screenshot of the whole desktop as a QImage, by [image] capture or the first of the
    known tools that's installed."""
    cmds = [cfg["image"]["capture"]] if cfg["image"]["capture"] else [c for c in CAPTURE if shutil.which(c[0])]
    if not cmds:
        raise RuntimeError("no screenshot tool found (spectacle, grim, gnome-screenshot); set [image] capture")
    with tempfile.TemporaryDirectory(prefix="sublay-") as d:
        out = os.path.join(d, "screen.png")
        cmd = [a.replace("{out}", out) for a in cmds[0]]
        try:
            subprocess.run(cmd, capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as e:
            raise RuntimeError(f"{cmd[0]} failed: {e}") from None
        img = QtGui.QImage(out)
        if img.isNull():
            raise RuntimeError(f"{cmd[0]} didn't produce a screenshot")
        return img


def _desktop():
    """Bounding rect of all screens, in Qt's screen coordinates."""
    r = QtCore.QRect()
    for s in QtGui.QGuiApplication.screens():
        r = r.united(s.geometry())
    return r


class Selector(QtWidgets.QWidget):
    """Fullscreen on one screen, showing its part of the frozen screenshot: drag a rectangle,
    Esc cancels. Selections can't span screens."""

    def __init__(self, screen, shot, part, done):
        super().__init__(flags=Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.shot, self.part, self.done = shot, part, done
        self.origin = self.rect_ = None
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.drawImage(QtCore.QRectF(self.rect()), self.shot, QtCore.QRectF(self.part))
        dim = QtGui.QPainterPath()
        dim.addRect(QtCore.QRectF(self.rect()))
        sel = self.rect_ if self.rect_ is not None and not self.rect_.isNull() else None
        if sel is not None:
            hole = QtGui.QPainterPath()
            hole.addRect(QtCore.QRectF(sel))
            dim = dim.subtracted(hole)
        p.fillPath(dim, QtGui.QColor(0, 0, 0, 110))
        if sel is not None:
            p.setPen(QtGui.QPen(QtGui.QColor("#ffe9a8"), 2))
            p.drawRect(sel)
        else:
            f = p.font()
            f.setPixelSize(18)
            p.setFont(f)
            r = QtCore.QRect(0, 40, self.width(), 40)
            p.setPen(QtGui.QColor("white"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, "Drag over the text to translate · Esc cancels")
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.origin = e.position().toPoint()
            self.rect_ = QtCore.QRect(self.origin, QtCore.QSize(0, 0))
        elif e.button() == Qt.MouseButton.RightButton:
            self.done(None)

    @staticmethod
    def _span(a, pos):
        b = pos.toPoint()
        return QtCore.QRect(min(a.x(), b.x()), min(a.y(), b.y()), abs(b.x() - a.x()), abs(b.y() - a.y()))

    def mouseMoveEvent(self, e):
        if self.origin is not None:
            self.rect_ = self._span(self.origin, e.position())
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self.origin is None:
            return
        r = self._span(self.origin, e.position())
        self.origin = self.rect_ = None
        if r.width() < 8 or r.height() < 8:
            self.update()
            return
        self.done(r.translated(self.geometry().topLeft()))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.done(None)


# The open Selectors, kept alive until a selection ends.
_selectors = []


def pick_region(cfg, done):
    """Screenshot, let the user select an area, then done(png_bytes, QRect in screen coordinates),
    or done(None, None) if cancelled or the screenshot failed. done runs from the event loop."""
    try:
        shot = capture(cfg)
    except RuntimeError as e:
        log(f"region: {e}")
        QtCore.QTimer.singleShot(0, lambda: done(None, None))
        return
    desk = _desktop()
    # The screenshot covers the whole desktop; at fractional scaling it's in device pixels.
    fx, fy = shot.width() / desk.width(), shot.height() / desk.height()

    def to_shot(r):
        r = r.translated(-desk.topLeft())
        return QtCore.QRect(round(r.x() * fx), round(r.y() * fy), round(r.width() * fx), round(r.height() * fy))

    selectors = []

    def finish(r):
        for w in selectors:
            w.close()
        if r is None:
            done(None, None)
            return
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        shot.copy(to_shot(r)).save(buf, "PNG")
        done(bytes(buf.data()), r)

    for screen in QtGui.QGuiApplication.screens():
        w = Selector(screen, shot, to_shot(screen.geometry()), finish)
        selectors.append(w)
        w.showFullScreen()
        w.raise_()
        w.activateWindow()
    global _selectors
    _selectors = selectors


@dataclasses.dataclass
class _Line:
    """A TextLayer line: edges are its character boundaries along it, 0-1."""

    block: int
    text: str
    quad: list[QtCore.QPointF]
    edges: list[float]
    poly: QtGui.QPolygonF


class TextLayer:
    """The text over a result image, for selecting it: lines as image.Result gives them (quads
    and texts, see image.Block.lines), in reading order. Positions are (line, character
    boundary); the characters' widths along their quads are in proportion to a plain font's."""

    def __init__(self, blocks):
        """blocks: a list of each block's lines."""
        metrics = QtGui.QFontMetricsF(QtGui.QFont())
        self.lines = []
        for i, lines in enumerate(blocks):
            for line in lines:
                q = [QtCore.QPointF(x, y) for x, y in line["quad"]]
                advances = [max(metrics.horizontalAdvance(c), 1.0) for c in line["text"]]
                # Trailing spaces join the next line; they take no room on this one.
                shown = len(line["text"].rstrip())
                total = sum(advances[:shown]) or 1.0
                edges = list(itertools.accumulate(advances[:shown], initial=0.0))
                edges = [e / total for e in edges] + [1.0] * (len(advances) - shown)
                self.lines.append(_Line(i, line["text"], q, edges, QtGui.QPolygonF(q)))

    @staticmethod
    def _local(line, pt):
        """pt in line's quad as (along, across), each 0-1 inside it."""
        q0, q1, _, q3 = line.quad
        ax, ay = q1.x() - q0.x(), q1.y() - q0.y()
        bx, by = q3.x() - q0.x(), q3.y() - q0.y()
        dx, dy = pt.x() - q0.x(), pt.y() - q0.y()
        det = ax * by - ay * bx
        if not det:
            return 0.0, 0.0
        return (dx * by - dy * bx) / det, (ax * dy - ay * dx) / det

    def line_at(self, pt):
        """Index of the line under pt (image pixels), or None."""
        for i, line in enumerate(self.lines):
            if line.poly.containsPoint(pt, Qt.FillRule.OddEvenFill):
                return i
        return None

    def _nearest(self, pt):
        """(line, how far along it) for the line under pt, else the nearest one (by how far
        outside its quad pt is, in line heights); None without lines."""
        best, best_d = None, None
        for i, line in enumerate(self.lines):
            u, v = self._local(line, pt)
            d = max(-u, u - 1, 0) * self._aspect(line) + max(-v, v - 1, 0)
            if best_d is None or d < best_d:
                best, best_d = (i, u), d
        return best

    def position(self, pt):
        """The position nearest pt, or None without lines."""
        if (near := self._nearest(pt)) is None:
            return None
        i, u = near
        edges = self.lines[i].edges
        return i, min(range(len(edges)), key=lambda k: abs(edges[k] - u))

    def word(self, pt):
        """Positions around the word (or run of spaces or punctuation) nearest pt, as
        QTextBoundaryFinder finds words; None without lines."""
        if (near := self._nearest(pt)) is None:
            return None
        i, u = near
        line = self.lines[i]
        text, edges = line.text, line.edges
        if not text:
            return (i, 0), (i, 0)
        # The character under pt, or the line's last that takes room.
        shown = max(1, len(text.rstrip()))
        c = min(max(sum(1 for e in edges[1:shown] if e <= u), 0), shown - 1)
        bf = QtCore.QTextBoundaryFinder(QtCore.QTextBoundaryFinder.BoundaryType.Word, text)
        bf.setPosition(c)
        start = c if bf.isAtBoundary() else max(bf.toPreviousBoundary(), 0)
        bf.setPosition(c + 1)
        end = c + 1 if bf.isAtBoundary() else bf.toNextBoundary()
        return (i, start), (i, len(text) if end < 0 else end)

    @staticmethod
    def _aspect(line):
        q0, q1, _, q3 = line.quad
        h = math.hypot(q3.x() - q0.x(), q3.y() - q0.y())
        return math.hypot(q1.x() - q0.x(), q1.y() - q0.y()) / h if h else 1.0

    def _spans(self, a, b):
        """(line index, first char, end char) for each line between positions a and b."""
        a, b = sorted((a, b))
        for i in range(a[0], b[0] + 1):
            start = a[1] if i == a[0] else 0
            end = b[1] if i == b[0] else len(self.lines[i].text)
            if end > start:
                yield i, start, end

    def text(self, a, b):
        """The text between positions a and b: lines of a block joined as its text is, blocks on
        lines of their own."""
        out, block = "", None
        for i, start, end in self._spans(a, b):
            line = self.lines[i]
            if block is not None and line.block != block:
                out = out.rstrip() + "\n"
            out += line.text[start:end]
            block = line.block
        return out.strip()

    def everything(self):
        """Positions spanning all the text, or None without any."""
        if not self.lines:
            return None
        return (0, 0), (len(self.lines) - 1, len(self.lines[-1].text))

    def highlight(self, a, b):
        """Polygons (image pixels) covering the text between positions a and b."""
        out = []
        for i, start, end in self._spans(a, b):
            line = self.lines[i]
            u0, u1 = line.edges[start], line.edges[end]
            if u1 <= u0:
                continue
            q0, q1, q2, q3 = line.quad
            top0, top1 = q0 + (q1 - q0) * u0, q0 + (q1 - q0) * u1
            bottom0, bottom1 = q3 + (q2 - q3) * u0, q3 + (q2 - q3) * u1
            out.append(QtGui.QPolygonF([top0, top1, bottom1, bottom0]))
        return out


class ResultWindow(QtWidgets.QWidget):
    """One image: the original, dimmed and pulsing with progress in a corner, until its
    translation arrives, then the translation. Space toggles between them; text is selected as
    in a text view: dragging, double-clicking a word and dragging on by whole words, Ctrl+A for
    all, and Ctrl+C copies. Hovering text shows source and translation, Q or Esc closes."""

    # Pixels the mouse moves with the button down before a click becomes a drag.
    DRAG_PX = 4

    def __init__(self, original, title, region=None, progress=None, progress_secs=0.5):
        super().__init__(flags=Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.original = original
        self.translated = None
        self.blocks = []
        self.show_original = False
        self.layer = TextLayer([])
        # Positions in self.layer: where the selection began, and where it reaches (or None);
        # pressed is where the left button went down, while it's down; words, after a double
        # click, the positions around the word it was on, which dragging extends by words.
        self.anchor = self.focus = None
        self.pressed = None
        self.words = None
        # Shown as the extension shows its messages, until the window closes.
        self.message = ""
        self.name = title
        self.setWindowTitle(f"sublay: {title}")
        if region is None:
            self._size_to_image()
        else:
            # Over the selected area: the client area exactly where the text was on screen.
            self.setGeometry(region)
        # Dimmed and pulsing while translating, as in the browser extension (dimmer there).
        self._pulse = QtCore.QTimer(self)
        self._pulse.setInterval(30)
        self._pulse.timeout.connect(self.update)
        self._pulse_start = QtCore.QElapsedTimer()
        self._pulse_start.start()
        self._pulse.start()
        self.progress, self.progress_text = progress, None
        self._progress = QtCore.QTimer(self)
        self._progress.setInterval(max(1, int(progress_secs * 1000)))
        self._progress.timeout.connect(self._poll)
        if progress is not None and progress_secs > 0:
            self._progress.start()

    def _poll(self):
        if self.progress is not None:
            self.progress_text = self.progress.text()

    def _size_to_image(self):
        screen = QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos()) or QtGui.QGuiApplication.primaryScreen()
        assert screen is not None
        avail = screen.availableGeometry()
        dpr = screen.devicePixelRatio()
        # 1:1 device pixels unless that doesn't fit.
        w, h = self.original.width() / dpr, self.original.height() / dpr
        scale = min(1.0, 0.9 * avail.width() / w, 0.9 * avail.height() / h)
        self.resize(max(1, round(w * scale)), max(1, round(h * scale)))
        self.move(avail.x() + (avail.width() - self.width()) // 2, avail.y() + (avail.height() - self.height()) // 2)

    def set_result(self, res):
        self._pulse.stop()
        self._progress.stop()
        self.blocks = [
            ([QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in q]) for q in b["quads"]], b) for b in res.blocks
        ]
        if not any(b["translation"] for b in res.blocks):
            # Nothing drawn in: the "translation" is the original, so there's nothing to toggle;
            # text left as it is can still be selected.
            self.message = "nothing to translate" if res.blocks else "no text found"
            self._relayer()
            return
        self.translated = QtGui.QImage.fromData(res.png)
        self._relayer()
        first = next((b["translation"] for b in res.blocks if b["translation"]), "")
        if first:
            self.setWindowTitle(f"sublay: {first[:60]}{'...' if len(first) > 60 else ''}")
        self.update()

    def set_error(self, msg):
        self._pulse.stop()
        self._progress.stop()
        self.message = msg
        self.update()

    def _current(self):
        return self.original if self.show_original or self.translated is None else self.translated

    def _relayer(self):
        """Selectable text for the image shown: the translation's lines where it was drawn in,
        the source's elsewhere."""
        translated = self._current() is self.translated
        self.layer = TextLayer([b["drawn"] if translated and b["translation"] else b["lines"] for _, b in self.blocks])
        self.anchor = self.focus = None
        self.update()

    def _image_point(self, pos):
        t = self._target()
        img = self._current()
        return QtCore.QPointF(
            (pos.x() - t.x()) * img.width() / t.width(), (pos.y() - t.y()) * img.height() / t.height()
        )

    def _selected(self):
        return self.layer.text(self.anchor, self.focus) if self.anchor and self.focus else ""

    def _copy_selection(self):
        if text := self._selected():
            app().clipboard().setText(text)

    def _select_all(self):
        if span := self.layer.everything():
            self.anchor, self.focus = span
            self.update()

    def _target(self):
        """Where the image is drawn: fit into the window, centered, aspect kept."""
        img = self._current()
        s = min(self.width() / img.width(), self.height() / img.height())
        w, h = img.width() * s, img.height() * s
        return QtCore.QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(32, 32, 32))
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        if self._pulse.isActive():
            # 0.7 → 0.35 → 0.7 every 1.4 s, the extension's 700 ms ease-in-out alternation.
            t = self._pulse_start.elapsed() / 1400
            p.setOpacity(0.525 + 0.175 * math.cos(2 * math.pi * t))
        p.drawImage(self._target(), self._current())
        p.setOpacity(1)
        if self.anchor and self.focus:
            t = self._target()
            img = self._current()
            p.save()
            p.translate(t.topLeft())
            p.scale(t.width() / img.width(), t.height() / img.height())
            p.setPen(Qt.PenStyle.NoPen)
            colour = self.palette().color(QtGui.QPalette.ColorRole.Highlight)
            colour.setAlpha(110)
            p.setBrush(colour)
            for poly in self.layer.highlight(self.anchor, self.focus):
                p.drawPolygon(poly)
            p.restore()
        progress = self._progress.isActive() and self.progress_text
        if text := self.message or progress or ("original image" if self.show_original else ""):
            self._paint_note(p, f"sublay: {text}")
        p.end()

    def _paint_note(self, p, text):
        """Like the browser extension's messages: a rounded, translucent box at the image's top left,
        wrapping at 360 px."""
        f = p.font()
        f.setPixelSize(13)
        p.setFont(f)
        t = self._target()
        x, y = max(8, t.x() + 8), max(8, t.y() + 8)
        width = max(40, min(340, self.width() - x - 28))
        flags = Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap
        r = QtGui.QFontMetrics(f).boundingRect(QtCore.QRect(0, 0, width, 10000), flags, text)
        box = QtCore.QRectF(x, y, r.width() + 20, r.height() + 12)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(0, 0, 0, 217))
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QtGui.QColor("white"))
        p.drawText(box.adjusted(10, 6, -10, -6), flags, text)

    def _block_at(self, pos):
        pt = self._image_point(pos)
        for polys, b in self.blocks:
            if any(poly.containsPoint(pt, Qt.FillRule.OddEvenFill) for poly in polys):
                return b
        return None

    def mouseMoveEvent(self, e):
        pos = e.position()
        if self.pressed is not None:
            if self.words:
                if word := self.layer.word(self._image_point(pos)):
                    self.anchor, self.focus = min(self.words[0], word[0]), max(self.words[1], word[1])
            else:
                if self.focus is None and (pos - self.pressed).manhattanLength() < self.DRAG_PX:
                    return
                if self.anchor is None:
                    self.anchor = self.layer.position(self._image_point(self.pressed))
                self.focus = self.layer.position(self._image_point(pos))
            QtWidgets.QToolTip.hideText()
            self.update()
            return
        over = self.layer.line_at(self._image_point(pos)) is not None
        self.setCursor(Qt.CursorShape.IBeamCursor if over else Qt.CursorShape.ArrowCursor)
        b = self._block_at(pos)
        if b and b["translation"]:
            QtWidgets.QToolTip.showText(e.globalPosition().toPoint(), f"{b['source']}\n\n{b['translation']}", self)
        else:
            QtWidgets.QToolTip.hideText()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.pressed = e.position()
            self.anchor = self.focus = self.words = None
            self.update()

    def mouseDoubleClickEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.pressed = e.position()
        self.words = self.layer.word(self._image_point(self.pressed))
        self.anchor, self.focus = self.words or (None, None)
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or self.pressed is None:
            return
        self.pressed = None
        if self.anchor == self.focus:
            self.anchor = self.focus = None
            self.update()

    def keyPressEvent(self, e):
        if e.matches(QtGui.QKeySequence.StandardKey.Copy):
            self._copy_selection()
        elif e.matches(QtGui.QKeySequence.StandardKey.SelectAll):
            self._select_all()
        elif e.key() == Qt.Key.Key_Escape and self.anchor:
            self.anchor = self.focus = None
            self.update()
        elif e.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Q):
            self.close()
        elif e.key() == Qt.Key.Key_Space:
            self._toggle()

    def contextMenuEvent(self, e):
        m = QtWidgets.QMenu(self)
        _add(m, "Copy\tCtrl+C", self._copy_selection).setEnabled(bool(self._selected()))
        _add(m, "Select all\tCtrl+A", self._select_all).setEnabled(bool(self.layer.lines))
        m.addSeparator()
        m.addAction("Copy image", lambda: app().clipboard().setImage(self._current()))
        m.addAction("Save as...", self._save)
        a = _add(m, "Show original\tSpace", self._toggle)
        a.setCheckable(True)
        a.setChecked(self.show_original)
        a.setEnabled(self.translated is not None)
        m.addSeparator()
        m.addAction("Close\tQ", self.close)
        m.exec(e.globalPos())

    def _toggle(self):
        if self.translated is not None:
            self.show_original = not self.show_original
            self._relayer()

    def _save(self):
        base = os.path.splitext(os.path.basename(self.name))[0] or "image"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save image", f"{base}.translated.png", "PNG (*.png);;JPEG (*.jpg *.jpeg);;WebP (*.webp)"
        )
        if path and not self._current().save(path):
            QtWidgets.QMessageBox.warning(self, "sublay", f"Couldn't save {path}")


class Windows(QtCore.QObject):
    """Result windows, opened and updated on the GUI thread whichever thread asks."""

    _open = QtCore.pyqtSignal(int, object, str, object, object)  # ty: ignore[missing-argument]
    _done = QtCore.pyqtSignal(int, object)  # ty: ignore[missing-argument]
    _failed = QtCore.pyqtSignal(int, str)  # ty: ignore[missing-argument]

    def __init__(self, progress_secs=0.5):
        super().__init__()
        self.progress_secs = progress_secs
        self.ids = itertools.count(1)
        self.windows = {}
        self._open.connect(self._on_open)
        self._done.connect(self._on_done)
        self._failed.connect(self._on_failed)

    def _on_open(self, wid, original, title, region, progress):
        if isinstance(region, (list, tuple)):
            region = QtCore.QRect(*region)
        w = ResultWindow(original, title, region, progress, self.progress_secs)
        self.windows[wid] = w
        w.destroyed.connect(lambda *_: self.windows.pop(wid, None))
        w.show()
        w.raise_()
        w.activateWindow()

    def _on_done(self, wid, res):
        if w := self.windows.get(wid):
            w.set_result(res)

    def _on_failed(self, wid, msg):
        if w := self.windows.get(wid):
            w.set_error(msg)

    def translate(self, data, title, translate, region=None):
        """Opens a window with the image right away (over region, a QRect in screen coordinates, if
        given) and fills in translate(data, progress=)'s Result from a worker thread, showing
        how far it is meanwhile. data must already be a readable image."""
        wid = next(self.ids)
        progress = image.Progress()
        self._open.emit(wid, image.qimage(data), title, region, progress)

        def work():
            try:
                self._done.emit(wid, translate(data, progress=progress))
            except BaseException as e:
                msg = str(e) or type(e).__name__
                log(f"image translation failed: {msg}")
                self._failed.emit(wid, msg)

        threading.Thread(target=work, daemon=True).start()
        return wid

    def count(self):
        return len(self.windows)


class _SizeItem(QtWidgets.QTreeWidgetItem):
    """Sorts by the size in bytes kept in each column's UserRole, where there is one. Sections
    (with their place in ORDER) keep that order whichever way the column sorts."""

    ORDER = Qt.ItemDataRole.UserRole + 2

    def __lt__(self, other):
        tree = self.treeWidget()
        a, b = self.data(0, self.ORDER), other.data(0, self.ORDER)
        if a is not None and b is not None:
            header = tree.header() if tree else None
            ascending = header is None or header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
            return a < b if ascending else a > b
        col = tree.sortColumn() if tree else 0
        a, b = self.data(col, Qt.ItemDataRole.UserRole), other.data(col, Qt.ItemDataRole.UserRole)
        if isinstance(a, int) and isinstance(b, int):
            return a < b
        return self.text(col).lower() < other.text(col).lower()


class _Roomy(QtWidgets.QStyledItemDelegate):
    """Rows a little taller than their text."""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QtCore.QSize(size.width(), size.height() + 8)


class _ArrowsBySize(QtWidgets.QProxyStyle):
    """Header sort arrows as file managers draw them, down when the largest come first, where Qt
    draws them the other way round; right-aligned labels kept clear of them."""

    def drawControl(self, element, option, painter, widget=None):
        if (
            element == QtWidgets.QStyle.ControlElement.CE_HeaderLabel
            and option.sortIndicator != QtWidgets.QStyleOptionHeader.SortIndicator.None_
            and option.textAlignment & Qt.AlignmentFlag.AlignRight
        ):
            option = QtWidgets.QStyleOptionHeader(option)
            mark = self.pixelMetric(QtWidgets.QStyle.PixelMetric.PM_HeaderMarkSize, option, widget)
            option.rect = option.rect.adjusted(0, 0, -mark - 4, 0)
        super().drawControl(element, option, painter, widget)

    def drawPrimitive(self, element, option, painter, widget=None):
        if element == QtWidgets.QStyle.PrimitiveElement.PE_IndicatorHeaderArrow:
            S = QtWidgets.QStyleOptionHeader.SortIndicator
            option = QtWidgets.QStyleOptionHeader(option)
            option.sortIndicator = {S.SortUp: S.SortDown, S.SortDown: S.SortUp}.get(
                option.sortIndicator, option.sortIndicator
            )
        super().drawPrimitive(element, option, painter, widget)


class ModelsWindow(QtWidgets.QWidget):
    """The files in the models folder, grouped by what they're for: their keys in the config,
    size, and the profiles that use them (the path in a tooltip); selected ones can be deleted
    (downloaded again when next needed)."""

    COLUMNS = ("Model", "Size", "Used by")
    PATH = Qt.ItemDataRole.UserRole + 1
    # Pixels each column gets past its contents.
    SLACK = 28

    def __init__(self):
        super().__init__(flags=Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("sublay: models")
        self.resize(720, 540)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setItemsExpandable(False)
        self.tree.setIndentation(14)
        self.tree.setAlternatingRowColors(True)
        self.tree.setItemDelegate(_Roomy(self.tree))
        self.tree.setHeaderLabels(self.COLUMNS)
        header, header_item = self.tree.header(), self.tree.headerItem()
        assert header is not None and header_item is not None
        header_item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.arrows = _ArrowsBySize(QtWidgets.QStyleFactory.create(app().style().name()))
        header.setStyle(self.arrows)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setSortingEnabled(True)
        self.tree.itemSelectionChanged.connect(self._selected)
        self.total = QtWidgets.QLabel()
        self.delete = QtWidgets.QPushButton("Delete...")
        self.delete.clicked.connect(self._delete)
        folder = QtWidgets.QPushButton("Open models folder")
        folder.clicked.connect(self._open_folder)
        refresh = QtWidgets.QPushButton("Refresh")
        refresh.clicked.connect(self.refresh)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.close)
        buttons = QtWidgets.QHBoxLayout()
        for w in (self.delete, folder, refresh):
            buttons.addWidget(w)
        buttons.addStretch()
        buttons.addWidget(self.total)
        buttons.addSpacing(12)
        buttons.addWidget(close)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.tree)
        layout.addLayout(buttons)
        QtGui.QShortcut(QtGui.QKeySequence.StandardKey.Delete, self, self._delete)
        QtGui.QShortcut(QtGui.QKeySequence("Esc"), self, self.close)
        self.refresh()

    def refresh(self):
        self.tree.clear()
        keys, users, kinds = fetch.model_keys(), fetch.model_users(), fetch.model_kinds()
        everyone = {"", *config.profiles()}
        sections = {}
        order = [*fetch.KINDS, None]
        for path, size in fetch.installed():
            part = path.name.endswith(".part")
            whole = path.with_name(path.name.removesuffix(".part")) if part else path
            names = ", ".join(keys.get(whole, [])) or path.name
            profiles = list(dict.fromkeys(p for p, _ in users.get(whole, [])))
            used = [profile_name(p) for p in profiles]
            shown = "All profiles" if set(profiles) == everyone else ", ".join(used)
            item = _SizeItem([f"{names} (unfinished download)" if part else names, fetch.size_text(size), shown])
            item.setData(1, Qt.ItemDataRole.UserRole, size)
            item.setData(2, Qt.ItemDataRole.UserRole, used)
            item.setData(0, self.PATH, str(path))
            tip = str(path) + (f"\nUsed by {', '.join(used)}" if used else "\nUsed by no profile")
            for col in range(len(self.COLUMNS)):
                item.setToolTip(col, tip)
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            kind = kinds.get(whole)
            if kind not in sections:
                sections[kind] = section = _SizeItem()
                section.setData(0, _SizeItem.ORDER, order.index(kind))
                section.setFlags(Qt.ItemFlag.ItemIsEnabled)
                font = section.font(0)
                font.setBold(True)
                section.setFont(0, font)
                section.setData(1, Qt.ItemDataRole.UserRole, 0)
                self.tree.addTopLevelItem(section)
            section = sections[kind]
            section.addChild(item)
            section.setData(1, Qt.ItemDataRole.UserRole, section.data(1, Qt.ItemDataRole.UserRole) + size)
        total = 0
        for kind, section in sections.items():
            n, size = section.childCount(), section.data(1, Qt.ItemDataRole.UserRole)
            total += size
            section.setText(
                0, f"{fetch.KINDS.get(kind, 'Other files')}: {n} file{'' if n == 1 else 's'}, {fetch.size_text(size)}"
            )
            section.setFirstColumnSpanned(True)
        self.tree.expandAll()
        self.tree.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.tree.setCurrentItem(None)
        for col in range(len(self.COLUMNS) - 1):
            self.tree.resizeColumnToContents(col)
            self.tree.setColumnWidth(col, self.tree.columnWidth(col) + self.SLACK)
        n = sum(s.childCount() for s in sections.values())
        self.total.setText(
            f"{n} file{'' if n == 1 else 's'}, {fetch.size_text(total)}" if n else "No models downloaded"
        )
        self._selected()

    def _items(self):
        return [i for i in self.tree.selectedItems() if i.data(0, self.PATH)]

    def _selected(self):
        self.delete.setEnabled(bool(self._items()))

    def _delete(self):
        items = self._items()
        if not items:
            return
        if fetch.current and any(i.data(0, self.PATH).endswith(".part") for i in items):
            QtWidgets.QMessageBox.warning(
                self, "sublay", "A download is underway; delete unfinished downloads once it's done."
            )
            return
        size = sum(i.data(1, Qt.ItemDataRole.UserRole) for i in items)
        used = list(dict.fromkeys(u for i in items for u in i.data(2, Qt.ItemDataRole.UserRole)))
        what = items[0].text(0) if len(items) == 1 else f"{len(items)} files"
        text = f"Delete {what} ({fetch.size_text(size)})?"
        if used:
            text += f"\n\nUsed by {', '.join(used)}: downloaded again when next needed."
        answer = QtWidgets.QMessageBox.question(self, "sublay", text)
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        failed = []
        for path in [i.data(0, self.PATH) for i in items]:
            try:
                os.unlink(path)
                log(f"deleted {path}")
            except FileNotFoundError:
                pass
            except OSError as e:
                failed.append(f"{path}: {e.strerror}")
        if failed:
            QtWidgets.QMessageBox.warning(self, "sublay", "Couldn't delete:\n" + "\n".join(failed))
        self.refresh()

    def _open_folder(self):
        try:
            fetch.MODELS.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QtWidgets.QMessageBox.warning(self, "sublay", f"Couldn't create {fetch.MODELS}: {e.strerror}")
            return
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(fetch.MODELS))):
            QtWidgets.QMessageBox.warning(self, "sublay", f"Couldn't open {fetch.MODELS}")


_TOGGLES = {"split": "Split channels", "translate": "Translate", "partial": "Translate in-progress lines"}
_LOOKS = {"on": "#ffe9a8", "paused": "#b3a476", "job": "#9cc3ec", "off": "#9a9a9a"}


def _icon(look="on", alpha=1.0):
    """on: yellow; paused: dimmed yellow with a pause mark; job: blue, --video jobs running (or
    just ran, see [live] grace_secs); off: grey. alpha fades it, for the pulse while loading."""
    # The icon's background colour is the "on" one.
    svg = config.ICON.read_text().replace("#ffe9a8", _LOOKS[look])
    pm = QtGui.QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setOpacity(alpha)
    QtSvg.QSvgRenderer(svg.encode()).render(p)
    if look == "paused":
        p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 3))
        p.setBrush(QtGui.QColor("#202020"))
        p.drawEllipse(36, 36, 26, 26)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor("#ffffff"))
        p.drawRect(43, 42, 4, 14)
        p.drawRect(51, 42, 4, 14)
    p.end()
    return QtGui.QIcon(pm)


class Tray(QtWidgets.QSystemTrayIcon):
    """Live mode's tray icon: translate the clipboard image or a screen region, unload the profile
    or load the last one, pause or reset listening, pick the profile, set options (until quitting)
    and settings (saved), quit. Left click pauses or resumes, or loads the last profile, paused,
    when nothing is loaded."""

    def __init__(self, cfg, windows, svc):
        super().__init__(_icon("off"))
        self.cfg, self.windows, self.svc = cfg, windows, svc
        # The pulse while loading, in the look being loaded: frames made once per look, swapped
        # in by a timer.
        self.pulse_frames = {}
        self.pulse_look = "off"
        self.pulse_i = 0
        self.pulse = QtCore.QTimer(self)
        self.pulse.setInterval(120)
        self.pulse.timeout.connect(self._pulse)
        self.models_window = None
        m = QtWidgets.QMenu()
        self.clip = _add(m, "Translate clipboard image", self._clipboard)
        self.region = _add(m, "Translate region...", lambda: QtCore.QTimer.singleShot(300, self._region))
        m.addSeparator()
        self.active_action = _add(m, "Active")
        self.active_action.setCheckable(True)
        self.active_action.triggered.connect(lambda on: self._load_last() if on else svc.set_home(None))
        self.pause_action = _add(m, "Pause listening", svc.toggle_pause)
        self.pause_action.setCheckable(True)
        self.reset_action = _add(m, "Reset listening", svc.reset)
        self.profiles = m.addMenu("Profile")
        group = QtGui.QActionGroup(self.profiles)
        self.profile_actions = {}
        for name in ["", *config.profiles(), None]:
            if name is None:
                self.profiles.addSeparator()
            a = _add(
                self.profiles,
                "Disable" if name is None else "Default" if name == "" else name,
                lambda name=name: svc.set_home(name, paused=True),
            )
            a.setCheckable(True)
            group.addAction(a)
            self.profile_actions[name] = a
        m.addSeparator()
        self.options_menu = m.addMenu("Options (this session)")
        self._build_options(self.options_menu)
        settings = m.addMenu("Settings (persistent)")
        settings.addAction("Edit config...", self._edit_config)
        settings.addAction("Manage models...", self._manage_models)
        settings.addAction("Open profiles folder", lambda: self._open(config.USER / "profiles"))
        settings.addAction("Open log folder", lambda: self._open(config.STATE))
        settings.addSeparator()
        self.desktop_action = _add(settings, "Show in application menu")
        self.desktop_action.setCheckable(True)
        self.desktop_action.triggered.connect(
            lambda on: self._setting(lambda: desktop.install() if on else desktop.uninstall(), "application menu")
        )
        self.autostart_action = _add(settings, "Start on login")
        self.autostart_action.setCheckable(True)
        self.autostart_action.triggered.connect(
            lambda on: self._setting(lambda: desktop.autostart(on), "start on login")
        )
        settings.addSeparator()
        _add(settings, f"sublay v{config.VERSION}").setEnabled(False)
        settings.aboutToShow.connect(self._refresh_settings)
        m.addSeparator()
        m.addAction("Quit", app().quit)
        m.aboutToShow.connect(self._refresh)
        self.menu = m
        self.setContextMenu(m)
        self.activated.connect(self._activated)
        svc.changed.connect(self._refresh)
        self._refresh()
        self.show()

    def _refresh(self):
        st = self.svc.status()
        self.clip.setEnabled(st["translate"])
        self.region.setEnabled(st["translate"])
        self.active_action.setChecked(st["home"] is not None)
        self.pause_action.setEnabled(st["home"] is not None)
        self.pause_action.setChecked(st["paused"])
        self.reset_action.setEnabled(st["live"])
        self.options_menu.setEnabled(st["home"] is not None)
        if a := self.profile_actions.get(st["home"]):
            a.setChecked(True)
        # Settling covers the moments before the worker starts loading or unloading, when the
        # models still loaded aren't the chosen ones but aren't a job's either.
        if st["state"] == "loading" or st["settling"]:
            self.pulse_look = (
                "job" if st["job"] is not None else "off" if st["home"] is None else "paused" if st["paused"] else "on"
            )
            if self.pulse_look not in self.pulse_frames:
                self.pulse_frames[self.pulse_look] = [
                    _icon(self.pulse_look, 0.75 + 0.25 * math.cos(2 * math.pi * i / 12)) for i in range(12)
                ]
            if not self.pulse.isActive():
                self.pulse.start()
            target = st["loading"] if st["loading"] is not None else st["home"]
            tip = "sublay: unloading..." if target is None else f"sublay: loading {profile_name(target)}..."
        else:
            self.pulse.stop()
            if st["state"] == "off":
                self.setIcon(_icon("off"))
                tip = "sublay: no profile loaded"
            else:
                self.setIcon(
                    _icon(
                        "job"
                        if st["busy"] or st["foreign"]
                        else "paused"
                        if st["paused"] or not st["listening"]
                        else "on"
                    )
                )
                tip = f"sublay: {profile_name(st['active'])}{' (paused)' if st['paused'] else ''}"
                if st["job"] is not None:
                    tip = f"sublay: {profile_name(st['active'])}, video job"
                    if st["listening"]:
                        tip += ", listening"
                    if st["queued"]:
                        tip += f" ({st['queued']} queued)"
                elif st["busy"]:
                    tip = f"sublay: {profile_name(st['active'])}, waiting for more video jobs"
                if st["home"] != st["active"]:
                    tip += f"\nthen {'nothing loaded' if st['home'] is None else profile_name(st['home'])}"
        if st["download"]:
            tip += f"\n{st['download']}"
        if st["error"]:
            tip += f"\n{st['error']}"
        self.setToolTip(tip)

    def _build_options(self, menu):
        """Options apply to the profile chosen and those chosen after it, until quitting; the
        models only to the profile chosen."""
        self.source_menu = menu.addMenu("Audio source")
        self.source_menu.aboutToShow.connect(self._fill_sources)
        self.screen_menu = menu.addMenu("Overlay screen")
        self.screen_menu.aboutToShow.connect(self._fill_screens)
        self.align_menu = menu.addMenu("Overlay alignment")
        self.align_menu.aboutToShow.connect(self._fill_aligns)
        menu.addSeparator()
        self.toggles = {}
        for key, label in _TOGGLES.items():
            a = self.toggles[key] = _add(menu, label)
            a.setCheckable(True)
            a.triggered.connect(lambda on, key=key: self.svc.set_option(key, on))
        menu.addSeparator()
        self.stt_menu = menu.addMenu("Speech-to-text model")
        self.stt_menu.aboutToShow.connect(lambda: self._fill_models(self.stt_menu, "stt", "stt_models"))
        self.translator_menu = menu.addMenu("Translation model")
        self.translator_menu.aboutToShow.connect(
            lambda: self._fill_models(self.translator_menu, "translator", "translators")
        )
        menu.addSeparator()
        self.reset_options_action = _add(menu, "Reset to profile's defaults", self.svc.reset_options)
        menu.aboutToShow.connect(self._refresh_options)

    def _refresh_options(self):
        opts = self.svc.options()
        if opts is None:
            return
        self.source_menu.setEnabled(not opts["file"])
        for key, a in self.toggles.items():
            a.setChecked(opts[key])
            own = opts["default"].get(key)
            a.setText(_TOGGLES[key] + (f" (profile: {'on' if own else 'off'})" if key in opts["set"] else ""))
        self.toggles["partial"].setEnabled(opts["translate"])
        self.translator_menu.setEnabled(opts["translate"])
        self.reset_options_action.setEnabled(bool(opts["set"]))

    def _fill_choices(self, menu, key, choices, notes=None):
        """choices: [(value, label) or None for a separator], after the profile's default; the
        current value is checked, and listed even when it isn't among them. notes: {value: text}
        shown after their labels."""
        notes = notes or {}
        menu.clear()
        opts = self.svc.options()
        if opts is None:
            return
        labels = {c[0]: c[1] for c in choices if c}
        default = opts["default"][key]
        current = opts[key] if key in opts["set"] else None
        if current is not None and current not in labels:
            choices = [*choices, None, (current, str(current))]
        note = f", {notes[default]}" if default in notes else ""
        choices = [(None, f"Profile's default ({labels.get(default, default)}{note})"), None, *choices]
        group = QtGui.QActionGroup(menu)
        for c in choices:
            if c is None:
                menu.addSeparator()
                continue
            value, label = c
            if value in notes:
                label += f" ({notes[value]})"
            a = _add(menu, label, lambda value=value: self.svc.set_option(key, value))
            a.setCheckable(True)
            a.setChecked(value == current)
            group.addAction(a)

    def _fill_sources(self):
        self._fill_choices(
            self.source_menu,
            "source",
            [("@DEFAULT_MONITOR@", "Default output"), ("@DEFAULT_SOURCE@", "Default input"), None, *audio_sources()],
        )

    def _fill_models(self, menu, key, models):
        opts = self.svc.options()
        missing = opts["missing"][key] if opts else []
        self._fill_choices(
            menu, key, [(k, k) for k in opts[models]] if opts else [], dict.fromkeys(missing, "will be downloaded")
        )

    def _fill_aligns(self):
        self._fill_choices(self.align_menu, "align", [("left", "Left"), ("center", "Centered")])

    def _fill_screens(self):
        screens = [
            (i, f"{s.name() or f'Screen {i + 1}'} ({s.geometry().width()}×{s.geometry().height()})")
            for i, s in enumerate(QtGui.QGuiApplication.screens())
        ]
        self._fill_choices(self.screen_menu, "screen", [(-1, "Primary"), None, *screens])

    def _open(self, path):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._warn(f"Couldn't create {path}: {e.strerror}")
            return
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path))):
            self._warn(f"Couldn't open {path}")

    def _edit_config(self):
        path = config.USER / "config.toml"
        if not path.exists():
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    "# This file is merged over sublay's default configuration, set only what you change here.\n"
                    f"# Available settings and default values: {config.DEFAULTS_URL}\n"
                    "# (replace HEAD with your version, shown at the bottom of the tray's Settings menu)\n"
                )
            except OSError as e:
                self._warn(f"Couldn't create {path}: {e.strerror}")
                return
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path))):
            self._warn(f"Couldn't open {path}")

    def _manage_models(self):
        if self.models_window is None:
            self.models_window = ModelsWindow()
            self.models_window.destroyed.connect(lambda *_: setattr(self, "models_window", None))
        else:
            self.models_window.refresh()
        self.models_window.show()
        self.models_window.raise_()
        self.models_window.activateWindow()

    def _warn(self, text):
        log(text)
        self.showMessage("sublay", text, QtWidgets.QSystemTrayIcon.MessageIcon.Warning)

    def _refresh_settings(self):
        self.autostart_action.setChecked(desktop.autostarts())
        # A package's entry can't be turned off from here, and another would show twice.
        system = desktop.system_entry() is not None
        self.desktop_action.setEnabled(not system)
        self.desktop_action.setChecked(system or desktop.installed())

    def _setting(self, change, what):
        try:
            path = change()
            if path:
                log(f"{what}: {'wrote' if path.exists() else 'removed'} {path}")
        except (OSError, SystemExit) as e:
            msg = e.code if isinstance(e, SystemExit) else str(e)
            log(f"couldn't change {what}: {msg}")
            self.showMessage("sublay", f"Couldn't change {what}: {msg}", QtWidgets.QSystemTrayIcon.MessageIcon.Warning)
        self._refresh_settings()

    def _pulse(self):
        frames = self.pulse_frames[self.pulse_look]
        self.pulse_i = (self.pulse_i + 1) % len(frames)
        self.setIcon(frames[self.pulse_i])

    def _activated(self, reason):
        if reason != QtWidgets.QSystemTrayIcon.ActivationReason.Trigger:
            return
        if self.svc.status()["home"] is None:
            self._load_last()
        else:
            self.svc.toggle_pause()

    def _load_last(self):
        last = config.last_profile()
        self.svc.set_home(last if last is not None and (last == "" or last in config.profiles()) else "", paused=True)

    def _clipboard(self):
        data = read_clipboard()
        try:
            if data is None:
                raise image.Image.UnidentifiedImageError
            image.check(data)
        except image.Image.UnidentifiedImageError:
            self.showMessage("sublay", "No image on the clipboard", QtWidgets.QSystemTrayIcon.MessageIcon.Warning)
            return
        self.windows.translate(data, "clipboard", self.svc.translate_image)

    def _region(self):
        """Delayed after the menu click, so the closing menu isn't in the screenshot."""

        def done(data, rect):
            if data is not None:
                self.windows.translate(data, "region", self.svc.translate_image, rect)

        pick_region(self.cfg, done)


def audio_sources():
    """[(name, description)] of the PulseAudio/PipeWire sources, monitors of outputs included."""
    try:
        out = subprocess.run(
            ["pactl", "--format=json", "list", "sources"], capture_output=True, text=True, timeout=5, check=True
        ).stdout
        return [(s["name"], s.get("description") or s["name"]) for s in json.loads(out)]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return []


def profile_name(profile):
    return "Default" if profile == "" else str(profile)
