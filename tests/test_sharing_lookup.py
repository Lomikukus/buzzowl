"""Share-invite lookup must not be a directory of every other tenant's users."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import context
import db as db_real
from routers import sharing as sharing_router
from routers.auth import current_user

ME = {"id": 1, "org_id": 10, "role": "member", "username": "me", "email": "me@a.example"}
ROWS = [
    {"id": 7, "org_id": 20, "username": "alice", "display_name": "Alice", "email": None, "org_name": "Org B"},
    {"id": 8, "org_id": 30, "username": "bob", "display_name": "Bob", "email": "bob@c.example", "org_name": "Org C"},
]


class _FakeDB:
    def __init__(self):
        self.queries = []

    async def find_users_global(self, q, exclude_org_id=None, limit=5):
        self.queries.append(q)
        if "@" in q:
            return [r for r in ROWS if (r["email"] or "") == q.lower()]
        return ROWS


@pytest.fixture
def client(monkeypatch):
    fake = _FakeDB()
    monkeypatch.setattr(sharing_router, "db_module", fake)
    monkeypatch.setattr(sharing_router, "DB_AVAILABLE", True)
    monkeypatch.setitem(context.config, "sharing", {})
    app = FastAPI()
    app.include_router(sharing_router.router)
    app.dependency_overrides[current_user] = lambda: ME
    with TestClient(app) as c:
        c.fake = fake
        yield c


def test_name_prefix_does_not_list_other_orgs_users_by_default(client):
    r = client.get("/api/sharing/lookup", params={"q": "%%%"})
    assert r.status_code == 200
    assert r.json()["users"] == []
    r = client.get("/api/sharing/lookup", params={"q": "ali"})
    assert r.json()["users"] == []
    assert client.fake.queries == []                    # nothing was even looked up


def test_exact_email_still_finds_the_person(client):
    r = client.get("/api/sharing/lookup", params={"q": "Bob@C.example"})
    users = r.json()["users"]
    assert [u["user_id"] for u in users] == [8]


def test_directory_search_can_be_switched_on(client, monkeypatch):
    monkeypatch.setitem(context.config, "sharing", {"directory_search": True})
    r = client.get("/api/sharing/lookup", params={"q": "ali"})
    assert [u["user_id"] for u in r.json()["users"]] == [7, 8]


class _Conn:
    def __init__(self, sink):
        self.sink = sink

    async def fetch(self, sql, *args):
        self.sink.append((sql, args))
        return []


class _Pool:
    def __init__(self):
        self.calls = []

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self_inner):
                return _Conn(pool.calls)

            async def __aexit__(self_inner, *exc):
                return False
        return _Ctx()


async def test_find_users_global_matches_wildcards_literally(monkeypatch):
    pool = _Pool()
    monkeypatch.setattr(db_real, "_pool", pool)
    await db_real.find_users_global("50%_off\\x")
    sql, args = pool.calls[0]
    assert "ESCAPE" in sql
    assert "50\\%\\_off\\\\x%" in args
