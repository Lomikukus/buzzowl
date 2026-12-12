"""
News feed router — the news ticker and the Feed tab on /news (newsfeeds.py).

  GET  /api/news/items        newest feed items of the org (client / source / time filters)
  POST /api/news/items/read   mark items read for the current user
  GET  /api/news/feeds        feed configuration + per-feed fetch status
  PUT  /api/news/feeds        replace the configuration (admin)
  POST /api/news/feeds/test   fetch and parse one feed without storing (admin)
  POST /api/news/refresh      start an ingestion run now (admin, per-org cooldown)
  GET  /api/news/status       is a run in progress, and what did the last one do

Every query is scoped by the caller's org_id; a client id from the request is
looked up in that org before it is used. Feed text is untrusted — the API
returns it as plain strings and the pages render it with textContent.
"""

from __future__ import annotations

import asyncio
import ipaddress
from typing import Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import context
import netguard
import newsfeeds
from routers.auth import current_user

router = APIRouter()

_background: set = set()          # keep refresh tasks referenced until they finish


def _db():
    if not context.DB_AVAILABLE or context.db_module is None:
        raise HTTPException(status_code=503, detail="DB unavailable")
    return context.db_module


def _require_admin(user: dict) -> None:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")


def url_problem(url: str) -> Optional[str]:
    """Why a feed URL is refused at save time (no DNS here — every fetch is
    checked again, hop by hop, by netguard)."""
    if not newsfeeds._http_url(url):
        return "only absolute http(s) URLs are allowed"
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return netguard._blocked_reason(url)          # literal address: no DNS involved
    except ValueError:
        pass
    if host in netguard._BLOCKED_HOSTS or host.endswith(netguard._BLOCKED_SUFFIXES) or "." not in host:
        return "host is a local or internal name"
    return None


def _iso_param(value: Optional[str], name: str) -> Optional[str]:
    if not value:
        return None
    dt = newsfeeds.parse_date(value)
    if dt is None:
        raise HTTPException(status_code=400, detail=f"{name} must be an ISO date or timestamp")
    return newsfeeds.iso_utc(dt)


def _shape_item(row: dict) -> dict:
    meta = row.get("metadata") or {}
    url = newsfeeds._http_url(meta.get("url"))
    title = row.get("title") or ""
    source = meta.get("source") or ""
    if source and title.endswith(f" - {source}") and len(title) > len(source) + 12:
        title = title[: -len(source) - 3]          # aggregator headline: "Headline - Publisher"
    return {
        "doc_id": row["doc_id"],
        "title": title,
        "url": url,
        "source": meta.get("source") or "",
        "feed_label": meta.get("feed_label") or "",
        "feed_kind": meta.get("feed_kind") or "",
        "published_at": meta.get("published_at"),
        "summary": meta.get("summary") or "",
        "clients": [{"id": c.get("id"), "name": c.get("name")} for c in (row.get("clients") or [])
                    if isinstance(c, dict)],
        "match": [{"client_id": m.get("client_id"), "reason": m.get("reason"), "strong": bool(m.get("strong"))}
                  for m in (meta.get("matches") or []) if isinstance(m, dict)],
        "scope": meta.get("scope") or "org",
        "read": bool(row.get("is_read")),
        "escalated": meta.get("escalated") or None,
    }


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------

@router.get("/api/news/items")
async def list_items(
    client_id: Optional[int] = None,
    since: Optional[str] = None,
    before: Optional[str] = None,
    limit: int = 50,
    source: Optional[str] = None,
    scope: Optional[str] = None,
    unread: bool = False,
    sources: bool = False,
    user: dict = Depends(current_user),
):
    db = _db()
    org_id = user["org_id"]
    if client_id is not None and not await db.get_client_by_id(org_id, client_id):
        raise HTTPException(status_code=404, detail="Client not found")
    if scope not in (None, "", "client", "org"):
        raise HTTPException(status_code=400, detail="scope must be 'client' or 'org'")
    rows = await db.list_news_items(
        org_id, user_id=user.get("id"), client_id=client_id,
        since=_iso_param(since, "since"), before=_iso_param(before, "before"),
        source=(source or None), scope=(scope or None), unread_only=unread,
        limit=max(1, min(limit, 200)),
    )
    out = {"items": [_shape_item(r) for r in rows]}
    out["count"] = len(out["items"])
    if sources:
        out["sources"] = await db.news_sources(org_id)
    return out


class ReadBody(BaseModel):
    doc_ids: Optional[list[str]] = None
    all: bool = False


@router.post("/api/news/items/read")
async def mark_read(body: ReadBody, user: dict = Depends(current_user)):
    db = _db()
    if not body.all and not body.doc_ids:
        raise HTTPException(status_code=400, detail="doc_ids or all is required")
    ids = None if body.all else [str(d)[:80] for d in (body.doc_ids or [])][:500]
    n = await db.mark_news_read(user["org_id"], user["id"], ids)
    return {"ok": True, "marked": n}


# ---------------------------------------------------------------------------
# Feed configuration
# ---------------------------------------------------------------------------

def _status(state: dict, url: str) -> dict:
    st = state.get(newsfeeds.feed_key(url)) or {}
    return {k: st.get(k) for k in ("last_status", "last_error", "last_fetched_at", "last_ok_at",
                                   "last_new", "last_items", "feed_title", "feed_format")}


@router.get("/api/news/feeds")
async def get_feeds(user: dict = Depends(current_user)):
    db = _db()
    org_id = user["org_id"]
    settings = await db.get_org_settings(org_id)
    cfg = newsfeeds.load_config(settings)
    state = settings.get("news_feeds_state") or {}
    opts = cfg["options"]
    clients = []
    for c in await db.list_clients(org_id):
        s = newsfeeds.client_feed_settings(c)
        search_on = s["search"] if s["search"] is not None else opts["client_search_default"]
        search_url = newsfeeds.search_feed_url(c, opts["engine"], opts["locale"]) if opts["engine"] != "off" else ""
        clients.append({
            "id": c["id"], "name": c["name"],
            "search": bool(search_on), "search_explicit": s["search"] is not None,
            "search_url": search_url,
            "search_status": _status(state, search_url) if search_url else {},
            "aliases": s["aliases"],
            "custom": [{"url": f["url"], "label": f.get("label") or "", **{"status": _status(state, f["url"])}}
                       for f in s["custom"]],
        })
    return {
        "generic": [{**f, "status": _status(state, f["url"])} for f in cfg["generic"]],
        "defaults": newsfeeds.DEFAULT_FEEDS,
        "options": opts,
        "engines": list(newsfeeds.SEARCH_ENGINES),
        "locales": list(newsfeeds.SEARCH_LOCALES),
        "clients": clients,
        "running": newsfeeds.is_running(org_id),
        "last_run": newsfeeds.last_summary.get(org_id),
        "can_edit": user.get("role") == "admin",
    }


class FeedEntry(BaseModel):
    url: str
    label: Optional[str] = ""
    enabled: bool = True


class ClientFeedEntry(BaseModel):
    id: int
    search: Optional[bool] = None
    aliases: Optional[list[str]] = None
    custom: Optional[list[FeedEntry]] = None


class FeedsBody(BaseModel):
    generic: Optional[list[FeedEntry]] = None
    options: Optional[dict] = None
    clients: Optional[list[ClientFeedEntry]] = None


def _clean_feed(entry: FeedEntry) -> dict:
    url = (entry.url or "").strip()
    problem = url_problem(url)
    if problem:
        raise HTTPException(status_code=400, detail=f"{url[:120]}: {problem}")
    return {"url": url, "label": (entry.label or "").strip()[:80] or url[:80], "enabled": bool(entry.enabled)}


@router.put("/api/news/feeds")
async def put_feeds(body: FeedsBody, user: dict = Depends(current_user)):
    _require_admin(user)
    db = _db()
    org_id = user["org_id"]
    settings = await db.get_org_settings(org_id)
    current = settings.get("news_feeds") if isinstance(settings.get("news_feeds"), dict) else {}
    new_cfg = dict(current)

    if body.generic is not None:
        if len(body.generic) > newsfeeds.MAX_GENERIC_FEEDS:
            raise HTTPException(status_code=400, detail=f"at most {newsfeeds.MAX_GENERIC_FEEDS} feeds")
        seen, generic = set(), []
        for e in body.generic:
            f = _clean_feed(e)
            if f["url"] not in seen:
                seen.add(f["url"])
                generic.append(f)
        new_cfg["generic"] = generic
        new_cfg["seeded"] = True
    if body.options is not None:
        new_cfg["options"] = newsfeeds.normalize_options({**(current.get("options") or {}), **body.options})

    # validate every client entry before writing anything
    updates = []
    if body.clients:
        by_id = {c["id"]: c for c in await db.list_clients(org_id)}
        for ce in body.clients:
            client = by_id.get(ce.id)
            if not client:
                raise HTTPException(status_code=404, detail=f"client {ce.id} not found")
            prev = newsfeeds.client_feed_settings(client)
            block = {"search": prev["search"], "aliases": prev["aliases"], "custom": prev["custom"]}
            if ce.search is not None or "search" in ce.model_fields_set:
                block["search"] = ce.search
            if ce.aliases is not None:
                block["aliases"] = [a.strip()[:80] for a in ce.aliases if a and a.strip()][:newsfeeds.MAX_ALIASES_PER_CLIENT]
            if ce.custom is not None:
                if len(ce.custom) > newsfeeds.MAX_CUSTOM_FEEDS_PER_CLIENT:
                    raise HTTPException(status_code=400,
                                        detail=f"at most {newsfeeds.MAX_CUSTOM_FEEDS_PER_CLIENT} feeds per client")
                block["custom"] = [{"url": f["url"], "label": f["label"]} for f in map(_clean_feed, ce.custom)]
            updates.append((client["name"], block))

    if body.generic is not None or body.options is not None:
        await db.update_org_settings(org_id, {"news_feeds": new_cfg})
    for name, block in updates:
        await db.update_client_metadata(org_id, name, {"news_feeds": block})
    if updates:
        context.cache_clear(org_id)                    # /api/clients caches client metadata
    return await get_feeds(user)


class TestBody(BaseModel):
    url: str


@router.post("/api/news/feeds/test")
async def test_feed(body: TestBody, user: dict = Depends(current_user)):
    _require_admin(user)
    db = _db()
    url = (body.url or "").strip()
    problem = url_problem(url)
    if problem:
        return {"ok": False, "error": problem}
    clients = await db.list_clients(user["org_id"])
    return await newsfeeds.test_feed(url, clients)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

@router.post("/api/news/refresh")
async def refresh(user: dict = Depends(current_user)):
    _require_admin(user)
    _db()
    org_id = user["org_id"]
    if newsfeeds.is_running(org_id):
        return {"started": False, "running": True}
    ok, wait = newsfeeds.manual_refresh_allowed(org_id)
    if not ok:
        raise HTTPException(status_code=429, detail=f"Refreshed a moment ago — try again in {wait}s")

    async def _run():
        try:
            await newsfeeds.run_news_feeds(org_id, force=True)
        except Exception as exc:                 # logged, never raised into the loop
            newsfeeds.logger.warning("manual news refresh failed for org %s: %s", org_id, exc)

    task = asyncio.create_task(_run())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"started": True, "running": True}


@router.get("/api/news/status")
async def status(user: dict = Depends(current_user)):
    org_id = user["org_id"]
    return {"running": newsfeeds.is_running(org_id), "last_run": newsfeeds.last_summary.get(org_id)}
