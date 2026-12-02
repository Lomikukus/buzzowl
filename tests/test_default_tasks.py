"""A new client gets two runs with two different jobs: summary and newest news."""

from datetime import date

import db
import routers.agents as agents


def test_research_run_gets_the_summary_task():
    task = agents._default_task("research", "Bmw")
    assert task.startswith("Write a general summary of Bmw")
    assert "Do NOT collect news" in task and "type='research'" in task
    assert "update_client" not in task          # the research agent has no such tool


def test_news_run_gets_the_newest_news_task_with_todays_date():
    task = agents._default_task("osint", "Bmw")
    assert task.startswith("Find the newest news about Bmw")
    assert date.today().isoformat() in task and "last 90 days" in task
    assert "Do NOT write a company profile" in task and "type='osint'" in task


def test_the_two_runs_do_not_get_the_same_task():
    assert agents._default_task("research", "X") != agents._default_task("osint", "X")
    # any other agent type without a task of its own falls back to the summary
    assert agents._default_task("pain_point_research", "X") == agents._default_task("research", "X")


def test_run_lists_leave_out_the_agent_services_mirror_row():
    sql = db._NOT_MIRROR_RUN
    assert "external_service" in sql and "service_run_id" in sql
    assert "p.org_id = r.org_id" in sql         # the partner lookup stays inside the tenant


# -- a single-workspace install runs background calls on the workspace's key --

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import requests

import context
import llm


@pytest.fixture
def one_org_with_own_key(monkeypatch):
    overlay = {"plan": "light", "enforce": False, "month_cost": 0.0, "budget": None,
               "providers": {"opencode-go": {"kind": "openai-compat", "base_url": "https://x.example/v1", "api_key": "k"}},
               "roles": {"default": {"provider": "opencode-go", "model": "kimi-k3"}}}
    monkeypatch.setattr(llm, "_org_overlays", {7: (9e18, overlay)})
    monkeypatch.setattr(llm, "_default_org_id", None)
    yield


def test_call_without_an_org_uses_the_only_workspace(one_org_with_own_key, monkeypatch):
    monkeypatch.setattr(context.db_module, "list_orgs", AsyncMock(return_value=[{"id": 7}]))
    assert asyncio.run(llm.refresh_default_org()) == 7
    provider, model = llm.resolve("pipeline", None, None)
    assert (provider.name, model) == ("opencode-go", "kimi-k3")
    assert llm.effective_org(None) == 7 and llm.effective_org(3) == 3


def test_with_two_workspaces_there_is_no_default(one_org_with_own_key, monkeypatch):
    monkeypatch.setattr(llm, "_default_org_id", 7)
    monkeypatch.setattr(context.db_module, "list_orgs", AsyncMock(return_value=[{"id": 7}, {"id": 8}]))
    assert asyncio.run(llm.refresh_default_org()) is None
    provider, _ = llm.resolve("pipeline", None, None)
    assert provider.name != "opencode-go"          # one tenant's key never serves an unscoped call
    assert llm.effective_org(True) is None         # a stray value in the org slot is not an org


def test_read_timeout_is_retried_once_not_three_times():
    calls = MagicMock(side_effect=requests.ReadTimeout("read timed out"))
    with patch("time.sleep"), pytest.raises(llm.LLMError) as exc:
        llm._with_retry(calls, what="test")
    assert calls.call_count == 2 and "timed out twice" in str(exc.value)


def test_other_transient_errors_keep_the_full_retry_budget():
    calls = MagicMock(side_effect=requests.ConnectionError("reset"))
    with patch("time.sleep"), pytest.raises(llm.LLMError):
        llm._with_retry(calls, what="test")
    assert calls.call_count == llm._MAX_ATTEMPTS


# -- long completions on OpenCode are read as a stream ------------------------

def _sse(*events):
    lines = []
    for e in events:
        lines.append(("data: " + (e if isinstance(e, str) else __import__("json").dumps(e))).encode())
        lines.append(b"")
    resp = MagicMock(status_code=200)
    resp.iter_lines.return_value = lines
    return resp


def test_opencode_completion_is_streamed_and_metered(monkeypatch):
    provider = llm.ProviderConfig(name="opencode-go", kind="openai-compat",
                                  base_url="https://opencode.ai/inference/go/openai/v1", api_key="k")
    monkeypatch.setattr(llm, "resolve", lambda role, model, org_id: (provider, "kimi-k3"))
    recorded = {}
    monkeypatch.setattr(llm, "_record_usage", lambda *a: recorded.setdefault("usage", a[4]))
    stream = _sse({"choices": [{"delta": {"reasoning_content": "thinking…"}}]},
                  {"choices": [{"delta": {"content": "Dear "}}]},
                  {"choices": [{"delta": {"content": "Ms Hennig"}, "finish_reason": "stop"}]},
                  {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 4}},
                  "[DONE]")
    with patch("requests.post", return_value=stream) as post:
        out = llm.chat(prompt="write a mail", role="research")
    assert out["content"] == "Dear Ms Hennig"
    sent = post.call_args.kwargs
    assert sent["stream"] is True and sent["json"]["stream"] is True
    assert sent["json"]["stream_options"] == {"include_usage": True}
    assert recorded["usage"] == {"prompt_tokens": 9, "completion_tokens": 4}


def test_other_providers_keep_the_single_response_path(monkeypatch):
    provider = llm.ProviderConfig(name="openai", kind="openai-compat", base_url="https://api.openai.com/v1", api_key="k")
    monkeypatch.setattr(llm, "resolve", lambda role, model, org_id: (provider, "gpt-x"))
    monkeypatch.setattr(llm, "_record_usage", lambda *a: None)
    ok = MagicMock(status_code=200)
    ok.json.return_value = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}
    with patch("requests.post", return_value=ok) as post:
        assert llm.chat(prompt="x")["content"] == "hi"
    assert post.call_args.kwargs["stream"] is False and "stream_options" not in post.call_args.kwargs["json"]
