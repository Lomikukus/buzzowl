"""Tests for GET/POST /api/llm/config — the admin provider/role editor.

Handlers are exercised directly (Depends bypassed by passing a user dict),
matching the pattern used elsewhere in this suite. config.yaml writes go to a
tmp file via the module's _CONFIG_YAML_PATH seam — the repo config is never
touched.
"""

import pytest
from fastapi import HTTPException

import context
from routers import transcription as tr

ADMIN = {"role": "admin", "id": 1}
MEMBER = {"role": "member", "id": 2}


@pytest.fixture()
def cfg(monkeypatch, tmp_path):
    """Shared live config dict patched into both context and the router module,
    plus a tmp config.yaml the POST handler persists to."""
    shared = {
        "llm": {
            "providers": {
                "openrouter": {"kind": "openai-compat",
                               "base_url": "https://openrouter.ai/api/v1",
                               "api_key": "sk-or-secret",
                               "api_key_env": "OPENROUTER_API_KEY"},
                "ollama": {"kind": "openai-compat",
                           "base_url": "http://localhost:11434/v1",
                           "api_key": "local"},
            },
            "roles": {
                "default": {"provider": "openrouter", "model": "m1"},
                "summary": {"provider": "ollama", "model": "m2"},
            },
        }
    }
    yaml_path = tmp_path / "config.yaml"
    yaml_path.write_text("llm: {}\nother_key: keep-me\n", encoding="utf-8")
    monkeypatch.setattr(context, "config", shared)
    monkeypatch.setattr(tr, "config", shared)
    monkeypatch.setattr(tr, "_CONFIG_YAML_PATH", yaml_path)
    return shared, yaml_path


def _valid_body():
    return {
        "providers": {
            "openrouter": {"kind": "openai-compat",
                           "base_url": "https://openrouter.ai/api/v1",
                           "api_key": tr._KEY_MASK,
                           "api_key_env": "OPENROUTER_API_KEY"},
        },
        "roles": {"default": {"provider": "openrouter", "model": "new/model"}},
    }


# ---------------------------------------------------------------------------
# Auth + masking
# ---------------------------------------------------------------------------

async def test_non_admin_forbidden(cfg):
    with pytest.raises(HTTPException) as exc:
        await tr.get_llm_config(user=MEMBER)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        await tr.save_llm_config(_valid_body(), user=MEMBER)
    assert exc.value.status_code == 403


async def test_get_masks_inline_keys(cfg):
    result = await tr.get_llm_config(user=ADMIN)
    orp = result["providers"]["openrouter"]
    assert orp["api_key"] == tr._KEY_MASK          # never the raw key
    assert orp["has_key"] is True
    assert "sk-or-secret" not in str(result)
    assert result["explicit"] is True


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

async def test_rejects_unknown_kind(cfg):
    body = _valid_body()
    body["providers"]["openrouter"]["kind"] = "grpc"
    with pytest.raises(HTTPException) as exc:
        await tr.save_llm_config(body, user=ADMIN)
    assert exc.value.status_code == 400
    assert "kind" in exc.value.detail


async def test_rejects_role_with_missing_provider(cfg):
    body = _valid_body()
    body["roles"]["default"]["provider"] = "ghost"
    with pytest.raises(HTTPException) as exc:
        await tr.save_llm_config(body, user=ADMIN)
    assert "unknown provider" in exc.value.detail


async def test_rejects_missing_base_url_for_openai_compat(cfg):
    body = _valid_body()
    body["providers"]["openrouter"].pop("base_url")
    with pytest.raises(HTTPException) as exc:
        await tr.save_llm_config(body, user=ADMIN)
    assert "base_url" in exc.value.detail


async def test_rejects_missing_default_role(cfg):
    body = _valid_body()
    body["roles"] = {"chat": {"provider": "openrouter", "model": "m"}}
    with pytest.raises(HTTPException) as exc:
        await tr.save_llm_config(body, user=ADMIN)
    assert "default" in exc.value.detail


# ---------------------------------------------------------------------------
# Key preservation + persistence
# ---------------------------------------------------------------------------

async def test_masked_key_preserves_stored_value(cfg):
    shared, yaml_path = cfg
    result = await tr.save_llm_config(_valid_body(), user=ADMIN)
    # live config kept the real key even though the client sent the mask
    assert shared["llm"]["providers"]["openrouter"]["api_key"] == "sk-or-secret"
    # response is masked
    assert result["providers"]["openrouter"]["api_key"] == tr._KEY_MASK
    # persisted yaml carries the real key but other keys survive
    text = yaml_path.read_text(encoding="utf-8")
    assert "sk-or-secret" in text
    assert "keep-me" in text


async def test_real_key_overwrites(cfg):
    shared, _ = cfg
    body = _valid_body()
    body["providers"]["openrouter"]["api_key"] = "sk-or-NEW"
    await tr.save_llm_config(body, user=ADMIN)
    assert shared["llm"]["providers"]["openrouter"]["api_key"] == "sk-or-NEW"


async def test_empty_key_keeps_existing(cfg):
    shared, _ = cfg
    body = _valid_body()
    body["providers"]["openrouter"]["api_key"] = ""
    await tr.save_llm_config(body, user=ADMIN)
    assert shared["llm"]["providers"]["openrouter"]["api_key"] == "sk-or-secret"


async def test_roles_replaced_and_live(cfg):
    shared, _ = cfg
    await tr.save_llm_config(_valid_body(), user=ADMIN)
    assert shared["llm"]["roles"] == {"default": {"provider": "openrouter", "model": "new/model"}}
    # llm.resolve sees the update through the live config
    import llm
    provider, model = llm.resolve("default")
    assert provider.name == "openrouter"
    assert model == "new/model"


# ---------------------------------------------------------------------------
# OpenRouter OAuth connect
# ---------------------------------------------------------------------------

async def test_openrouter_start_requires_admin_and_callback(cfg):
    with pytest.raises(HTTPException) as exc:
        await tr.openrouter_oauth_start({"callback_url": "http://x/settings"}, user=MEMBER)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        await tr.openrouter_oauth_start({"callback_url": "javascript:alert(1)"}, user=ADMIN)
    assert exc.value.status_code == 400


async def test_openrouter_complete_without_pending_rejected(cfg):
    tr._or_pending.clear()
    with pytest.raises(HTTPException) as exc:
        await tr.openrouter_oauth_complete({"code": "abc"}, user=ADMIN)
    assert "start again" in exc.value.detail


async def test_openrouter_full_flow_stores_key(cfg, monkeypatch):
    shared, yaml_path = cfg
    d = await tr.openrouter_oauth_start(
        {"callback_url": "http://localhost:8000/settings"}, user=ADMIN)
    assert "openrouter.ai/auth" in d["auth_url"]
    assert "code_challenge=" in d["auth_url"]

    class _Resp:
        def raise_for_status(self): pass
        def json(self): return {"key": "sk-or-v1-provisioned"}

    class _Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None): return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    result = await tr.openrouter_oauth_complete({"code": "authcode"}, user=ADMIN)
    assert result["ok"] is True
    assert shared["llm"]["providers"]["openrouter"]["api_key"] == "sk-or-v1-provisioned"
    assert "sk-or-v1-provisioned" not in str(result)      # masked in response
    assert "sk-or-v1-provisioned" in yaml_path.read_text()  # persisted


async def test_gray_oauth_flag_gates_start(cfg):
    # flag absent/false → gray providers refused before any network call
    with pytest.raises(HTTPException) as exc:
        await tr.pi_oauth_start({"provider": "openai-codex"}, user=ADMIN)
    assert exc.value.status_code == 403
    assert "llm_oauth_gray_flows" in exc.value.detail
    # status endpoint reports disabled without proxying
    d = await tr.pi_oauth_status(user=ADMIN)
    assert d == {"enabled": False, "providers": {}}
    # non-admin blocked regardless
    with pytest.raises(HTTPException) as exc:
        await tr.pi_oauth_status(user=MEMBER)
    assert exc.value.status_code == 403


# ---------------------------------------------------------------------------
# Deployment-wide settings are not an org admin's to change once the install
# hosts more than one org (or lets anyone sign up).
# ---------------------------------------------------------------------------

def _orgs(monkeypatch, n):
    from unittest.mock import AsyncMock
    from routers import auth
    monkeypatch.setattr(auth, "DB_AVAILABLE", True)
    monkeypatch.setattr(auth.db_module, "list_orgs",
                        AsyncMock(return_value=[{"id": i + 1} for i in range(n)]))


async def _platform_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "BASE_DIR", tmp_path)
    return [
        lambda: tr.get_llm_config(user=ADMIN),
        lambda: tr.save_llm_config(_valid_body(), user=ADMIN),
        lambda: tr.save_settings({"hf_token": "hf_abc"}, user=ADMIN),
        lambda: tr.openrouter_oauth_start({}, user=ADMIN),
        lambda: tr.openrouter_oauth_complete({"code": "x"}, user=ADMIN),
        lambda: tr.pi_oauth_start({"provider": "github-copilot"}, user=ADMIN),
        lambda: tr.pi_oauth_disconnect({"provider": "github-copilot"}, user=ADMIN),
    ]


async def test_multi_org_admin_cannot_touch_platform_settings(cfg, tmp_path, monkeypatch):
    shared, yaml_path = cfg
    before = yaml_path.read_text(encoding="utf-8")
    _orgs(monkeypatch, 2)
    for call in await _platform_calls(tmp_path, monkeypatch):
        with pytest.raises(HTTPException) as exc:
            await call()
        assert exc.value.status_code == 403
        assert "operator" in exc.value.detail
    assert yaml_path.read_text(encoding="utf-8") == before
    assert not (tmp_path / ".env").exists()
    assert shared["llm"]["roles"]["default"]["model"] == "m1"


async def test_open_signup_blocks_platform_settings_even_with_one_org(cfg, tmp_path, monkeypatch):
    shared, yaml_path = cfg
    shared["hosted"] = {"signup_enabled": True}
    _orgs(monkeypatch, 1)
    for call in await _platform_calls(tmp_path, monkeypatch):
        with pytest.raises(HTTPException) as exc:
            await call()
        assert exc.value.status_code == 403


async def test_single_org_admin_keeps_access(cfg, tmp_path, monkeypatch):
    _orgs(monkeypatch, 1)
    monkeypatch.setattr(tr, "BASE_DIR", tmp_path)
    assert "providers" in await tr.get_llm_config(user=ADMIN)
    assert (await tr.save_settings({"hf_token": "hf_abc-DEF_123"}, user=ADMIN))["hf_token_set"] is True
    assert (tmp_path / ".env").read_text(encoding="utf-8") == 'HFTOKEN="hf_abc-DEF_123"\n'


@pytest.mark.parametrize("bad", ['x"\nBUZZOWL_SECRET_KEY="pwned', "a b", "tok\r\nADMIN_PASSWORD=x", 'q"q', "a" * 201])
async def test_hf_token_cannot_inject_env_lines(cfg, tmp_path, monkeypatch, bad):
    _orgs(monkeypatch, 1)
    monkeypatch.setattr(tr, "BASE_DIR", tmp_path)
    with pytest.raises(HTTPException) as exc:
        await tr.save_settings({"hf_token": bad}, user=ADMIN)
    assert exc.value.status_code == 400
    assert not (tmp_path / ".env").exists()
