"""--image: translates an image file, stdin or the clipboard, into a window or a file."""
import os
import signal
import sys

from . import core, image
from .core import log

def _source(src):
    """(bytes, title) for an --image source."""
    if src == "-":
        return sys.stdin.buffer.read(), "stdin"
    if src == "clip":
        from . import gui
        data = gui.read_clipboard()
        if data is None:
            raise SystemExit("no image on the clipboard")
        return data, "clipboard"
    try:
        with open(src, "rb") as f:
            return f.read(), os.path.basename(src)
    except OSError as e:
        raise SystemExit(f"can't read {src}: {e.strerror}")


def run_image(cfg, src, output):
    data, title = _source(src)
    try:
        image.check(data)
    except image.Image.UnidentifiedImageError:
        raise SystemExit(f"{src}: not an image format sublay can read")
    _standalone(cfg, data, title, output, core.single_instance(image=True))


def _write(path, png):
    with open(path, "wb") as f:
        f.write(png)
    log(f"wrote {path}")


def _standalone(cfg, data, title, output, lock):
    """Translates with a llama-server of its own (or one already on the port), which is stopped,
    and the lock released, as soon as the image is done. Without output, the result window stays
    up until closed."""
    if not cfg["translate"]["enabled"]:
        raise SystemExit("translation is disabled")
    tm = cfg["translate"]["models"][cfg["translate"]["model"]]

    def translate(data):
        try:
            log(f"translator {cfg['translate']['model']}")
            server = core.LlamaServer(cfg, tm)
            try:
                return image.translate_image(data, cfg, server.port)
            finally:
                server.stop()
        except SystemExit as e:
            raise RuntimeError(str(e.code)) from None
        finally:
            lock.close()

    if output is not None:
        image.ensure_qt()
        try:
            res = translate(data)
        except (OSError, RuntimeError) as e:
            raise SystemExit(f"image translation failed: {e}")
        _write(output, res.png)
        return

    from . import gui
    qapp = gui.app()
    windows = gui.Windows()
    windows.translate(data, title, translate)
    signal.signal(signal.SIGINT, lambda *a: qapp.quit())
    signal.signal(signal.SIGTERM, lambda *a: qapp.quit())
    # Let the Python interpreter run so signal handlers fire while Qt's loop is idle.
    tick = gui.QtCore.QTimer(interval=200, timeout=lambda: None)
    tick.start()
    qapp.exec()
