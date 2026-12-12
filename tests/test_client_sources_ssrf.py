"""The older client-sources endpoint must refuse internal addresses, like
/api/clients/{id}/monitoring does."""

from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from routers import knowledge as knowledge_router
from routers.auth import current_user

USER = {"id": 1, "org_id": 1, "role": "admin", "username": "u"}


@pytest.fixture
def tc(monkeypatch):
    fake = AsyncMock()
    fake.get_client.return_value = {"id": 10, "name": "ACME", "metadata": {}}
    monkeypatch.setattr(knowledge_router, "db_module", fake)
    monkeypatch.setattr(knowledge_router, "DB_AVAILABLE", True)
    app = FastAPI()
    app.include_router(knowledge_router.router)
    app.dependency_overrides[current_user] = lambda: USER
    with TestClient(app) as c:
        c.fake = fake
        yield c


@pytest.mark.netguard
@pytest.mark.parametrize("url", [
    "http://127.0.0.1:5432/",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/admin",
    "http://[::1]/",
])
def test_internal_source_urls_are_refused(tc, url):
    r = tc.put("/api/clients/ACME/sources", json={"sources": [{"url": url}]})
    assert r.status_code == 400
    tc.fake.update_client_metadata.assert_not_awaited()


def test_public_source_url_is_stored(tc, monkeypatch):
    async def ok(url):
        return None
    monkeypatch.setattr(knowledge_router.netguard, "acheck_public_url", ok)
    r = tc.put("/api/clients/ACME/sources", json={"sources": [{"url": "https://acme.example/news"}]})
    assert r.status_code == 200
    tc.fake.update_client_metadata.assert_awaited_once()
