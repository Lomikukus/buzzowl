"""
tests/test_monitoring.py — per-client watch level (monitoring.py, routers/monitoring.py)
and the chat control tools that drive it (routers/chat_control.py).

No database and no model: a small in-memory FakeDB stands in for the db module
functions the feature touches (org-scoped like the real SQL), and the chat test
feeds a scripted model reply through the real tool-dispatch loop.
"""

import copy
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

import autonomy
import db
import monitoring
from routers import pipeline

NOW = datetime(2026, 12, 12, 10, 30, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# In-memory stand-in for the db module (org-scoped like the real queries)
# ---------------------------------------------------------------------------

class FakeDB:
    def __init__(self):
        self.clients = {
            1: {"id": 1, "org_id": 1, "name": "ACME GmbH", "created_by": 10, "metadata": {}},
            2: {"id": 2, "org_id": 1, "name": "Bosch AG", "created_by": 10, "metadata": {}},
            3: {"id": 3, "org_id": 1, "name": "ACME Logistics", "created_by": 10, "metadata": {}},
            9: {"id": 9, "org_id": 2, "name": "Other Org Corp", "created_by": 99, "metadata": {}},
        }
        self.heartbeats = {
            100: {"id": 100, "org_id": 1, "agent_type": "source_monitor", "cron_expr": "0 6 * * *",
                  "task": "sweep", "enabled": True, "last_run_at": None},
            101: {"id": 101, "org_id": 1, "agent_type": "osint", "cron_expr": "0 9 * * *",
                  "task": "osint", "enabled": True, "last_run_at": None},
        }
        self.org_settings = {1: {}, 2: {}}
        self.next_hb = 200
        self.meta_updates = []

    def _row(self, c):
        return copy.deepcopy(c) if c else None

    async def get_client_by_id(self, org_id, cid):
        c = self.clients.get(int(cid))
        return self._row(c) if c and c["org_id"] == org_id else None

    async def search_clients(self, org_id, partial, limit=5):
        p = partial.lower()
        return [self._row(c) for c in self.clients.values()
                if c["org_id"] == org_id and p in c["name"].lower()][:limit]

    async def get_client(self, org_id, name):
        for c in self.clients.values():
            if c["org_id"] == org_id and c["name"].lower() == name.lower():
                return self._row(c)
        return None

    async def update_client_metadata(self, org_id, name, patch_):
        for c in self.clients.values():
            if c["org_id"] == org_id and c["name"].lower() == name.lower():
                c["metadata"] = {**c["metadata"], **copy.deepcopy(patch_)}
                self.meta_updates.append((org_id, name, patch_))
                return self._row(c)
        return None

    async def list_watch_level_clients(self, org_id):
        return [self._row(c) for c in self.clients.values() if c["org_id"] == org_id
                and c["metadata"].get("watch_level") in ("paused", "high", "intense")]

    async def get_client_by_watch_heartbeat(self, org_id, hb_id):
        for c in self.clients.values():
            if c["org_id"] == org_id and str(c["metadata"].get("watch_hb_id")) == str(hb_id):
                return self._row(c)
        return None

    async def get_heartbeat(self, hb_id, org_id):
        hb = self.heartbeats.get(int(hb_id))
        return dict(hb) if hb and hb["org_id"] == org_id else None

    async def list_all_heartbeats(self, org_id):
        return [dict(h) for h in self.heartbeats.values() if h["org_id"] == org_id]

    async def create_heartbeat(self, org_id, agent_type, cron_expr, task, enabled=True):
        self.next_hb += 1
        hb = {"id": self.next_hb, "org_id": org_id, "agent_type": agent_type, "cron_expr": cron_expr,
              "task": task, "enabled": enabled, "last_run_at": None}
        self.heartbeats[hb["id"]] = hb
        return dict(hb)

    async def update_heartbeat(self, hb_id, org_id, agent_type, cron_expr, task, enabled):
        hb = self.heartbeats.get(hb_id)
        if not hb or hb["org_id"] != org_id:
            return None
        hb.update(agent_type=agent_type, cron_expr=cron_expr, task=task, enabled=enabled)
        return dict(hb)

    async def delete_heartbeat(self, hb_id, org_id):
        hb = self.heartbeats.get(hb_id)
        if hb and hb["org_id"] == org_id:
            del self.heartbeats[hb_id]
            return True
        return False

    async def get_org_settings(self, org_id):
        return dict(self.org_settings.get(org_id, {}))

    async def update_org_settings(self, org_id, patch_):
        self.org_settings.setdefault(org_id, {}).update(patch_)
        return dict(self.org_settings[org_id])

    async def count_autonomous_runs_today(self, org_id):
        return 0

    async def list_clients(self, org_id, sort="name"):
        return [self._row(c) for c in self.clients.values() if c["org_id"] == org_id]

    async def list_contacts(self, org_id):
        return []

    async def sharing_non_monitor_client_ids(self, org_id):
        return set()

    def log_prompt(self, *a, **kw):
        return None


_FAKE_FUNCS = [
    "get_client_by_id", "search_clients", "get_client", "update_client_metadata",
    "list_watch_level_clients", "get_client_by_watch_heartbeat", "get_heartbeat",
    "list_all_heartbeats", "create_heartbeat", "update_heartbeat", "delete_heartbeat",
    "get_org_settings", "update_org_settings", "count_autonomous_runs_today",
    "list_clients", "list_contacts", "sharing_non_monitor_client_ids", "log_prompt",
]


@pytest.fixture()
def fake_db():
    fdb = FakeDB()
    patches = [patch.object(db, name, getattr(fdb, name)) for name in _FAKE_FUNCS]
    for p in patches:
        p.start()
    try:
        yield fdb
    finally:
        for p in patches:
            p.stop()


ADMIN = {"id": 10, "org_id": 1, "username": "admin", "display_name": "Admin", "role": "admin",
         "org_name": "North"}
OWNER_MEMBER = {"id": 10, "org_id": 1, "username": "owner", "display_name": "Owner", "role": "member",
                "org_name": "North"}
OTHER_MEMBER = {"id": 11, "org_id": 1, "username": "m", "display_name": "M", "role": "member",
                "org_name": "North"}


@pytest.fixture(scope="module")
def app():
    with (
        patch("server.get_live_model", return_value=MagicMock()),
        patch("server.db_module.init_db", new_callable=AsyncMock),
        patch("server.db_module.close_db", new_callable=AsyncMock),
        patch("server.DB_AVAILABLE", True),
    ):
        from server import app as _app
        yield _app


@pytest.fixture()
def as_user(app):
    """as_user(user) → TestClient signed in as `user`."""
    from routers.auth import current_user
    clients = []

    def _make(user):
        app.dependency_overrides[current_user] = lambda: user
        tc = TestClient(app, raise_server_exceptions=True)
        clients.append(tc)
        return tc

    yield _make
    app.dependency_overrides.pop(current_user, None)


# ---------------------------------------------------------------------------
# Levels → schedules
# ---------------------------------------------------------------------------

def _fires_per_day(cron, start=NOW):
    n, t = 0, start
    end = start + timedelta(days=1)
    while True:
        t = monitoring.next_fire(cron, t + timedelta(seconds=1))
        if not t or t >= end:
            return n
        n += 1


class TestLevelSchedules:
    def test_watch_cron_per_level(self):
        assert monitoring.watch_cron(7, "paused") is None
        assert monitoring.watch_cron(7, "normal") is None
        assert monitoring.watch_cron(7, "high") == "7 */6 * * *"
        assert monitoring.watch_cron(67, "intense") == "7 */2 * * *"   # minute spread by id

    def test_higher_level_checks_more_often(self):
        normal = _fires_per_day("0 6 * * *")                       # daily Source Monitor sweep
        high = _fires_per_day(monitoring.watch_cron(1, "high"))
        intense = _fires_per_day(monitoring.watch_cron(1, "intense"))
        assert (normal, high, intense) == (1, 4, 12)

    def test_normalize_level_synonyms(self):
        assert monitoring.normalize_level("Intensive") == "intense"
        assert monitoring.normalize_level("off") == "paused"
        assert monitoring.normalize_level("default") == "normal"
        assert monitoring.normalize_level("hourly") is None

    def test_paused_schedule_has_no_checks(self):
        c = {"id": 1, "name": "A", "metadata": {"watch_level": "paused"}}
        s = monitoring.compute_schedule(c, settings={"cooldown_hours": 24}, now=NOW)
        assert s["next_source_check"] is None and s["next_news_refresh"] is None

    def test_high_schedule_next_checks(self):
        c = {"id": 1, "name": "A", "metadata": {"watch_level": "high"}}
        hb = {"id": 5, "cron_expr": "1 */6 * * *", "enabled": True}
        s = monitoring.compute_schedule(c, settings={"cooldown_hours": 24}, watch_hb=hb, now=NOW)
        assert s["next_source_check"] == "2026-12-12T12:01:00+00:00"
        # never refreshed → news due now → next watch tick
        assert s["next_news_refresh"] == "2026-12-12T12:01:00+00:00"
        assert s["news_every_hours"] == 72

    def test_cooldown_stretches_news_interval(self):
        # intense = 24 h news interval, but a 48 h cooldown wins
        assert monitoring.effective_news_hours("intense", 48) == 48
        meta = {"watch_level": "intense", "last_watch_news_at": NOW.isoformat(),
                "last_watch_run_at": NOW.isoformat()}
        due = monitoring.news_due_at(meta, "intense", 48)
        assert due == NOW + timedelta(hours=48)

    def test_watch_decision(self):
        fresh = {}
        assert monitoring.watch_decision(fresh, "high", 24, [], now=NOW) == (True, "news refresh due")
        recent = {"last_watch_run_at": (NOW - timedelta(hours=1)).isoformat(),
                  "last_watch_news_at": (NOW - timedelta(hours=1)).isoformat()}
        fire, reason = monitoring.watch_decision(recent, "intense", 24, ["Newsroom"], now=NOW)
        assert not fire and "cooldown" in reason
        older = {"last_watch_run_at": (NOW - timedelta(hours=30)).isoformat(),
                 "last_watch_news_at": (NOW - timedelta(hours=30)).isoformat()}
        assert monitoring.watch_decision(older, "high", 24, [], now=NOW)[0] is False   # 72 h not over
        assert monitoring.watch_decision(older, "high", 24, ["Newsroom"], now=NOW)[0] is True
        assert monitoring.watch_decision(fresh, "normal", 24, ["x"], now=NOW)[0] is False


class TestSchedulerEffect:
    @pytest.mark.asyncio
    async def test_selection_paused_excluded_boosted_in_focus_tier(self):
        clients = [
            {"id": 1, "name": "Normal", "metadata": {}},
            {"id": 2, "name": "High", "metadata": {"watch_level": "high"}},
            {"id": 3, "name": "PausedFocus", "metadata": {"is_focus": True, "watch_level": "paused"}},
            {"id": 4, "name": "Intense", "metadata": {"watch_level": "intense"}},
        ]
        fresh = datetime.now(timezone.utc)
        dbm = MagicMock()
        dbm.list_clients = AsyncMock(return_value=clients)
        dbm.sharing_non_monitor_client_ids = AsyncMock(return_value=set())
        dbm.get_client_last_doc_dates = AsyncMock(return_value={1: fresh, 2: fresh, 3: fresh, 4: fresh})
        with patch.object(pipeline, "db_module", dbm), \
             patch.object(pipeline.autonomy, "level", AsyncMock(return_value=0)):
            selected, summary = await pipeline._select_heartbeat_clients(1, "research")
        assert [c["name"] for c in selected] == ["High", "Intense"]

    @pytest.mark.asyncio
    async def test_source_monitor_sweep_skips_paused(self):
        clients = [{"id": 1, "name": "A", "metadata": {}},
                   {"id": 2, "name": "P", "metadata": {"watch_level": "paused"}}]
        dbm = MagicMock()
        dbm.create_agent_run = AsyncMock(return_value=5)
        dbm.update_agent_run = AsyncMock()
        dbm.update_heartbeat_last_run = AsyncMock()
        dbm.list_clients = AsyncMock(return_value=clients)
        dbm.sharing_non_monitor_client_ids = AsyncMock(return_value=set())
        summary = {"changed": [], "researched": False, "escalated": False, "flagged": False, "discovered": 0}
        mon = AsyncMock(return_value=summary)
        with patch.object(pipeline, "db_module", dbm), patch.object(pipeline, "DB_AVAILABLE", True), \
             patch.object(pipeline, "_kill_switch_on", AsyncMock(return_value=False)), \
             patch.object(pipeline, "_monitor_client", mon), \
             patch("routers.operator.is_suspended", AsyncMock(return_value=False)):
            await pipeline._run_heartbeat_job(100, 1, "source_monitor", "sweep")
        assert [call.args[1]["name"] for call in mon.await_args_list] == ["A"]

    @pytest.mark.asyncio
    async def test_kill_switch_skips_agent_heartbeats(self):
        dbm = MagicMock()
        dbm.create_agent_run = AsyncMock(return_value=5)
        watch = AsyncMock()
        with patch.object(pipeline, "db_module", dbm), patch.object(pipeline, "DB_AVAILABLE", True), \
             patch.object(pipeline, "_kill_switch_on", AsyncMock(return_value=True)), \
             patch.object(pipeline, "_run_client_watch", watch), \
             patch("routers.operator.is_suspended", AsyncMock(return_value=False)):
            await pipeline._run_heartbeat_job(1, 1, "research", "t")
            await pipeline._run_heartbeat_job(2, 1, "client_watch", "t")
        dbm.create_agent_run.assert_not_awaited()
        watch.assert_not_awaited()


class TestClientWatchJob:
    def _setup(self, fdb, **meta):
        fdb.clients[1]["metadata"] = {"watch_level": "high", "watch_hb_id": 300, **meta}
        fdb.heartbeats[300] = {"id": 300, "org_id": 1, "agent_type": "client_watch",
                               "cron_expr": "1 */6 * * *", "task": "w", "enabled": True}

    def _patches(self, changed, budget_ok=True):
        summary = {"changed": changed, "researched": False, "escalated": False,
                   "flagged": bool(changed), "discovered": 0}
        fire = AsyncMock(return_value=77)
        budget = autonomy.BudgetStatus(ok=budget_ok, reason="" if budget_ok else "daily cap reached (20/20)")
        return fire, [
            patch.object(pipeline, "_monitor_client", AsyncMock(return_value=summary)),
            patch.object(pipeline, "_fire_news_research", fire),
            patch.object(pipeline, "_maybe_escalate_match", AsyncMock(return_value=False)),
            patch.object(pipeline.autonomy, "check_budget", AsyncMock(return_value=budget)),
        ]

    async def _run(self, patches):
        for p in patches:
            p.start()
        try:
            return await pipeline._run_client_watch(1, 300)
        finally:
            for p in patches:
                p.stop()

    @pytest.mark.asyncio
    async def test_change_fires_watch_run(self, fake_db):
        self._setup(fake_db)
        fire, patches = self._patches(["Newsroom"])
        res = await self._run(patches)
        assert res["fired"] and res["run_id"] == 77
        assert fire.await_args.kwargs["trigger_type"] == "watch"   # counts against the daily cap
        meta = fake_db.clients[1]["metadata"]
        assert meta["last_watch_news_at"] and meta["news_pending"] is False

    @pytest.mark.asyncio
    async def test_daily_cap_blocks_run(self, fake_db):
        self._setup(fake_db)
        fire, patches = self._patches(["Newsroom"], budget_ok=False)
        res = await self._run(patches)
        fire.assert_not_awaited()
        assert not res["fired"] and "daily cap" in res["reason"]

    @pytest.mark.asyncio
    async def test_cooldown_blocks_run(self, fake_db):
        recent = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self._setup(fake_db, last_watch_run_at=recent, last_watch_news_at=recent)
        fire, patches = self._patches(["Newsroom"])
        res = await self._run(patches)
        fire.assert_not_awaited()
        assert "cooldown" in res["reason"]

    @pytest.mark.asyncio
    async def test_job_removes_itself_when_level_lowered(self, fake_db):
        self._setup(fake_db)
        fake_db.clients[1]["metadata"]["watch_level"] = "normal"
        fire, patches = self._patches([])
        res = await self._run(patches)
        assert res["status"] == "removed" and 300 not in fake_db.heartbeats
        fire.assert_not_awaited()


# ---------------------------------------------------------------------------
# REST: org isolation, roles, SSRF guard
# ---------------------------------------------------------------------------

class TestMonitoringEndpoints:
    def test_get_other_orgs_client_is_404(self, fake_db, as_user):
        tc = as_user(ADMIN)
        assert tc.get("/api/clients/9/monitoring").status_code == 404
        assert tc.put("/api/clients/9/monitoring", json={"level": "high"}).status_code == 404
        assert fake_db.clients[9]["metadata"] == {}

    def test_get_returns_level_and_schedule(self, fake_db, as_user):
        r = as_user(ADMIN).get("/api/clients/1/monitoring")
        assert r.status_code == 200
        d = r.json()
        assert d["level"] == "normal" and d["can_edit"] is True
        assert d["schedule"]["source_check_via"].startswith("Source Monitor")
        assert {lv["value"] for lv in d["levels"]} == set(monitoring.LEVELS)

    def test_admin_sets_high_creates_watch_job(self, fake_db, as_user):
        r = as_user(ADMIN).put("/api/clients/1/monitoring", json={"level": "high"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["level"] == "high"
        hb_id = fake_db.clients[1]["metadata"]["watch_hb_id"]
        hb = fake_db.heartbeats[hb_id]
        assert hb["agent_type"] == "client_watch" and hb["cron_expr"] == "1 */6 * * *"
        assert d["schedule"]["watch_job"]["heartbeat_id"] == hb_id
        assert d["schedule"]["next_source_check"]
        # back to normal removes the job again
        r = as_user(ADMIN).put("/api/clients/1/monitoring", json={"level": "normal"})
        assert r.json()["level"] == "normal" and hb_id not in fake_db.heartbeats

    def test_member_roles(self, fake_db, as_user):
        # not the owner → 403
        r = as_user(OTHER_MEMBER).put("/api/clients/1/monitoring", json={"level": "high"})
        assert r.status_code == 403
        assert as_user(OTHER_MEMBER).get("/api/clients/1/monitoring").json()["can_edit"] is False
        # owner may raise to high …
        r = as_user(OWNER_MEMBER).put("/api/clients/1/monitoring", json={"level": "high"})
        assert r.status_code == 200
        # … but intense is admin-only
        r = as_user(OWNER_MEMBER).put("/api/clients/1/monitoring", json={"level": "intense"})
        assert r.status_code == 403
        assert fake_db.clients[1]["metadata"]["watch_level"] == "high"

    def test_bad_level_400(self, fake_db, as_user):
        assert as_user(ADMIN).put("/api/clients/1/monitoring", json={"level": "hourly"}).status_code == 400

    def test_add_and_remove_source(self, fake_db, as_user):
        tc = as_user(ADMIN)
        r = tc.put("/api/clients/1/monitoring", json={"add_sources": ["https://acme.example/news"]})
        assert r.status_code == 200
        assert [s["url"] for s in r.json()["sources"]] == ["https://acme.example/news"]
        r = tc.put("/api/clients/1/monitoring", json={"remove_sources": ["https://acme.example/news/"]})
        assert r.json()["sources"] == []

    @pytest.mark.netguard
    def test_private_url_refused_by_ssrf_guard(self, fake_db, as_user):
        tc = as_user(ADMIN)
        for url in ("http://127.0.0.1:5432/", "http://169.254.169.254/latest/meta-data",
                    "http://agent.internal/"):
            r = tc.put("/api/clients/1/monitoring", json={"add_sources": [url]})
            assert r.status_code == 400, url
            assert "refused" in r.json()["detail"]
        assert not fake_db.clients[1]["metadata"].get("monitored_sources")


# ---------------------------------------------------------------------------
# Chat: scripted model reply → real tool dispatch → DB change + actions
# ---------------------------------------------------------------------------

def _scripted(*replies):
    """llm.achat stand-in returning the given replies in order."""
    return AsyncMock(side_effect=list(replies))


class TestChatControl:
    def test_set_client_monitoring_through_chat(self, fake_db, as_user):
        model = _scripted(
            {"content": "", "tool_calls": [{"id": "c1", "name": "set_client_monitoring",
                                            "arguments": {"client": "bosch", "level": "high"}}]},
            {"content": "Bosch AG is now checked every 6 hours.", "tool_calls": []},
        )
        with patch("routers.chat.llm.achat", model):
            r = as_user(ADMIN).post("/api/chat", json={"message": "check Bosch more often"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["answer"] == "Bosch AG is now checked every 6 hours."
        assert len(d["actions"]) == 1
        act = d["actions"][0]
        assert act["tool"] == "set_client_monitoring" and act["ok"] is True
        assert "normal → high" in act["summary"]
        assert fake_db.clients[2]["metadata"]["watch_level"] == "high"
        assert fake_db.heartbeats[fake_db.clients[2]["metadata"]["watch_hb_id"]]["agent_type"] == "client_watch"
        # the tool result the model saw carries the new schedule
        tool_msg = model.await_args_list[1].args[0][-1]
        assert tool_msg["role"] == "tool" and "Next page check" in tool_msg["content"]
        # the control tools were offered to the model
        offered = {t["function"]["name"] for t in model.await_args_list[0].args[1]}
        assert {"set_client_monitoring", "pause_agents", "draft_outreach"} <= offered
        assert not any("send" in n for n in offered)

    def test_ambiguous_client_asks_back(self, fake_db, as_user):
        model = _scripted(
            {"content": "", "tool_calls": [{"id": "c1", "name": "set_client_monitoring",
                                            "arguments": {"client": "ACME", "level": "intense"}}]},
            {"content": "Which ACME do you mean?", "tool_calls": []},
        )
        with patch("routers.chat.llm.achat", model):
            d = as_user(ADMIN).post("/api/chat", json={"message": "watch ACME intensely"}).json()
        assert d["actions"][0]["ok"] is False
        assert "several clients" in model.await_args_list[1].args[0][-1]["content"]
        assert "watch_level" not in fake_db.clients[1]["metadata"]
        assert "watch_level" not in fake_db.clients[3]["metadata"]

    def test_member_cannot_pause_agents_via_chat(self, fake_db, as_user):
        model = _scripted(
            {"content": "", "tool_calls": [{"id": "c1", "name": "pause_agents", "arguments": {}}]},
            {"content": "Only an admin can do that.", "tool_calls": []},
        )
        with patch("routers.chat.llm.achat", model):
            d = as_user(OTHER_MEMBER).post("/api/chat", json={"message": "pause all agents"}).json()
        assert d["actions"] == [{"tool": "pause_agents", "summary": "Not changed: Admin only", "ok": False}]
        assert not fake_db.org_settings[1].get("kill_switch")

    def test_admin_pause_and_autonomy_level(self, fake_db, as_user):
        model = _scripted(
            {"content": "", "tool_calls": [
                {"id": "c1", "name": "pause_agents", "arguments": {}},
                {"id": "c2", "name": "set_autonomy_level", "arguments": {"level": 2}}]},
            {"content": "Paused; autonomy level 2.", "tool_calls": []},
        )
        with patch("routers.chat.llm.achat", model):
            d = as_user(ADMIN).post("/api/chat", json={"message": "pause agents, then level 2"}).json()
        assert [a["ok"] for a in d["actions"]] == [True, True]
        assert fake_db.org_settings[1] == {"kill_switch": True, "autonomy_level": 2}

    def test_member_cannot_set_intense_via_chat(self, fake_db, as_user):
        model = _scripted(
            {"content": "", "tool_calls": [{"id": "c1", "name": "set_client_monitoring",
                                            "arguments": {"client": "Bosch AG", "level": "intense"}}]},
            {"content": "Not allowed.", "tool_calls": []},
        )
        with patch("routers.chat.llm.achat", model):
            d = as_user(OWNER_MEMBER).post("/api/chat", json={"message": "watch Bosch intensely"}).json()
        assert d["actions"][0]["ok"] is False and "admin" in d["actions"][0]["summary"]
        assert "watch_level" not in fake_db.clients[2]["metadata"]

    def test_read_only_answer_has_empty_actions(self, fake_db, as_user):
        model = _scripted({"content": "Hello.", "tool_calls": []})
        with patch("routers.chat.llm.achat", model):
            d = as_user(ADMIN).post("/api/chat", json={"message": "hi"}).json()
        assert d["actions"] == [] and d["answer"] == "Hello."

    @pytest.mark.asyncio
    async def test_draft_outreach_only_drafts(self, fake_db):
        from routers import chat_control
        draft = AsyncMock(return_value={"id": 5, "state": "draft"})
        with patch("routers.outreach._create_draft", draft):
            text, action = await chat_control.run_control_tool(
                "draft_outreach", {"client": "Bosch", "subject": "Hi", "body": "Hello"}, ADMIN)
        assert action["ok"] and "NOT sent" in text
        assert draft.await_args.kwargs["source"] == "agent"
        assert not any("send" in n or "approve" in n for n in chat_control.CONTROL_TOOL_NAMES)
