"""
tests/test_pipeline.py — Pipeline integration tests.

Tests session promotion end-to-end: file I/O, DB indexing,
metadata state transitions, pipeline sweep behaviour, and the manual
promote HTTP endpoint.

Strategy:
  - server.BASE_DIR is patched to a tmp_path so all data/ reads/writes
    go to a temp tree and never touch real data.
  - DB calls are either disabled (DB_AVAILABLE=False) or wired through
    _sync_run so AsyncMocks return their configured values without needing
    the real DB pool.
  - Ollama calls (extract_entities) are patched to return fixture entities.
"""

import asyncio
import json
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_SESSION_DIR = FIXTURES / "sessions" / "fixture_session"
FIXTURE_TRANSCRIPT = FIXTURES / "transcripts" / "acme_gmbh.txt"
FIXTURE_SUMMARY = FIXTURES / "summaries" / "acme_gmbh.md"
SESSION_ID = "20260101-120000"

FIXTURE_ENTITIES = {
    "companies": [
        {"name": "Acme GmbH", "confidence": "high"},
        {"name": "NorthStar Solutions", "confidence": "medium"},
    ],
    "people": [
        {"name": "Sarah Berger", "role": "Account Executive", "confidence": "high"},
        {"name": "Marcus Weber", "role": "Kunde bei Acme GmbH", "confidence": "high"},
        {"name": "Jana Kiefer", "role": "Vertriebsleiterin", "confidence": "high"},
    ],
    "topics": ["CRM-System Salesforce", "Demo-Vereinbarung"],
}

BASE_CONFIG = {
    "vault_path": "",  # filled per test
    "language": "de",
    "ollama_model": "llama3.2",
    "embed_model": "nomic-embed-text",
    "embed_dim": 768,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _seed_session(base_dir: Path, session_id: str, status: str = "staged") -> None:
    """Write fixture files into base_dir/data/{raw,staged}/{session_id}/."""
    raw_dir = base_dir / "data" / "raw" / session_id
    staged_dir = base_dir / "data" / "staged" / session_id
    for d in (raw_dir, staged_dir, base_dir / "data" / "sorted"):
        d.mkdir(parents=True, exist_ok=True)

    shutil.copy(FIXTURE_TRANSCRIPT, raw_dir / "transcript.txt")
    shutil.copy(FIXTURE_SUMMARY, staged_dir / "summary.md")

    meta = json.loads((FIXTURE_SESSION_DIR / "metadata.json").read_text())
    meta.update({"session_id": session_id, "status": status})
    (staged_dir / "metadata.json").write_text(json.dumps(meta, indent=2))


def _read_meta(base_dir: Path, session_id: str) -> dict:
    return json.loads(
        (base_dir / "data" / "staged" / session_id / "metadata.json").read_text()
    )


def _sync_run(coro, timeout=60):
    """Run a coroutine in a fresh, isolated event loop.

    Used as a drop-in replacement for db._run_coro_from_thread so that
    AsyncMock-based db stubs are actually awaited in sync test contexts.
    """
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _promote(base_dir: Path, vault: Path, session_id: str = SESSION_ID, db: bool = False):
    """Call _promote_session with a patched BASE_DIR and vault config."""
    from routers.pipeline import _promote_session

    cfg = {**BASE_CONFIG, "vault_path": str(vault)}
    with (
        patch("routers.pipeline.BASE_DIR", base_dir),
        patch("routers.pipeline.config", cfg),
        patch("routers.pipeline.DB_AVAILABLE", db),
    ):
        return _promote_session(session_id)


# ---------------------------------------------------------------------------
# TestPromotionRoundTrip
# ---------------------------------------------------------------------------

class TestPromotionRoundTrip:
    """_promote_session produces all expected outputs for a staged fixture session."""

    def test_returns_ok_and_title(self, staged_session, temp_vault_dir):
        base, sid = staged_session
        result = _promote(base, temp_vault_dir, sid)
        assert result["ok"] is True
        assert "Acme" in result["title"]

    def test_sorted_files_written(self, staged_session, temp_vault_dir):
        base, sid = staged_session
        _promote(base, temp_vault_dir, sid)
        assert (base / "data" / "sorted" / sid / "transcript.txt").is_file()
        assert (base / "data" / "sorted" / sid / "summary.md").is_file()

    def test_metadata_status_is_promoted(self, staged_session, temp_vault_dir):
        base, sid = staged_session
        _promote(base, temp_vault_dir, sid)
        meta = _read_meta(base, sid)
        assert meta["status"] == "promoted"
        assert meta["promoted_at"] is not None

    def test_db_document_created_with_meeting_type(self, staged_session, temp_vault_dir):
        base, sid = staged_session
        from routers.pipeline import _promote_session

        mock_index = AsyncMock(return_value=10)
        mock_upsert_client = AsyncMock(return_value=20)
        mock_upsert_contact = AsyncMock(return_value=30)
        mock_get_client = AsyncMock(return_value={"id": 20})
        mock_link = AsyncMock(return_value=None)
        mock_first_org = AsyncMock(return_value={"id": 1, "name": "North", "slug": "north"})

        mock_find_client  = AsyncMock(return_value=None)  # no existing similar client
        mock_find_contact = AsyncMock(return_value=None)  # no existing similar contact
        cfg = {**BASE_CONFIG, "vault_path": str(temp_vault_dir)}
        with (
            patch("routers.pipeline.BASE_DIR", base),
            patch("routers.pipeline.config", cfg),
            patch("routers.pipeline.DB_AVAILABLE", True),
            patch("routers.pipeline.db_module._run_coro_from_thread", side_effect=_sync_run),
            patch("routers.pipeline.db_module.get_embedding", return_value=[0.1] * 768),
            patch("routers.pipeline.db_module.get_first_org", mock_first_org),
            patch("routers.pipeline.db_module.index_document", mock_index),
            patch("routers.pipeline.db_module.find_similar_client", mock_find_client),
            patch("routers.pipeline.db_module.find_similar_contact", mock_find_contact),
            patch("routers.pipeline.db_module.upsert_client", mock_upsert_client),
            patch("routers.pipeline.db_module.upsert_contact", mock_upsert_contact),
            patch("routers.pipeline.db_module.get_client", mock_get_client),
            patch("routers.pipeline.db_module.link_document", mock_link),
        ):
            result = _promote_session(sid)

        assert result["ok"] is True
        mock_index.assert_called_once()
        _, kwargs = mock_index.call_args
        assert kwargs["doc_type"] == "meeting"
        assert kwargs["doc_id"] == sid
        # 2 companies → 2 upsert_client; 3 contacts → 3 upsert_contact
        assert mock_upsert_client.call_count == 2
        assert mock_upsert_contact.call_count == 3
        # 2 client links + 3 contact links
        assert mock_link.call_count == 5


# ---------------------------------------------------------------------------
# TestIdempotency
# ---------------------------------------------------------------------------

class TestIdempotency:
    """Calling _promote_session twice on the same session is a no-op the second time."""

    def test_second_promote_returns_already_promoted(self, staged_session, temp_vault_dir):
        base, sid = staged_session
        _promote(base, temp_vault_dir, sid)
        result2 = _promote(base, temp_vault_dir, sid)
        assert result2["ok"] is True
        assert result2.get("already_promoted") is True

    def test_second_promote_keeps_metadata_promoted(self, staged_session, temp_vault_dir):
        base, sid = staged_session
        _promote(base, temp_vault_dir, sid)
        _promote(base, temp_vault_dir, sid)
        assert _read_meta(base, sid)["status"] == "promoted"


# ---------------------------------------------------------------------------
# TestMetadataTransitions
# ---------------------------------------------------------------------------

class TestMetadataTransitions:
    """metadata.json progresses correctly through the pipeline states."""

    def test_initial_status_is_staged(self, staged_session):
        base, sid = staged_session
        assert _read_meta(base, sid)["status"] == "staged"

    def test_update_metadata_patches_fields(self, staged_session):
        base, sid = staged_session
        from routers.pipeline import _update_session_metadata, _read_session_metadata

        with patch("routers.pipeline.BASE_DIR", base):
            _update_session_metadata(sid, status="agent_working", agent_run_id=42)
            meta = _read_session_metadata(sid)

        assert meta["status"] == "agent_working"
        assert meta["agent_run_id"] == 42

    async def test_trigger_enrichment_transitions_staged_to_promoted(
        self, staged_session, temp_vault_dir
    ):
        base, sid = staged_session
        from routers.pipeline import _trigger_enrichment

        status_log: list[str] = []
        import routers.pipeline as _pl

        original_update = _pl._update_session_metadata

        def _track_update(session_id, **fields):
            if "status" in fields:
                status_log.append(fields["status"])
            original_update(session_id, **fields)

        cfg = {**BASE_CONFIG, "vault_path": str(temp_vault_dir)}
        mock_run_id = 99
        with (
            patch("routers.pipeline.BASE_DIR", base),
            patch("routers.pipeline.config", cfg),
            patch("routers.pipeline.DB_AVAILABLE", True),
            patch("routers.pipeline._update_session_metadata", side_effect=_track_update),
            patch("routers.pipeline.extract_entities", return_value=FIXTURE_ENTITIES),
            patch("routers.pipeline.db_module.create_agent_run", new_callable=AsyncMock,
                  return_value=mock_run_id),
            patch("routers.pipeline.db_module.update_agent_run", new_callable=AsyncMock),
            patch("agents._legacy.enrichment.run_enrichment", new_callable=AsyncMock,
                  return_value={"enriched": 2, "docs": ["d1"], "errors": []}),
            # _promote_session's DB block: get_first_org returns None → block skipped gracefully.
            # _run_coro_from_thread must be patched too so the unawaited coroutine is consumed.
            patch("routers.pipeline.db_module.get_first_org", new_callable=AsyncMock, return_value=None),
            patch("routers.pipeline.db_module._run_coro_from_thread", side_effect=_sync_run),
        ):
            await _trigger_enrichment(sid, org_id=1)

        # Status must have passed through agent_working → agent_done → promoted
        assert "agent_working" in status_log
        assert "agent_done" in status_log
        assert status_log[-1] == "promoted"
        assert status_log.index("agent_working") < status_log.index("agent_done")
        assert status_log.index("agent_done") < status_log.index("promoted")


# ---------------------------------------------------------------------------
# TestPipelineSweep
# ---------------------------------------------------------------------------

class TestPipelineSweep:
    """_pipeline_sweep triggers enrichment for unprocessed sessions."""

    async def test_sweep_triggers_staged_and_failed_sessions(
        self, tmp_path, temp_vault_dir
    ):
        for d in ("data/raw", "data/staged", "data/sorted"):
            (tmp_path / d).mkdir(parents=True)

        _seed_session(tmp_path, "session-a", status="staged")
        _seed_session(tmp_path, "session-b", status="failed")

        from routers.pipeline import _pipeline_sweep

        cfg = {**BASE_CONFIG, "vault_path": str(temp_vault_dir)}
        with (
            patch("routers.pipeline.BASE_DIR", tmp_path),
            patch("routers.pipeline.config", cfg),
            patch("routers.pipeline.DB_AVAILABLE", False),
            patch("routers.pipeline._trigger_enrichment", new_callable=AsyncMock) as mock_trigger,
        ):
            await _pipeline_sweep()
            # Let any created tasks complete
            await asyncio.sleep(0)

        triggered = {c.args[0] for c in mock_trigger.call_args_list}
        assert "session-a" in triggered
        assert "session-b" in triggered
        assert mock_trigger.call_count == 2

    async def test_sweep_skips_promoted_and_agent_working(
        self, tmp_path, temp_vault_dir
    ):
        for d in ("data/raw", "data/staged", "data/sorted"):
            (tmp_path / d).mkdir(parents=True)

        _seed_session(tmp_path, "done-session", status="promoted")
        _seed_session(tmp_path, "working-session", status="agent_working")
        _seed_session(tmp_path, "new-session", status="staged")

        from routers.pipeline import _pipeline_sweep

        cfg = {**BASE_CONFIG, "vault_path": str(temp_vault_dir)}
        with (
            patch("routers.pipeline.BASE_DIR", tmp_path),
            patch("routers.pipeline.config", cfg),
            patch("routers.pipeline.DB_AVAILABLE", False),
            patch("routers.pipeline._trigger_enrichment", new_callable=AsyncMock) as mock_trigger,
        ):
            await _pipeline_sweep()
            await asyncio.sleep(0)

        triggered = {c.args[0] for c in mock_trigger.call_args_list}
        assert "new-session" in triggered
        assert "done-session" not in triggered
        assert "working-session" not in triggered

    async def test_sweep_skips_session_without_summary(
        self, tmp_path, temp_vault_dir
    ):
        for d in ("data/raw", "data/staged", "data/sorted"):
            (tmp_path / d).mkdir(parents=True)

        # Seed without a summary.md (Ollama still running)
        sid = "no-summary-session"
        raw_dir = tmp_path / "data" / "raw" / sid
        staged_dir = tmp_path / "data" / "staged" / sid
        raw_dir.mkdir(parents=True)
        staged_dir.mkdir(parents=True)
        shutil.copy(FIXTURE_TRANSCRIPT, raw_dir / "transcript.txt")
        meta = {"session_id": sid, "status": "staged"}
        (staged_dir / "metadata.json").write_text(json.dumps(meta))

        from routers.pipeline import _pipeline_sweep

        cfg = {**BASE_CONFIG, "vault_path": str(temp_vault_dir)}
        with (
            patch("routers.pipeline.BASE_DIR", tmp_path),
            patch("routers.pipeline.config", cfg),
            patch("routers.pipeline.DB_AVAILABLE", False),
            patch("routers.pipeline._trigger_enrichment", new_callable=AsyncMock) as mock_trigger,
        ):
            await _pipeline_sweep()
            await asyncio.sleep(0)

        assert mock_trigger.call_count == 0


# ---------------------------------------------------------------------------
# TestManualPromoteEndpoint
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def pipeline_client():
    """TestClient for pipeline endpoint tests — startup patched, real auth dependency."""
    with (
        patch("server.get_live_model", return_value=MagicMock()),
        patch("server.db_module.init_db", new_callable=AsyncMock),
        patch("server.db_module.close_db", new_callable=AsyncMock),
        patch("server.DB_AVAILABLE", False),
    ):
        from server import app
        with TestClient(app, raise_server_exceptions=True) as client:
            yield client


USER_ORG_1 = {"id": 11, "org_id": 1, "username": "anna", "display_name": "Anna", "role": "member"}
USER_ORG_2 = {"id": 22, "org_id": 2, "username": "ben", "display_name": "Ben", "role": "member"}
TOKENS = {"tok-org1": USER_ORG_1, "tok-org2": USER_ORG_2}


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _stamp_org(base_dir: Path, session_id: str, org_id) -> None:
    path = base_dir / "data" / "staged" / session_id / "metadata.json"
    meta = json.loads(path.read_text())
    if org_id is None:
        meta.pop("org_id", None)
    else:
        meta["org_id"] = org_id
    path.write_text(json.dumps(meta, indent=2))


@pytest.fixture
def staged_env(tmp_path, temp_vault_dir):
    """Temp data tree + the real auth path, backed by a fake token table.

    Org 1 is the deployment's first org (the owner of sessions staged before
    org stamping existed).
    """
    for d in ("data/raw", "data/staged", "data/sorted"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    cfg = {**BASE_CONFIG, "vault_path": str(temp_vault_dir), "agent_service_token": "svc-secret"}

    async def _lookup(token):
        return TOKENS.get(token)

    with (
        patch("routers.pipeline.BASE_DIR", tmp_path),
        patch("routers.pipeline.config", cfg),
        patch("routers.pipeline.DB_AVAILABLE", False),
        patch("routers.auth.DB_AVAILABLE", True),
        patch("routers.auth.db_module.get_user_by_token", new=_lookup),
        patch("routers.operator.is_suspended", new_callable=AsyncMock, return_value=False),
        patch("context._default_org_id", new_callable=AsyncMock, return_value=1),
    ):
        yield tmp_path, cfg


class TestManualPromoteEndpoint:
    """POST /api/pipeline/staged/{id}/promote via HTTP."""

    def test_promote_returns_200_and_ok(self, staged_env, pipeline_client):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 1)

        resp = pipeline_client.post(f"/api/pipeline/staged/{SESSION_ID}/promote", headers=_bearer("tok-org1"))

        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_promoted_session_appears_in_staged_list(self, staged_env, pipeline_client):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 1)

        pipeline_client.post(f"/api/pipeline/staged/{SESSION_ID}/promote", headers=_bearer("tok-org1"))
        list_resp = pipeline_client.get("/api/pipeline/staged", headers=_bearer("tok-org1"))

        assert list_resp.status_code == 200
        sessions = list_resp.json()["sessions"]
        matching = [s for s in sessions if s.get("session_id") == SESSION_ID]
        assert len(matching) == 1
        assert matching[0]["status"] == "promoted"


class TestStagedSessionAccessControl:
    """The staged-session endpoints need a login and never cross an org boundary."""

    @pytest.mark.parametrize("method,path,body", [
        ("get",  "/api/pipeline/staged", None),
        ("get",  f"/api/pipeline/staged/{SESSION_ID}", None),
        ("get",  f"/api/transcript/session/{SESSION_ID}", None),
        ("post", f"/api/pipeline/staged/{SESSION_ID}/promote", None),
        ("post", "/api/export", {"session_id": SESSION_ID}),
    ])
    def test_requires_auth(self, staged_env, pipeline_client, method, path, body):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 1)

        kwargs = {"json": body} if body is not None else {}
        assert getattr(pipeline_client, method)(path, **kwargs).status_code == 401
        bad = getattr(pipeline_client, method)(path, headers=_bearer("not-a-token"), **kwargs)
        assert bad.status_code == 401
        assert _read_meta(tmp_path, SESSION_ID)["status"] == "staged"

    def test_other_org_cannot_read_or_promote(self, staged_env, pipeline_client):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 1)
        h = _bearer("tok-org2")

        assert pipeline_client.get(f"/api/pipeline/staged/{SESSION_ID}", headers=h).status_code == 404
        assert pipeline_client.get(f"/api/transcript/session/{SESSION_ID}", headers=h).status_code == 404
        assert pipeline_client.post(f"/api/pipeline/staged/{SESSION_ID}/promote", headers=h).status_code == 404
        assert pipeline_client.post("/api/export", json={"session_id": SESSION_ID}, headers=h).status_code == 404
        assert _read_meta(tmp_path, SESSION_ID)["status"] == "staged"

    def test_list_shows_only_own_org(self, staged_env, pipeline_client):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, "session-org1")
        _stamp_org(tmp_path, "session-org1", 1)
        _seed_session(tmp_path, "session-org2")
        _stamp_org(tmp_path, "session-org2", 2)
        _seed_session(tmp_path, "session-legacy")      # staged before org stamping
        _stamp_org(tmp_path, "session-legacy", None)

        def ids(token):
            r = pipeline_client.get("/api/pipeline/staged", headers=_bearer(token))
            assert r.status_code == 200
            return {s["session_id"] for s in r.json()["sessions"]}

        assert ids("tok-org1") == {"session-org1", "session-legacy"}   # org 1 is the first org
        assert ids("tok-org2") == {"session-org2"}

    def test_owner_can_read(self, staged_env, pipeline_client):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 2)
        h = _bearer("tok-org2")

        assert pipeline_client.get(f"/api/pipeline/staged/{SESSION_ID}", headers=h).json()["session_id"] == SESSION_ID
        assert pipeline_client.get(f"/api/transcript/session/{SESSION_ID}", headers=h).status_code == 200

    def test_service_token_may_promote(self, staged_env, pipeline_client):
        tmp_path, _ = staged_env
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 2)

        resp = pipeline_client.post(f"/api/pipeline/staged/{SESSION_ID}/promote", headers=_bearer("svc-secret"))
        assert resp.status_code == 200 and resp.json()["ok"] is True
        # ...but it is not a user: the read endpoints stay user-only
        assert pipeline_client.get("/api/pipeline/staged", headers=_bearer("svc-secret")).status_code == 401

    def test_blank_service_token_never_authenticates(self, staged_env, pipeline_client):
        tmp_path, cfg = staged_env
        cfg["agent_service_token"] = ""
        _seed_session(tmp_path, SESSION_ID)
        _stamp_org(tmp_path, SESSION_ID, 1)

        for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer"}):
            resp = pipeline_client.post(f"/api/pipeline/staged/{SESSION_ID}/promote", headers=headers)
            assert resp.status_code == 401
        assert _read_meta(tmp_path, SESSION_ID)["status"] == "staged"

    @pytest.mark.parametrize("bad_id", ["../../etc", "..", "a/b", "x.y", "a" * 65])
    def test_rejects_path_like_session_ids(self, staged_env, pipeline_client, bad_id):
        resp = pipeline_client.post("/api/export", json={"session_id": bad_id}, headers=_bearer("tok-org1"))
        assert resp.status_code == 404

    def test_ingest_requires_auth_when_db_is_up(self, staged_env, pipeline_client):
        tmp_path, cfg = staged_env
        cfg["agent_service_token"] = ""          # blank token must not open the door
        with patch("routers.pipeline.DB_AVAILABLE", True):
            resp = pipeline_client.post(
                "/api/transcript/ingest",
                json={"session_id": "mac-1", "transcript_chunk": "hello", "is_final": True},
            )
        assert resp.status_code == 401
        assert list((tmp_path / "data" / "staged").iterdir()) == []


# ---------------------------------------------------------------------------
# TestOsintTriggerRouting
# ---------------------------------------------------------------------------

class TestOsintTriggerRouting:
    """Verify all agent types route to Pi after Phase 29 (Hermes retired)."""

    def test_trigger_osint_fires_to_pi_url(self, test_db_org_id):
        """osint must route to Pi."""
        from routers.agents import _get_service_url
        with patch("routers.agents.config") as mock_cfg:
            mock_cfg.get = lambda key, default=None: {
                "agent_service_url_pi": "http://pi:8001",
            }.get(key, default)
            url = _get_service_url("osint")
        assert url == "http://pi:8001", f"osint must route to Pi, got {url}"

    def test_trigger_research_fires_to_pi_url(self, test_db_org_id):
        """research must route to Pi."""
        from routers.agents import _get_service_url
        with patch("routers.agents.config") as mock_cfg:
            mock_cfg.get = lambda key, default=None: {
                "agent_service_url_pi": "http://pi:8001",
            }.get(key, default)
            url = _get_service_url("research")
        assert url == "http://pi:8001", f"research must route to Pi, got {url}"

    def test_monitor_routes_to_pi(self, test_db_org_id):
        """monitor must route to Pi after Phase 29 (Hermes retired)."""
        from routers.agents import _get_service_url
        with patch("routers.agents.config") as mock_cfg:
            mock_cfg.get = lambda key, default=None: {
                "agent_service_url_pi": "http://pi:8001",
            }.get(key, default)
            url = _get_service_url("monitor")
        assert url == "http://pi:8001", f"monitor must route to Pi, got {url}"

    def test_all_formerly_hermes_types_route_to_pi(self):
        """After Phase 29, monitor/product_research/pain_point_research/match_monitor all go to Pi."""
        from routers.agents import _get_service_url
        formerly_hermes = ["monitor", "product_research", "pain_point_research", "match_monitor"]
        with patch("routers.agents.config") as mock_cfg:
            mock_cfg.get = lambda key, default=None: {
                "agent_service_url_pi": "http://pi:8001",
            }.get(key, default)
            for agent_type in formerly_hermes:
                url = _get_service_url(agent_type)
                assert url == "http://pi:8001", f"{agent_type} must route to Pi, got {url}"
