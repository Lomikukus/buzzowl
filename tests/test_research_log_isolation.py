"""The research log is an in-memory buffer shared by every workspace on the
install; each reader must see only their own org's entries."""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from agents import research_log
from routers import agents as agents_router
from routers.auth import current_user


@pytest.fixture(autouse=True)
def _empty_log():
    research_log._entries.clear()
    yield
    research_log._entries.clear()


def test_get_recent_returns_only_the_callers_org():
    research_log.info(1, "runner", "Acme GmbH", "org one finding")
    research_log.warn(2, "delegator", "Globex AG", "org two finding")

    mine = research_log.get_recent(1)
    assert [e["subject"] for e in mine] == ["Acme GmbH"]
    assert research_log.get_recent(2)[0]["message"] == "org two finding"
    assert research_log.get_recent(3) == []


def test_subject_filter_stays_inside_the_org():
    research_log.info(1, "runner", "Shared Name", "mine")
    research_log.info(2, "runner", "Shared Name", "theirs")
    got = research_log.get_recent(1, subject="shared name")
    assert [e["message"] for e in got] == ["mine"]


def test_endpoint_does_not_show_other_orgs():
    research_log.info(10, "runner", "My Client", "visible")
    research_log.error(20, "runner", "Other Tenant Client", "must not leak")

    app = FastAPI()
    app.include_router(agents_router.router)
    app.dependency_overrides[current_user] = lambda: {"id": 1, "org_id": 10, "role": "member"}
    with TestClient(app) as c:
        body = c.get("/api/research/log?n=500").json()

    assert body["count"] == 1
    assert body["entries"][0]["subject"] == "My Client"
    assert "Other Tenant Client" not in str(body)
