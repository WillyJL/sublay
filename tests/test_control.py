"""Who the local server lets in."""

import http.client

import pytest

from sublay import config, control


@pytest.fixture
def port():
    cfg = config.load()
    cfg["live"]["port"] = 0
    srv = control.serve(cfg, None, None, lambda: {"translate": True})
    assert srv is not None
    yield srv.server_port
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize(
    "origin, code",
    [
        (None, 200),
        ("moz-extension://6c1a1b0e-0000-4000-8000-000000000000", 200),
        ("chrome-extension://abcdefghijklmnopabcdefghijklmnop", 200),
        ("https://example.com", 403),
        ("https://chrome-extension.example.com", 403),
        ("null", 403),
    ],
)
def test_origins(port, origin, code):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/status", headers={"Origin": origin} if origin else {})
    r = conn.getresponse()
    r.read()
    assert r.status == code
    conn.close()
