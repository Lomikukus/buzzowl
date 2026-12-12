"""
tests/test_newsfeeds_pg.py — the news-item SQL in db.py against a real Postgres.

Skipped unless BUZZOWL_TEST_PG_URL points at a migrated Buzzowl database (v11+).
Creates two throw-away orgs, ingests fixture feeds into both through
newsfeeds.run_news_feeds, checks tenant isolation, read state, client links,
dedupe and the retention delete (DB-wide, cutoff 399 days), then removes both
orgs (cascade).

  BUZZOWL_TEST_PG_URL=postgresql://user:pw@host:5432/buzzowl_dev pytest tests/test_newsfeeds_pg.py
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PG_URL = os.environ.get("BUZZOWL_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(not PG_URL, reason="BUZZOWL_TEST_PG_URL not set")

FIX = Path(__file__).parent / "fixtures" / "feeds"


def test_news_sql_round_trip(monkeypatch):
    asyncio.run(_round_trip(monkeypatch))


async def _round_trip(monkeypatch):
    import asyncpg
    import context
    import db
    import newsfeeds as nf

    pool = await asyncpg.create_pool(PG_URL, min_size=1, max_size=4, init=db._init_conn)
    monkeypatch.setattr(db, "_pool", pool)
    monkeypatch.setattr(context, "db_module", db)
    tag = uuid.uuid4().hex[:8]
    orgs = []
    try:
        for n in (1, 2):
            orgs.append(await pool.fetchval(
                "INSERT INTO orgs (name, slug) VALUES ($1, $2) RETURNING id", f"news-test-{tag}-{n}",
                f"news-test-{tag}-{n}"))
        a, b = orgs
        cid = {}
        for org in orgs:
            for name in ("Northwind Logistics", "Meridian Health"):
                cid[(org, name)] = await pool.fetchval(
                    "INSERT INTO clients (org_id, name, metadata) VALUES ($1, $2, $3) RETURNING id",
                    org, name, {"news_feeds": {"search": False}})

        async def fetch(url, etag="", last_modified=""):
            return nf.FetchResult(200, (FIX / url.split(":", 1)[1]).read_bytes(), "", "", url)

        now = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
        specs = [nf.FeedSpec("file:rss2.xml", "Wirtschaft", "generic"),
                 nf.FeedSpec("file:atom.xml", "Tech", "generic")]
        s1 = await nf.run_news_feeds(a, fetcher=fetch, specs=specs, host_delay=0, now=now,
                                     escalate_items=False)
        assert s1["items_new"] == 5 and s1["feeds_failed"] == 0, s1
        # org b only reads the RSS feed
        await nf.run_news_feeds(b, fetcher=fetch, specs=specs[:1], host_delay=0, now=now,
                                escalate_items=False)

        items_a = await db.list_news_items(a, user_id=1)
        items_b = await db.list_news_items(b, user_id=1)
        assert len(items_a) == 5 and len(items_b) == 3
        assert {i["doc_id"] for i in items_a} >= {i["doc_id"] for i in items_b}   # same URLs …
        assert not {i["id"] for i in items_a} & {i["id"] for i in items_b}        # … separate rows
        hub_a = next(i for i in items_a if "planning hub" in i["title"])
        hub_b = next(i for i in items_b if "planning hub" in i["title"])
        assert hub_a["clients"] == [{"id": cid[(a, "Northwind Logistics")], "name": "Northwind Logistics"}]
        assert hub_b["clients"] == [{"id": cid[(b, "Northwind Logistics")], "name": "Northwind Logistics"}]

        # client filter cannot reach across orgs
        assert await db.list_news_items(b, client_id=cid[(a, "Meridian Health")]) == []
        only = await db.list_news_items(a, client_id=cid[(a, "Meridian Health")])
        assert [i["title"] for i in only] == ["Meridian Health picks a new patient portal vendor"]
        # ordering, time window, scope
        pubs = [i["metadata"]["published_at"] for i in items_a]
        assert pubs == sorted(pubs, reverse=True)
        assert all(i["metadata"]["published_at"] >= "2026-12-11"
                   for i in await db.list_news_items(a, since="2026-12-11T00:00:00Z"))
        assert all(not i["clients"] for i in await db.list_news_items(a, scope="org"))

        # dedupe on a second pass, links added to an existing item stay in-org
        s2 = await nf.run_news_feeds(a, fetcher=fetch, specs=specs, host_delay=0, now=now,
                                     escalate_items=False)
        assert s2["items_new"] == 0
        foreign = cid[(b, "Meridian Health")]
        assert await db.news_add_clients(a, hub_a["id"], [foreign], []) == 0
        assert await db.news_add_clients(b, hub_a["id"], [foreign], []) == 0       # not b's document
        added = await db.news_add_clients(a, hub_a["id"], [cid[(a, "Meridian Health")]],
                                          [{"client_id": cid[(a, "Meridian Health")], "reason": "test"}])
        assert added == 1
        row = await db.get_document_by_int_id(a, hub_a["id"])
        assert sorted(row["metadata"]["client_ids"]) == sorted(
            [cid[(a, "Northwind Logistics")], cid[(a, "Meridian Health")]])

        # read state is per user and per org
        assert await db.mark_news_read(a, 7, [hub_a["doc_id"]]) == 1
        assert await db.mark_news_read(a, 7, [hub_a["doc_id"]]) == 0
        assert next(i for i in await db.list_news_items(a, user_id=7) if i["id"] == hub_a["id"])["is_read"]
        assert not next(i for i in await db.list_news_items(a, user_id=8) if i["id"] == hub_a["id"])["is_read"]
        assert not next(i for i in await db.list_news_items(b, user_id=7) if i["id"] == hub_b["id"])["is_read"]
        assert len(await db.list_news_items(a, user_id=7, unread_only=True)) == 4

        # client document lists leave feed items out
        assert await db.list_documents(a, client_id=cid[(a, "Northwind Logistics")]) == []

        # retention: kept (escalated) rows survive, the rest of these orgs' rows go
        await db.news_mark_escalated(a, hub_a["doc_id"], 4, "opportunity")
        await pool.execute("UPDATE documents SET created_at = NOW() - interval '400 days' "
                           "WHERE org_id = ANY($1::bigint[]) AND type = 'news_item'", orgs)
        await db.delete_news_items_before(datetime.now(timezone.utc) - timedelta(days=399))
        left = await pool.fetch("SELECT org_id, doc_id FROM documents WHERE org_id = ANY($1::bigint[]) "
                                "AND type = 'news_item'", orgs)
        assert [(r["org_id"], r["doc_id"]) for r in left] == [(a, hub_a["doc_id"])]
    finally:
        if orgs:
            await pool.execute("DELETE FROM orgs WHERE id = ANY($1::bigint[])", orgs)
        await pool.close()
