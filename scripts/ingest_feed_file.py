#!/usr/bin/env python3
"""
Ingest a local RSS/Atom/RDF file into a workspace through the real news-feed
path (newsfeeds.run_news_feeds: parse → dedupe → match clients → store) — for
demos, screenshots and offline development, where the feed hosts can't be reached.

  python scripts/ingest_feed_file.py tests/fixtures/feeds/demo_wirtschaft.xml
  python scripts/ingest_feed_file.py tests/fixtures/feeds/demo_tech.xml --label "Tech Wire"
  python scripts/ingest_feed_file.py tests/fixtures/feeds/google_news.xml \\
         --client "Northwind Logistics" --kind client_search
  python scripts/ingest_feed_file.py FILE --org acme-sales --keep-dates

Only the fetch is replaced (the file instead of HTTP); everything after it is
the code the hourly heartbeat runs. By default the item dates are shifted so the
newest item is a few minutes old — fixture dates would otherwise fall outside the
max-age window. Nothing is sent anywhere; no LLM is called unless --escalate.

Database: DATABASE_URL, else db_url in config.yaml.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import asyncpg  # noqa: E402
import yaml     # noqa: E402

_DATE_TAGS = re.compile(
    rb"(<(?P<tag>pubDate|published|updated|dc:date|date)>)(?P<val>[^<]+)(</(?P=tag)>)")


def load_db_url() -> str:
    if url := os.environ.get("DATABASE_URL"):
        return url
    with open(Path(__file__).resolve().parent.parent / "config.yaml") as f:
        return (yaml.safe_load(f) or {}).get("db_url", "")


def restamp(data: bytes, newest_age: timedelta = timedelta(minutes=8)) -> bytes:
    """Shift every date in the feed by the same amount so the newest is recent."""
    import newsfeeds as nf
    found = [nf.parse_date(m.group("val").decode("utf-8", "replace")) for m in _DATE_TAGS.finditer(data)]
    found = [d for d in found if d]
    if not found:
        return data
    shift = (datetime.now(timezone.utc) - newest_age) - max(found)

    def sub(m):
        dt = nf.parse_date(m.group("val").decode("utf-8", "replace"))
        if not dt:
            return m.group(0)
        dt = dt + shift
        if m.group("tag") == b"pubDate":
            val = format_datetime(dt.astimezone(timezone.utc), usegmt=True)
        else:
            val = nf.iso_utc(dt)
        return m.group(1) + val.encode() + m.group(4)
    return _DATE_TAGS.sub(sub, data)


async def main(args) -> None:
    import context
    import db
    import newsfeeds as nf

    path = Path(args.file)
    data = path.read_bytes()
    if not args.keep_dates:
        data = restamp(data)

    url = load_db_url()
    if not url:
        raise SystemExit("No database URL — set DATABASE_URL or db_url in config.yaml.")
    db._pool = await asyncpg.create_pool(url, min_size=1, max_size=4, init=db._init_conn)
    context.db_module = db
    try:
        org = await db._pool.fetchrow("SELECT id, name FROM orgs WHERE slug = $1", args.org)
        if not org:
            raise SystemExit(f"No org with slug '{args.org}'.")
        org_id = org["id"]
        client_id, client_name = None, ""
        if args.client:
            c = await db.get_client(org_id, args.client)
            if not c:
                raise SystemExit(f"No client '{args.client}' in org '{args.org}'.")
            client_id, client_name = c["id"], c["name"]
        kind = args.kind or ("client_custom" if client_id else "generic")
        label = args.label or (f"Google News: {client_name}" if kind == "client_search" else path.stem)
        spec = nf.FeedSpec(url=f"file:{path.name}", label=label, kind=kind,
                           client_id=client_id, client_name=client_name)

        async def file_fetcher(_url, etag="", last_modified=""):
            return nf.FetchResult(200, data, "", "", spec.url)

        summary = await nf.run_news_feeds(org_id, fetcher=file_fetcher, specs=[spec], host_delay=0,
                                          escalate_items=args.escalate)
        print(f"{path.name} → org '{args.org}' (id {org_id}): {summary.get('summary')}")
        for err in summary.get("errors") or []:
            print(f"  error: {err['feed']}: {err['error']}")
    finally:
        await db._pool.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Ingest a local news feed file (same path as the live fetch).")
    p.add_argument("file", help="RSS 2.0, Atom or RSS 1.0 (RDF) file")
    p.add_argument("--org", default="demo", help="org slug (default: demo)")
    p.add_argument("--label", help="feed label shown with each item")
    p.add_argument("--client", help="treat the file as this client's feed (links every item to it)")
    p.add_argument("--kind", choices=["generic", "client_search", "client_custom"],
                   help="feed kind (default: generic, or client_custom with --client)")
    p.add_argument("--keep-dates", action="store_true", help="keep the file's dates instead of shifting them")
    p.add_argument("--escalate", action="store_true", help="let an LLM turn strong matches into signals")
    asyncio.run(main(p.parse_args()))
