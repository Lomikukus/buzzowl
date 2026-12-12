"""netguard — server-side fetches must only reach public addresses (SSRF guard)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import netguard

pytestmark = pytest.mark.netguard          # use the real check; DNS is stubbed below

PUBLIC = ["93.184.216.34"]


@pytest.fixture(autouse=True)
def _dns(monkeypatch):
    table = {
        "example.com": PUBLIC,
        "news.example.com": PUBLIC,
        "dual.example.com": ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"],
        "rebind.example.com": ["93.184.216.34", "10.0.0.5"],      # one private answer is enough
        "intranet.example.com": ["192.168.1.10"],
        "meta.example.com": ["169.254.169.254"],
        "v6local.example.com": ["fe80::1%eth0"],
    }

    def resolve(host):
        if host not in table:
            raise OSError("NXDOMAIN")
        return table[host]

    monkeypatch.setattr(netguard, "_resolve_host", resolve)


@pytest.mark.parametrize("url", [
    "https://example.com/",
    "http://news.example.com:8443/a?b=1",
    "https://dual.example.com/",
    "https://93.184.216.34/",
    "https://[2606:2800:220:1:248:1893:25c8:1946]/",
    "HTTPS://EXAMPLE.COM./path",
])
def test_public_urls_pass(url):
    netguard.check_public_url(url)
    assert netguard.is_public_url(url)


@pytest.mark.parametrize("url", [
    # loopback / this machine
    "http://localhost:8000/api/internal/clients",
    "http://127.0.0.1:8001/runs",
    "http://127.1/",
    "http://[::1]:5432/",
    "http://0.0.0.0/",
    "http://app.localhost/",
    "http://host.docker.internal:8000/",
    # the compose network: bare service names
    "http://db:5432/",
    "http://agent-pi:8001/runs",
    "http://camofox:9377/tabs",
    "http://searxng:8080/",
    # private ranges, link-local, metadata, CGNAT
    "http://10.0.0.5/",
    "http://172.16.4.4/",
    "http://192.168.1.1/admin",
    "http://169.254.169.254/latest/meta-data/",
    "http://100.64.0.1/",
    "http://metadata.google.internal/computeMetadata/v1/",
    "http://printer.local/",
    "http://nas.lan/",
    # IPv6 forms of the same
    "http://[fe80::1]/",
    "http://[fd00::1]/",
    "http://[::ffff:10.0.0.1]/",
    "http://[::ffff:127.0.0.1]/",
    "http://[64:ff9b::a00:1]/",
    # integer / hex spellings of 127.0.0.1 never reach a public host
    "http://2130706433/",
    "http://0x7f000001/",
    # names that resolve inward
    "https://intranet.example.com/",
    "https://meta.example.com/",
    "https://rebind.example.com/",
    "https://v6local.example.com/",
    "https://does-not-exist.example.com/",
    # not http(s) at all
    "file:///etc/passwd",
    "ftp://example.com/",
    "gopher://example.com/",
    "javascript:alert(1)",
    "//example.com/",
    "example.com",
    "",
    "http://",
])
def test_non_public_urls_are_blocked(url):
    assert not netguard.is_public_url(url)
    with pytest.raises(netguard.BlockedURLError):
        netguard.check_public_url(url)


def _resp(status=200, location=None, text="ok"):
    r = MagicMock(status_code=status, text=text)
    r.headers = {"location": location} if location else {}
    return r


def test_requests_get_follows_public_redirects():
    with patch("requests.get", side_effect=[_resp(302, "/next"), _resp(301, "https://news.example.com/x"), _resp(200)]) as get:
        resp = netguard.safe_requests_get("https://example.com/start", timeout=5, allow_redirects=True)
    assert resp.status_code == 200
    assert [c.args[0] for c in get.call_args_list] == [
        "https://example.com/start", "https://example.com/next", "https://news.example.com/x"]
    assert all(c.kwargs["allow_redirects"] is False for c in get.call_args_list)


@pytest.mark.parametrize("target", [
    "http://169.254.169.254/latest/meta-data/",
    "http://localhost:8000/api/internal/clients",
    "http://db:5432/",
    "https://intranet.example.com/",
    "file:///etc/passwd",
])
def test_requests_get_refuses_redirect_to_internal(target):
    with patch("requests.get", side_effect=[_resp(302, target), _resp(200, text="secret")]) as get:
        with pytest.raises(netguard.BlockedURLError):
            netguard.safe_requests_get("https://example.com/start")
    assert get.call_count == 1                      # the internal target was never requested


def test_requests_get_never_requests_a_blocked_url():
    with patch("requests.get") as get:
        with pytest.raises(netguard.BlockedURLError):
            netguard.safe_requests_get("http://127.0.0.1:8001/runs")
    get.assert_not_called()


def test_requests_get_stops_redirect_loops():
    with patch("requests.get", return_value=_resp(302, "https://example.com/again")) as get:
        with pytest.raises(netguard.BlockedURLError):
            netguard.safe_requests_get("https://example.com/again")
    assert get.call_count == netguard.MAX_REDIRECTS + 1


async def test_httpx_get_refuses_redirect_to_internal():
    http = MagicMock()
    http.get = AsyncMock(side_effect=[_resp(307, "http://agent-pi:8001/runs"), _resp(200, text="secret")])
    with pytest.raises(netguard.BlockedURLError):
        await netguard.safe_httpx_get(http, "https://example.com/start")
    assert http.get.await_count == 1


async def test_httpx_get_follows_public_redirects():
    http = MagicMock()
    http.get = AsyncMock(side_effect=[_resp(302, "https://news.example.com/x"), _resp(200)])
    resp = await netguard.safe_httpx_get(http, "https://example.com/start", follow_redirects=True)
    assert resp.status_code == 200
    assert http.get.await_args_list[1].args[0] == "https://news.example.com/x"
    assert all(c.kwargs["follow_redirects"] is False for c in http.get.await_args_list)


# -- the call sites ---------------------------------------------------------

def test_agent_http_fetch_is_guarded():
    from agents import tools
    with patch("requests.get") as get:
        with pytest.raises(netguard.BlockedURLError):
            tools._http_fetch("http://169.254.169.254/latest/meta-data/")
    get.assert_not_called()


async def test_pipeline_fetchers_refuse_internal_urls():
    from routers import pipeline
    client = MagicMock()
    client.get = AsyncMock(return_value=_resp(200, text="x" * 2000))
    client.post = AsyncMock(return_value=_resp(200))
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=client)
    ctx.__aexit__ = AsyncMock(return_value=False)
    with patch.object(pipeline.httpx, "AsyncClient", return_value=ctx):
        assert await pipeline._fetch_page_text("http://db:5432/") == ""
        assert await pipeline._fetch_source_fp("http://localhost:8000/api/status") is None
        assert await pipeline._fetch_page_raw("http://10.0.0.5/") == ("", "")
    client.get.assert_not_awaited()
    client.post.assert_not_awaited()            # the browser-service fallback is not a way round it


# -- parser differentials ---------------------------------------------------
# urllib.parse and urllib3 (what requests uses) disagree on where the host of
# some URLs ends. The guard must judge the host the HTTP client will connect to.

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8001\\@example.com/runs",            # requests → 127.0.0.1:8001
    "http://169.254.169.254\\@example.com/latest/meta-data/",
    "http://db:5432\\\\@example.com/",
    "http://example.com\\@127.0.0.1/",
    "http://exa mple.com@127.0.0.1/",
    "http://127.0.0.1\x00@example.com/",
])
def test_urls_parsed_differently_by_the_http_client_are_blocked(url):
    assert not netguard.is_public_url(url)
    with pytest.raises(netguard.BlockedURLError):
        netguard.check_public_url(url)


def test_requests_get_never_connects_past_a_backslash_host():
    with patch("requests.get") as get:
        with pytest.raises(netguard.BlockedURLError):
            netguard.safe_requests_get("http://127.0.0.1:8001\\@example.com/runs")
    get.assert_not_called()


def test_requests_get_refuses_redirect_to_a_backslash_host():
    with patch("requests.get", side_effect=[_resp(302, "http://169.254.169.254\\@example.com/"), _resp(200)]) as get:
        with pytest.raises(netguard.BlockedURLError):
            netguard.safe_requests_get("https://example.com/start")
    assert get.call_count == 1
