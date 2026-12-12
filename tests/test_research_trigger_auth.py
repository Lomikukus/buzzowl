"""/api/research/trigger: a user token gets the same checks as every other
write endpoint (suspended workspaces are read-only)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from routers import agents as agents_router
import routers.operator as operator


def _req(token: str) -> Request:
    return Request({"type": "http", "client": ("127.0.0.1", 1234), "method": "POST",
                    "path": "/api/research/trigger", "query_string": b"", "scheme": "http",
                    "server": ("test", 80), "headers": [(b"authorization", f"Bearer {token}".encode())]})


@pytest.fixture
def fake_db(monkeypatch):
    fake = MagicMock()
    fake.get_user_by_token = AsyncMock(return_value={"id": 3, "org_id": 9, "role": "member"})
    monkeypatch.setattr(agents_router, "db_module", fake)
    monkeypatch.setattr(agents_router, "DB_AVAILABLE", True)
    import routers.auth as auth
    monkeypatch.setattr(auth, "db_module", fake)
    monkeypatch.setattr(auth, "DB_AVAILABLE", True)
    return fake


async def test_suspended_workspace_cannot_start_research(fake_db, monkeypatch):
    monkeypatch.setattr(operator, "is_suspended", AsyncMock(return_value=True))
    with pytest.raises(HTTPException) as exc:
        await agents_router.trigger_research_no_auth({"subject": "ACME"}, _req("user-token"))
    assert exc.value.status_code == 402


async def test_bad_token_is_401(fake_db, monkeypatch):
    fake_db.get_user_by_token.return_value = None
    with pytest.raises(HTTPException) as exc:
        await agents_router.trigger_research_no_auth({"subject": "ACME"}, _req("nope"))
    assert exc.value.status_code == 401
