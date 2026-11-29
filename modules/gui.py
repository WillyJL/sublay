"""Image translation UI: result windows, the tray icon, clipboard images. Qt objects here live on
the GUI thread; other threads go through Windows' signals."""
import itertools
import os
import shutil
import subprocess
import threading
import urllib.parse

os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6 import QtCore, QtGui, QtWidgets

from . import image
from .core import log

Qt = QtCore.Qt


def app():
    """The QApplication, created if there's none yet."""
    if QtWidgets.QApplication.instance() is None:
        app.created = QtWidgets.QApplication(["sublay"])
    return QtWidgets.QApplication.instance()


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


class ResultWindow(QtWidgets.QWidget):
    """One image: the original until its translation arrives, then the translation. Click toggles
    between them, hovering text shows source and translation."""

    def __init__(self, original, title):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.original = original
        self.translated = None
        self.blocks = []
        self.show_original = False
        self.status = "translating…"
        self.name = title
        self.setWindowTitle(f"sublay: {title}")
        self._size_to_image()

    def _size_to_image(self):
        screen = QtGui.QGuiApplication.screenAt(QtGui.QCursor.pos()) or QtGui.QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()
        dpr = screen.devicePixelRatio()
        # 1:1 device pixels unless that doesn't fit.
        w, h = self.original.width() / dpr, self.original.height() / dpr
        scale = min(1.0, 0.9 * avail.width() / w, 0.9 * avail.height() / h)
        self.resize(max(1, round(w * scale)), max(1, round(h * scale)))
        self.move(avail.x() + (avail.width() - self.width()) // 2, avail.y() + (avail.height() - self.height()) // 2)

    def set_result(self, res):
        self.translated = QtGui.QImage.fromData(res.png)
        self.blocks = [([QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in q]) for q in b["quads"]], b)
                       for b in res.blocks]
        self.status = "" if any(b["translation"] for b in res.blocks) else "no text found"
        first = next((b["translation"] for b in res.blocks if b["translation"]), "")
        if first:
            self.setWindowTitle(f"sublay: {first[:60]}{'…' if len(first) > 60 else ''}")
        self.update()

    def set_error(self, msg):
        self.status = f"failed: {msg}"
        self.update()

    def _current(self):
        return self.original if self.show_original or self.translated is None else self.translated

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
        p.drawImage(self._target(), self._current())
        label = self.status or ("original" if self.show_original else "")
        if label:
            f = p.font()
            f.setPixelSize(14)
            p.setFont(f)
            r = QtCore.QRectF(0, 0, self.width(), 26)
            p.fillRect(r, QtGui.QColor(0, 0, 0, 170))
            p.setPen(QtGui.QColor("white"))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, label)
        p.end()

    def _block_at(self, pos):
        t = self._target()
        img = self._current()
        pt = QtCore.QPointF((pos.x() - t.x()) * img.width() / t.width(), (pos.y() - t.y()) * img.height() / t.height())
        for polys, b in self.blocks:
            if any(poly.containsPoint(pt, Qt.FillRule.OddEvenFill) for poly in polys):
                return b
        return None

    def mouseMoveEvent(self, e):
        b = self._block_at(e.position())
        if b and b["translation"]:
            QtWidgets.QToolTip.showText(e.globalPosition().toPoint(), f"{b['source']}\n\n{b['translation']}", self)
        else:
            QtWidgets.QToolTip.hideText()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.translated is not None:
            self.show_original = not self.show_original
            self.update()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()

    def contextMenuEvent(self, e):
        m = QtWidgets.QMenu(self)
        m.addAction("Copy image", lambda: app().clipboard().setImage(self._current()))
        texts = [b["translation"] for _, b in self.blocks if b["translation"]]
        m.addAction("Copy text", lambda: app().clipboard().setText("\n".join(texts))).setEnabled(bool(texts))
        m.addAction("Save as…", self._save)
        a = m.addAction("Show original", self._toggle)
        a.setCheckable(True)
        a.setChecked(self.show_original)
        a.setEnabled(self.translated is not None)
        m.exec(e.globalPos())

    def _toggle(self):
        self.show_original = not self.show_original
        self.update()

    def _save(self):
        base = os.path.splitext(os.path.basename(self.name))[0] or "image"
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save image", f"{base}.translated.png",
                                                        "PNG (*.png);;JPEG (*.jpg *.jpeg);;WebP (*.webp)")
        if path and not self._current().save(path):
            QtWidgets.QMessageBox.warning(self, "sublay", f"Couldn't save {path}")


class Windows(QtCore.QObject):
    """Result windows, opened and updated on the GUI thread whichever thread asks."""
    _open = QtCore.pyqtSignal(int, object, str)
    _done = QtCore.pyqtSignal(int, object)
    _failed = QtCore.pyqtSignal(int, str)

    def __init__(self):
        super().__init__()
        self.ids = itertools.count(1)
        self.windows = {}
        self._open.connect(self._on_open)
        self._done.connect(self._on_done)
        self._failed.connect(self._on_failed)

    def _on_open(self, wid, original, title):
        w = ResultWindow(original, title)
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

    def translate(self, data, title, translate):
        """Opens a window with the image right away and fills in translate(data)'s Result from a
        worker thread. data must already be a readable image."""
        wid = next(self.ids)
        self._open.emit(wid, image.qimage(data), title)

        def work():
            try:
                self._done.emit(wid, translate(data))
            except BaseException as e:
                msg = str(e) or type(e).__name__
                log(f"image translation failed: {msg}")
                self._failed.emit(wid, msg)

        threading.Thread(target=work, daemon=True).start()
        return wid

    def count(self):
        return len(self.windows)


def _icon():
    pm = QtGui.QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setBrush(QtGui.QColor("#ffe9a8"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 12, 12)
    f = p.font()
    f.setPixelSize(40)
    f.setBold(True)
    p.setFont(f)
    p.setPen(QtGui.QColor("#202020"))
    p.drawText(QtCore.QRect(0, 0, 64, 64), Qt.AlignmentFlag.AlignCenter, "訳")
    p.end()
    return QtGui.QIcon(pm)


class Tray(QtWidgets.QSystemTrayIcon):
    """Live mode's tray icon: translate the clipboard image, hide the subtitles, quit."""

    def __init__(self, windows, translate, overlay):
        super().__init__(_icon())
        self.windows, self.translate, self.overlay = windows, translate, overlay
        self.setToolTip("sublay")
        m = QtWidgets.QMenu()
        clip = m.addAction("Translate clipboard image", self._clipboard)
        clip.setEnabled(translate is not None)
        self.hide_subs = m.addAction("Hide subtitles", self._toggle_subs)
        self.hide_subs.setCheckable(True)
        m.addSeparator()
        m.addAction("Quit", app().quit)
        self.menu = m
        self.setContextMenu(m)
        self.show()

    def _clipboard(self):
        data = read_clipboard()
        try:
            if data is None:
                raise image.Image.UnidentifiedImageError
            image.check(data)
        except image.Image.UnidentifiedImageError:
            self.showMessage("sublay", "No image on the clipboard", QtWidgets.QSystemTrayIcon.MessageIcon.Warning)
            return
        self.windows.translate(data, "clipboard", self.translate)

    def _toggle_subs(self):
        self.overlay.set_muted(self.hide_subs.isChecked())
