"""
tests/test_newsfeeds.py — RSS/Atom/RDF news-feed ingestion (newsfeeds.py, routers/news.py).

No network: fixture XML from tests/fixtures/feeds goes through an injected
fetcher into the real parse → dedupe → match → store path. The store is an
in-memory stand-in for the db.py news functions that keeps rows per org, so
tenant isolation is checked on the same code path the server runs.
"""

from __future__ import annotations

import asyncio
import copy
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

import context
import netguard
import newsfeeds as nf

FIX = Path(__file__).parent / "fixtures" / "feeds"
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def fx(name: str) -> bytes:
    return (FIX / name).read_bytes()


# ---------------------------------------------------------------------------
# In-memory store with the db.py news API (org-scoped like the SQL)
# ---------------------------------------------------------------------------

class FakeDB:
    def __init__(self):
        self.settings: dict[int, dict] = {}
        self.clients: dict[int, list[dict]] = {}
        self.docs: dict[int, dict[str, dict]] = {}     # org -> doc_id -> row
        self.links: set[tuple[int, int]] = set()       # (document id, client id)
        self.signals: list[dict] = []
        self._next = 1

    # org settings / clients
    async def get_org_settings(self, org_id):
        return copy.deepcopy(self.settings.get(org_id, {}))

    async def update_org_settings(self, org_id, patch):
        self.settings.setdefault(org_id, {}).update(copy.deepcopy(patch))
        return copy.deepcopy(self.settings[org_id])

    async def list_clients(self, org_id):
        return copy.deepcopy(self.clients.get(org_id, []))

    async def get_client_by_id(self, org_id, cid):
        return next((copy.deepcopy(c) for c in self.clients.get(org_id, []) if c["id"] == cid), None)

    async def update_client_metadata(self, org_id, name, patch):
        for c in self.clients.get(org_id, []):
            if c["name"] == name:
                c["metadata"] = {**(c.get("metadata") or {}), **copy.deepcopy(patch)}
                return copy.deepcopy(c)
        return None

    def _client_ids(self, org_id):
        return {c["id"] for c in self.clients.get(org_id, [])}

    def _linked(self, org_id, row):
        ids = self._client_ids(org_id)
        return [cid for (did, cid) in self.links if did == row["id"] and cid in ids]

    # news functions
    async def news_lookup(self, org_id, doc_ids, title_keys, since):
        out = {"by_doc_id": {}, "by_title_key": {}}
        for row in self.docs.get(org_id, {}).values():
            entry = {"id": row["id"], "doc_id": row["doc_id"], "client_ids": self._linked(org_id, row)}
            tk = row["metadata"].get("title_key")
            if row["doc_id"] in doc_ids:
                out["by_doc_id"][row["doc_id"]] = entry
            if tk and tk in title_keys:
                out["by_title_key"].setdefault(tk, entry)
        return out

    async def news_insert(self, org_id, doc_id, title, content, metadata, client_ids):
        docs = self.docs.setdefault(org_id, {})
        if doc_id in docs:
            return None
        row = {"id": self._next, "doc_id": doc_id, "title": title, "content": content,
               "metadata": copy.deepcopy(metadata), "created_at": NOW}
        self._next += 1
        docs[doc_id] = row
        for cid in client_ids:
            if cid in self._client_ids(org_id):       # same guard as the SQL join on clients.org_id
                self.links.add((row["id"], cid))
        return row["id"]

    async def news_add_clients(self, org_id, document_id, client_ids, matches):
        row = next((r for r in self.docs.get(org_id, {}).values() if r["id"] == document_id), None)
        if not row:
            return 0
        n = 0
        for cid in client_ids:
            if cid in self._client_ids(org_id) and (row["id"], cid) not in self.links:
                self.links.add((row["id"], cid))
                n += 1
        if n:
            row["metadata"]["client_ids"] = sorted(self._linked(org_id, row))
            row["metadata"]["matches"] = row["metadata"].get("matches", []) + matches
            row["metadata"]["scope"] = "client"
        return n

    async def news_mark_escalated(self, org_id, doc_id, relevance, signal_type):
        row = self.docs.get(org_id, {}).get(doc_id)
        if row:
            row["metadata"]["escalated"] = {"relevance": relevance, "signal_type": signal_type}
            row["metadata"]["keep"] = True

    async def index_document(self, **kw):
        self.signals.append(kw)
        return 1000 + len(self.signals)

    async def link_document(self, document_id, entity_type, entity_id):
        self.signals[-1].setdefault("_links", []).append((entity_type, entity_id))

    async def list_news_items(self, org_id, *, user_id=None, client_id=None, since=None, before=None,
                              source=None, scope=None, unread_only=False, limit=50):
        rows = []
        names = {c["id"]: c["name"] for c in self.clients.get(org_id, [])}
        for r in self.docs.get(org_id, {}).values():
            m = r["metadata"]
            linked = self._linked(org_id, r)
            if client_id is not None and client_id not in linked:
                continue
            if since and m["published_at"] < since:
                continue
            if before and m["published_at"] >= before:
                continue
            if source and source not in (m.get("source"), m.get("feed_label")):
                continue
            if scope and m.get("scope") != scope:
                continue
            is_read = user_id in (m.get("read_by") or [])
            if unread_only and is_read:
                continue
            rows.append({**copy.deepcopy(r), "is_read": is_read,
                         "clients": [{"id": cid, "name": names[cid]} for cid in sorted(linked)]})
        rows.sort(key=lambda r: (r["metadata"]["published_at"], r["id"]), reverse=True)
        return rows[:limit]

    async def news_sources(self, org_id, days=30):
        return []

    async def mark_news_read(self, org_id, user_id, doc_ids=None):
        n = 0
        for r in self.docs.get(org_id, {}).values():
            if doc_ids is not None and r["doc_id"] not in doc_ids:
                continue
            rb = r["metadata"].setdefault("read_by", [])
            if user_id not in rb:
                rb.append(user_id)
                n += 1
        return n

    # helpers for assertions
    def items(self, org_id):
        return list(self.docs.get(org_id, {}).values())

    def by_title(self, org_id, needle):
        return [r for r in self.items(org_id) if needle.lower() in r["title"].lower()]


ORG1_CLIENTS = [
    {"id": 11, "name": "Northwind Logistics", "metadata": {"website": "https://northwind-logistics.example"}},
    {"id": 12, "name": "Solaris Energy", "metadata": {}},
    {"id": 13, "name": "Meridian Health", "metadata": {}},
    {"id": 14, "name": "Volt & Kettle", "metadata": {"news_feeds": {"search": False}}},
]
# a second tenant with a same-named client: it must never receive org 1's items
ORG2_CLIENTS = [
    {"id": 21, "name": "Northwind Logistics", "metadata": {"news_feeds": {"search": False}}},
]

GENERIC = [
    {"url": "https://news.example.com/wirtschaft.rss", "label": "Wirtschaft Kompakt", "enabled": True},
    {"url": "https://tech.example.org/atom.xml", "label": "Tech Ticker", "enabled": True},
    {"url": "https://rdf.example.net/index.rdf", "label": "RDF Ticker", "enabled": True},
]

FEED_FILES = {
    "https://news.example.com/wirtschaft.rss": "rss2.xml",
    "https://tech.example.org/atom.xml": "atom.xml",
    "https://rdf.example.net/index.rdf": "rdf.xml",
}


EMPTY_RSS = b'<rss version="2.0"><channel><title>Nothing</title><link>https://news.google.com/</link></channel></rss>'


def fixture_fetcher(calls=None, overrides=None):
    async def fetch(url, etag="", last_modified=""):
        if calls is not None:
            calls.append((url, etag, last_modified))
        if overrides and url in overrides:
            val = overrides[url]
            if isinstance(val, Exception):
                raise val
            return val
        if url.startswith("https://news.google.com/rss/search"):
            body = fx("google_news.xml") if "Northwind" in url else EMPTY_RSS
            return nf.FetchResult(200, body, '"g1"', "", url)
        name = FEED_FILES.get(url)
        if not name:
            raise nf.FeedError("HTTP 404")
        return nf.FetchResult(200, fx(name), f'"{name}"', "Fri, 11 Dec 2026 10:00:00 GMT", url)
    return fetch


@pytest.fixture()
def fake_db(monkeypatch):
    db = FakeDB()
    db.clients = {1: copy.deepcopy(ORG1_CLIENTS), 2: copy.deepcopy(ORG2_CLIENTS)}
    db.settings = {1: {"news_feeds": {"generic": copy.deepcopy(GENERIC), "seeded": True,
                                      "options": {"escalate": False}}},
                   2: {"news_feeds": {"generic": [], "seeded": True}}}
    monkeypatch.setattr(context, "db_module", db)
    monkeypatch.setattr(context, "DB_AVAILABLE", True)
    nf._org_locks.clear()
    nf._last_manual.clear()
    nf.last_summary.clear()
    return db


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

class TestParse:
    def test_rss2_items_are_normalised(self):
        feed = nf.parse_feed(fx("rss2.xml"))
        assert feed.kind == "rss" and feed.title == "Wirtschaft Kompakt (Test)"
        titles = [i.title for i in feed.items]
        assert "Dangerous link is dropped" not in titles          # javascript: link
        first = feed.items[0]
        assert first.summary == "The freight forwarder consolidates dispatch for three regions."
        assert "alert" not in first.summary                        # <script> body dropped
        assert first.published == datetime(2026, 12, 11, 6, 30, tzinfo=timezone.utc)
        assert first.author == "Jana Beispiel" and first.categories == ["Logistik"]
        solar = feed.items[1]
        assert solar.summary.startswith("Analysts expect fewer residential")   # escaped HTML stripped
        repair = feed.items[2]
        assert repair.summary == "Brussels wants spare parts for ten years."   # content:encoded

    def test_atom_relative_links_html_titles_and_xhtml_content(self):
        feed = nf.parse_feed(fx("atom.xml"), base_url="https://tech.example.org/atom.xml")
        assert feed.kind == "atom" and feed.link == "https://tech.example.org/"
        assert len(feed.items) == 2                                # the entry without a link is skipped
        a, b = feed.items
        assert a.title == "Meridian Health picks a new patient portal vendor"
        assert a.link == "https://tech.example.org/news/meridian-portal-123.html"
        assert a.published == datetime(2026, 12, 11, 7, 15, tzinfo=timezone.utc)
        assert a.summary == "Eleven clinics move to one portal."
        assert b.summary == "Providers pass on energy costs."

    def test_atom_relative_links_without_a_fetch_url_use_the_feeds_own_link(self):
        feed = nf.parse_feed(fx("atom.xml"), base_url="file:atom.xml")
        assert feed.items[0].link == "https://tech.example.org/news/meridian-portal-123.html"

    def test_rdf_rss1(self):
        feed = nf.parse_feed(fx("rdf.xml"))
        assert feed.kind == "rdf" and len(feed.items) == 2
        assert feed.items[0].title == "Volt & Kettle recalls a kettle series"
        assert feed.items[0].published == datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc)

    def test_google_news_source_and_echoed_description(self):
        feed = nf.parse_feed(fx("google_news.xml"))
        it = feed.items[0]
        assert it.source == "Hafen Kurier"
        assert it.summary == ""                                    # description only repeated the headline
        assert nf.title_key(it.title, it.source) == nf.title_key(
            "Northwind Logistics opens a planning hub in Hamburg")

    def test_html_named_entities_are_recovered(self):
        feed = nf.parse_feed(fx("html_entities.xml"))
        assert feed.items[0].title == "Café chain – results up"
        assert feed.items[0].summary == "München & Hamburg done"

    def test_plain_doctype_without_entities_is_tolerated(self):
        feed = nf.parse_feed(fx("netscape_doctype.xml"))
        assert feed.items[0].title == "München bleibt Standort"

    @pytest.mark.parametrize("name", ["malformed.xml", "not_a_feed.html"])
    def test_broken_or_foreign_documents_raise(self, name):
        with pytest.raises(nf.FeedError):
            nf.parse_feed(fx(name))

    def test_empty_body_raises(self):
        with pytest.raises(nf.FeedError):
            nf.parse_feed(b"   ")

    def test_xxe_is_refused_and_no_file_is_read(self):
        with pytest.raises(nf.FeedError) as exc:
            nf.parse_feed(fx("xxe.xml"))
        assert "root:" not in str(exc.value)
        assert "refused" in str(exc.value)

    def test_billion_laughs_is_refused_without_expansion(self):
        t0 = time.monotonic()
        with pytest.raises(nf.FeedError) as exc:
            nf.parse_feed(fx("billion_laughs.xml"))
        assert time.monotonic() - t0 < 1.0
        assert "refused" in str(exc.value)

    def test_entity_recovery_never_runs_on_documents_with_a_dtd(self):
        # an undefined entity next to an internal subset must not be "repaired"
        doc = (b'<?xml version="1.0"?><!DOCTYPE rss [<!ELEMENT rss ANY>]>'
               b'<rss><channel><item><title>&nbsp;x</title><link>https://a.example.com/</link>'
               b'</item></channel></rss>')
        with pytest.raises(nf.FeedError):
            nf.parse_feed(doc)

    def test_huge_feed_is_refused_by_size(self):
        item = b"<item><title>Filler headline number %d</title><link>https://h.example.com/%d</link></item>"
        body = b'<rss version="2.0"><channel><title>Huge</title>' + b"".join(
            item % (i, i) for i in range(60000)) + b"</channel></rss>"
        assert len(body) > nf.MAX_FEED_BYTES
        with pytest.raises(nf.FeedError) as exc:
            nf.parse_feed(body)
        assert "larger than" in str(exc.value)

    def test_item_count_is_capped(self):
        item = b"<item><title>Filler headline number %d</title><link>https://h.example.com/%d</link></item>"
        body = b'<rss version="2.0"><channel><title>Many</title>' + b"".join(
            item % (i, i) for i in range(500)) + b"</channel></rss>"
        assert len(nf.parse_feed(body).items) == nf.MAX_ITEMS_PER_FEED

    def test_dates(self):
        assert nf.parse_date("Fri, 11 Dec 2026 07:30:00 +0100") == datetime(2026, 12, 11, 6, 30, tzinfo=timezone.utc)
        assert nf.parse_date("2026-12-11T08:15:00Z") == datetime(2026, 12, 11, 8, 15, tzinfo=timezone.utc)
        assert nf.parse_date("2026-12-11") == datetime(2026, 12, 11, tzinfo=timezone.utc)
        assert nf.parse_date("yesterday-ish") is None
        assert nf.iso_utc(datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)) == "2026-01-02T03:04:05Z"

    def test_strip_html_caps_length(self):
        text = nf.strip_html("<p>" + "word " * 500 + "</p>")
        assert len(text) <= nf.MAX_SUMMARY_CHARS + 1 and text.endswith("…")


class TestUrls:
    def test_canonical_url_drops_tracking_and_noise(self):
        a = nf.canonical_url("https://news.example.com/2026/12/northwind-hub?utm_source=rss&utm_medium=feed&id=42")
        b = nf.canonical_url("http://WWW.News.Example.com/2026/12/northwind-hub/?id=42&fbclid=abc#comments")
        assert a == b == "https://news.example.com/2026/12/northwind-hub?id=42"

    def test_title_key_ignores_short_titles(self):
        assert nf.title_key("Update") == ""
        assert nf.title_key("Cloud prices rise again – for the third time") != ""

    def test_search_feed_urls(self):
        g = nf.search_feed_url({"name": "Meridian Health GmbH"})
        assert g == "https://news.google.com/rss/search?q=%22Meridian+Health%22&hl=de&gl=DE&ceid=DE:de"
        b = nf.search_feed_url({"name": "Volt & Kettle"}, "bing", "en-US")
        assert b.startswith("https://www.bing.com/news/search?q=%22Volt+%26+Kettle%22&format=rss")
        alias = nf.search_feed_url({"name": "Meridian Health",
                                    "metadata": {"news_feeds": {"aliases": ["Meridian Kliniken"]}}})
        assert "%22Meridian+Kliniken%22" in alias and "+OR+" in alias


# ---------------------------------------------------------------------------
# Client matching
# ---------------------------------------------------------------------------

MATCH_CLIENTS = [
    {"id": 1, "name": "Northwind Logistics", "metadata": {"website": "https://northwind-logistics.example"}},
    {"id": 2, "name": "Solaris Energy"},
    {"id": 3, "name": "Meridian Health GmbH"},
    {"id": 4, "name": "Volt & Kettle"},
    {"id": 5, "name": "SAP SE"},
    {"id": 6, "name": "Energy GmbH"},
    {"id": 7, "name": "Apple"},
    {"id": 8, "name": "Bosch GmbH", "metadata": {"news_feeds": {"aliases": ["Robert Bosch"]}}},
]


class TestMatcher:
    @pytest.mark.parametrize("title,expected", [
        ("Northwind Logistics opens hub", {"Northwind Logistics"}),
        ("northwind logistics's results beat forecasts", {"Northwind Logistics"}),
        ("Meridian Health picks a portal", {"Meridian Health GmbH"}),        # legal form stripped
        ("Meridian Healthcare Inc reports", set()),                          # word boundary
        ("Volt and Kettle expands", {"Volt & Kettle"}),
        ("Volt & Kettle-Chef tritt ab", {"Volt & Kettle"}),                  # German compound
        ("SAP raises guidance", {"SAP SE"}),
        ("the sap rises in the trees", set()),                               # short names: exact case
        ("Energy prices climb again", set()),                                # generic core never matches
        ("Apple unveils a phone", {"Apple"}),
        ("an apple a day", set()),
        ("Robert Bosch Stiftung", {"Bosch GmbH"}),
        ("Boschs Werk in Reutlingen", {"Bosch GmbH"}),
        ("Solarisation of rooftops", set()),
    ])
    def test_headline_matches(self, title, expected):
        m = nf.ClientMatcher(MATCH_CLIENTS)
        assert {x.name for x in m.match(title)} == expected

    def test_summary_match_is_weak_and_domain_match_strong(self):
        m = nf.ClientMatcher(MATCH_CLIENTS)
        weak = m.match("Solar market cools", "Solaris Energy declined to comment.")
        assert [(x.name, x.strong) for x in weak] == [("Solaris Energy", False)]
        own = m.match("Press release", "", "https://www.northwind-logistics.example/press/1")
        assert [(x.name, x.reason, x.strong) for x in own] == [("Northwind Logistics", "own domain", True)]

    def test_generic_single_word_name_only_counts_in_headline(self):
        m = nf.ClientMatcher([{"id": 1, "name": "Apple"}])
        assert m.match("Fruit report", "Apple growers expect a good harvest") == []

    def test_core_name(self):
        assert nf.core_name("Meridian Health GmbH & Co. KG") == "Meridian Health"
        assert nf.core_name("ACME Holding AG (Deutschland)") == "ACME"


# ---------------------------------------------------------------------------
# Ingestion: fetch → parse → dedupe → match → store
# ---------------------------------------------------------------------------

class TestIngest:
    def test_end_to_end_store_and_link(self, fake_db):
        calls = []
        summary = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(calls), host_delay=0, now=NOW))
        assert summary["feeds_failed"] == 0, summary["errors"]
        fetched = {u for u, _, _ in calls}
        # 3 generic feeds + search feeds for 3 clients (Volt & Kettle switched its off)
        assert len(fetched) == 6
        assert not any("Volt" in u for u in fetched)

        hub = fake_db.by_title(1, "planning hub")
        assert len(hub) == 1                                       # RSS + tracking dupe + Google News = one item
        hub_row = hub[0]
        assert fake_db._linked(1, hub_row) == [11]
        assert hub_row["metadata"]["scope"] == "client"
        assert hub_row["metadata"]["url"].startswith("https://news.example.com/")
        assert "## Sources" in hub_row["content"]

        solar = fake_db.by_title(1, "Solar market")[0]
        assert fake_db._linked(1, solar) == [12]
        assert solar["metadata"]["matches"][0]["strong"] is False

        repair = fake_db.by_title(1, "repair rules")[0]
        assert repair["metadata"]["scope"] == "org" and fake_db._linked(1, repair) == []

        assert not fake_db.by_title(1, "old story")                # older than max_age_days
        assert not fake_db.by_title(1, "Dangerous link")
        meridian = fake_db.by_title(1, "patient portal")[0]
        assert fake_db._linked(1, meridian) == [13]
        volt = fake_db.by_title(1, "Volt")
        assert {fake_db._linked(1, r)[0] for r in volt} == {14}    # "Volt & Kettle" and "Volt and Kettle"

        # the search feed of Northwind also brought an article that doesn't name it
        etruck = fake_db.by_title(1, "E-Lkw")[0]
        assert etruck["metadata"]["feed_kind"] == "client_search"
        assert etruck["metadata"]["matches"] == [{"client_id": 11, "reason": "client feed", "strong": False}]

        state = fake_db.settings[1]["news_feeds_state"]
        assert all(s["last_status"] == "ok" for s in state.values())
        assert summary["items_new"] == len(fake_db.items(1))

    def test_org_isolation(self, fake_db):
        fake_db.settings[2]["news_feeds"]["generic"] = [GENERIC[0]]
        run(nf.run_news_feeds(1, fetcher=fixture_fetcher(), host_delay=0, now=NOW))
        assert fake_db.items(2) == []
        run(nf.run_news_feeds(2, fetcher=fixture_fetcher(), host_delay=0, now=NOW))
        hub1 = fake_db.by_title(1, "planning hub")[0]
        hub2 = fake_db.by_title(2, "planning hub")[0]
        assert hub1["id"] != hub2["id"]
        assert fake_db._linked(1, hub1) == [11] and fake_db._linked(2, hub2) == [21]
        # org 2 never got org 1's search-feed or Atom items
        assert not fake_db.by_title(2, "patient portal") and not fake_db.by_title(2, "E-Lkw")
        assert run(fake_db.list_news_items(2, client_id=11)) == []

    def test_cross_org_client_id_is_never_linked(self, fake_db):
        # even if a matcher were fed a foreign client, the store refuses the link
        spec = nf.FeedSpec("https://x.example.com/f", "X", "client_custom", client_id=21, client_name="Other org")
        items = nf.parse_feed(fx("rdf.xml")).items
        run(nf.store_items(1, spec, items, nf.ClientMatcher([]), now=NOW))
        assert all(fake_db._linked(1, r) == [] for r in fake_db.items(1))
        assert not any(cid == 21 for _, cid in fake_db.links)

    def test_rerun_respects_intervals_and_dedupes(self, fake_db):
        run(nf.run_news_feeds(1, fetcher=fixture_fetcher(), host_delay=0, now=NOW))
        n = len(fake_db.items(1))
        calls = []
        s2 = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(calls), host_delay=0,
                                   now=NOW + timedelta(minutes=5)))
        assert calls == [] and s2["feeds_fetched"] == 0
        calls = []
        s3 = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(calls), host_delay=0,
                                   now=NOW + timedelta(minutes=30)))
        assert {u for u, _, _ in calls} == set(FEED_FILES)          # search feeds wait 3 h
        assert s3["items_new"] == 0 and len(fake_db.items(1)) == n
        # conditional GET: the stored validators are sent back
        assert all(etag for _, etag, _ in calls)

    def test_failures_and_not_modified_are_recorded(self, fake_db):
        overrides = {
            GENERIC[0]["url"]: nf.FeedError("HTTP 503"),
            GENERIC[1]["url"]: nf.FetchResult(304, b"", "", "", GENERIC[1]["url"]),
            GENERIC[2]["url"]: nf.FetchResult(200, fx("billion_laughs.xml"), "", "", GENERIC[2]["url"]),
        }
        s = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(overrides=overrides), host_delay=0, now=NOW))
        assert s["feeds_failed"] == 2 and s["feeds_unchanged"] == 1
        state = fake_db.settings[1]["news_feeds_state"]
        st = state[nf.feed_key(GENERIC[0]["url"])]
        assert st["last_status"] == "error" and st["consecutive_errors"] == 1
        assert "refused" in state[nf.feed_key(GENERIC[2]["url"])]["last_error"]
        # failing feed backs off: not retried 30 minutes later
        calls = []
        run(nf.run_news_feeds(1, fetcher=fixture_fetcher(calls), host_delay=0, now=NOW + timedelta(minutes=30)))
        assert GENERIC[0]["url"] not in {u for u, _, _ in calls}

    def test_one_run_per_org_at_a_time(self, fake_db):
        async def both():
            gate = asyncio.Event()

            async def slow(url, etag="", last_modified=""):
                await gate.wait()
                return await fixture_fetcher()(url)
            t = asyncio.create_task(nf.run_news_feeds(1, fetcher=slow, host_delay=0, now=NOW))
            await asyncio.sleep(0)
            second = await nf.run_news_feeds(1, fetcher=slow, host_delay=0, now=NOW)
            gate.set()
            await t
            return second
        assert "skipped" in run(both())

    def test_feeds_per_run_cap_rotates(self, fake_db):
        calls = []
        run(nf.run_news_feeds(1, fetcher=fixture_fetcher(calls), host_delay=0, max_feeds=2, now=NOW))
        assert len(calls) == 2


class TestEscalation:
    def test_strong_matches_become_signals_when_llm_answers(self, fake_db):
        fake_db.settings[1]["news_feeds"]["options"]["escalate"] = True
        prompts = []

        async def complete(prompt):
            prompts.append(prompt)
            return '[{"n": 1, "relevance": 4, "signal_type": "opportunity", "why": "New hub needs planning software."},' \
                   ' {"n": 2, "relevance": 1, "signal_type": "news", "why": "noise"}]'
        s = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(), host_delay=0, now=NOW, complete=complete))
        assert len(prompts) == 1 and s["signals"] >= 1
        sig = fake_db.signals[0]
        assert sig["org_id"] == 1 and sig["doc_type"] == "signal"
        assert sig["metadata"]["relevance_score"] == 4 and sig["metadata"]["from_feed"] is True
        assert "## Sources" in sig["content"]
        assert sig["_links"] and sig["_links"][0][0] == "client"
        escalated = [r for r in fake_db.items(1) if r["metadata"].get("escalated")]
        assert len(escalated) == 1 and escalated[0]["metadata"]["keep"] is True

    def test_no_llm_means_no_call_and_no_failure(self, fake_db, monkeypatch):
        fake_db.settings[1]["news_feeds"]["options"]["escalate"] = True

        async def not_ready(org_id):
            return False
        monkeypatch.setattr(nf, "llm_ready", not_ready)
        s = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(), host_delay=0, now=NOW))
        assert s["signals"] == 0 and s["items_new"] > 0 and fake_db.signals == []

    def test_llm_failure_degrades(self, fake_db):
        fake_db.settings[1]["news_feeds"]["options"]["escalate"] = True

        async def broken(prompt):
            raise RuntimeError("provider down")
        s = run(nf.run_news_feeds(1, fetcher=fixture_fetcher(), host_delay=0, now=NOW, complete=broken))
        assert s["signals"] == 0 and s["items_new"] > 0


# ---------------------------------------------------------------------------
# HTTP fetch: size cap, conditional GET, SSRF guard on every hop
# ---------------------------------------------------------------------------

def _mock_client(monkeypatch, handler):
    real = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))


class TestHttpFetch:
    def test_streams_and_caps_body(self, monkeypatch):
        _mock_client(monkeypatch, lambda req: httpx.Response(200, content=b"x" * 5000))
        with pytest.raises(nf.FeedError) as exc:
            run(nf.http_fetch("https://feeds.example.com/big.xml", max_bytes=1000))
        assert "larger than" in str(exc.value)

    def test_conditional_headers_and_304(self, monkeypatch):
        seen = {}

        def handler(req):
            seen.update(req.headers)
            return httpx.Response(304)
        _mock_client(monkeypatch, handler)
        res = run(nf.http_fetch("https://feeds.example.com/f.xml", etag='"abc"', last_modified="Fri, 11 Dec 2026"))
        assert res.status == 304
        assert seen["if-none-match"] == '"abc"' and seen["if-modified-since"] == "Fri, 11 Dec 2026"

    def test_http_error_is_a_feed_error(self, monkeypatch):
        _mock_client(monkeypatch, lambda req: httpx.Response(500))
        with pytest.raises(nf.FeedError):
            run(nf.http_fetch("https://feeds.example.com/f.xml"))

    @pytest.mark.netguard
    def test_redirect_to_internal_address_is_blocked(self, monkeypatch):
        monkeypatch.setattr(netguard, "_resolve_host",
                            lambda host: ["93.184.216.34"] if host == "feeds.example.com" else ["127.0.0.1"])
        hits = []

        def handler(req):
            hits.append(str(req.url))
            return httpx.Response(302, headers={"location": "http://metadata.internal.example/latest"})
        _mock_client(monkeypatch, handler)
        with pytest.raises(nf.FeedError) as exc:
            run(nf.http_fetch("https://feeds.example.com/f.xml"))
        assert "blocked" in str(exc.value)
        assert hits == ["https://feeds.example.com/f.xml"]       # the inner URL was never requested

    @pytest.mark.netguard
    def test_localhost_feed_is_never_requested(self, monkeypatch):
        hits = []
        _mock_client(monkeypatch, lambda req: hits.append(1) or httpx.Response(200, content=b""))
        for url in ("http://127.0.0.1:8000/api/health", "http://localhost/feed", "http://db:5432/",
                    "file:///etc/passwd"):
            with pytest.raises(nf.FeedError):
                run(nf.http_fetch(url))
        assert hits == []


# ---------------------------------------------------------------------------
# API (routers/news.py) on a minimal app
# ---------------------------------------------------------------------------

@pytest.fixture()
def api(fake_db):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from routers import news
    from routers.auth import current_user

    app = FastAPI()
    app.include_router(news.router)
    who = {"user": {"id": 7, "org_id": 1, "role": "admin"}}

    async def _user():
        return who["user"]
    app.dependency_overrides[current_user] = _user
    run(nf.run_news_feeds(1, fetcher=fixture_fetcher(), host_delay=0, now=NOW))
    with TestClient(app) as client:
        yield client, who, fake_db


class TestApi:
    def test_items_newest_first_with_clients(self, api):
        client, who, db = api
        r = client.get("/api/news/items?limit=50")
        assert r.status_code == 200
        items = r.json()["items"]
        assert items and items == sorted(items, key=lambda i: i["published_at"], reverse=True)
        hub = next(i for i in items if "planning hub" in i["title"])
        assert hub["clients"] == [{"id": 11, "name": "Northwind Logistics"}]
        etruck = next(i for i in items if "E-Lkw" in i["title"])
        assert etruck["title"] == "Spediteur testet E-Lkw auf der A7"     # " - Logistik Heute" dropped
        assert etruck["source"] == "Logistik Heute"
        assert hub["url"].startswith("https://") and hub["read"] is False

    def test_filters(self, api):
        client, who, db = api
        only = client.get("/api/news/items?client_id=13").json()["items"]
        assert [i["title"] for i in only] == ["Meridian Health picks a new patient portal vendor"]
        since = client.get("/api/news/items?since=2026-12-11").json()["items"]
        assert since and all(i["published_at"] >= "2026-12-11" for i in since)
        org_only = client.get("/api/news/items?scope=org").json()["items"]
        assert org_only and all(not i["clients"] for i in org_only)
        assert client.get("/api/news/items?since=garbage").status_code == 400
        assert client.get("/api/news/items?scope=everyone").status_code == 400

    def test_other_orgs_client_and_items_are_invisible(self, api):
        client, who, db = api
        who["user"] = {"id": 9, "org_id": 2, "role": "admin"}
        assert client.get("/api/news/items").json()["items"] == []
        assert client.get("/api/news/items?client_id=11").status_code == 404   # org 1's client
        r = client.put("/api/news/feeds", json={"clients": [{"id": 11, "search": False}]})
        assert r.status_code == 404
        assert db.clients[1][0]["metadata"].get("news_feeds") is None

    def test_read_state_is_per_user(self, api):
        client, who, db = api
        first = client.get("/api/news/items").json()["items"][0]["doc_id"]
        assert client.post("/api/news/items/read", json={"doc_ids": [first]}).json()["marked"] == 1
        assert client.get("/api/news/items").json()["items"][0]["read"] is True
        unread = client.get("/api/news/items?unread=true").json()["items"]
        assert first not in [i["doc_id"] for i in unread]
        who["user"] = {"id": 8, "org_id": 1, "role": "member"}
        assert client.get("/api/news/items").json()["items"][0]["read"] is False
        assert client.post("/api/news/items/read", json={}).status_code == 400

    def test_feed_config_round_trip(self, api):
        client, who, db = api
        cfg = client.get("/api/news/feeds").json()
        assert [f["url"] for f in cfg["generic"]] == [g["url"] for g in GENERIC]
        assert cfg["generic"][0]["status"]["last_status"] == "ok"
        nw = next(c for c in cfg["clients"] if c["id"] == 11)
        assert nw["search"] is True and nw["search_url"].startswith("https://news.google.com/rss/search")
        body = {"generic": [{"url": "https://feeds.example.com/a.xml", "label": "A"}],
                "options": {"engine": "bing", "locale": "en-US"},
                "clients": [{"id": 11, "search": False, "aliases": ["Northwind"],
                             "custom": [{"url": "https://northwind-logistics.example/press.rss", "label": "Press"}]}]}
        r = client.put("/api/news/feeds", json=body)
        assert r.status_code == 200, r.text
        out = r.json()
        assert [f["url"] for f in out["generic"]] == ["https://feeds.example.com/a.xml"]
        assert out["options"]["engine"] == "bing"
        nw = next(c for c in out["clients"] if c["id"] == 11)
        assert nw["search"] is False and nw["aliases"] == ["Northwind"] and nw["custom"][0]["label"] == "Press"
        assert db.settings[1]["news_feeds"]["seeded"] is True

    @pytest.mark.parametrize("bad", ["http://127.0.0.1/feed", "http://localhost/rss", "file:///etc/passwd",
                                     "http://db:5432/", "http://10.0.0.5/feed", "javascript:alert(1)",
                                     "http://metadata.google.internal/x"])
    def test_internal_feed_urls_are_refused(self, api, bad):
        client, who, db = api
        r = client.put("/api/news/feeds", json={"generic": [{"url": bad}]})
        assert r.status_code == 400
        assert client.post("/api/news/feeds/test", json={"url": bad}).json()["ok"] is False

    def test_members_cannot_change_or_refresh(self, api):
        client, who, db = api
        who["user"] = {"id": 8, "org_id": 1, "role": "member"}
        assert client.get("/api/news/feeds").json()["can_edit"] is False
        assert client.put("/api/news/feeds", json={"generic": []}).status_code == 403
        assert client.post("/api/news/feeds/test", json={"url": "https://a.example.com/f"}).status_code == 403
        assert client.post("/api/news/refresh").status_code == 403

    def test_test_endpoint_dry_runs(self, api, monkeypatch):
        client, who, db = api
        monkeypatch.setattr(nf, "http_fetch", fixture_fetcher())
        before = len(db.items(1))
        r = client.post("/api/news/feeds/test", json={"url": "https://tech.example.org/atom.xml"}).json()
        assert r["ok"] is True and r["format"] == "atom" and r["items"] == 2
        assert r["sample"][0]["clients"] == ["Meridian Health"]
        assert len(db.items(1)) == before

    def test_refresh_has_a_cooldown(self, api, monkeypatch):
        client, who, db = api

        async def fake_run(org_id, **kw):
            return {}
        monkeypatch.setattr(nf, "run_news_feeds", fake_run)
        assert client.post("/api/news/refresh").json()["started"] is True
        assert client.post("/api/news/refresh").status_code == 429
        assert client.get("/api/news/status").json()["running"] is False


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def test_heartbeat_is_registered_and_seeded():
    import inspect
    import db
    from routers import pipeline
    assert "news_feeds" in pipeline._HB_NAMES
    assert 'agent_type == "news_feeds"' in inspect.getsource(pipeline._run_heartbeat_job)
    assert '"news_feeds": (NEWS_FEEDS_CRON' in inspect.getsource(pipeline._start_heartbeat_scheduler)
    src = inspect.getsource(db.seed_default_heartbeats)
    assert f'"{pipeline.NEWS_FEEDS_CRON}"' in src and pipeline.NEWS_FEEDS_TASK in src


def test_client_document_lists_leave_feed_items_out():
    import inspect
    import db
    assert inspect.getsource(db.list_documents).count("d.type <> 'news_item'") == 2


def test_default_feeds_are_https_and_unique():
    urls = [f["url"] for f in nf.DEFAULT_FEEDS]
    assert len(set(urls)) == len(urls) and all(u.startswith("https://") for u in urls)
    cfg = nf.load_config({})
    assert [f["url"] for f in cfg["generic"]] == urls
    assert nf.load_config({"news_feeds": {"generic": [], "seeded": True}})["generic"] == []


def test_pages_never_put_feed_text_into_innerhtml():
    static = Path(__file__).parent.parent / "static"
    ticker = (static / "components" / "news-ticker.js").read_text()
    assert "innerHTML" not in ticker and "insertAdjacentHTML" not in ticker
    assert 'rel = \'noopener noreferrer\'' in ticker
    news = (static / "news.html").read_text()
    feed_js = news[news.index("// ── Feed tab"):]
    assert "innerHTML" not in feed_js and "insertAdjacentHTML" not in feed_js
    for page in ("today.html", "home.html"):
        assert (static / page).read_text().count("/static/components/news-ticker.js") == 1
