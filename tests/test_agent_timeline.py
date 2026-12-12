"""Agents timeline: lane assembly (agent_timeline.py), lineage recording
(run_lineage + db.create_agent_run), the /api/agents/timeline endpoints and
their org scoping.

The assembly and endpoint tests need no database. The last class runs against
a real Postgres when BUZZOWL_TEST_DATABASE_URL is set (skipped otherwise)."""

import asyncio
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

import agent_timeline as tl
import run_lineage

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def at(minutes_ago: float) -> datetime:
    return NOW - timedelta(minutes=minutes_ago)


def run(rid, agent_type="research", status="done", start=60, end=50, **kw):
    row = {
        "id": rid, "agent_type": agent_type, "status": status, "task": kw.pop("task", f"Research: Acme {rid}"),
        "trigger_type": kw.pop("trigger_type", "event_hook"), "triggered_by": None,
        "created_at": at(start), "completed_at": at(end) if end is not None else None,
        "error": None, "tool_calls": [], "output": {}, "subject": None,
        "parent_run_id": None, "merge_run_ids": [],
    }
    row.update(kw)
    return row


def tc(tool, minutes_ago, result="", **args):
    return {"tool": tool, "args": args, "result": result, "ts": at(minutes_ago).isoformat()}


def assemble(runs, mirrors=(), docs=(), tasks=(), clients=("Acme GmbH", "Globex"), **kw):
    data = {"runs": list(runs), "mirrors": list(mirrors), "docs": list(docs),
            "tasks": list(tasks), "clients": list(clients)}
    return {l["id"]: l for l in tl.assemble_timeline(data, now=NOW, **kw)}


# ---------------------------------------------------------------------------
# folding the two rows of a run, steps, documents
# ---------------------------------------------------------------------------

class TestLanes:
    def test_server_row_and_mirror_are_one_lane_with_the_longer_tool_list(self):
        server = run(10, output={"service_run_id": 11},
                     tool_calls=[tc("web_search", 58, query="acme news")])
        mirror = run(11, trigger_type="external_service",
                     tool_calls=[tc("web_search", 58, query="acme news"),
                                 tc("fetch_page", 57, url="https://acme.example/press/2026"),
                                 tc("write_document", 55, "Saved as document #900 linked to Acme GmbH",
                                    type="research", title="Acme GmbH — summary")])
        doc = {"id": 900, "doc_id": "pi-research-1", "type": "research", "title": "Acme GmbH — summary [Pi]",
               "agent_run_id": 11, "created_at": at(55), "source_url": None, "client_name": "Acme GmbH"}
        lanes = assemble([server], mirrors=[mirror], docs=[doc])
        assert list(lanes) == [10]
        lane = lanes[10]
        assert lane["service_run_id"] == 11
        assert [s["kind"] for s in lane["steps"]] == ["search", "fetch", "write"]
        assert lane["steps"][1]["label"] == "acme.example/press/2026"
        assert lane["steps"][2]["doc"]["id"] == 900          # linked through "document #900"
        assert lane["docs"][0]["client"] == "Acme GmbH"
        assert lane["subject"] == "Acme GmbH" and lane["client"] == "Acme GmbH"
        assert "args" not in lane["steps"][0]                 # list view stays slim

    def test_full_mode_carries_arguments_and_results(self):
        lanes = assemble([run(1, tool_calls=[tc("web_search", 58, "3 results", query="q")])], full=True)
        step = lanes[1]["steps"][0]
        assert step["args"] == {"query": "q"} and step["result"] == "3 results"

    def test_documents_without_a_tool_call_become_steps(self):
        doc = {"id": 5, "doc_id": "d", "type": "brief", "title": "Brief", "agent_run_id": 1,
               "created_at": at(52), "source_url": None, "client_name": None}
        steps = assemble([run(1)], docs=[doc])[1]["steps"]
        assert steps[0]["tool"] == "document" and steps[0]["doc"]["id"] == 5

    def test_tool_calls_without_timestamps_are_spread_over_the_run(self):
        calls = [{"tool": "search_kb", "arguments": {"query": "a"}, "result": {"count": 1}},
                 {"tool": "search_kb", "arguments": {"query": "b"}, "result": {"count": 2}}]
        steps = assemble([run(1, start=60, end=30, tool_calls=calls)])[1]["steps"]
        ts = [datetime.fromisoformat(s["ts"]) for s in steps]
        assert at(60) < ts[0] < ts[1] < at(30)
        assert steps[0]["label"] == "a"

    def test_queue_tasks_are_steps_of_their_run(self):
        task = {"id": 1, "task_type": "web_search", "status": "done", "payload": {"query": "acme ceo"},
                "assigned_agent_run_id": 1, "created_at": at(55)}
        steps = assemble([run(1, agent_type="orchestrator")], tasks=[task])[1]["steps"]
        assert steps[0]["tool"] == "queue:web_search" and steps[0]["kind"] == "search"

    def test_long_runs_are_sampled_but_keep_every_document(self):
        calls = [tc("web_search", 59 - i * 0.01, query=f"q{i}") for i in range(600)]
        calls.append(tc("write_document", 1, "Saved as document #1", type="finding", title="F"))
        doc = {"id": 1, "doc_id": "x", "type": "finding", "title": "F", "agent_run_id": 1,
               "created_at": at(1), "source_url": None, "client_name": None}
        lane = assemble([run(1, start=60, end=0, tool_calls=calls)], docs=[doc], max_steps=100)[1]
        assert len(lane["steps"]) <= 100 and lane["step_count"] == 601
        assert any(s.get("doc") for s in lane["steps"])
        assert lane["steps_truncated"] == 601 - len(lane["steps"])

    def test_status_and_duration(self):
        lanes = assemble([run(1, status="running", start=10, end=None),
                          run(2, status="queued", start=5, end=None),
                          run(3, status="timeout", start=30, end=20)])
        assert lanes[1]["duration_s"] == 600 and lanes[1]["completed_at"] is None
        assert lanes[2]["status"] == "pending"
        assert lanes[3]["status"] == "failed" and lanes[3]["duration_s"] == 600

    def test_server_row_still_running_but_agent_service_finished(self):
        lanes = assemble([run(1, status="running", end=None, output={"service_run_id": 2})],
                         mirrors=[run(2, trigger_type="external_service", status="done", end=40)])
        assert lanes[1]["status"] == "done" and lanes[1]["duration_s"] == 1200

    def test_plumbing_fields_are_left_out_of_the_output(self):
        out = assemble([run(1, output={"service_run_id": 9, "service_url": "http://x", "_pi_model": "m",
                                       "documents_written": 2, "researched": ["A", "B"]})])[1]["output"]
        assert out == {"documents_written": 2, "researched": ["A", "B"]}


class TestSubject:
    def test_recorded_subject_wins(self):
        assert tl.infer_subject({"subject": "Globex", "task": "Research: Acme GmbH"}, ["Acme GmbH"], []) == "Globex"

    def test_client_named_in_the_task(self):
        r = {"task": "Write the general summary of Acme GmbH for a B2B seller", "output": {}}
        assert tl.infer_subject(r, ["Acme", "Acme GmbH"], []) == "Acme GmbH"   # longest whole-word match

    def test_partial_word_is_not_a_match(self):
        r = {"task": "Research: Acmeville", "output": {}}
        assert tl.infer_subject(r, ["Acme"], []) == "Acmeville"

    def test_documents_then_task_patterns(self):
        assert tl.infer_subject({"task": "find things", "output": {}}, [], ["Globex", "Globex"]) == "Globex"
        assert tl.infer_subject({"task": "Subject: Initech\n\nhint", "output": {}}, [], []) == "Initech"
        assert tl.infer_subject({"task": "Match: Initech", "output": {}}, [], []) == "Initech"

    def test_workspace_jobs(self):
        assert tl.infer_subject({"task": "Daily sweep", "agent_type": "source_monitor", "output": {}}, [], []) == "org"
        assert tl.infer_subject({"task": "refresh", "agent_type": "research",
                                 "output": {"triggered": []}}, [], []) == "org"


# ---------------------------------------------------------------------------
# lineage
# ---------------------------------------------------------------------------

class TestLineage:
    def test_recorded_parent_and_merges(self):
        lanes = assemble([run(1, start=60, end=40), run(2, start=59, end=45),
                          run(3, agent_type="match_synthesis", start=39, end=38, merge_run_ids=[1, 2, 999]),
                          run(4, start=50, end=48, parent_run_id=1)])
        assert lanes[3]["merge_ids"] == [1, 2]                 # 999 is not visible: dropped
        assert lanes[4]["parent_id"] == 1 and lanes[1]["children"] == [4]
        assert lanes[4]["inferred"] == [] and lanes[4]["fork_ts"] == at(50).isoformat()

    def test_trigger_run_result_names_the_child(self):
        parent = run(1, agent_type="orchestrate", start=60, end=40,
                     tool_calls=[tc("trigger_run", 55, 'Queued research run for "Acme GmbH" (run_id: 2). Results…',
                                    agent_type="research", subject="Acme GmbH")])
        lanes = assemble([parent, run(2, trigger_type="agent", start=54.9, end=30)])
        assert lanes[2]["parent_id"] == 1 and lanes[2]["inferred"] == ["parent"]
        assert lanes[2]["fork_ts"] == at(55).isoformat()        # branches off at the tool call
        assert lanes[1]["steps"][0]["child_run_id"] == 2

    def test_heartbeat_output_lists_its_children(self):
        hb = run(1, agent_type="focus_osint", trigger_type="heartbeat", start=60, end=10,
                 output={"triggered": [{"name": "Acme GmbH", "run_id": 2}, {"name": "x", "run_id": "bad"}]})
        lanes = assemble([hb, run(2, agent_type="osint", trigger_type="heartbeat", start=58, end=50)])
        assert lanes[2]["parent_id"] == 1

    def test_monitor_and_the_research_it_queued(self):
        mon = run(1, agent_type="monitor", start=60, end=50, output={"stale_clients": ["Globex"]})
        lanes = assemble([mon, run(2, task="Research: Globex", trigger_type="heartbeat", start=49.5, end=40),
                          run(3, task="Research: Acme GmbH", start=49.5, end=40)])
        assert lanes[2]["parent_id"] == 1 and lanes[2]["fork_ts"] == at(50).isoformat()
        assert lanes[3]["parent_id"] is None

    def test_contact_extraction_follows_enrichment(self):
        lanes = assemble([run(1, agent_type="enrichment", task="Enrich: Companies: Acme GmbH", start=60, end=50),
                          run(2, agent_type="contact_extraction",
                              task="Extract contacts from recent research findings for Acme GmbH.",
                              start=49, end=45)])
        assert lanes[2]["parent_id"] == 1

    def test_match_merges_the_research_and_news_runs(self):
        lanes = assemble([run(1, start=60, end=40, task="Research: Acme GmbH"),
                          run(2, agent_type="osint", start=60, end=45, task="OSINT: Acme GmbH"),
                          run(5, agent_type="osint", start=600, end=590, task="OSINT: Acme GmbH"),  # too old
                          run(3, agent_type="match_synthesis", start=38, end=36, task="Match: Acme GmbH")])
        assert lanes[3]["merge_ids"] == [1, 2] and lanes[3]["inferred"] == ["merge"]

    def test_no_cycles_and_parents_start_first(self):
        a = run(1, start=60, end=40, parent_run_id=2)
        b = run(2, start=50, end=30, parent_run_id=1)      # recorded nonsense: a loop
        lanes = assemble([a, b])
        assert lanes[1]["parent_id"] is None               # 2 starts after 1
        assert lanes[2]["parent_id"] == 1


# ---------------------------------------------------------------------------
# run_lineage: the current run becomes the parent, per asyncio task
# ---------------------------------------------------------------------------

def test_current_run_does_not_leak_out_of_a_task():
    async def child():
        run_lineage.set_current(42)
        return run_lineage.current()

    async def main():
        assert run_lineage.current() is None
        assert await asyncio.create_task(child()) == 42
        return run_lineage.current()

    assert asyncio.run(main()) is None


def test_reset_restores_the_outer_run():
    async def main():
        run_lineage.set_current(1)
        tok = run_lineage.set_current(2)
        run_lineage.reset(tok)
        return run_lineage.current()

    assert asyncio.run(main()) == 1
    assert run_lineage.set_current(-1) and run_lineage.current() is None


def test_create_agent_run_records_the_current_run_as_parent():
    import db

    class Conn:
        def __init__(self):
            self.args = None

        async def fetchrow(self, sql, *args):
            self.args = (sql, args)
            return {"id": 7}

    class Pool:
        def __init__(self, conn):
            self.conn = conn

        def acquire(self):
            pool = self

            class _Ctx:
                async def __aenter__(self):
                    return pool.conn

                async def __aexit__(self, *a):
                    return False
            return _Ctx()

    conn = Conn()

    async def main():
        run_lineage.set_current(5)
        await db.create_agent_run(3, "research", "t", "event_hook", subject="Acme", merge_run_ids=[9, 9, 0])
        return conn.args

    with patch.object(db, "_pool", Pool(conn)):
        sql, args = asyncio.run(main())
    assert args[0] == 3 and args[5] == "Acme" and args[6] == 5 and args[7] == [9]
    # parent and merge ids are only kept when they are runs of the same org
    assert "p.org_id = $1" in sql and "m.org_id = $1" in sql


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------

FAKE_USER = {"id": 1, "org_id": 7, "username": "u", "display_name": "U", "email": "u@x.example",
             "role": "admin", "org_name": "Seven", "org_slug": "seven"}


@pytest.fixture()
def client():
    from unittest.mock import MagicMock
    from starlette.testclient import TestClient
    with (
        patch("server.get_live_model", return_value=MagicMock()),
        patch("server.db_module.init_db", new_callable=AsyncMock),
        patch("server.db_module.close_db", new_callable=AsyncMock),
        patch("server.DB_AVAILABLE", True),
        patch("routers.agents.DB_AVAILABLE", True),
    ):
        from server import app
        from routers.auth import current_user

        async def _user():
            return FAKE_USER
        app.dependency_overrides[current_user] = _user
        try:
            with TestClient(app) as c:
                yield c
        finally:
            app.dependency_overrides.pop(current_user, None)


def _data(*runs):
    return {"runs": list(runs), "mirrors": [], "docs": [], "tasks": [], "clients": []}


class TestEndpoints:
    def test_timeline_is_read_for_the_callers_org(self, client):
        fake = AsyncMock(return_value=_data(run(1, start=5, end=1)))
        with patch("routers.agents.db_module.list_timeline_runs", fake):
            r = client.get("/api/agents/timeline?window=24h")
        assert r.status_code == 200
        assert fake.await_args.args[0] == 7
        since = fake.await_args.args[1]
        assert timedelta(hours=23.9) < datetime.now(timezone.utc) - since < timedelta(hours=24.1)
        body = r.json()
        assert body["window"] == "24h" and body["runs"][0]["id"] == 1

    def test_unknown_window_is_refused(self, client):
        assert client.get("/api/agents/timeline?window=1y").status_code == 400

    def test_run_detail_is_read_for_the_callers_org(self, client):
        fake = AsyncMock(return_value=_data(run(3, tool_calls=[tc("web_search", 55, "r", query="q")])))
        with patch("routers.agents.db_module.list_timeline_runs", fake):
            r = client.get("/api/agents/timeline/3")
        assert r.status_code == 200
        assert fake.await_args.args[0] == 7 and fake.await_args.kwargs["run_ids"] == [3]
        assert r.json()["run"]["steps"][0]["args"] == {"query": "q"}

    def test_run_of_another_org_is_not_found(self, client):
        with patch("routers.agents.db_module.list_timeline_runs", AsyncMock(return_value=_data())):
            assert client.get("/api/agents/timeline/3").status_code == 404


# ---------------------------------------------------------------------------
# org scoping of the queries
# ---------------------------------------------------------------------------

def test_every_timeline_query_is_scoped_to_the_org():
    import db

    calls = []

    class Conn:
        async def fetch(self, sql, *args):
            calls.append((sql, args))
            if len(calls) == 1:          # the runs query: one run with an agent-service mirror
                return [dict(run(1, output={"service_run_id": 2}))]
            return []

    class Pool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self):
                    return Conn()

                async def __aexit__(self, *a):
                    return False
            return _Ctx()

    with patch.object(db, "_pool", Pool()):
        asyncio.run(db.list_timeline_runs(7, NOW))
    assert len(calls) >= 5                     # runs, mirrors, docs, tasks, clients
    for sql, args in calls:
        assert "org_id = $1" in sql, sql
        assert args[0] == 7


# ---------------------------------------------------------------------------
# against a real database (optional)
# ---------------------------------------------------------------------------

DB_URL = os.environ.get("BUZZOWL_TEST_DATABASE_URL")


@pytest.mark.skipif(not DB_URL, reason="set BUZZOWL_TEST_DATABASE_URL to run against Postgres")
def test_other_orgs_runs_never_reach_the_timeline():
    import asyncpg
    import db

    async def main():
        pool = await asyncpg.create_pool(DB_URL, min_size=1, max_size=2)
        tag = f"tl-test-{os.getpid()}"
        try:
            async with pool.acquire() as conn:
                a = await conn.fetchval("INSERT INTO orgs (name, slug) VALUES ($1, $1) RETURNING id", tag + "-a")
                b = await conn.fetchval("INSERT INTO orgs (name, slug) VALUES ($1, $1) RETURNING id", tag + "-b")
            with patch.object(db, "_pool", pool):
                async with pool.acquire() as conn:
                    # org B: a run, its mirror and a document
                    b_mirror = await conn.fetchval(
                        "INSERT INTO agent_runs (org_id, trigger_type, agent_type, task, status) "
                        "VALUES ($1, 'external_service', 'research', 'secret B task', 'done') RETURNING id", b)
                    b_run = await conn.fetchval(
                        "INSERT INTO agent_runs (org_id, trigger_type, agent_type, task, status, output) "
                        "VALUES ($1, 'event_hook', 'research', 'Research: B Corp', 'done', $2::jsonb) RETURNING id",
                        b, f'{{"service_run_id": {b_mirror}}}')
                    await conn.execute(
                        "INSERT INTO documents (org_id, doc_id, type, title, agent_run_id) "
                        "VALUES ($1, $2, 'research', 'B report', $3)", b, tag + "-doc", b_mirror)
                    # org A: a run that claims B's mirror as its service run
                    a_run = await conn.fetchval(
                        "INSERT INTO agent_runs (org_id, trigger_type, agent_type, task, status, output) "
                        "VALUES ($1, 'event_hook', 'research', 'Research: A Corp', 'done', $2::jsonb) RETURNING id",
                        a, f'{{"service_run_id": {b_mirror}}}')
                # a parent from another org is not recorded
                run_lineage.set_current(b_run)
                a_child = await db.create_agent_run(a, "contact_extraction", "x", "event_hook",
                                                    merge_run_ids=[b_run, a_run])
                run_lineage.set_current(None)
                data = await db.list_timeline_runs(a, datetime.now(timezone.utc) - timedelta(hours=1))
                one = await db.list_timeline_runs(a, datetime.now(timezone.utc), run_ids=[b_run, a_run])
            ids = {r["id"] for r in data["runs"]}
            assert ids == {a_run, a_child}
            assert data["mirrors"] == [] and data["docs"] == []
            assert [r["id"] for r in one["runs"]] == [a_run]
            child = next(r for r in data["runs"] if r["id"] == a_child)
            assert child["parent_run_id"] is None and child["merge_run_ids"] == [a_run]
        finally:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM orgs WHERE slug LIKE $1", tag + "-%")
            await pool.close()

    asyncio.run(main())
