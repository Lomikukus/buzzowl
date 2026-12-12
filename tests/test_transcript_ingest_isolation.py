"""App transcript chunks are buffered per org: a session id is chosen by the
client, so another workspace sending the same id must not collect them."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from routers import pipeline

USERS = {
    "tok-a": {"id": 1, "org_id": 10, "username": "a", "display_name": "A"},
    "tok-b": {"id": 2, "org_id": 20, "username": "b", "display_name": "B"},
}


class _FakeDB:
    async def get_user_by_token(self, token):
        return USERS.get(token)


@pytest.fixture
def client(monkeypatch, tmp_path):
    staged = []

    async def fake_enrich(session_id, org_id):
        staged.append((session_id, org_id))

    monkeypatch.setattr(pipeline, "db_module", _FakeDB())
    monkeypatch.setattr(pipeline, "DB_AVAILABLE", True)
    monkeypatch.setattr(pipeline, "BASE_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "_trigger_enrichment", fake_enrich)
    monkeypatch.setattr(pipeline, "_write_session_metadata", lambda sid, meta: staged.append(("meta", meta["org_id"])))
    monkeypatch.setattr(pipeline, "_transcript_buffers", {})
    app = FastAPI()
    app.include_router(pipeline.router)
    with TestClient(app) as c:
        c.tmp = tmp_path
        yield c


def _post(c, token, **body):
    return c.post("/api/transcript/ingest", json=body, headers={"Authorization": f"Bearer {token}"})


def test_other_org_cannot_flush_a_foreign_session(client):
    assert _post(client, "tok-a", session_id="meeting-1", transcript_chunk="secret pricing for ACME").status_code == 200
    r = _post(client, "tok-b", session_id="meeting-1", is_final=True)
    assert r.json().get("warning") == "no chunks buffered"
    assert not any("secret" in p.read_text() for p in client.tmp.rglob("transcript.txt"))

    r = _post(client, "tok-a", session_id="meeting-1", is_final=True)
    assert r.json()["ok"] and "warning" not in r.json()
    texts = [p.read_text() for p in client.tmp.rglob("transcript.txt")]
    assert texts == ["secret pricing for ACME"]


def test_other_org_cannot_append_to_a_foreign_session(client):
    _post(client, "tok-a", session_id="m2", transcript_chunk="from A")
    _post(client, "tok-b", session_id="m2", transcript_chunk="injected by B")
    _post(client, "tok-a", session_id="m2", is_final=True)
    texts = [p.read_text() for p in client.tmp.rglob("transcript.txt")]
    assert texts == ["from A"]
