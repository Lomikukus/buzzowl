"""First-run LLM setup: /api/org/setup/* — paste a key, test it, store it encrypted."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

import context
import llm
import plans
import routers.org_settings as org

ADMIN = {"id": 1, "org_id": 1, "role": "admin"}
MEMBER = {"id": 2, "org_id": 1, "role": "member"}


@pytest.fixture(autouse=True)
def env(monkeypatch):
    """One org, an encryption key, a platform config whose default provider has no key."""
    cfg = {
        "agent_service_token": "unit-test-secret",
        "llm": {"providers": {"openrouter": {"kind": "openai-compat", "base_url": "https://openrouter.ai/api/v1",
                                             "api_key_env": "OPENROUTER_API_KEY"}},
                "roles": {"default": {"provider": "openrouter", "model": "deepseek/deepseek-v4-flash"}}},
        "hosted": {},
    }
    for var in ("BUZZOWL_SECRET_KEY", "OPENROUTER_API_KEY", "OPENROUTE", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(context, "config", cfg)
    monkeypatch.setattr(org, "_config", cfg)
    monkeypatch.setattr(org, "DB_AVAILABLE", True)
    monkeypatch.setattr(context, "DB_AVAILABLE", True)
    store = {"settings": {}}

    async def get_settings(org_id):
        return dict(store["settings"])

    async def update_settings(org_id, patch_):
        store["settings"] = {**store["settings"], **patch_}

    monkeypatch.setattr(org.db_module, "get_org_settings", get_settings)
    monkeypatch.setattr(org.db_module, "update_org_settings", update_settings)
    monkeypatch.setattr(context.db_module, "list_orgs", AsyncMock(return_value=[{"id": 1}]))
    monkeypatch.setattr(context.db_module, "llm_usage_month_cost", AsyncMock(return_value=0.0), raising=False)
    llm.invalidate_org_overlay()
    yield store
    llm.invalidate_org_overlay()


# -- status -----------------------------------------------------------------

async def test_status_fresh_install_needs_setup(env):
    s = await org.setup_status(user=ADMIN)
    assert s["llm_ready"] is False and s["source"] is None
    assert s["is_admin"] is True and s["can_store_keys"] is True
    assert [p["id"] for p in s["presets"]] == ["openrouter", "anthropic", "openai", "google", "opencode-go", "custom"]


async def test_status_ready_from_server_env_key(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-env")
    s = await org.setup_status(user=MEMBER)
    assert s["llm_ready"] is True and s["source"] == "server" and s["is_admin"] is False


async def test_status_never_returns_a_key(env):
    with patch.object(llm, "probe", return_value="OK"):
        await org.setup_llm({"provider": "anthropic", "api_key": "sk-ant-SECRET", "model": "claude-x"}, user=ADMIN)
    s = await org.setup_status(user=ADMIN)
    assert s["llm_ready"] is True and s["source"] == "workspace"
    assert s["provider"] == "anthropic" and s["model"] == "claude-x"
    assert "SECRET" not in repr(s)


async def test_status_reports_missing_encryption_key(env, monkeypatch):
    monkeypatch.setitem(context.config, "agent_service_token", "")
    assert (await org.setup_status(user=ADMIN))["can_store_keys"] is False


# -- save -------------------------------------------------------------------

async def test_save_tests_first_then_stores_encrypted(env):
    with patch.object(llm, "probe", return_value="OK") as probe:
        out = await org.setup_llm({"provider": "anthropic", "api_key": " sk-ant-123 ", "model": "claude-x"}, user=ADMIN)
    assert out == {"ok": True, "provider": "anthropic", "model": "claude-x", "reply": "OK"}
    probe.assert_called_once_with("anthropic", "", "sk-ant-123", "claude-x")
    stored = env["settings"]["llm"]
    assert stored["roles"] == {"default": {"provider": "anthropic", "model": "claude-x"}}
    key = stored["providers"]["anthropic"]["api_key"]
    assert key.startswith("enc:v1:") and "sk-ant-123" not in key
    assert plans.decrypt_secret(key) == "sk-ant-123"


async def test_failed_test_stores_nothing(env):
    with patch.object(llm, "probe", side_effect=llm.LLMError("provider answered HTTP 401: invalid x-api-key")):
        out = await org.setup_llm({"provider": "anthropic", "api_key": "sk-bad", "model": "claude-x"}, user=ADMIN)
    assert out["ok"] is False and "rejected this API key" in out["error"]
    assert env["settings"] == {}


async def test_failed_test_keeps_the_previous_key(env):
    with patch.object(llm, "probe", return_value="OK"):
        await org.setup_llm({"provider": "openai", "api_key": "sk-good", "model": "gpt-x"}, user=ADMIN)
    before = env["settings"]["llm"]
    with patch.object(llm, "probe", side_effect=llm.LLMError("provider answered HTTP 404: model not found")):
        out = await org.setup_llm({"provider": "anthropic", "api_key": "sk-other", "model": "nope"}, user=ADMIN)
    assert out["ok"] is False and "not available" in out["error"]
    assert env["settings"]["llm"] == before


async def test_saving_a_new_provider_replaces_the_old_one(env):
    with patch.object(llm, "probe", return_value="OK"):
        await org.setup_llm({"provider": "openai", "api_key": "sk-1", "model": "gpt-x"}, user=ADMIN)
        await org.setup_llm({"provider": "google", "api_key": "g-2", "model": "gemini-x"}, user=ADMIN)
    stored = env["settings"]["llm"]
    assert list(stored["providers"]) == ["google"]
    assert stored["providers"]["google"]["base_url"].startswith("https://generativelanguage.googleapis.com")


@pytest.mark.parametrize("body,code", [
    ({"provider": "nope", "api_key": "k", "model": "m"}, 400),
    ({"provider": "openai", "api_key": "", "model": "m"}, 400),
    ({"provider": "openai", "api_key": "k", "model": ""}, 400),
    ({"provider": "custom", "api_key": "k", "model": "m", "base_url": "ftp://x"}, 400),
    ({"provider": "custom", "api_key": "k", "model": "m", "base_url": ""}, 400),
])
async def test_bad_input_is_rejected_before_any_request(env, body, code):
    with patch.object(llm, "probe") as probe:
        with pytest.raises(HTTPException) as exc:
            await org.setup_llm(body, user=ADMIN)
    assert exc.value.status_code == code
    probe.assert_not_called()


async def test_members_cannot_set_or_list(env):
    for call in (org.setup_llm, org.setup_models):
        with pytest.raises(HTTPException) as exc:
            await call({"provider": "openai", "api_key": "k", "model": "m"}, user=MEMBER)
        assert exc.value.status_code == 403


async def test_no_encryption_key_refuses_to_store(env, monkeypatch):
    monkeypatch.setitem(context.config, "agent_service_token", "")
    with patch.object(llm, "probe") as probe:
        with pytest.raises(HTTPException) as exc:
            await org.setup_llm({"provider": "openai", "api_key": "k", "model": "m"}, user=ADMIN)
    assert exc.value.status_code == 503
    probe.assert_not_called()


async def test_custom_local_address_allowed_on_single_org_install(env):
    with patch.object(llm, "probe", return_value="") as probe:
        out = await org.setup_llm({"provider": "custom", "api_key": "", "model": "qwen3",
                                   "base_url": "http://localhost:11434/v1/"}, user=ADMIN)
    assert out["ok"] is True
    probe.assert_called_once_with("openai-compat", "http://localhost:11434/v1", "", "qwen3")


@pytest.mark.netguard
async def test_custom_internal_address_blocked_on_shared_install(env, monkeypatch):
    monkeypatch.setattr(context.db_module, "list_orgs", AsyncMock(return_value=[{"id": 1}, {"id": 2}]))
    for call in (org.setup_llm, org.setup_models):
        with patch.object(llm, "probe") as probe, patch("requests.get") as get:
            with pytest.raises(HTTPException) as exc:
                await call({"provider": "custom", "api_key": "k", "model": "m",
                            "base_url": "http://agent-pi:8001"}, user=ADMIN)
        assert exc.value.status_code == 400
        probe.assert_not_called()
        get.assert_not_called()


# -- model listing ----------------------------------------------------------

def _models_resp(status=200, payload=None):
    r = MagicMock(status_code=status)
    r.json.return_value = payload if payload is not None else {}
    return r


async def test_models_listed_filtered_and_suggested(env):
    payload = {"data": [{"id": "claude-opus-x"}, {"id": "claude-sonnet-x"}, {"id": "claude-haiku-x"}]}
    with patch("requests.get", return_value=_models_resp(payload=payload)) as get:
        out = await org.setup_models({"provider": "anthropic", "api_key": "sk-ant"}, user=ADMIN)
    assert out == {"ok": True, "models": ["claude-opus-x", "claude-sonnet-x", "claude-haiku-x"],
                   "suggested": "claude-sonnet-x"}
    url, kwargs = get.call_args.args[0], get.call_args.kwargs
    assert url.startswith("https://api.anthropic.com/v1/models")
    assert kwargs["headers"]["x-api-key"] == "sk-ant" and kwargs["allow_redirects"] is False


async def test_models_drop_non_chat_and_pick_newest_small_openai(env):
    payload = {"data": [
        {"id": "text-embedding-3-small", "created": 9}, {"id": "whisper-1", "created": 9},
        {"id": "gpt-old-mini", "created": 1}, {"id": "gpt-new-mini", "created": 5}, {"id": "gpt-new", "created": 6},
    ]}
    with patch("requests.get", return_value=_models_resp(payload=payload)):
        out = await org.setup_models({"provider": "openai", "api_key": "sk"}, user=ADMIN)
    assert out["models"] == ["gpt-old-mini", "gpt-new-mini", "gpt-new"]
    assert out["suggested"] == "gpt-new-mini"


async def test_models_openrouter_suggests_the_project_default(env):
    payload = {"data": [{"id": "a/b"}, {"id": "deepseek/deepseek-v4-flash"}]}
    with patch("requests.get", return_value=_models_resp(payload=payload)):
        out = await org.setup_models({"provider": "openrouter", "api_key": "sk-or"}, user=ADMIN)
    assert out["suggested"] == "deepseek/deepseek-v4-flash"


async def test_models_rejected_key_is_a_plain_message(env):
    with patch("requests.get", return_value=_models_resp(status=401)):
        out = await org.setup_models({"provider": "openai", "api_key": "sk-bad"}, user=ADMIN)
    assert out == {"ok": False, "error": "The provider rejected this API key."}


# -- llm: an org's own provider runs the org's own model ---------------------

async def test_resolve_uses_org_model_not_the_platform_model(env):
    with patch.object(llm, "probe", return_value="OK"):
        await org.setup_llm({"provider": "anthropic", "api_key": "sk-ant", "model": "claude-x"}, user=ADMIN)
    await llm.ensure_org_overlay(1, force=True)
    provider, model = llm.resolve("research", "deepseek/deepseek-v4-flash", 1)   # caller passes a platform model
    assert (provider.name, provider.kind, model) == ("anthropic", "anthropic", "claude-x")
    assert provider.resolve_key() == "sk-ant"
    _, model = llm.resolve("default", "claude-x", 1)                               # the org's own model is honoured
    assert model == "claude-x"


# -- llm: a rejected key fails once, not four times --------------------------

def test_rejected_key_is_not_retried():
    resp = MagicMock(status_code=401)
    resp.json.return_value = {"error": {"message": "No auth credentials found"}}
    provider = llm.ProviderConfig(name="openrouter", kind="openai-compat", base_url="https://x/v1", api_key="bad")
    with patch("requests.post", return_value=resp) as post, patch("time.sleep") as sleep:
        with pytest.raises(llm.LLMError) as exc:
            llm._with_retry(lambda: llm._openai_chat(provider, "m", [], [], 16, 5), what="test")
    assert post.call_count == 1 and not sleep.called
    assert "401" in str(exc.value) and "No auth credentials found" in str(exc.value)


def test_probe_reports_provider_message_and_survives_empty_reply():
    ok = MagicMock(status_code=200)
    ok.json.return_value = {"choices": [{"message": {"content": None}, "finish_reason": "length"}]}
    with patch("requests.post", return_value=ok):
        assert llm.probe("openai-compat", "https://x/v1/", "k", "m") == ""
    bad = MagicMock(status_code=404)
    bad.json.return_value = {"error": {"message": "model m not found"}}
    with patch("requests.post", return_value=bad):
        with pytest.raises(llm.LLMError) as exc:
            llm.probe("openai-compat", "https://x/v1", "k", "m")
    assert "404" in str(exc.value) and "model m not found" in str(exc.value)


# -- OpenCode Go -------------------------------------------------------------

GO_BASE = "https://opencode.ai/inference/go/openai/v1"
GO_MODELS = {"data": [
    {"id": "muse-spark-1.3-contributor", "type": "chat"}, {"id": "beam-free", "type": "chat"},
    {"id": "glm-5.3", "type": "chat"}, {"id": "kimi-k3", "type": "chat"},
    {"id": "jev-1.14", "type": "decision"}, {"id": "qwen3-embedding-8b", "type": "embedding"},
]}


async def test_opencode_go_is_offered_without_internal_fields(env):
    presets = (await org.setup_status(user=ADMIN))["presets"]
    go = next(p for p in presets if p["id"] == "opencode-go")
    assert go["kind"] == "openai-compat" and go["base_url"] == GO_BASE
    assert all("key_check_url" not in p for p in presets)


async def test_opencode_go_checks_the_key_before_listing_its_public_model_list(env):
    def get(url, **kw):
        return _models_resp(status=401) if url.endswith("/usage") else _models_resp(payload=GO_MODELS)
    with patch("requests.get", side_effect=get) as mock:
        out = await org.setup_models({"provider": "opencode-go", "api_key": "bad"}, user=ADMIN)
    assert out == {"ok": False, "error": "The provider rejected this API key."}
    assert mock.call_count == 1          # the model list is public — it would have "worked"
    assert mock.call_args.kwargs["headers"]["Authorization"] == "Bearer bad"


async def test_opencode_go_without_subscription_says_why(env):
    denied = _models_resp(status=403, payload={"type": "error", "error": {
        "type": "EntitlementError", "message": "OpenCode Go subscription required."}})
    with patch("requests.get", return_value=denied):
        out = await org.setup_models({"provider": "opencode-go", "api_key": "k"}, user=ADMIN)
    assert out["ok"] is False and "OpenCode Go subscription required." in out["error"]


async def test_opencode_go_lists_chat_models_and_suggests_a_private_one(env):
    with patch("requests.get", return_value=_models_resp(payload=GO_MODELS)) as get:
        out = await org.setup_models({"provider": "opencode-go", "api_key": "k"}, user=ADMIN)
    assert out["models"] == ["muse-spark-1.3-contributor", "beam-free", "glm-5.3", "kimi-k3"]
    assert out["suggested"] == "kimi-k3"
    assert get.call_args.args[0] == GO_BASE + "/models"
    assert get.call_args.kwargs["headers"]["User-Agent"] == llm.CLIENT_USER_AGENT
    # without the documented example model: still never a "contributor" or free one
    assert org._suggest_model("opencode-go", [{"id": "x-contributor"}, {"id": "y-free"}, {"id": "glm-5.3"}]) == "glm-5.3"


async def test_opencode_go_saved_under_its_own_name_and_resolved(env):
    with patch.object(llm, "probe", return_value="OK") as probe:
        out = await org.setup_llm({"provider": "opencode-go", "api_key": "oc_sk", "model": "kimi-k3"}, user=ADMIN)
    assert out["ok"] is True and probe.call_args.args[:2] == ("openai-compat", GO_BASE)
    await llm.ensure_org_overlay(1, force=True)
    provider, model = llm.resolve("research", "deepseek/deepseek-v4-flash", 1)
    assert (provider.name, provider.base_url, model) == ("opencode-go", GO_BASE, "kimi-k3")


def test_opencode_requests_carry_a_session_that_is_stable_per_conversation():
    ok = MagicMock(status_code=200)
    provider = llm.ProviderConfig(name="opencode-go", kind="openai-compat", base_url=GO_BASE, api_key="k")
    first = [{"role": "system", "content": "s"}, {"role": "user", "content": "find Acme"}]
    later = first + [{"role": "assistant", "content": "…"}, {"role": "user", "content": "and Bosch"}]
    other = [{"role": "system", "content": "s"}, {"role": "user", "content": "something else"}]
    seen = []
    with patch("requests.post", return_value=ok) as post:
        for msgs in (first, later, other):
            llm._openai_chat(provider, "kimi-k3", msgs, [], 16, 5)
            seen.append(post.call_args.kwargs["headers"])
    assert seen[0]["x-opencode-session"].startswith("ses_")
    assert seen[0]["x-opencode-session"] == seen[1]["x-opencode-session"] != seen[2]["x-opencode-session"]
    assert seen[0]["User-Agent"] == llm.CLIENT_USER_AGENT


def test_other_providers_get_no_opencode_headers():
    assert llm.gateway_headers("https://api.openai.com/v1", "ses_x") == {}
    assert llm.gateway_headers("https://opencode.ai.evil.example/v1", "ses_x") == {}
    assert llm.gateway_headers("", "ses_x") == {}
    provider = llm.ProviderConfig(name="openai", kind="openai-compat", base_url="https://api.openai.com/v1", api_key="k")
    assert "x-opencode-session" not in llm._openai_headers(provider, "ses_x")


def test_missing_subscription_is_not_reported_as_a_bad_key():
    msg = org._friendly_llm_error(llm.LLMError("provider answered HTTP 403: OpenCode Go subscription required."))
    assert "subscription" in msg and "rejected" not in msg
