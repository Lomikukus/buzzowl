"""The generic document PATCH must not be a side door into the outreach state
machine: approval is reserved to the sender or an admin (routers/outreach.py),
and the send worker mails anything whose metadata says state=approved."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from routers import knowledge
from routers.auth import current_user

MEMBER = {"id": 5, "org_id": 10, "role": "member", "username": "m"}
DOCS = {
    "outreach-1": {"id": 1, "doc_id": "outreach-1", "type": "outreach",
                   "metadata": {"state": "draft", "sender_user_id": 9}},
    "note-1": {"id": 2, "doc_id": "note-1", "type": "note", "metadata": {}},
}


class _FakeDB:
    def __init__(self):
        self.updates = []

    async def get_document(self, org_id, doc_id):
        return DOCS.get(doc_id) if org_id == 10 else None

    async def update_document(self, org_id, doc_id, patch):
        self.updates.append((doc_id, patch))
        return {**DOCS[doc_id], **patch}


@pytest.fixture
def client(monkeypatch):
    fake = _FakeDB()
    monkeypatch.setattr(knowledge, "db_module", fake)
    app = FastAPI()
    app.include_router(knowledge.router)
    app.dependency_overrides[current_user] = lambda: MEMBER
    with TestClient(app) as c:
        c.fake = fake
        yield c


def test_member_cannot_approve_outreach_through_document_patch(client):
    r = client.patch("/api/documents/outreach-1", json={"metadata": {"state": "approved"}})
    assert r.status_code == 409
    assert client.fake.updates == []


def test_outreach_body_cannot_be_swapped_through_document_patch(client):
    r = client.patch("/api/documents/outreach-1", json={"content": "different mail"})
    assert r.status_code == 409
    assert client.fake.updates == []


def test_other_documents_still_patch(client):
    r = client.patch("/api/documents/note-1", json={"title": "renamed"})
    assert r.status_code == 200
    assert client.fake.updates == [("note-1", {"title": "renamed"})]
