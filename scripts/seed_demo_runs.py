#!/usr/bin/env python3
"""
Demo agent runs for the Agents timeline — a DEMO SEEDER, nothing here ran.

Writes agent_runs rows (and the documents they "wrote") in the shape the real
pipeline leaves behind, so the timeline has something to show on an install
without an agent service or an LLM key:

  * a new client (Kestrel Robotics): research + news (osint) in parallel, then
    the product match built from both reports (a merge);
  * the daily source_monitor sweep that found a change and fired a news run,
    which escalated into a match re-analysis;
  * a monitor heartbeat that queued research for a stale client;
  * an orchestrate run that called trigger_run, and the run it spawned;
  * a failed run, a cancelled run, a run waiting for a free slot;
  * a run that is executing right now, with its tool calls so far.

One run is two rows, as in production: the server's row (how it was started,
output.service_run_id) and the agent service's own row (trigger_type
'external_service'), which documents point at. Tool calls use the agent
service's format ({tool, args, result, ts}; tools.ts log()), slimmed as the
server stores them (routers/agents.py _clean_tool_call).

Every company, person and URL is invented (.example domains).

  python scripts/seed_demo_runs.py              # add the runs to org "demo"
  python scripts/seed_demo_runs.py --reset      # remove earlier demo runs first
  python scripts/seed_demo_runs.py --remove     # remove the demo runs and exit
  python scripts/seed_demo_runs.py --advance 3  # the running demo run makes 3 more
                                                # tool calls (to watch the page update)
  python scripts/seed_demo_runs.py --finish     # the running demo run finishes

Rows are marked output.demo_seed = true (documents: doc_id 'demo-run-…'), and
--reset / --remove delete only those, only in the org named by --org.
"""

import argparse
import asyncio
import json
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncpg
import yaml

NOW = datetime.now(timezone.utc)
SVC_URL = "http://agent-pi:8001"
NEW_CLIENT = "Kestrel Robotics"


def load_db_url() -> str:
    if url := os.environ.get("DATABASE_URL"):
        return url
    with open(Path(__file__).parent.parent / "config.yaml") as f:
        return (yaml.safe_load(f) or {}).get("db_url", "")


def ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


# ---------------------------------------------------------------------------
# tool-call builders (agent service format)
# ---------------------------------------------------------------------------

class Calls:
    """Accumulates tool calls with increasing timestamps from `start`."""

    def __init__(self, start: datetime, rng: random.Random):
        self.t = start
        self.rng = rng
        self.items: list[dict] = []

    def _add(self, tool: str, args: dict, result: str, gap: tuple = (6, 30)) -> dict:
        self.t += timedelta(seconds=self.rng.uniform(*gap))
        tc = {"tool": tool, "args": args, "result": result[:300], "ts": self.t.isoformat()}
        self.items.append(tc)
        return tc

    def kb(self, query: str, client: str = "") -> None:
        args = {"query": query, **({"client": client} if client else {})}
        self._add("search_kb", args, "(no results)" if not client else
                  f"[meeting] Discovery call — {client}\nNotes from the first call …", (3, 8))

    def get_client(self, name: str) -> None:
        self._add("get_client", {"name": name},
                  f"Client: {name}\nSessions: 0\nMetadata: {{}}\n\nLinked documents (0):", (2, 6))

    def search(self, query: str, hits: list) -> None:
        text = "\n\n".join(f"{t}\n{u}\nSnippet …" for t, u in hits) or "(no results)"
        self._add("web_search", {"query": query, "n_results": 5}, text, (8, 25))

    def fetch(self, url: str, text: str = "") -> None:
        self._add("fetch_page", {"url": url}, text or f"Title: {url}\n\nPage text …", (10, 40))

    def write(self, dtype: str, title: str, client: str, source_url: str = "") -> dict:
        args = {"type": dtype, "title": title}
        # tools.ts logs write_document with {type, title}; the doc id is filled in later
        return self._add("write_document", args, f"Saved as document #? linked to {client}", (15, 45))

    def trigger_run(self, agent_type: str, subject: str) -> dict:
        return self._add("trigger_run", {"agent_type": agent_type, "subject": subject, "task": ""},
                         f'Queued {agent_type} run for "{subject}" (run_id: ?). '
                         "Results will appear in the knowledge base when complete.", (5, 12))

    def steer(self, text: str) -> None:
        self._add("steering", {}, text, (1, 3))


def server_copy(calls: list) -> list:
    """The server's slimmed copy of the agent service's tool calls."""
    out = []
    for t in calls:
        args = {k: (str(v)[:120] if k == "content" else v) for k, v in (t.get("args") or {}).items()}
        out.append({"tool": t["tool"], "args": args, "result": str(t["result"])[:200], "ts": t["ts"]})
    return out


def sources(*urls: str) -> str:
    return "\n\n## Sources\n" + "\n".join(f"- {u}" for u in urls) + "\n"


# ---------------------------------------------------------------------------
# writers
# ---------------------------------------------------------------------------

class Seeder:
    def __init__(self, conn, org_id: int, user_id: int, client_ids: dict):
        self.conn = conn
        self.org_id = org_id
        self.user_id = user_id
        self.client_ids = client_ids
        self.n_runs = 0
        self.n_docs = 0

    async def run(self, *, agent_type: str, trigger: str, status: str, task: str,
                  svc_task: str = "", start: datetime, end: datetime | None,
                  calls: list | None = None, subject: str | None = None,
                  parent: int | None = None, merges: list | None = None,
                  output: dict | None = None, error: str | None = None,
                  delegated: bool = True, docs: list | None = None) -> int:
        """Insert one run (server row + agent-service row when delegated).
        docs: (type, title, client, content, metadata) written by the run, matched in
        order to its write_document tool calls."""
        calls = calls or []
        done = status in ("done", "failed", "cancelled")
        svc_id = None
        base_out = {"demo_seed": True, **(output or {})}
        if delegated:
            svc_out = {}
            if status in ("done", "failed"):
                svc_out = {"tool_calls_made": len(calls),
                           "documents_written": sum(1 for c in calls if c["tool"] == "write_document"),
                           "searches_made": sum(1 for c in calls if c["tool"] == "web_search")}
            svc_id = await self.conn.fetchval(
                """INSERT INTO agent_runs (org_id, trigger_type, agent_type, status, task, tool_calls,
                                           output, error, created_at, completed_at)
                   VALUES ($1, 'external_service', $2, $3, $4, $5::jsonb, $6::jsonb, $7, $8, $9)
                   RETURNING id""",
                self.org_id, agent_type, status, svc_task or task,
                # the agent service writes its tool calls when the run ends
                json.dumps(calls if done else []),
                json.dumps({"demo_seed": True, **svc_out}), error, start, end if done else None,
            )
            base_out = {"service_run_id": svc_id, "service_url": SVC_URL, **base_out}
            if status in ("done", "failed"):
                base_out.update({k: v for k, v in svc_out.items()})
        run_id = await self.conn.fetchval(
            """INSERT INTO agent_runs (org_id, triggered_by, trigger_type, agent_type, status, task,
                                       tool_calls, output, error, created_at, completed_at,
                                       subject, parent_run_id, merge_run_ids)
               VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8::jsonb, $9, $10, $11, $12, $13, $14)
               RETURNING id""",
            self.org_id, self.user_id if trigger == "manual" else None, trigger, agent_type, status,
            task, json.dumps(server_copy(calls)), json.dumps(base_out), error, start,
            end if done else None, subject, parent, merges or [],
        )
        self.n_runs += 1
        writes = [c for c in calls if c["tool"] == "write_document"]
        for i, (dtype, title, client, content, meta) in enumerate(docs or []):
            ts = datetime.fromisoformat(writes[i]["ts"]) if i < len(writes) else (end or NOW)
            doc_title = f"{title} [Pi]" if dtype in ("research", "osint") else title
            doc_pk = await self.conn.fetchval(
                """INSERT INTO documents (org_id, doc_id, type, title, content, metadata, source,
                                          agent_run_id, created_at, updated_at)
                   VALUES ($1, $2, $3, $4, $5, $6::jsonb, 'agent', $7, $8, $8)
                   ON CONFLICT (org_id, doc_id) DO UPDATE SET title = EXCLUDED.title
                   RETURNING id""",
                self.org_id, f"demo-run-{dtype}-{run_id}-{i}", dtype, doc_title, content,
                json.dumps({"service": "pi", "demo_seed": True, **meta}),
                svc_id or run_id, ts,
            )
            self.n_docs += 1
            if client in self.client_ids:
                await self.conn.execute(
                    "INSERT INTO document_links (document_id, entity_type, entity_id) "
                    "VALUES ($1, 'client', $2) ON CONFLICT DO NOTHING",
                    doc_pk, self.client_ids[client])
            if i < len(writes):
                writes[i]["result"] = f"Saved as document #{doc_pk} linked to {client}"
        if writes:
            await self._store_calls(run_id, svc_id, calls, done)
        return run_id

    async def _store_calls(self, run_id: int, svc_id: int | None, calls: list, done: bool) -> None:
        await self.conn.execute("UPDATE agent_runs SET tool_calls = $2::jsonb WHERE id = $1",
                                run_id, json.dumps(server_copy(calls)))
        if svc_id and done:
            await self.conn.execute("UPDATE agent_runs SET tool_calls = $2::jsonb WHERE id = $1",
                                    svc_id, json.dumps(calls))

    async def fix_spawn(self, run_id: int, calls: list, child_id: int) -> None:
        """Fill the child's run id into the parent's trigger_run result."""
        for c in calls:
            if c["tool"] == "trigger_run" and "(run_id: ?)" in c["result"]:
                c["result"] = c["result"].replace("(run_id: ?)", f"(run_id: {child_id})")
                break
        svc = await self.conn.fetchval(
            "SELECT (output->>'service_run_id')::bigint FROM agent_runs WHERE id = $1", run_id)
        await self._store_calls(run_id, svc, calls, True)


# ---------------------------------------------------------------------------
# the scenarios
# ---------------------------------------------------------------------------

RESEARCH_TASK = ("Write the general summary of {s} for a B2B seller: what the company does, size, "
                 "locations, leadership, strategy, technology, and what a seller should know. "
                 "End with one final report (type='research') … then ## Sources.")
NEWS_TASK = ("Find the newest news about {s} from the last 90 days. End with one final report "
             "(type='osint') of at most about 800 words: '## Newest news' … then ## Sources.")


async def seed(s: Seeder, rng: random.Random) -> None:
    # ── 1. New client: research + osint in parallel → match (merge) ──────────
    c = NEW_CLIENT
    t0 = ago(185)
    rc = Calls(t0, rng)
    rc.kb(f"{c} overview")
    rc.get_client(c)
    rc.search(f"{c} company profile", [("Kestrel Robotics — About", "https://kestrel-robotics.example/about"),
                                        ("Kestrel Robotics raises Series B", "https://robotics-weekly.example/kestrel-series-b")])
    rc.fetch("https://kestrel-robotics.example/about")
    rc.fetch("https://kestrel-robotics.example/products/k7-picker")
    rc.search(f"{c} leadership team CEO", [("Leadership", "https://kestrel-robotics.example/team")])
    rc.fetch("https://kestrel-robotics.example/team")
    rc.write("finding", "Kestrel Robotics: 240 employees, plants in Linz and Brno", c)
    rc.search(f"{c} warehouse automation customers", [("Case study: Alder Retail", "https://kestrel-robotics.example/cases/alder")])
    rc.fetch("https://kestrel-robotics.example/cases/alder")
    rc.fetch("https://robotics-weekly.example/kestrel-series-b")
    rc.write("finding", "Series B of EUR 38m led by Fernhill Capital (2026)", c)
    rc.search(f"{c} ERP system SAP", [("Job: SAP S/4 consultant — Kestrel", "https://jobs.example/kestrel-sap")])
    rc.fetch("https://jobs.example/kestrel-sap")
    rc.search(f"{c} expansion 2027", [("Kestrel plans US assembly site", "https://industry-news.example/kestrel-us")])
    rc.fetch("https://industry-news.example/kestrel-us")
    rc.write("finding", "Planned US assembly site in Ohio, hiring from Q2 2027", c)
    rc.kb(f"{c} pain points", c)
    rc.write("research", f"{c} — company summary", c)
    research_end = rc.t + timedelta(seconds=8)
    research_id = await s.run(
        agent_type="research", trigger="event_hook", status="done", task=f"Research: {c}",
        svc_task=RESEARCH_TASK.format(s=c), start=t0, end=research_end, calls=rc.items, subject=c,
        docs=[("finding", "Kestrel Robotics: 240 employees, plants in Linz and Brno", c,
               "Kestrel Robotics employs about 240 people across two plants (Linz, Brno)."
               + sources("https://kestrel-robotics.example/about"), {"source_url": "https://kestrel-robotics.example/about"}),
              ("finding", "Series B of EUR 38m led by Fernhill Capital (2026)", c,
               "Kestrel closed a EUR 38m Series B led by Fernhill Capital."
               + sources("https://robotics-weekly.example/kestrel-series-b"), {"source_url": "https://robotics-weekly.example/kestrel-series-b"}),
              ("finding", "Planned US assembly site in Ohio, hiring from Q2 2027", c,
               "Kestrel plans a US assembly site; hiring starts Q2 2027 (unconfirmed)."
               + sources("https://industry-news.example/kestrel-us"), {"source_url": "https://industry-news.example/kestrel-us"}),
              ("research", f"{c} — company summary", c,
               f"# {c} — company summary\n\n**What they do:** autonomous picking robots for mid-size "
               "warehouses (K7 picker).\n\n**Size:** ~240 employees, plants in Linz and Brno.\n\n"
               "**Money:** EUR 38m Series B (Fernhill Capital).\n\n**Systems:** moving to SAP S/4 "
               "(job ads).\n\n## What a seller should know\n- Scaling production fast; a US site is planned.\n"
               "- ERP migration under way — integration partners are being chosen now."
               + sources("https://kestrel-robotics.example/about", "https://robotics-weekly.example/kestrel-series-b",
                         "https://jobs.example/kestrel-sap"), {})],
    )
    oc = Calls(t0 + timedelta(seconds=1), rng)
    oc.kb(f"{c} news")
    oc.search(f"{c} news 2026", [("Kestrel Robotics raises Series B", "https://robotics-weekly.example/kestrel-series-b"),
                                 ("Kestrel at LogiMAT", "https://trade-fair.example/logimat-kestrel")])
    oc.fetch("https://robotics-weekly.example/kestrel-series-b")
    oc.fetch("https://trade-fair.example/logimat-kestrel")
    oc.write("signal", "Kestrel Robotics closes EUR 38m Series B", c)
    oc.search(f"{c} CEO interview", [("Interview: scaling robot production", "https://ceo-talks.example/kestrel")])
    oc.fetch("https://ceo-talks.example/kestrel")
    oc.search(f"{c} partnership", [("Kestrel and Alder Retail extend rollout", "https://retail-tech.example/alder-kestrel")])
    oc.fetch("https://retail-tech.example/alder-kestrel")
    oc.write("signal", "Alder Retail extends K7 rollout to 14 warehouses", c)
    oc.write("osint", f"{c} — newest news", c)
    osint_end = oc.t + timedelta(seconds=5)
    osint_id = await s.run(
        agent_type="osint", trigger="event_hook", status="done", task=f"OSINT: {c}",
        svc_task=NEWS_TASK.format(s=c), start=t0 + timedelta(seconds=1), end=osint_end,
        calls=oc.items, subject=c,
        docs=[("signal", "Kestrel Robotics closes EUR 38m Series B", c,
               "Funding round closed; proceeds go to production capacity."
               + sources("https://robotics-weekly.example/kestrel-series-b"),
               {"source_url": "https://robotics-weekly.example/kestrel-series-b", "relevance_score": 4, "signal_type": "opportunity"}),
              ("signal", "Alder Retail extends K7 rollout to 14 warehouses", c,
               "Largest customer extends the rollout." + sources("https://retail-tech.example/alder-kestrel"),
               {"source_url": "https://retail-tech.example/alder-kestrel", "relevance_score": 3, "signal_type": "news"}),
              ("osint", f"{c} — newest news", c,
               "## Newest news\n- 2026-11-28 — EUR 38m Series B (Fernhill Capital): capacity expansion.\n"
               "- 2026-11-02 — Alder Retail extends K7 rollout to 14 warehouses.\n\n"
               "## What this means for a seller\n- Budget is there; production scaling is the priority."
               + sources("https://robotics-weekly.example/kestrel-series-b", "https://retail-tech.example/alder-kestrel"), {})],
    )
    # the brief is written by the server between the two (no run); then the match
    mc = Calls(max(research_end, osint_end) + timedelta(seconds=70), rng)
    m_start = mc.t
    mc.kb(f"{c} needs", c)
    mc.get_client(c)
    mc.write("match_report", f"Match: {c} — 2026-12-12", c)
    await s.run(
        agent_type="match_synthesis", trigger="auto", status="done", task=f"Match: {c}",
        svc_task=f"Match the seller's products against what is on file about {c} …",
        start=m_start, end=mc.t + timedelta(seconds=4), calls=mc.items, subject=c,
        merges=[research_id, osint_id],
        output={"subject": c, "evidence_documents": 6, "reports_used": 2},
        docs=[("match_report", f"Match: {c} — 2026-12-12", c,
               "## Best fit\n**Integration services for the SAP S/4 move** — the ERP migration is under way "
               "and integration partners are being chosen (job ads, summary).\n\n## Second\n"
               "**Production analytics** — scaling two plants plus a planned US site (unconfirmed)."
               + sources("https://jobs.example/kestrel-sap", "https://robotics-weekly.example/kestrel-series-b"), {})],
    )

    # ── 2. source_monitor (no LLM) → news run → match re-analysis ───────────
    sm_start = ago(9 * 60)
    sm_id = await s.run(
        agent_type="source_monitor", trigger="heartbeat", status="done",
        task="Daily no-LLM sweep: fingerprint every client's monitored news/press pages; "
             "auto-research focus clients on change, flag the rest with a New-info badge.",
        start=sm_start, end=sm_start + timedelta(minutes=14), delegated=False,
        output={"clients_checked": 5, "researched": ["Solaris Energy"], "escalated": ["Solaris Energy"],
                "flagged": ["Meridian Health"], "sources_discovered": 1},
    )
    sc = Calls(sm_start + timedelta(seconds=40), rng)
    sc.kb("Solaris Energy latest", "Solaris Energy")
    sc.search("Solaris Energy news", [("Solaris picks storage supplier shortlist", "https://energy-desk.example/solaris-shortlist")])
    sc.fetch("https://energy-desk.example/solaris-shortlist")
    sc.fetch("https://solaris-energy.example/press/2026-12-storage")
    sc.write("signal", "Solaris Energy shortlists three storage suppliers", "Solaris Energy")
    sc.search("Solaris Energy board decision storage", [])
    sc.write("osint", "Solaris Energy — newest news", "Solaris Energy")
    news_end = sc.t + timedelta(seconds=6)
    news_id = await s.run(
        agent_type="osint", trigger="heartbeat", status="done",
        task="Find the newest news about Solaris Energy … For every significant development also "
             "write a type='signal' document with metadata.relevance_score …",
        start=sm_start + timedelta(seconds=40), end=news_end, calls=sc.items, subject="Solaris Energy",
        parent=sm_id,
        docs=[("signal", "Solaris Energy shortlists three storage suppliers", "Solaris Energy",
               "Decision expected at the September board." + sources("https://energy-desk.example/solaris-shortlist"),
               {"source_url": "https://energy-desk.example/solaris-shortlist", "relevance_score": 5, "signal_type": "opportunity"}),
              ("osint", "Solaris Energy — newest news", "Solaris Energy",
               "## Newest news\n- 2026-12-11 — Supplier shortlist for the storage rollout."
               + sources("https://energy-desk.example/solaris-shortlist"), {})],
    )
    ec = Calls(news_end + timedelta(seconds=20), rng)
    e_start = ec.t
    ec.kb("Solaris Energy storage", "Solaris Energy")
    ec.write("match_report", "Match: Solaris Energy — 2026-12-12", "Solaris Energy")
    await s.run(
        agent_type="match_synthesis", trigger="auto", status="done", task="Match: Solaris Energy",
        start=e_start, end=ec.t + timedelta(seconds=3), calls=ec.items, subject="Solaris Energy",
        parent=sm_id, merges=[news_id],
        output={"subject": "Solaris Energy", "evidence_documents": 9, "reports_used": 2},
        docs=[("match_report", "Match: Solaris Energy — 2026-12-12", "Solaris Energy",
               "## Best fit\n**Storage commissioning services** — a supplier shortlist exists and the "
               "board decides in September." + sources("https://energy-desk.example/solaris-shortlist"), {})],
    )

    # ── 3. monitor heartbeat → research for a stale client ──────────────────
    mo_start = ago(2 * 24 * 60 + 30)
    moc = Calls(mo_start, rng)
    moc._add("list_clients", {}, "Northwind Logistics (3 sessions)\nSolaris Energy (2 sessions)\n"
                                 "Meridian Health (1 sessions)\nVolt & Kettle (4 sessions)", (2, 4))
    moc._add("get_recent_findings", {"client_name": "Volt & Kettle", "days": 30}, "(none in 30 days)", (2, 5))
    moc._add("get_recent_findings", {"client_name": "Meridian Health", "days": 30}, "2 findings", (2, 5))
    mon_end = moc.t + timedelta(seconds=10)
    mon_id = await s.run(
        agent_type="monitor", trigger="heartbeat", status="done",
        task="Monitor all clients for research staleness", start=mo_start, end=mon_end,
        calls=moc.items, subject="org", output={"stale_clients": ["Volt & Kettle"]},
    )
    vc = Calls(mon_end + timedelta(seconds=3), rng)
    v_start = vc.t
    vc.kb("Volt & Kettle", "Volt & Kettle")
    vc.search("Volt & Kettle service desk", [("Volt & Kettle careers", "https://voltkettle.example/careers")])
    vc.fetch("https://voltkettle.example/careers")
    vc.search("Volt & Kettle new head of IT", [("People moves: Volt & Kettle", "https://people-moves.example/vk")])
    vc.fetch("https://people-moves.example/vk")
    vc.write("research", "Volt & Kettle — company summary", "Volt & Kettle")
    await s.run(
        agent_type="research", trigger="heartbeat", status="done", task="Research: Volt & Kettle",
        svc_task=RESEARCH_TASK.format(s="Volt & Kettle"), start=v_start, end=vc.t + timedelta(seconds=5),
        calls=vc.items, subject="Volt & Kettle", parent=mon_id,
        docs=[("research", "Volt & Kettle — company summary", "Volt & Kettle",
               "# Volt & Kettle\n\nNew head of IT since November (unconfirmed); service desk tender expected."
               + sources("https://people-moves.example/vk"), {})],
    )

    # ── 4. orchestrate → trigger_run → child research (agent-spawned) ───────
    or_start = ago(26 * 60)
    orc = Calls(or_start, rng)
    orc.kb("Meridian Health", "Meridian Health")
    orc.get_client("Meridian Health")
    orc._add("get_recent_findings", {"client_name": "Meridian Health", "days": 60}, "1 finding (52 days old)", (2, 5))
    spawn = orc.trigger_run("research", "Meridian Health")
    orc.kb("Meridian Health DPA", "Meridian Health")
    orch_id = await s.run(
        agent_type="orchestrate", trigger="autonomous", status="done",
        task="Subject: Meridian Health\n\nCustom task hint: refresh what is stale",
        start=or_start, end=orc.t + timedelta(seconds=4), calls=orc.items, subject="Meridian Health",
        output={"decision": "research", "reason": "summary older than 45 days"},
    )
    mh = Calls(datetime.fromisoformat(spawn["ts"]) + timedelta(seconds=2), rng)
    mh_start = mh.t
    mh.search("Meridian Health clinics 2026", [("Meridian opens two clinics", "https://health-news.example/meridian")])
    mh.fetch("https://health-news.example/meridian")
    mh.search("Meridian Health platform consolidation", [])
    mh.write("research", "Meridian Health — company summary", "Meridian Health")
    child_id = await s.run(
        agent_type="research", trigger="agent", status="done", task=RESEARCH_TASK.format(s="Meridian Health")[:500],
        start=mh_start, end=mh.t + timedelta(seconds=6), calls=mh.items, subject="Meridian Health",
        parent=orch_id,
        docs=[("research", "Meridian Health — company summary", "Meridian Health",
               "# Meridian Health\n\nTwo new clinics; platform consolidation planned for 2027 (unconfirmed)."
               + sources("https://health-news.example/meridian"), {})],
    )
    await s.fix_spawn(orch_id, orc.items, child_id)

    # ── 5. a failed run, a cancelled run ────────────────────────────────────
    f_start = ago(30 * 60)
    fc = Calls(f_start, rng)
    for q in ("Volt & Kettle news", "Volt & Kettle kettle recall", "Volt & Kettle press release",
              "Volt & Kettle CEO", "Volt & Kettle retail partners"):
        fc.search(q, [])
    fc.fetch("https://voltkettle.example/press")
    fc.fetch("https://voltkettle.example/press?page=2", "(page returned no readable text)")
    fc.steer("You have made many tool calls. Narrow down and write the report now.")
    err = ("run wrote no documents (8 tool calls, 5 searches) — the model never called write_document")
    await s.run(
        agent_type="osint", trigger="heartbeat", status="failed", task=NEWS_TASK.format(s="Volt & Kettle"),
        start=f_start, end=fc.t + timedelta(seconds=30), calls=fc.items, subject="Volt & Kettle", error=err,
    )
    p_start = ago(5 * 60)
    pc = Calls(p_start, rng)
    pc.search("Northwind Logistics head of operations", [("Team", "https://northwind-logistics.example/team")])
    pc.fetch("https://northwind-logistics.example/team")
    await s.run(
        agent_type="people_search", trigger="manual", status="cancelled",
        task="Find decision makers (operations, IT) for Northwind Logistics.",
        start=p_start, end=pc.t + timedelta(seconds=20), calls=pc.items, subject="Northwind Logistics",
        error="cancelled by user",
    )

    # ── 6. executing now, and one waiting for a free slot ───────────────────
    r_start = ago(4)
    lc = Calls(r_start, rng)
    lc.kb("Northwind Logistics", "Northwind Logistics")
    lc.get_client("Northwind Logistics")
    lc.search("Northwind Logistics hubs 2026", [("Northwind opens Gdansk hub", "https://freight-news.example/northwind-gdansk")])
    lc.fetch("https://freight-news.example/northwind-gdansk")
    lc.search("Northwind Logistics TMS", [("Northwind selects TMS vendor shortlist", "https://supply-chain.example/northwind-tms")])
    lc.fetch("https://supply-chain.example/northwind-tms")
    lc.write("finding", "Northwind opens a third hub in Gdansk (2027)", "Northwind Logistics")
    lc.search("Northwind Logistics dispatcher hiring", [])
    # keep the last call within the last minute
    shift = (lc.t - (NOW - timedelta(seconds=20)))
    for t in lc.items:
        t["ts"] = (datetime.fromisoformat(t["ts"]) - shift).isoformat() if shift.total_seconds() > 0 else t["ts"]
    await s.run(
        agent_type="research", trigger="manual", status="running", task="Research: Northwind Logistics",
        svc_task=RESEARCH_TASK.format(s="Northwind Logistics"), start=r_start, end=None,
        calls=lc.items, subject="Northwind Logistics",
        docs=[("finding", "Northwind opens a third hub in Gdansk (2027)", "Northwind Logistics",
               "Third hub planned in Gdansk for 2027." + sources("https://freight-news.example/northwind-gdansk"),
               {"source_url": "https://freight-news.example/northwind-gdansk"})],
    )
    await s.run(
        agent_type="osint", trigger="manual", status="pending", task="OSINT: Northwind Logistics",
        svc_task=NEWS_TASK.format(s="Northwind Logistics"), start=ago(1.5), end=None,
        subject="Northwind Logistics",
    )


# ---------------------------------------------------------------------------
# --advance / --finish: move the running demo run along (to watch the page update)
# ---------------------------------------------------------------------------

ADVANCE_STEPS = [
    ("web_search", {"query": "Northwind Logistics dispatcher shortage"}, "3 results"),
    ("fetch_page", {"url": "https://freight-news.example/dispatcher-shortage"}, "Title: Dispatcher shortage …"),
    ("search_kb", {"query": "Northwind pilot hubs", "client": "Northwind Logistics"}, "[meeting] Pilot outline …"),
    ("web_search", {"query": "Northwind Logistics Gdansk hub opening date"}, "2 results"),
    ("fetch_page", {"url": "https://port-gdansk.example/tenants/northwind"}, "Title: New tenants …"),
]


async def advance(conn, org_id: int, n: int, finish: bool) -> str:
    row = await conn.fetchrow(
        """SELECT id, tool_calls, output FROM agent_runs
           WHERE org_id = $1 AND status = 'running' AND output->>'demo_seed' = 'true'
             AND trigger_type <> 'external_service'
           ORDER BY id DESC LIMIT 1""", org_id)
    if not row:
        return "no running demo run (seed first)"
    calls = json.loads(row["tool_calls"]) if isinstance(row["tool_calls"], str) else list(row["tool_calls"])
    out = json.loads(row["output"]) if isinstance(row["output"], str) else dict(row["output"])
    have = len(calls)
    for i in range(n):
        tool, args, result = ADVANCE_STEPS[(have + i) % len(ADVANCE_STEPS)]
        ts = datetime.now(timezone.utc) - timedelta(seconds=(n - i) * 2)
        calls.append({"tool": tool, "args": args, "result": result, "ts": ts.isoformat()})
    await conn.execute("UPDATE agent_runs SET tool_calls = $2::jsonb WHERE id = $1", row["id"], json.dumps(calls))
    msg = f"run {row['id']}: {have} → {len(calls)} tool calls"
    if finish:
        svc = out.get("service_run_id")
        stats = {"tool_calls_made": len(calls),
                 "documents_written": sum(1 for c in calls if c["tool"] == "write_document"),
                 "searches_made": sum(1 for c in calls if c["tool"] == "web_search")}
        await conn.execute(
            "UPDATE agent_runs SET status = 'done', completed_at = NOW(), output = output || $2::jsonb "
            "WHERE id = $1 AND org_id = $3", row["id"], json.dumps(stats), org_id)
        if svc:
            await conn.execute(
                "UPDATE agent_runs SET status = 'done', completed_at = NOW(), tool_calls = $2::jsonb, "
                "output = output || $3::jsonb WHERE id = $1 AND org_id = $4",
                int(svc), json.dumps(calls), json.dumps(stats), org_id)
        msg += ", finished"
    return msg


async def remove(conn, org_id: int) -> int:
    await conn.execute(
        "DELETE FROM documents WHERE org_id = $1 AND doc_id LIKE 'demo-run-%'", org_id)
    n = await conn.fetchval(
        "WITH d AS (DELETE FROM agent_runs WHERE org_id = $1 AND output->>'demo_seed' = 'true' RETURNING 1) "
        "SELECT COUNT(*) FROM d", org_id)
    await conn.execute(
        "DELETE FROM clients WHERE org_id = $1 AND name = $2 AND metadata->>'demo_seed' = 'true'",
        org_id, NEW_CLIENT)
    return int(n or 0)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--org", default="demo", help="org slug (default: demo)")
    ap.add_argument("--reset", action="store_true", help="remove earlier demo runs first")
    ap.add_argument("--remove", action="store_true", help="remove the demo runs and exit")
    ap.add_argument("--advance", type=int, default=0, metavar="N",
                    help="the running demo run makes N more tool calls")
    ap.add_argument("--finish", action="store_true", help="the running demo run finishes")
    ap.add_argument("--seed", type=int, default=7, help="random seed for timing jitter")
    args = ap.parse_args()

    conn = await asyncpg.connect(load_db_url())
    try:
        org = await conn.fetchrow("SELECT id FROM orgs WHERE slug = $1", args.org)
        if not org:
            raise SystemExit(f"No org with slug '{args.org}'. Run scripts/seed_demo.py first.")
        org_id = org["id"]
        if args.advance or args.finish:
            print(await advance(conn, org_id, args.advance, args.finish))
            return
        if args.remove or args.reset:
            print(f"removed {await remove(conn, org_id)} demo run rows")
            if args.remove:
                return
        has_cols = await conn.fetchval(
            "SELECT COUNT(*) FROM information_schema.columns WHERE table_name = 'agent_runs' "
            "AND column_name IN ('subject', 'parent_run_id', 'merge_run_ids')")
        if has_cols != 3:
            raise SystemExit("agent_runs lacks the lineage columns — start the server once "
                             "so migration 014 is applied, then run this again.")
        user = await conn.fetchrow("SELECT id FROM users WHERE org_id = $1 ORDER BY id LIMIT 1", org_id)
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO clients (org_id, name, metadata, created_by)
                   VALUES ($1, $2, $3::jsonb, $4) ON CONFLICT (org_id, name) DO NOTHING""",
                org_id, NEW_CLIENT,
                json.dumps({"industry": "Industrial robotics", "website": "https://kestrel-robotics.example",
                            "demo_seed": True}), user["id"] if user else None)
            rows = await conn.fetch("SELECT id, name FROM clients WHERE org_id = $1", org_id)
            seeder = Seeder(conn, org_id, user["id"] if user else None, {r["name"]: r["id"] for r in rows})
            await seed(seeder, random.Random(args.seed))
        print(f"seeded {seeder.n_runs} demo runs and {seeder.n_docs} documents into org '{args.org}' "
              "(demo data — nothing here ran)")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
