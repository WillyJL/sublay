"""The live instance's local HTTP server, and --image and --video, which use it when a live
instance is running and work on their own otherwise.

GET  /status            what's loaded and running (Service.status()), JSON
POST /image/translate   image bytes -> {png, w, h, blocks}; ?inpaint= auto|fill|lama;
                        ?progress=1 streams JSON lines: {progress}..., then {result} or {error}
POST /image/show        image bytes -> opens a result window, over ?x=&y=&w=&h= if given;
                        ?title=, ?inpaint=
POST /video/run         a --video job as JSON -> JSON lines: {log} and {progress: [fraction or
                        null when a step ends, text, time left or null]}..., then {done, error}

Errors are JSON {error} with a 4xx/5xx status. Only the CLI (no Origin) and the browser extensions
(moz-extension:// or chrome-extension:// Origin, /status and /image/* only) are let in."""

import base64
import http.client
import json
import os
import queue
import select
import signal
import socket
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import core, image
from .core import dlog, log

MAX_BODY = 64 << 20
INPAINT = ("auto", "fill", "lama")
# What the browser extensions' Origin starts with, in Firefox and Chrome.
EXTENSIONS = ("moz-extension://", "chrome-extension://")


class Unavailable(Exception):
    """Translation can't be done right now (nothing loaded, or translation off): a 503."""


class _Server(ThreadingHTTPServer):
    """Holds serve()'s callbacks for the handlers."""

    daemon_threads = True

    def __init__(self, address, cfg, translate, show, status, submit, drop):
        super().__init__(address, _Handler)
        self.translate, self.show, self.status, self.submit, self.drop = translate, show, status, submit, drop
        self.progress_secs = cfg["image"]["progress_secs"]


class _Handler(BaseHTTPRequestHandler):
    server_version = "sublay"
    protocol_version = "HTTP/1.1"
    server: _Server  # ty: ignore[incompatible-mutable-override]

    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if code >= 400:
            # The request body may be unread; it mustn't be taken for the next request.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        """Only local callers that aren't web pages: the CLI (no Origin) and the browser extensions.
        Any site could otherwise post here from the user's browser, and a Host check stops DNS
        rebinding."""
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._reply(403, {"error": "bad host"})
            return False
        origin = self.headers.get("Origin")
        if origin and not origin.startswith(EXTENSIONS):
            self._reply(403, {"error": "origin not allowed"})
            return False
        return True

    def do_GET(self):
        if not self._allowed():
            return
        if urllib.parse.urlsplit(self.path).path == "/status":
            self._reply(200, {"ok": True, **self.server.status()})
        else:
            self._reply(404, {"error": "not found"})

    def do_POST(self):
        if not self._allowed():
            return
        url = urllib.parse.urlsplit(self.path)
        if url.path not in ("/image/translate", "/image/show", "/video/run"):
            self._reply(404, {"error": "not found"})
            return
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._reply(411, {"error": "Content-Length required"})
            return
        if n > MAX_BODY:
            self._reply(413, {"error": "request too large"})
            return
        data = self.rfile.read(n)
        if url.path == "/video/run":
            self._video(data)
            return
        try:
            image.check(data)
        except image.Image.UnidentifiedImageError:
            self._reply(415, {"error": "not an image format sublay can read"})
            return
        query = urllib.parse.parse_qs(url.query)
        inpaint = query.get("inpaint", [None])[0]
        if inpaint not in (None, *INPAINT):
            self._reply(400, {"error": f"inpaint must be one of {', '.join(INPAINT)}"})
            return
        if url.path == "/image/show":
            try:
                region = [int(query[k][0]) for k in "xywh"] if "x" in query else None
            except (KeyError, ValueError):
                self._reply(400, {"error": "x, y, w and h must all be integers"})
                return
            if error := self.server.status().get("unavailable"):
                self._reply(503, {"error": error})
                return
            self.server.show(data, query.get("title", ["image"])[0], region, inpaint)
            self._reply(202, {"ok": True})
            return
        if query.get("progress") == ["1"]:
            if error := self.server.status().get("unavailable"):
                self._reply(503, {"error": error})
                return
            self._translate_streamed(data, inpaint)
            return
        try:
            res = self.server.translate(data, inpaint)
        except BaseException as e:
            self._reply(*_failure(e))
            return
        self._reply(200, _result(res))

    def _translate_streamed(self, data, inpaint):
        """/image/translate?progress=1: JSON lines of {"progress": text} every [image] progress_secs
        while it changes, then {"result": ...} or {"error": ...}. A client that goes away doesn't
        stop the translation."""
        progress, out = image.Progress(), {}

        def work():
            try:
                out["result"] = _result(self.server.translate(data, inpaint, progress))
            except BaseException as e:
                out["error"] = _failure(e)[1]["error"]

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        every = self.server.progress_secs
        last = None
        try:
            while worker.is_alive():
                worker.join(every if every > 0 else None)
                text = progress.text()
                if worker.is_alive() and text and text != last:
                    self.wfile.write(json.dumps({"progress": text}).encode() + b"\n")
                    self.wfile.flush()
                    last = text
            self.wfile.write(json.dumps(out).encode() + b"\n")
            self.wfile.flush()
        except OSError:
            pass

    def _video(self, data):
        """Queues a --video job and streams what it logs as JSON lines, then {"done", "error"}.
        The job is dropped if the client goes away. Not for the extension: only the CLI."""
        if self.headers.get("Origin"):
            self._reply(403, {"error": "origin not allowed"})
            return
        try:
            req = json.loads(data)
            if not isinstance(req, dict) or not isinstance(req.get("media"), str):
                raise ValueError("media missing")
            job = self.server.submit(req)
        except ValueError as e:
            self._reply(400, {"error": str(e)})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                try:
                    msg = job.out.get(timeout=0.5)
                except queue.Empty:
                    if self._gone():
                        raise ConnectionResetError from None
                    continue
                self.wfile.write(json.dumps(msg).encode() + b"\n")
                self.wfile.flush()
                if msg.get("done"):
                    return
        except OSError:
            self.server.drop(job)

    def _gone(self):
        """Whether the client closed its end (only EOF is ever readable: it sends nothing more)."""
        r, _, _ = select.select([self.connection], [], [], 0)
        try:
            return bool(r) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def do_OPTIONS(self):
        # No CORS: the extension's host permission makes it unnecessary, and web pages get nothing.
        self._reply(405, {"error": "method not allowed"})

    def log_message(self, format, *args):
        dlog("http:", format % args)


def _result(res):
    return {"png": base64.b64encode(res.png).decode(), "w": res.w, "h": res.h, "blocks": res.blocks, "font": res.font}


def _failure(e):
    """(HTTP status, body) for an exception from translating an image."""
    if isinstance(e, Unavailable):
        return 503, {"error": str(e)}
    if isinstance(e, OSError):
        log(f"image translation failed: {e}")
        return 502, {"error": f"translation failed: {e}"}
    if isinstance(e, SystemExit):
        # A setup problem, like inpaint = "lama" without the model.
        return 500, {"error": str(e.code)}
    log(f"image translation failed: {e!r}")
    return 500, {"error": str(e) or type(e).__name__}


def serve(cfg, translate, show, status, submit=None, drop=None):
    """Starts the server on [live] port in a daemon thread. translate(data, inpaint, progress=None)
    -> image.Result, raising Unavailable when it can't right now (inpaint: an [image] inpaint value
    for this image, or None; progress: an image.Progress to keep up to date); show(data, title, region, inpaint) opens a result window, over
    region ([x, y, w, h] in screen coordinates) if given; status() -> a dict for /status,
    whose "unavailable" (why images can't be translated now, if they can't) /image/show checks first;
    submit(req) queues a --video job (see service.Job), drop(job) unqueues or stops it. Returns the
    server, or None if the port is taken."""
    port = cfg["live"]["port"]
    try:
        srv = _Server(("127.0.0.1", port), cfg, translate, show, status, submit, drop)
    except OSError as e:
        log(f"can't serve on 127.0.0.1:{port}: {e.strerror}")
        return None
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f"serving on http://127.0.0.1:{port}")
    return srv


def _request(port, method, path, body=None, timeout=5):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body, {"Content-Type": "application/octet-stream"} if body else {})
        r = conn.getresponse()
        data = r.read()
        try:
            return r.status, json.loads(data)
        except ValueError:
            return r.status, {"error": data[:200].decode(errors="replace")}
    finally:
        conn.close()


def live(port):
    """Whether a live instance's server answers on port."""
    try:
        status, body = _request(port, "GET", "/status", timeout=0.5)
        return status == 200 and body.get("ok") is True
    except OSError:
        return False


def _source(cfg, src):
    """(bytes, title, region) for an --image source; region (a QRect on screen) only for region."""
    if src == "-":
        return sys.stdin.buffer.read(), "stdin", None
    if src == "clip":
        from . import gui

        data = gui.read_clipboard()
        if data is None:
            raise SystemExit("no image on the clipboard")
        return data, "clipboard", None
    if src == "region":
        from . import gui

        app = gui.app()
        got = []
        gui.pick_region(cfg, lambda data, rect: (got.append((data, rect)), app.quit()))
        if not got:
            app.exec()
        if not got or got[0][0] is None:
            raise SystemExit("no region selected")
        return got[0][0], "region", got[0][1]
    try:
        with open(src, "rb") as f:
            return f.read(), os.path.basename(src), None
    except OSError as e:
        raise SystemExit(f"can't read {src}: {e.strerror}") from None


def run_image(cfg, src, output, inpaint=None):
    data, title, region = _source(cfg, src)
    try:
        image.check(data)
    except image.Image.UnidentifiedImageError:
        raise SystemExit(f"{src}: not an image format sublay can read") from None
    port = cfg["live"]["port"]
    if not live(port):
        lock = core.single_instance(give_up=lambda: live(port), image=True)
        if lock is not None:
            if inpaint:
                cfg["image"]["inpaint"] = inpaint
            return _standalone(cfg, data, title, region, output, lock)
    _client(port, data, title, region, output, inpaint)


def _client(port, data, title, region, output, inpaint):
    extra = {"inpaint": inpaint} if inpaint else {}
    if output is None:
        query = {"title": title, **extra}
        if region is not None:
            query.update(x=region.x(), y=region.y(), w=region.width(), h=region.height())
        status, body = _request(port, "POST", "/image/show?" + urllib.parse.urlencode(query), data)
        if status != 202:
            raise SystemExit(f"the live instance refused the image: {body.get('error', status)}")
        log("sent to the running sublay")
        return
    status, body = _request(port, "POST", "/image/translate?" + urllib.parse.urlencode(extra), data, timeout=600)
    if status != 200:
        raise SystemExit(f"translation failed: {body.get('error', status)}")
    _write(output, base64.b64decode(body["png"]))


def _write(path, png):
    with open(path, "wb") as f:
        f.write(png)
    log(f"wrote {path}")


def _standalone(cfg, data, title, region, output, lock):
    """Translates with a llama-server of its own (or one already on the port, or the one at
    [translate.server] url), which is stopped if it's its own, and the lock released, as soon as
    the image is done. Without output, the result window stays up until closed."""
    if not cfg["translate"]["enabled"]:
        raise SystemExit("translation is disabled")

    def translate(data, progress=None):
        try:
            log(f"translator {cfg['translate']['model']}")
            server = core.LlamaServer(cfg, cfg["translate"]["model"])
            try:
                return image.translate_image(data, cfg, server.endpoint, progress)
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
            raise SystemExit(f"image translation failed: {e}") from None
        _write(output, res.png)
        return

    from . import gui

    qapp = gui.app()
    windows = gui.Windows(cfg["image"]["progress_secs"])
    windows.translate(data, title, translate, region)
    signal.signal(signal.SIGINT, lambda *a: qapp.quit())
    signal.signal(signal.SIGTERM, lambda *a: qapp.quit())
    # Let the Python interpreter run so signal handlers fire while Qt's loop is idle.
    tick = gui.QtCore.QTimer()
    tick.timeout.connect(lambda: None)
    tick.start(200)
    qapp.exec()


def run_video(port, req):
    """Has the live instance on port run a --video job and relays its log; exits with its error."""
    req = {**req, "media": os.path.abspath(req["media"]), "output": req["output"] and os.path.abspath(req["output"])}
    if not os.path.isfile(req["media"]):
        raise SystemExit(f"no such file: {req['media']}")
    conn = http.client.HTTPConnection("127.0.0.1", port)
    try:
        conn.request("POST", "/video/run", json.dumps(req).encode(), {"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status != 200:
            try:
                error = json.loads(r.read()).get("error")
            except ValueError:
                error = r.status
            raise SystemExit(f"the live instance refused the job: {error}")
        log("sent to the running sublay")
        for line in r:
            msg = json.loads(line)
            if "log" in msg:
                log(msg["log"])
            if "progress" in msg:
                core.draw_bar(*msg["progress"])
            if msg.get("done"):
                if msg["error"]:
                    raise SystemExit(msg["error"])
                return
        raise SystemExit("the live instance stopped before the job was done")
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    finally:
        core.draw_bar(None)
        conn.close()
