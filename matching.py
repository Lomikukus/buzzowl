"""
matching.py — the evidence a product–client match is written from.

A match used to start with a second web-research run per client (100+ tool
calls) that mostly re-found what the summary and news runs had just stored.
Now it is retrieval: for every seller product, pull the client's stored
documents that speak to that product (full-text, plus vectors when the install
has embeddings), add the latest summary and news report, and hand that to the
one model call that writes the report.

Pure helpers here; the SQL is `db.search_client_evidence` / `db.latest_client_docs`.
"""

from __future__ import annotations

import re
from typing import Optional

# What counts as stored evidence about a client. Reports that are themselves
# derived from this evidence (client_brief, match_report) are left out, so a
# match never cites an earlier match.
EVIDENCE_TYPES = ("finding", "signal", "note", "meeting", "jobs")
REPORT_TYPES = ("research", "osint")

PER_PRODUCT = 5          # evidence documents retrieved per product
RECENT_SIGNALS = 6       # newest signals added regardless of product, so news is never missed
EXCERPT_CHARS = 900      # per evidence document
REPORT_CHARS = 7000      # per summary / news report
MAX_EVIDENCE = 40        # documents in one match input

_STOPWORDS = frozenset("""
a about across all also an and any are as at be been best between both but by can company companies
customer customers data each enables enable ensure for from has have help helps how in including into is
it its key more most new of on one or other our over platform product products provide provides real
solution solutions service services software such support supports than that the their them these they
this through time to tool tools use used using via what when which while with within without your
general management based across enterprise business
""".split())


def product_terms(product: dict, seller_words: tuple = ()) -> list[str]:
    """Search words for one product: what it is and what it is for — not the
    seller's own brand, which appears nowhere in a client's documents."""
    features = product.get("key_features") or []
    if isinstance(features, str):
        features = [features]
    text = " ".join([
        str(product.get("name") or ""), str(product.get("category") or ""),
        str(product.get("description") or ""), " ".join(str(f) for f in features[:8]),
        str(product.get("target_customer") or ""),
    ]).lower()
    skip = _STOPWORDS | {w.lower() for w in seller_words}
    terms: list[str] = []
    for word in re.findall(r"[a-z][a-z0-9]{2,}", text):
        if word not in skip and word not in terms:
            terms.append(word)
    return terms[:28]


def or_tsquery(terms: list[str]) -> str:
    """'cloud | cost | kubernetes' for to_tsquery — any of the words may match."""
    clean = [t for t in (re.sub(r"[^a-z0-9]", "", str(t).lower()) for t in terms) if len(t) >= 3]
    return " | ".join(dict.fromkeys(clean))


def _excerpt(content: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", (content or "").strip())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = max(cut.rfind(". "), cut.rfind("\n"))
    return (cut[:stop + 1] if stop > limit * 0.6 else cut).rstrip() + " …"


def _line_date(row: dict) -> str:
    meta = row.get("metadata") or {}
    for key in ("event_date", "date", "published"):
        if isinstance(meta, dict) and meta.get(key):
            return str(meta[key])[:10]
    return str(row.get("created_at") or "")[:10]


def format_evidence(client_name: str, products: list[dict], reports: list[dict],
                    per_product: dict, recent: list[dict]) -> dict:
    """Assemble the match input.

    `per_product` maps product name → the rows retrieved for it. Every document
    appears once, numbered [E1]…, and each product lists the numbers retrieved
    for it. Returns {"text", "evidence_count", "report_count", "doc_ids"}.
    """
    numbered: dict[int, int] = {}      # document id → E-number
    rows: list[dict] = []

    def number(row: dict) -> Optional[int]:
        doc_id = int(row["id"])
        if doc_id not in numbered:
            if len(rows) >= MAX_EVIDENCE:
                return None
            rows.append(row)
            numbered[doc_id] = len(rows)
        return numbered[doc_id]

    # round-robin, so no product is starved when the cap is reached
    names = [p["name"] for p in products]
    refs: dict[str, list[int]] = {n: [] for n in names}
    for rank in range(PER_PRODUCT):
        for name in names:
            hits = per_product.get(name) or []
            if rank < len(hits):
                n = number(hits[rank])
                if n and n not in refs[name]:
                    refs[name].append(n)
    for row in recent:
        number(row)

    parts: list[str] = []
    for rep in reports:
        label = "GENERAL SUMMARY" if rep.get("type") == "research" else "NEWEST NEWS"
        parts.append(f"=== {label} of {client_name} (report of {_line_date(rep)}) ===\n"
                     f"{_excerpt(rep.get('content') or '', REPORT_CHARS)}")
    if rows:
        lines = [f"=== EVIDENCE ON FILE about {client_name} ({len(rows)} documents) ==="]
        for i, row in enumerate(rows, 1):
            url = (row.get("source_url") or "").strip()
            body = _excerpt(row.get("content") or "", EXCERPT_CHARS)
            lines.append(f"[E{i}] ({row.get('type')}, {_line_date(row)}) {row.get('title') or ''}\n{body}"
                         + (f"\nSource: {url}" if url and url not in body else ""))
        parts.append("\n\n".join(lines))
        index = ["=== EVIDENCE RETRIEVED PER PRODUCT ==="]
        for name in names:
            found = ", ".join(f"E{n}" for n in refs[name]) or "nothing on file matched this product"
            index.append(f"- {name}: {found}")
        parts.append("\n".join(index))
    return {
        "text": "\n\n".join(parts),
        "evidence_count": len(rows),
        "report_count": len(reports),
        "doc_ids": [int(r["id"]) for r in rows] + [int(r["id"]) for r in reports if r.get("id")],
    }


async def build_match_evidence(db, org_id: int, client: dict, products: list[dict],
                               seller_words: tuple = ()) -> dict:
    """Retrieve what is on file about `client` for each product. No web access,
    no model call — one embedding per product at most (none without an embeddings key)."""
    client_id = int(client["id"])
    reports = await db.latest_client_docs(org_id, client_id, REPORT_TYPES)
    per_product: dict = {}
    for product in products:
        terms = product_terms(product, seller_words)
        if not terms:
            continue
        embedding = None
        try:
            embedding = await db.embed_text(" ".join(terms)[:512]) or None
        except Exception:
            embedding = None            # degrade to full-text
        per_product[product["name"]] = await db.search_client_evidence(
            org_id, client_id, or_tsquery(terms), embedding, EVIDENCE_TYPES, PER_PRODUCT)
    recent = await db.recent_client_docs(org_id, client_id, ("signal",), RECENT_SIGNALS)
    return format_evidence(client["name"], products, reports, per_product, recent)
