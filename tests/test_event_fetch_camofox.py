"""_fetch_event_for_mail: Camofox follows redirects inside the browser, so what
it read is used only if the tab landed on a public address (netguard)."""

import httpx
import pytest

from routers import knowledge

SECRET = "SECRET-METADATA " * 30


def _transport(landed_on: str):
    def handler(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "/search" in u:
            return httpx.Response(200, json={"results": []})
        if u.endswith("/fetch"):
            return httpx.Response(503)
        if req.method == "POST" and u.endswith("/tabs"):
            return httpx.Response(200, json={"tabId": "t1"})
        if "/evaluate" in u:
            return httpx.Response(200, json={"result": landed_on})
        if "/snapshot" in u:
            return httpx.Response(200, json={"snapshot": SECRET})
        return httpx.Response(200, json={})
    return httpx.MockTransport(handler)


@pytest.fixture
def fake_net(monkeypatch):
    async def no_sleep(_):
        return None

    async def public(url):
        return url.startswith("https://93.184.216.34")

    monkeypatch.setattr(knowledge.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(knowledge.netguard, "ais_public_url", public)
    real = httpx.AsyncClient

    def use(landed_on):
        monkeypatch.setattr(knowledge.httpx, "AsyncClient",
                            lambda *a, **k: real(transport=_transport(landed_on), timeout=k.get("timeout")))
    return use


async def test_camofox_text_dropped_after_redirect_inward(fake_net):
    fake_net("http://169.254.169.254/latest/meta-data/")
    out = await knowledge._fetch_event_for_mail("https://93.184.216.34/event", "")
    assert "SECRET" not in out


async def test_camofox_text_kept_on_public_landing(fake_net):
    fake_net("https://93.184.216.34/event-page")
    out = await knowledge._fetch_event_for_mail("https://93.184.216.34/event", "")
    assert "SECRET" in out
