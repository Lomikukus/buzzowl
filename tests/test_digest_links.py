"""Rep digests are HTML (mailed, and shown in Insights): a signal's source URL
comes from an agent and must not become a javascript: link there."""

from routers import pipeline


def _sig(url):
    return {"title": "ACME raises prices", "metadata": {"source_url": url, "subject": "ACME"}}


def test_web_source_urls_are_linked():
    html = pipeline._render_digest_html("Ann", ["ACME"], [], [_sig("https://news.example.com/a")])
    assert 'href="https://news.example.com/a"' in html


def test_script_urls_are_not_linked():
    for bad in ("javascript:alert(document.domain)", " JavaScript:alert(1)", "data:text/html,<b>x</b>",
                "vbscript:x"):
        assert pipeline._signal_url(_sig(bad)) is None
        html = pipeline._render_digest_html("Ann", ["ACME"], [], [_sig(bad)])
        assert "javascript" not in html.lower() and "data:" not in html and "vbscript" not in html
        assert "ACME raises prices" in html
