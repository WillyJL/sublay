"""Talking to a llama-server elsewhere, here a stand-in on localhost."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from sublay import config, core, image


@pytest.fixture
def server():
    state: dict[str, Any] = {"ready_at": time.monotonic() + 0.6, "seen": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            state["seen"].append((self.path, self.headers.get("Authorization")))
            if self.path == "/llama/health":
                self.send_response(503 if time.monotonic() < state["ready_at"] else 200)
                self.end_headers()
            elif self.path == "/llama/props":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"total_slots": 3}')
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["seen"].append((self.path, self.headers.get("Authorization"), body["id_slot"]))
            n = body["messages"][-1]["content"].count("\n") + 1
            text = "\n".join(f"{i}. T{i}" for i in range(1, n + 1))
            self.send_response(200)
            self.end_headers()
            for chunk in (text[:4], text[4:]):
                delta = {"choices": [{"delta": {"content": chunk}}]}
                self.wfile.write(b"data: " + json.dumps(delta).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_port}/llama/"
    yield state
    srv.shutdown()


def test_endpoint():
    e = core.Endpoint("https://gpu.lan:8443/llama", "k")
    assert e.path("/health") == "/llama/health"
    assert e.headers(Accept="x") == {"Authorization": "Bearer k", "Accept": "x"}
    assert core.Endpoint("http://h:1").headers() == {}


def test_remote_server(server):
    cfg = config.load()
    cfg["translate"]["server"].update(url=server["url"], api_key="sekrit")
    s = core.LlamaServer(cfg, cfg["translate"]["model"])
    assert s.proc is None and s.endpoint.url == server["url"].rstrip("/")
    # It waited for the model to load.
    assert time.monotonic() >= server["ready_at"]
    assert image.ImageTranslator(cfg, s.endpoint).translate(["一", "二"]) == ["T1", "T2"]
    assert server["seen"][-1] == ("/llama/v1/chat/completions", "Bearer sekrit", 2)
    s.stop()


def test_remote_server_not_answering():
    cfg = config.load()
    cfg["translate"]["server"]["url"] = "http://127.0.0.1:1"
    with pytest.raises(SystemExit, match="no llama-server answers"):
        core.LlamaServer(cfg, "gemma")
