"""The Telegram webhook must only take updates Telegram itself sent.

Anyone can POST to a public URL. Without the secret_token check a forged update
with a victim's chat id unlinks their chat (/stop) or runs knowledge-base
questions on their org's LLM budget, answered into their chat.
"""

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import context
from routers import notifications as router_mod

UPDATE = {"update_id": 1, "message": {"chat": {"id": 111}, "from": {"id": 111}, "text": "/stop"}}


@pytest.fixture
def client(monkeypatch):
    handled = []

    async def fake_handle(update):
        handled.append(update)

    monkeypatch.setattr(router_mod._notify, "handle_update", fake_handle)
    monkeypatch.setitem(context.config, "notifications", {})
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    app = FastAPI()
    app.include_router(router_mod.router)
    with TestClient(app) as c:
        c.handled = handled
        yield c


def _webhook_mode(monkeypatch, secret="s3cret-token"):
    monkeypatch.setitem(context.config, "notifications",
                        {"telegram_webhook_url": "https://buzzowl.example/api/telegram/webhook",
                         "telegram_webhook_secret": secret})


def test_webhook_is_off_in_polling_mode(client):
    r = client.post("/api/telegram/webhook", json=UPDATE)
    assert r.status_code == 404
    assert client.handled == []


def test_webhook_refuses_update_without_secret_header(client, monkeypatch):
    _webhook_mode(monkeypatch)
    r = client.post("/api/telegram/webhook", json=UPDATE)
    assert r.status_code == 403
    assert client.handled == []


def test_webhook_refuses_wrong_secret(client, monkeypatch):
    _webhook_mode(monkeypatch)
    r = client.post("/api/telegram/webhook", json=UPDATE,
                    headers={"X-Telegram-Bot-Api-Secret-Token": "guess"})
    assert r.status_code == 403
    assert client.handled == []


def test_webhook_without_configured_secret_fails_closed(client, monkeypatch):
    _webhook_mode(monkeypatch, secret="")
    r = client.post("/api/telegram/webhook", json=UPDATE,
                    headers={"X-Telegram-Bot-Api-Secret-Token": ""})
    assert r.status_code == 403
    assert client.handled == []


def test_webhook_accepts_telegrams_secret(client, monkeypatch):
    _webhook_mode(monkeypatch)
    r = client.post("/api/telegram/webhook", json=UPDATE,
                    headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret-token"})
    assert r.status_code == 200
    assert client.handled == [UPDATE]


def test_secret_may_come_from_the_environment(client, monkeypatch):
    _webhook_mode(monkeypatch, secret="")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "from-env")
    r = client.post("/api/telegram/webhook", json=UPDATE,
                    headers={"X-Telegram-Bot-Api-Secret-Token": "from-env"})
    assert r.status_code == 200
