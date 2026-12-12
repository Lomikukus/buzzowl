"""
newsfeeds.py — news ticker ingestion from RSS 2.0 / Atom / RDF feeds, no LLM.

What it does
------------
Fetches structured news feeds, normalises their items, drops duplicates, links
each item to the clients it mentions and stores it as a `documents` row with
`type = 'news_item'` (attributes in `metadata`; no table of its own). The news
ticker, the Feed tab on /news and the per-client news list read those rows.

Feed sources, per org
---------------------
  generic        admin-edited list in `orgs.settings.news_feeds.generic`, seeded
                 with German/English business feeds (DEFAULT_FEEDS)
  client_search  one search feed per client, built from its name (Google News or
                 Bing News RSS); on unless `clients.metadata.news_feeds.search` is
                 false
  client_custom  feed URLs entered for one client (`clients.metadata.news_feeds.custom`),
                 e.g. the client's own press-release feed

Everything here is untrusted input: feed XML is parsed with defusedxml (no DTD
entities, no external references), the body is capped in bytes before parsing,
only http(s) item links are kept, and every fetch — each redirect hop included —
goes through the SSRF guard (`netguard`). Text leaves this module as plain text;
pages render it with textContent.

Rate limits: one run per org at a time, a minimum interval per feed (longer for
search feeds), a cap on feeds per run with least-recently-fetched rotation,
conditional GET (ETag / Last-Modified), exponential back-off for failing feeds,
and one request at a time per host.

The fetcher is injectable (`run_news_feeds(..., fetcher=...)`): tests and
`scripts/ingest_feed_file.py` hand in local XML and go through the same
parse → dedupe → match → store path as a live fetch.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.entities import name2codepoint
from html.parser import HTMLParser
from typing import Awaitable, Callable, Iterable, Optional
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree.ElementTree import ParseError

import netguard

logger = logging.getLogger("wk.newsfeeds")

DOC_TYPE = "news_item"

# Limits — a feed is a few hundred KB at most; anything far beyond is not a feed.
MAX_FEED_BYTES = 3 * 1024 * 1024
FETCH_TIMEOUT = 15.0
MAX_ITEMS_PER_FEED = 100
MAX_TITLE_CHARS = 300
MAX_SUMMARY_CHARS = 600
MAX_GENERIC_FEEDS = 40
MAX_CUSTOM_FEEDS_PER_CLIENT = 5
MAX_ALIASES_PER_CLIENT = 8

USER_AGENT = "Buzzowl-NewsFeeds/1.0 (+self-hosted; RSS reader)"
ACCEPT = "application/rss+xml, application/atom+xml, application/rdf+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.5"

# Sensible German/English business defaults. Not fetched while writing this —
# the URLs follow each publisher's documented feed scheme.
DEFAULT_FEEDS = [
    {"url": "https://www.tagesschau.de/wirtschaft/index~rss2.xml", "label": "tagesschau Wirtschaft"},
    {"url": "https://www.handelsblatt.com/contentexport/feed/schlagzeilen", "label": "Handelsblatt"},
    {"url": "https://www.heise.de/rss/heise-atom.xml", "label": "heise online"},
    {"url": "https://www.manager-magazin.de/news/index.rss", "label": "manager magazin"},
    {"url": "https://www.faz.net/rss/aktuell/wirtschaft/", "label": "FAZ Wirtschaft"},
    {"url": "https://feeds.bbci.co.uk/news/business/rss.xml", "label": "BBC Business"},
]

SEARCH_ENGINES = ("google", "bing", "off")
# locale → (Google hl, gl, ceid, Bing setlang, Bing cc)
SEARCH_LOCALES = {
    "de-DE": ("de", "DE", "DE:de", "de", "de"),
    "de-AT": ("de", "AT", "AT:de", "de", "at"),
    "de-CH": ("de", "CH", "CH:de", "de", "ch"),
    "en-US": ("en-US", "US", "US:en", "en", "us"),
    "en-GB": ("en-GB", "GB", "GB:en", "en", "gb"),
    "fr-FR": ("fr", "FR", "FR:fr", "fr", "fr"),
}

DEFAULT_OPTIONS = {
    "engine": "google",            # client search feeds: google | bing | off
    "locale": "de-DE",
    "client_search_default": True, # a client without an explicit toggle gets a search feed
    "escalate": True,              # with an LLM configured, strong client matches may become signals
    "max_age_days": 30,            # items published earlier than this are skipped
}

# Minimum minutes between two fetches of the same feed (manual refresh included).
MIN_INTERVAL_MIN = {"generic": 20, "client_custom": 45, "client_search": 180}
MANUAL_REFRESH_COOLDOWN_S = 60
MAX_FEEDS_PER_RUN = 60
HOST_CONCURRENCY = 4
HOST_DELAY_S = 1.0
MAX_ESCALATIONS_PER_RUN = 8
ESCALATE_MIN_RELEVANCE = 3


class FeedError(ValueError):
    """The feed could not be fetched or is not a usable RSS/Atom/RDF document."""


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "template", "iframe", "object"}
    _BREAK = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._BREAK:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        elif tag in self._BREAK:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def strip_html(value: Optional[str], limit: int = MAX_SUMMARY_CHARS) -> str:
    """Plain text from a feed's (often escaped) HTML: tags and scripts dropped,
    entities decoded, whitespace collapsed, length capped."""
    text = value or ""
    for _ in range(2):            # some feeds escape their HTML twice
        if "<" not in text and "&" not in text:
            break
        parser = _TextExtractor()
        try:
            parser.feed(text)
            parser.close()
            text = "".join(parser.parts)
        except Exception:
            text = re.sub(r"<[^>]*>", " ", text)
        text = html.unescape(text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if limit and len(text) > limit:
        cut = text[:limit].rsplit(" ", 1)[0]
        text = (cut or text[:limit]).rstrip(" ,;:-") + "…"
    return text


def _http_url(value: Optional[str], base: str = "") -> str:
    """An absolute http(s) URL, or '' (javascript:, data:, mailto: … are dropped)."""
    url = (value or "").strip()
    if not url:
        return ""
    if base:
        url = urljoin(base, url)
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    return url[:2000]


_TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "yclid", "igshid", "mc_cid", "mc_eid",
    "ref", "ref_src", "cmp", "cmpid", "xtor", "ito", "ncid", "ocid", "rss", "_ga",
}
_TRACKING_PREFIXES = ("utm_", "at_", "wt_", "wt.", "ns_", "pk_", "piwik_", "mtm_", "hsa_", "oly_")


def canonical_url(url: str) -> str:
    """The dedupe key form of an article URL: https, lower-case host without
    www., no fragment, no tracking parameters, sorted query, no trailing slash."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return (url or "").strip()
    host = (parts.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS and not k.lower().startswith(_TRACKING_PREFIXES)
    ]
    query.sort()
    return urlunsplit(("https", host, path, urlencode(query), ""))


def title_key(title: str, source: str = "") -> str:
    """Normalised headline for cross-feed dedupe ('' when too short to trust).

    Aggregators append the publisher ('Headline - Handelsblatt'); that suffix is
    dropped so the same story from a search feed and a publisher feed merges."""
    t = (title or "").strip()
    if source:
        for sep in (" - ", " – ", " | "):
            suffix = f"{sep}{source}"
            if t.lower().endswith(suffix.lower()):
                t = t[: -len(suffix)]
                break
    t = re.sub(r"[^\w]+", " ", t.lower(), flags=re.UNICODE).strip()
    return t if len(t) >= 24 else ""


def iso_utc(dt: datetime) -> str:
    """Fixed-width UTC timestamp — sorts correctly as text in JSONB."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(value: Optional[str]) -> Optional[datetime]:
    """RFC 822 (RSS) or ISO 8601 (Atom, dc:date) → aware UTC datetime, or None."""
    s = (value or "").strip()
    if not s:
        return None
    dt: Optional[datetime] = None
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        dt = None
    if dt is None:
        iso = s.replace("Z", "+00:00").replace("z", "+00:00")
        if re.match(r"^\d{4}-\d{2}-\d{2} \d", iso):
            iso = iso.replace(" ", "T", 1)
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
            if not m:
                return None
            try:
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

@dataclass
class FeedItem:
    title: str
    link: str
    guid: str = ""
    published: Optional[datetime] = None
    summary: str = ""
    source: str = ""          # publisher name when the feed names one (Google News <source>)
    author: str = ""
    categories: list = field(default_factory=list)


@dataclass
class ParsedFeed:
    kind: str                 # rss | atom | rdf
    title: str
    link: str
    items: list


def _local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _children(el, *names: str) -> list:
    wanted = set(names)
    return [c for c in list(el) if _local(c.tag) in wanted]


def _child(el, *names: str):
    for name in names:                       # order = preference
        for c in list(el):
            if _local(c.tag) == name:
                return c
    return None


def _text(el) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


_XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}
_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,31});")


def _replace_html_entities(data: bytes) -> bytes:
    """`&nbsp;` and friends are not XML; many feeds use them anyway. Turn the
    HTML named entities into numeric references so the XML parser accepts them."""
    def sub(m):
        name = m.group(1).decode("ascii")
        if name in _XML_ENTITIES:
            return m.group(0)
        cp = name2codepoint.get(name)
        return f"&#{cp};".encode("ascii") if cp else b""
    return _ENTITY_RE.sub(sub, data)


def _parse_xml(data: bytes):
    from defusedxml import DefusedXmlException
    from defusedxml.ElementTree import fromstring

    def _go(buf: bytes):
        # Entities and external references are refused (billion laughs, XXE);
        # a bare DOCTYPE line (old RSS 0.91 feeds carry one) is tolerated.
        return fromstring(buf, forbid_dtd=False, forbid_entities=True, forbid_external=True)

    try:
        return _go(data)
    except DefusedXmlException as exc:
        raise FeedError(f"feed refused: {type(exc).__name__} (entity or external reference)") from None
    except ParseError as exc:
        msg = str(exc)
        head = data[:4096].lower()
        if "undefined entity" in msg and b"<!doctype" not in head and b"<!entity" not in head:
            try:
                return _go(_replace_html_entities(data))
            except DefusedXmlException as exc2:
                raise FeedError(f"feed refused: {type(exc2).__name__}") from None
            except ParseError as exc2:
                raise FeedError(f"not well-formed XML: {exc2}") from None
        raise FeedError(f"not well-formed XML: {msg}") from None


def parse_feed(data: bytes, *, base_url: str = "", max_items: int = MAX_ITEMS_PER_FEED,
               max_bytes: int = MAX_FEED_BYTES) -> ParsedFeed:
    """Parse RSS 2.0/0.9x, RSS 1.0 (RDF) or Atom bytes. Raises FeedError."""
    if not data or not data.strip():
        raise FeedError("empty response")
    if len(data) > max_bytes:
        raise FeedError(f"feed larger than {max_bytes // 1024} KB")
    if isinstance(data, str):
        data = data.encode("utf-8")
    root = _parse_xml(data.lstrip(b"\xef\xbb\xbf \t\r\n"))
    kind = _local(root.tag)

    if kind == "rss":
        channel = _child(root, "channel")
        if channel is None:
            raise FeedError("RSS document without <channel>")
        items_el = _children(channel, "item") or _children(root, "item")
        feed_title = _text(_child(channel, "title"))
        feed_link = _text(_child(channel, "link"))
        items = [_rss_item(e, base_url) for e in items_el[:max_items * 2]]
        kind = "rss"
    elif kind == "rdf":
        channel = _child(root, "channel")
        feed_title = _text(_child(channel, "title")) if channel is not None else ""
        feed_link = _text(_child(channel, "link")) if channel is not None else ""
        items = [_rss_item(e, base_url) for e in _children(root, "item")[:max_items * 2]]
    elif kind == "feed":
        feed_title = _text(_child(root, "title"))
        xml_base = root.get("{http://www.w3.org/XML/1998/namespace}base") or ""
        if not _http_url(base_url):
            # no fetch URL to resolve against (local file): use xml:base or the
            # feed's own absolute alternate link for relative entry links
            base_url = _http_url(xml_base) or _atom_link(root, "")
        elif xml_base:
            base_url = _http_url(xml_base, base_url) or base_url
        feed_link = _atom_link(root, base_url)
        items = [_atom_entry(e, base_url) for e in _children(root, "entry")[:max_items * 2]]
        kind = "atom"
    else:
        raise FeedError(f"not an RSS/Atom feed (root element <{kind or '?'}>)")

    usable = [it for it in items if it is not None][:max_items]
    return ParsedFeed(kind=kind, title=strip_html(feed_title, 200),
                      link=_http_url(feed_link, base_url), items=usable)


def _rss_item(el, base_url: str) -> Optional[FeedItem]:
    title = strip_html(_text(_child(el, "title")), MAX_TITLE_CHARS)
    link_el = _child(el, "link")
    link = _text(link_el) or (link_el.get("href", "") if link_el is not None else "")
    guid_el = _child(el, "guid")
    guid = _text(guid_el)
    link = _http_url(link, base_url)
    if not link and guid and (guid_el.get("isPermaLink", "true").lower() != "false"):
        link = _http_url(guid, base_url)
    body = _text(_child(el, "description")) or _text(_child(el, "encoded", "content", "summary"))
    summary = strip_html(body)
    src_el = _child(el, "source")
    source = strip_html(_text(src_el), 80) if src_el is not None else ""
    published = parse_date(_text(_child(el, "pubdate", "date", "published", "updated", "issued")))
    author = strip_html(_text(_child(el, "creator", "author")), 120)
    cats = [strip_html(_text(c), 60) for c in _children(el, "category", "subject")][:8]
    if not title:
        title = summary[:MAX_TITLE_CHARS]
    if not title or not link:
        return None
    if source and summary.endswith(source):
        head = summary[: -len(source)].strip()
        if head and (head == title or title.startswith(head)):
            summary = ""      # Google News repeats "Headline  Publisher" as the description
    if summary == title:
        summary = ""
    return FeedItem(title=title, link=link, guid=guid[:500], published=published,
                    summary=summary, source=source, author=author, categories=[c for c in cats if c])


def _atom_link(el, base_url: str) -> str:
    best = ""
    for link in _children(el, "link"):
        rel = (link.get("rel") or "alternate").lower()
        href = _http_url(link.get("href"), base_url)
        if not href or rel != "alternate":
            continue
        if (link.get("type") or "text/html").lower() in ("text/html", "application/xhtml+xml"):
            return href
        best = best or href
    return best


def _atom_entry(el, base_url: str) -> Optional[FeedItem]:
    title = strip_html(_text(_child(el, "title")), MAX_TITLE_CHARS)
    link = _atom_link(el, base_url)
    guid = _text(_child(el, "id"))
    if not link and guid.startswith("http"):
        link = _http_url(guid)
    summary = strip_html(_text(_child(el, "summary")) or _text(_child(el, "content")))
    published = parse_date(_text(_child(el, "published", "issued", "updated", "modified")))
    author_el = _child(el, "author")
    author = strip_html(_text(_child(author_el, "name")) if author_el is not None else "", 120)
    src_el = _child(el, "source")
    source = strip_html(_text(_child(src_el, "title")), 80) if src_el is not None else ""
    cats = [strip_html(c.get("label") or c.get("term") or "", 60) for c in _children(el, "category")][:8]
    if not title or not link:
        return None
    if summary == title:
        summary = ""
    return FeedItem(title=title, link=link, guid=guid[:500], published=published,
                    summary=summary, source=source, author=author, categories=[c for c in cats if c])


# ---------------------------------------------------------------------------
# Client matching
# ---------------------------------------------------------------------------

_LEGAL_SUFFIX_RE = re.compile(
    r"(?:[\s,]+(?:gmbh\s*&\s*co\.?\s*kgaa?|gmbh\s*&\s*co\.?\s*kg|ag\s*&\s*co\.?\s*kgaa?|gmbh|ag|se|kgaa|kg|ohg|ug"
    r"|e\.\s?v\.|inc\.?|ltd\.?|llc|l\.l\.c\.|plc|corp\.?|corporation|co\.|company|limited|s\.a\.|sa|n\.v\.|nv"
    r"|b\.v\.|bv|s\.p\.a\.|spa|s\.r\.l\.|srl|a/s|ab|oy|holding|holdings|group|gruppe|international))+\s*$",
    re.IGNORECASE,
)

# Words that are company names for someone but ordinary words for everyone else.
# A client whose (core) name is one of these alone is only matched case-
# sensitively, and only in the headline or by its own domain.
COMMON_WORDS = {
    # English
    "about", "action", "active", "advance", "alpha", "apple", "atlas", "bank", "best", "beta", "blue",
    "bridge", "capital", "care", "central", "city", "clear", "cloud", "core", "data", "delta", "digital",
    "direct", "eagle", "east", "edge", "energy", "first", "focus", "fusion", "future", "general",
    "global", "gold", "green", "group", "health", "home", "horizon", "impact", "industries", "insight",
    "logistics", "market", "media", "metro", "modern", "national", "nature", "network", "news", "next",
    "north", "nova", "office", "omega", "one", "open", "orange", "pacific", "partners", "people", "pioneer",
    "power", "premier", "prime", "pro", "quality", "rapid", "royal", "smart", "solar", "solutions",
    "south", "spark", "standard", "star", "summit", "sun", "systems", "target", "tech", "total",
    "trust", "union", "united", "unity", "vision", "west", "world", "zenith",
    # German
    "auto", "bau", "deutsche", "energie", "gesundheit", "handel", "haus", "immobilien", "klinik",
    "logistik", "markt", "nord", "ost", "post", "sued", "süd", "service", "stadt", "technik", "verlag",
    "versicherung", "west", "werk", "zukunft",
}


@dataclass
class _Pattern:
    regex: re.Pattern
    reason: str               # name | alias | core name
    title_only: bool = False  # weak names: only a headline mention counts


@dataclass
class ClientMatch:
    client_id: int
    name: str
    reason: str               # 'name in headline', 'alias in summary', 'own domain', 'client feed'…
    strong: bool              # headline or own-domain match


def core_name(name: str) -> str:
    """'Meridian Health GmbH' → 'Meridian Health'; parenthesised parts dropped."""
    n = re.sub(r"\([^)]*\)", " ", name or "")
    n = re.sub(r"\s+", " ", n).strip(" ,-")
    prev = None
    while prev != n:
        prev = n
        n = _LEGAL_SUFFIX_RE.sub("", n).strip(" ,-")
    return n


def _phrase_regex(phrase: str, case_sensitive: bool) -> Optional[re.Pattern]:
    tokens = phrase.split()
    if not tokens:
        return None
    parts = []
    for tok in tokens:
        if tok in ("&", "+", "and", "und"):
            parts.append(r"(?:&|\+|and|und)")
        else:
            parts.append(re.escape(tok))
    body = r"[\s ]+".join(parts)
    # word boundaries on both ends; a trailing genitive s / 's is allowed
    # ("Northwind's", "Boschs"), a hyphenated compound too ("Bosch-Chef").
    pattern = r"(?<![\w&])" + body + r"(?:['’]?s)?(?!\w)"
    flags = re.UNICODE | (0 if case_sensitive else re.IGNORECASE)
    try:
        return re.compile(pattern, flags)
    except re.error:
        return None


def _patterns_for(phrase: str, reason: str, *, user_given: bool = False,
                  derived: bool = False) -> Optional[_Pattern]:
    """One match pattern for a client name/alias, or None when the phrase is too
    short or too generic to identify anyone. `derived` = the name with its legal
    form stripped; `user_given` = an alias someone typed in on purpose."""
    phrase = re.sub(r"\s+", " ", (phrase or "").strip())
    if not phrase:
        return None
    letters = re.sub(r"[^\w]", "", phrase, flags=re.UNICODE)
    tokens = phrase.split()
    if len(letters) < 2 or (len(letters) < 3 and not user_given):
        return None
    if len(tokens) == 1:
        low = phrase.lower()
        if len(letters) <= 4:
            # SAP, BASF, Otto: exact case only, or "sap" in a sentence would match
            rx = _phrase_regex(phrase, case_sensitive=True)
            return _Pattern(rx, reason) if rx else None
        if low in COMMON_WORDS:
            if derived:
                return None   # "Energy GmbH" → "Energy" is never a name on its own
            rx = _phrase_regex(phrase, case_sensitive=True)
            return _Pattern(rx, reason, title_only=True) if rx else None
        rx = _phrase_regex(phrase, case_sensitive=False)
        return _Pattern(rx, reason) if rx else None
    if all(t.lower() in COMMON_WORDS or len(t) <= 2 for t in tokens if t not in ("&", "+")):
        # "General Energy": specific as a phrase, still capitalised in real mentions
        rx = _phrase_regex(phrase, case_sensitive=True)
        return _Pattern(rx, reason) if rx else None
    rx = _phrase_regex(phrase, case_sensitive=False)
    return _Pattern(rx, reason) if rx else None


def client_domain(client: dict) -> str:
    website = ((client.get("metadata") or {}).get("website") or "").strip()
    if not website:
        return ""
    if "://" not in website:
        website = "https://" + website
    try:
        host = (urlsplit(website).hostname or "").lower()
    except ValueError:
        return ""
    host = host[4:] if host.startswith("www.") else host
    return host if "." in host else ""


def client_feed_settings(client: dict) -> dict:
    meta = client.get("metadata") or {}
    raw = meta.get("news_feeds") if isinstance(meta, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    aliases = raw.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [a for a in aliases.split(",")]
    custom = raw.get("custom") or []
    return {
        "search": raw.get("search"),       # None = org default
        "aliases": [str(a).strip()[:80] for a in aliases if str(a).strip()][:MAX_ALIASES_PER_CLIENT],
        "custom": [c for c in custom if isinstance(c, dict) and c.get("url")][:MAX_CUSTOM_FEEDS_PER_CLIENT],
    }


class ClientMatcher:
    """Finds which of an org's clients a headline is about.

    Word-boundary phrase matching on the full name, the name without its legal
    form, and user-entered aliases; plus the client's own web domain in the
    article link. Short and generic names get stricter rules (see
    `_patterns_for`) so 'Energy' or 'sap' in a sentence is not a client."""

    def __init__(self, clients: Iterable[dict]):
        self.entries: list[tuple[dict, list[_Pattern], str]] = []
        for c in clients:
            if not c or not c.get("id") or not c.get("name"):
                continue
            pats: list[_Pattern] = []
            seen: set[str] = set()
            full = re.sub(r"\s+", " ", str(c["name"]).strip())
            for phrase, reason, user_given, derived in (
                [(full, "name", False, False), (core_name(full), "name", False, True)]
                + [(a, "alias", True, False) for a in client_feed_settings(c)["aliases"]]
            ):
                key = phrase.lower()
                if not phrase or key in seen:
                    continue
                seen.add(key)
                p = _patterns_for(phrase, reason, user_given=user_given, derived=derived)
                if p:
                    pats.append(p)
            self.entries.append((c, pats, client_domain(c)))

    def match(self, title: str, summary: str = "", link: str = "") -> list[ClientMatch]:
        out: list[ClientMatch] = []
        host = ""
        try:
            host = (urlsplit(link).hostname or "").lower() if link else ""
        except ValueError:
            host = ""
        host = host[4:] if host.startswith("www.") else host
        for c, pats, domain in self.entries:
            found: Optional[ClientMatch] = None
            if domain and host and (host == domain or host.endswith("." + domain)):
                found = ClientMatch(c["id"], c["name"], "own domain", True)
            if not found:
                for p in pats:
                    if p.regex.search(title or ""):
                        found = ClientMatch(c["id"], c["name"], f"{p.reason} in headline", True)
                        break
            if not found:
                for p in pats:
                    if not p.title_only and summary and p.regex.search(summary):
                        found = ClientMatch(c["id"], c["name"], f"{p.reason} in summary", False)
                        break
            if found:
                out.append(found)
        return out


# ---------------------------------------------------------------------------
# Feed sources
# ---------------------------------------------------------------------------

@dataclass
class FeedSpec:
    url: str
    label: str
    kind: str                         # generic | client_search | client_custom
    client_id: Optional[int] = None
    client_name: str = ""

    @property
    def key(self) -> str:
        return feed_key(self.url)


def feed_key(url: str) -> str:
    return hashlib.sha1((url or "").strip().encode("utf-8")).hexdigest()[:16]


def search_terms(client: dict) -> list[str]:
    name = re.sub(r"\s+", " ", str(client.get("name") or "")).strip()
    core = core_name(name) or name
    terms = [core]
    for alias in client_feed_settings(client)["aliases"]:
        if alias.lower() not in {t.lower() for t in terms} and len(alias) >= 3:
            terms.append(alias)
    return terms[:3]


def search_feed_url(client: dict, engine: str = "google", locale: str = "de-DE") -> str:
    """Google News / Bing News RSS search for a client's name (and aliases)."""
    terms = search_terms(client)
    if not terms or engine not in ("google", "bing"):
        return ""
    query = " OR ".join('"' + t.replace('"', "") + '"' for t in terms)
    hl, gl, ceid, setlang, cc = SEARCH_LOCALES.get(locale) or SEARCH_LOCALES["de-DE"]
    if engine == "bing":
        return f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&setlang={setlang}&cc={cc}"
    return f"https://news.google.com/rss/search?q={quote_plus(query)}&hl={hl}&gl={gl}&ceid={ceid}"


def normalize_options(raw: Optional[dict]) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_OPTIONS)
    if raw.get("engine") in SEARCH_ENGINES:
        out["engine"] = raw["engine"]
    if raw.get("locale") in SEARCH_LOCALES:
        out["locale"] = raw["locale"]
    for k in ("client_search_default", "escalate"):
        if k in raw:
            out[k] = bool(raw[k])
    try:
        out["max_age_days"] = max(1, min(int(raw.get("max_age_days", out["max_age_days"])), 365))
    except (TypeError, ValueError):
        pass
    return out


def load_config(settings: dict) -> dict:
    """The org's feed config from orgs.settings, with defaults until first save."""
    cfg = settings.get("news_feeds") if isinstance(settings, dict) else None
    cfg = cfg if isinstance(cfg, dict) else {}
    generic = cfg.get("generic")
    if not isinstance(generic, list) or (not generic and not cfg.get("seeded")):
        generic = [{**f, "enabled": True} for f in DEFAULT_FEEDS]
    clean = []
    for f in generic:
        if isinstance(f, dict) and _http_url(f.get("url")):
            clean.append({"url": f["url"].strip(), "label": str(f.get("label") or f["url"]).strip()[:80],
                          "enabled": f.get("enabled", True) is not False})
    return {"generic": clean[:MAX_GENERIC_FEEDS], "options": normalize_options(cfg.get("options"))}


def build_feed_specs(cfg: dict, clients: list[dict]) -> list[FeedSpec]:
    specs: list[FeedSpec] = []
    seen: set[str] = set()

    def add(spec: FeedSpec):
        if spec.url and spec.key not in seen:
            seen.add(spec.key)
            specs.append(spec)

    for f in cfg["generic"]:
        if f.get("enabled", True):
            add(FeedSpec(f["url"], f.get("label") or f["url"], "generic"))
    opts = cfg["options"]
    for c in clients:
        s = client_feed_settings(c)
        for f in s["custom"]:
            url = _http_url(f.get("url"))
            if url:
                add(FeedSpec(url, str(f.get("label") or c["name"])[:80], "client_custom", c["id"], c["name"]))
        wanted = s["search"] if s["search"] is not None else opts["client_search_default"]
        if wanted and opts["engine"] != "off":
            url = search_feed_url(c, opts["engine"], opts["locale"])
            if url:
                label = f"{'Google' if opts['engine'] == 'google' else 'Bing'} News: {c['name']}"
                add(FeedSpec(url, label, "client_search", c["id"], c["name"]))
    return specs


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

@dataclass
class FetchResult:
    status: int                       # 200, 304, …
    body: bytes = b""
    etag: str = ""
    last_modified: str = ""
    url: str = ""


Fetcher = Callable[..., Awaitable[FetchResult]]


async def http_fetch(url: str, *, etag: str = "", last_modified: str = "",
                     timeout: float = FETCH_TIMEOUT, max_bytes: int = MAX_FEED_BYTES) -> FetchResult:
    """GET a feed through the SSRF guard: every hop is checked, the body is
    streamed and cut off at `max_bytes`, the whole fetch is time-boxed."""
    import httpx

    headers = {"User-Agent": USER_AGENT, "Accept": ACCEPT}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    async def _go() -> FetchResult:
        current = url
        async with httpx.AsyncClient(timeout=timeout, headers=headers) as http:
            for _ in range(netguard.MAX_REDIRECTS + 1):
                await netguard.acheck_public_url(current)
                async with http.stream("GET", current, follow_redirects=False) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        current = urljoin(current, resp.headers["location"])
                        continue
                    if resp.status_code == 304:
                        return FetchResult(304, b"", etag, last_modified, current)
                    if resp.status_code != 200:
                        raise FeedError(f"HTTP {resp.status_code}")
                    declared = resp.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise FeedError(f"feed larger than {max_bytes // 1024} KB")
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise FeedError(f"feed larger than {max_bytes // 1024} KB")
                    return FetchResult(200, bytes(buf), resp.headers.get("etag", ""),
                                       resp.headers.get("last-modified", ""), current)
        raise FeedError("too many redirects")

    try:
        return await asyncio.wait_for(_go(), timeout=timeout + 5)
    except netguard.BlockedURLError as exc:
        raise FeedError(str(exc)) from None
    except asyncio.TimeoutError:
        raise FeedError("timed out") from None
    except FeedError:
        raise
    except Exception as exc:                       # httpx errors, decoding, …
        raise FeedError(f"{type(exc).__name__}: {str(exc)[:160]}") from None


# ---------------------------------------------------------------------------
# Storing
# ---------------------------------------------------------------------------

def _db():
    import context
    return context.db_module


def item_doc_id(item: FeedItem) -> str:
    basis = canonical_url(item.link) if item.link else (item.guid or item.title)
    return "news-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:24]


def item_content(item: FeedItem, publisher: str) -> str:
    """Document body: the summary plus a Sources section (house rule)."""
    label = (publisher or urlsplit(item.link).hostname or "source").replace("[", "(").replace("]", ")")
    body = item.summary or ""
    return f"{body}\n\n## Sources\n- [{label}]({item.link})".strip()


@dataclass
class IngestStats:
    seen: int = 0
    new: int = 0
    duplicates: int = 0
    too_old: int = 0
    linked: int = 0            # client links added (new + existing items)
    strong_new: list = field(default_factory=list)   # [(doc_id, title, link, [ClientMatch])] for escalation


async def store_items(org_id: int, spec: FeedSpec, items: list[FeedItem], matcher: ClientMatcher,
                      *, max_age_days: int = 30, now: Optional[datetime] = None) -> IngestStats:
    """Dedupe, match and store one feed's items for one org."""
    db = _db()
    now = now or datetime.now(timezone.utc)
    stats = IngestStats(seen=len(items))
    oldest = now - timedelta(days=max_age_days)

    prepared = []
    batch_ids: set[str] = set()
    for it in items:
        published = it.published or now
        if published > now + timedelta(hours=6):   # clock-skewed or bogus future dates
            published = now
        if published < oldest:
            stats.too_old += 1
            continue
        publisher = it.source or (spec.label if spec.kind != "client_search" else "") or \
            (urlsplit(it.link).hostname or "").removeprefix("www.")
        doc_id = item_doc_id(it)
        if doc_id in batch_ids:
            stats.duplicates += 1
            continue
        batch_ids.add(doc_id)
        tkey = title_key(it.title, publisher)
        matches = matcher.match(it.title, it.summary, it.link)
        if spec.client_id and not any(m.client_id == spec.client_id for m in matches):
            # a client's own search/custom feed is about that client even when
            # the snippet doesn't spell the name out
            matches.append(ClientMatch(spec.client_id, spec.client_name, "client feed",
                                       spec.kind == "client_custom"))
        prepared.append((it, published, publisher, doc_id, tkey, matches))

    if not prepared:
        return stats

    existing = await db.news_lookup(
        org_id, [p[3] for p in prepared], [p[4] for p in prepared if p[4]],
        since=now - timedelta(days=3),
    )
    by_doc = existing.get("by_doc_id", {})
    by_title = existing.get("by_title_key", {})

    for it, published, publisher, doc_id, tkey, matches in prepared:
        hit = by_doc.get(doc_id) or (by_title.get(tkey) if tkey else None)
        client_ids = [m.client_id for m in matches]
        if hit:
            stats.duplicates += 1
            missing = [cid for cid in client_ids if cid not in set(hit.get("client_ids") or [])]
            if missing:
                ms = [m for m in matches if m.client_id in missing]
                added = await db.news_add_clients(
                    org_id, hit["id"], [m.client_id for m in ms],
                    [{"client_id": m.client_id, "reason": m.reason, "strong": m.strong} for m in ms],
                )
                stats.linked += added
                hit["client_ids"] = list(hit.get("client_ids") or []) + missing
            continue
        meta = {
            "url": it.link,
            "canonical_url": canonical_url(it.link),
            "guid": it.guid,
            "source": publisher[:80],
            "feed_url": spec.url,
            "feed_label": spec.label,
            "feed_kind": spec.kind,
            "published_at": iso_utc(published),
            "published_known": it.published is not None,
            "fetched_at": iso_utc(now),
            "summary": it.summary,
            "author": it.author,
            "categories": it.categories,
            "title_key": tkey,
            "client_ids": client_ids,
            "client_names": [m.name for m in matches],
            "matches": [{"client_id": m.client_id, "reason": m.reason, "strong": m.strong} for m in matches],
            "scope": "client" if matches else "org",
            "read_by": [],
        }
        new_id = await db.news_insert(org_id, doc_id, it.title, item_content(it, publisher), meta, client_ids)
        if not new_id:
            stats.duplicates += 1
            continue
        stats.new += 1
        stats.linked += len(client_ids)
        by_doc[doc_id] = {"id": new_id, "client_ids": client_ids}
        if tkey:
            by_title[tkey] = by_doc[doc_id]
        strong = [m for m in matches if m.strong]
        if strong:
            stats.strong_new.append((doc_id, it.title, it.link, it.summary, publisher, strong))
    return stats


# ---------------------------------------------------------------------------
# Escalation (optional, LLM): strong client matches → existing signal pipeline
# ---------------------------------------------------------------------------

def _parse_json_list(text: str) -> list:
    import json
    s = (text or "").strip()
    m = re.search(r"\[[\s\S]*\]", s)
    if not m:
        return []
    try:
        val = json.loads(m.group(0))
    except ValueError:
        return []
    return val if isinstance(val, list) else []


async def llm_ready(org_id: int) -> bool:
    try:
        from routers.org_settings import _llm_readiness
        return bool((await _llm_readiness(org_id)).get("llm_ready"))
    except Exception:
        return False


async def escalate(org_id: int, candidates: list, *, complete=None) -> int:
    """Rate the strongest client-matched headlines with one LLM call and write a
    `signal` for each that matters (relevance >= 3). Never raises: no LLM, a
    failed call or bad JSON simply means no signals this run."""
    if not candidates:
        return 0
    db = _db()
    batch = candidates[:MAX_ESCALATIONS_PER_RUN]
    lines = []
    for i, (doc_id, title, link, summary, publisher, matches) in enumerate(batch, 1):
        names = ", ".join(sorted({m.name for m in matches}))
        lines.append(f"{i}. CLIENT: {names}\n   HEADLINE: {title}\n   SOURCE: {publisher}\n"
                     f"   SNIPPET: {(summary or '')[:300]}")
    prompt = (
        "You triage news headlines for a B2B sales team. For each numbered item decide how relevant "
        "it is for selling to the named client (1 = irrelevant/noise, 3 = worth knowing, 5 = act now: "
        "leadership change, M&A, funding, big contract, restructuring, new site, regulatory trouble). "
        "Also say what kind of signal it is: pain_point, opportunity, risk or news. If the headline is "
        "about a different company that merely shares the name, give relevance 1.\n"
        'Return STRICT JSON only: [{"n": <item number>, "relevance": 1-5, "signal_type": "...", '
        '"why": "<one sentence for the seller>"}]\n\n' + "\n".join(lines)
    )
    try:
        if complete is None:
            import llm
            reply = await llm.acomplete(prompt, role="triage", max_tokens=900, timeout=90,
                                        org_id=org_id, surface="news_feeds")
        else:
            reply = await complete(prompt)
        rated = _parse_json_list(reply)
    except Exception as exc:
        logger.info("news escalation skipped for org %s: %s", org_id, exc)
        return 0

    written = 0
    for r in rated:
        if not isinstance(r, dict):
            continue
        try:
            n = int(r.get("n"))
            rel = int(r.get("relevance"))
        except (TypeError, ValueError):
            continue
        if not 1 <= n <= len(batch) or rel < ESCALATE_MIN_RELEVANCE:
            continue
        doc_id, title, link, summary, publisher, matches = batch[n - 1]
        stype = str(r.get("signal_type") or "news").strip().lower()
        if stype not in ("pain_point", "opportunity", "risk", "news"):
            stype = "news"
        why = strip_html(str(r.get("why") or ""), 400)
        for m in matches:
            sig_id = await db.index_document(
                org_id=org_id,
                doc_id=f"newsfeed-signal-{doc_id}-{m.client_id}",
                doc_type="signal",
                title=title,
                content=f"{why or title}\n\n## Sources\n- [{publisher or 'article'}]({link})",
                metadata={
                    "signal_type": stype,
                    "relevance_score": max(1, min(rel, 5)),
                    "source_url": link,
                    "subject": m.name,
                    "evidence": (summary or "")[:300],
                    "from_feed": True,
                    "news_doc_id": doc_id,
                },
                embedding=[],
                source="agent",
            )
            if sig_id and sig_id > 0:
                await db.link_document(sig_id, "client", m.client_id)
                written += 1
        await db.news_mark_escalated(org_id, doc_id, rel, stype)
    return written


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

_org_locks: dict[int, asyncio.Lock] = {}
_last_manual: dict[int, float] = {}
last_summary: dict[int, dict] = {}


def is_running(org_id: int) -> bool:
    lock = _org_locks.get(org_id)
    return bool(lock and lock.locked())


def _due(spec: FeedSpec, state: dict, now: datetime, force: bool) -> bool:
    st = state.get(spec.key) or {}
    last = parse_date(st.get("last_fetched_at"))
    if not last:
        return True
    interval = MIN_INTERVAL_MIN.get(spec.kind, 30)
    errors = int(st.get("consecutive_errors") or 0)
    if force:
        interval = 2           # a manual refresh still never hammers one feed
    elif errors:
        interval = min(interval * (2 ** min(errors, 6)), 24 * 60)
    return now - last >= timedelta(minutes=interval)


def _select(specs: list[FeedSpec], state: dict, now: datetime, force: bool,
            max_feeds: int) -> list[FeedSpec]:
    due = [s for s in specs if _due(s, state, now, force)]
    # generic feeds first, then client feeds least-recently fetched first
    def order(s: FeedSpec):
        last = (state.get(s.key) or {}).get("last_fetched_at") or ""
        return (0 if s.kind == "generic" else 1, last)
    due.sort(key=order)
    return due[:max_feeds]


async def _fetch_all(specs: list[FeedSpec], state: dict, fetcher: Fetcher,
                     host_delay: float) -> dict[str, object]:
    """Fetch selected feeds: hosts in parallel (bounded), one host serially."""
    by_host: dict[str, list[FeedSpec]] = {}
    for s in specs:
        by_host.setdefault((urlsplit(s.url).hostname or "").lower(), []).append(s)
    sem = asyncio.Semaphore(HOST_CONCURRENCY)
    results: dict[str, object] = {}

    async def run_host(group: list[FeedSpec]):
        async with sem:
            for i, s in enumerate(group):
                if i and host_delay:
                    await asyncio.sleep(host_delay)
                st = state.get(s.key) or {}
                try:
                    results[s.key] = await fetcher(s.url, etag=st.get("etag") or "",
                                                   last_modified=st.get("last_modified") or "")
                except FeedError as exc:
                    results[s.key] = exc
                except Exception as exc:          # an injected fetcher may raise anything
                    results[s.key] = FeedError(f"{type(exc).__name__}: {str(exc)[:160]}")

    await asyncio.gather(*(run_host(g) for g in by_host.values()))
    return results


async def run_news_feeds(org_id: int, *, fetcher: Optional[Fetcher] = None, force: bool = False,
                         specs: Optional[list[FeedSpec]] = None, max_feeds: int = MAX_FEEDS_PER_RUN,
                         host_delay: float = HOST_DELAY_S, escalate_items: bool = True,
                         complete=None, now: Optional[datetime] = None) -> dict:
    """One ingestion pass for one org. Never raises for a bad feed — each feed's
    outcome lands in `orgs.settings.news_feeds_state` and the returned summary.

    `specs` replaces the org's configured feeds for this run (the local-file
    ingest script); their fetch state is not saved."""
    db = _db()
    lock = _org_locks.setdefault(org_id, asyncio.Lock())
    if lock.locked():
        return {"skipped": "a news feed run is already in progress"}
    async with lock:
        started = time.monotonic()
        now = now or datetime.now(timezone.utc)
        settings = await db.get_org_settings(org_id)
        cfg = load_config(settings)
        state = dict(settings.get("news_feeds_state") or {})
        clients = await db.list_clients(org_id)
        override = specs is not None
        specs = list(specs) if override else build_feed_specs(cfg, clients)
        chosen = _select(specs, state, now, force or override, max_feeds)
        results = await _fetch_all(chosen, state, fetcher or http_fetch, host_delay)

        matcher = ClientMatcher(clients)
        summary = {"feeds_total": len(specs), "feeds_fetched": 0, "feeds_unchanged": 0,
                   "feeds_failed": 0, "items_seen": 0, "items_new": 0, "duplicates": 0,
                   "client_links": 0, "signals": 0, "errors": []}
        strong: list = []
        for s in chosen:
            res = results.get(s.key)
            st = dict(state.get(s.key) or {})
            st.update({"url": s.url, "label": s.label, "kind": s.kind,
                       "client_id": s.client_id, "last_fetched_at": iso_utc(now)})
            try:
                if isinstance(res, Exception) or res is None:
                    raise res or FeedError("no result")
                if res.status == 304:
                    summary["feeds_unchanged"] += 1
                    st.update({"last_status": "not modified", "last_error": "", "consecutive_errors": 0,
                               "last_new": 0})
                else:
                    parsed = parse_feed(res.body, base_url=res.url or s.url)
                    stats = await store_items(org_id, s, parsed.items, matcher,
                                              max_age_days=cfg["options"]["max_age_days"], now=now)
                    summary["feeds_fetched"] += 1
                    summary["items_seen"] += stats.seen
                    summary["items_new"] += stats.new
                    summary["duplicates"] += stats.duplicates
                    summary["client_links"] += stats.linked
                    strong.extend(stats.strong_new)
                    st.update({"last_status": "ok", "last_error": "", "consecutive_errors": 0,
                               "last_new": stats.new, "last_items": stats.seen,
                               "feed_title": parsed.title, "feed_format": parsed.kind,
                               "etag": res.etag[:200], "last_modified": res.last_modified[:100],
                               "last_ok_at": iso_utc(now)})
            except FeedError as exc:
                summary["feeds_failed"] += 1
                summary["errors"].append({"feed": s.label, "error": str(exc)[:200]})
                st.update({"last_status": "error", "last_error": str(exc)[:200],
                           "consecutive_errors": int(st.get("consecutive_errors") or 0) + 1})
            except Exception as exc:   # a DB hiccup on one feed must not end the run
                logger.warning("news feed %s failed for org %s: %s", s.url, org_id, exc)
                summary["feeds_failed"] += 1
                summary["errors"].append({"feed": s.label, "error": f"internal: {type(exc).__name__}"})
                st.update({"last_status": "error", "last_error": f"internal: {type(exc).__name__}",
                           "consecutive_errors": int(st.get("consecutive_errors") or 0) + 1})
            state[s.key] = st

        if not override:
            # forget state for feeds that no longer exist (removed client, edited list)
            live = {s.key for s in specs}
            state = {k: v for k, v in state.items() if k in live}
            try:
                await db.update_org_settings(org_id, {"news_feeds_state": state})
            except Exception as exc:
                logger.warning("news feed state not saved for org %s: %s", org_id, exc)

        if escalate_items and strong and cfg["options"]["escalate"]:
            if complete is not None or await llm_ready(org_id):
                try:
                    summary["signals"] = await escalate(org_id, strong, complete=complete)
                except Exception as exc:          # degrade gracefully
                    logger.info("news escalation failed for org %s: %s", org_id, exc)

        summary["seconds"] = round(time.monotonic() - started, 2)
        summary["finished_at"] = iso_utc(datetime.now(timezone.utc))
        summary["summary"] = (f"{summary['feeds_fetched']} feed(s) read, {summary['items_new']} new item(s), "
                              f"{summary['client_links']} client link(s)"
                              + (f", {summary['feeds_failed']} failed" if summary["feeds_failed"] else ""))
        summary["errors"] = summary["errors"][:20]
        last_summary[org_id] = summary
        return summary


def manual_refresh_allowed(org_id: int) -> tuple[bool, int]:
    """Per-org cooldown for the admin 'refresh now' button."""
    last = _last_manual.get(org_id, 0.0)
    wait = int(MANUAL_REFRESH_COOLDOWN_S - (time.monotonic() - last))
    if last and wait > 0:
        return False, wait
    _last_manual[org_id] = time.monotonic()
    return True, 0


async def test_feed(url: str, clients: list[dict], *, fetcher: Optional[Fetcher] = None) -> dict:
    """Fetch and parse one feed without storing anything (the editor's Test button)."""
    try:
        res = await (fetcher or http_fetch)(url)
        if res.status != 200:
            raise FeedError(f"HTTP {res.status}")
        parsed = parse_feed(res.body, base_url=res.url or url)
    except FeedError as exc:
        return {"ok": False, "error": str(exc)[:300]}
    matcher = ClientMatcher(clients)
    sample = []
    for it in parsed.items[:6]:
        sample.append({
            "title": it.title, "url": it.link, "source": it.source,
            "published_at": iso_utc(it.published) if it.published else None,
            "clients": [m.name for m in matcher.match(it.title, it.summary, it.link)],
        })
    return {"ok": True, "format": parsed.kind, "title": parsed.title, "items": len(parsed.items),
            "sample": sample}
