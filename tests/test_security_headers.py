"""
tests/test_security_headers.py — the Content-Security-Policy the app sends.

The pages keep inline scripts and handlers, so script-src needs 'unsafe-inline';
everything else is locked to what the pages use: same-origin fetches and the
page's own WebSocket, https images, no plugins, no <base> rewriting, no framing.
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

import server


def _client():
    app = FastAPI()
    app.add_middleware(server.SecurityHeadersMiddleware)

    @app.get("/x")
    async def x():
        return {"ok": True}

    return TestClient(app)


def _csp(resp) -> dict[str, list[str]]:
    out = {}
    for part in resp.headers["content-security-policy"].split(";"):
        bits = part.split()
        if bits:
            out[bits[0]] = bits[1:]
    return out


def test_connect_src_is_same_origin_only():
    csp = _csp(_client().get("/x", headers={"host": "buzzowl.example:8000"}))
    assert csp["connect-src"] == ["'self'", "ws://buzzowl.example:8000", "wss://buzzowl.example:8000"]


def test_lockdown_directives_present():
    csp = _csp(_client().get("/x"))
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert csp["form-action"] == ["'self'"]
    assert "http:" not in csp["img-src"]
    assert "*" not in csp["connect-src"]


def test_host_header_cannot_inject_directives():
    resp = _client().get("/x", headers={"host": "evil.example; script-src *"})
    csp = _csp(resp)
    assert csp["script-src"] == ["'self'", "'unsafe-inline'"]
    assert not any("evil" in v for v in csp["connect-src"])
