"""
routers/org_settings.py — per-org settings (autonomy level, budgets, kill
switch) + the autonomy audit surface.

  GET  /api/org/settings            (member: read)   effective settings
  POST /api/org/settings            (admin)          shallow-merge patch
  GET  /api/org/autonomy/status     (member)         level, budget used/max, kill switch
  GET  /api/org/autonomy/decisions  (member)         recent decision log (skips + actions)
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

import autonomy
import context
import netguard
from context import DB_AVAILABLE, db_module
from routers.auth import current_user

router = APIRouter(prefix="/api/org")

_ALLOWED_KEYS = set(autonomy.DEFAULT_SETTINGS)


@router.get("/settings")
async def get_settings(user: dict = Depends(current_user)):
    return await autonomy.settings(user["org_id"])


@router.post("/settings")
async def save_settings(body: dict, user: dict = Depends(current_user)):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    if not DB_AVAILABLE or db_module is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    patch: dict = {}
    for k, v in (body or {}).items():
        if k not in _ALLOWED_KEYS:
            raise HTTPException(status_code=400, detail=f"unknown setting {k!r}")
        if k == "autonomy_level":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="autonomy_level must be 0-3")
            if not 0 <= v <= 3:
                raise HTTPException(status_code=400, detail="autonomy_level must be 0-3")
        elif k in ("max_autonomous_runs_per_day", "cooldown_hours",
                   "outreach_max_per_day", "outreach_contact_floor_days"):
            try:
                v = float(v) if k == "cooldown_hours" else int(v)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"{k} must be a number")
            if v < 0:
                raise HTTPException(status_code=400, detail=f"{k} must be >= 0")
        elif k in ("kill_switch", "outreach_enabled", "outreach_kill_switch"):
            v = bool(v)
        elif k == "outreach_quiet_hours":
            try:
                v = [int(v[0]), int(v[1])]
            except (TypeError, ValueError, IndexError):
                raise HTTPException(status_code=400, detail="outreach_quiet_hours must be [start_hour, end_hour]")
            if not (0 <= v[0] <= 24 and 0 <= v[1] <= 24):
                raise HTTPException(status_code=400, detail="quiet hours must be 0-24")
        patch[k] = v
    if not patch:
        raise HTTPException(status_code=400, detail="empty patch")
    await db_module.update_org_settings(user["org_id"], patch)
    return await autonomy.settings(user["org_id"])


@router.get("/autonomy/status")
async def autonomy_status(user: dict = Depends(current_user)):
    org_id = user["org_id"]
    s = await autonomy.settings(org_id)
    budget = await autonomy.check_budget(org_id)
    return {
        "level": int(s.get("autonomy_level", 0)),
        "level_name": autonomy.LEVEL_NAMES.get(int(s.get("autonomy_level", 0)), "off"),
        "kill_switch": bool(s.get("kill_switch")),
        "used_today": budget.used_today,
        "max_per_day": budget.max_per_day or s.get("max_autonomous_runs_per_day"),
        "cooldown_hours": s.get("cooldown_hours"),
        "budget_ok": budget.ok,
        "budget_reason": budget.reason,
        "summary": autonomy.describe(s),
    }


@router.get("/autonomy/decisions")
async def autonomy_decisions(limit: int = 50, user: dict = Depends(current_user)):
    if not DB_AVAILABLE or db_module is None:
        return {"decisions": []}
    rows = await db_module.list_autonomy_decisions(user["org_id"], limit=min(max(limit, 1), 200))
    return {"decisions": rows}


# ---------------------------------------------------------------------------
# Plans, per-org LLM providers, usage (Phase 6a hosted)
# ---------------------------------------------------------------------------

import os as _os

import llm as _llm
import plans as _plans
from context import config as _config


def _hosted() -> dict:
    return (_config or {}).get("hosted") or {}


def _operator_ok(request_headers) -> bool:
    """Plan/budget changes are billing events. In hosted mode (signup enabled) they
    need the operator key (config hosted.operator_key or env HOSTED_OPERATOR_KEY);
    on a self-hosted install the org admin decides."""
    if not _hosted().get("signup_enabled"):
        return True
    key = _hosted().get("operator_key") or _os.environ.get("HOSTED_OPERATOR_KEY", "")
    return bool(key) and request_headers.get("x-operator-key", "") == key


@router.get("/plan")
async def get_plan(user: dict = Depends(current_user)):
    if not DB_AVAILABLE:
        raise HTTPException(status_code=503, detail="DB unavailable")
    settings = await db_module.get_org_settings(user["org_id"])
    usage = await db_module.llm_usage_summary(user["org_id"], days=31)
    budget = _plans.budget_usd(settings, _config)
    month_cost = float((usage.get("month") or {}).get("cost_usd") or 0)
    own = ((settings.get("llm") or {}).get("providers") or {})
    # Stored keys that no longer decrypt (encryption key changed) count as absent.
    broken = sorted(n for n, p in own.items()
                    if p.get("api_key") and not _plans.key_readable(p.get("api_key", "")))
    return {
        "plan": _plans.plan_of(settings),
        "plans": list(_plans.PLANS),
        "budget_usd": budget,
        "month_cost_usd": round(month_cost, 4),
        "budget_used_pct": round(100 * month_cost / budget, 1) if budget else None,
        "enforce_plans": _plans.enforce_plans(_config),
        "hosted_mode": bool(_hosted().get("signup_enabled")),
        "has_own_providers": bool(own) and len(broken) < len(own),
        "keys_need_reconnect": broken,
        "usage": usage,
    }


@router.post("/plan")
async def set_plan(body: dict, request: Request, user: dict = Depends(current_user)):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    if not _operator_ok(request.headers):
        raise HTTPException(status_code=403, detail="plan changes are done by the operator on this deployment")
    patch: dict = {}
    if "plan" in body:
        p = str(body.get("plan") or "").lower()
        if p not in _plans.PLANS:
            raise HTTPException(status_code=400, detail="plan must be light|premium")
        patch["plan"] = p
    if "llm_budget_usd_per_month" in body:
        v = body.get("llm_budget_usd_per_month")
        if v in (None, ""):
            patch["llm_budget_usd_per_month"] = None
        else:
            try:
                patch["llm_budget_usd_per_month"] = max(0.0, float(v))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="budget must be a number")
    if not patch:
        raise HTTPException(status_code=400, detail="nothing to change")
    await db_module.update_org_settings(user["org_id"], patch)
    _llm.invalidate_org_overlay(user["org_id"])
    return await get_plan(user)


@router.get("/llm")
async def get_org_llm(user: dict = Depends(current_user)):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    settings = await db_module.get_org_settings(user["org_id"])
    return {"llm": _plans.public_org_llm(settings.get("llm") or {}),
            "platform_roles": list(((_config.get("llm") or {}).get("roles") or {}).keys())}


async def _store_org_llm(org_id: int, body: dict) -> dict:
    """Validate, encrypt and store an org's own LLM block; returns the merged block."""
    settings = await db_module.get_org_settings(org_id)
    try:
        incoming = _plans.sanitize_org_llm(body or {})
    except _plans.SecretKeyMissingError as exc:
        # no encryption key on this install: refuse rather than store the key in the clear
        raise HTTPException(status_code=503, detail=str(exc))
    # This server calls base_url itself. On a shared install a tenant must not be
    # able to aim it at localhost, the compose network or a metadata endpoint;
    # on a single-org install a local Ollama / LM Studio address is the point.
    if await context.shared_deployment():
        for name, prov in (incoming.get("providers") or {}).items():
            url = prov.get("base_url") or ""
            if url and not await netguard.ais_public_url(url):
                raise HTTPException(
                    status_code=400,
                    detail=f"provider {name!r}: base_url must be a public http(s) address on this server")
    merged = _plans.merge_org_llm(settings.get("llm") or {}, incoming)
    await db_module.update_org_settings(org_id, {"llm": merged})
    _llm.invalidate_org_overlay(org_id)
    await _llm.refresh_default_org()     # background jobs pick the new key up at once
    return merged


@router.post("/llm")
async def set_org_llm(body: dict, user: dict = Depends(current_user)):
    """Store this org's own providers/roles (keys encrypted at rest). Empty/masked
    api_key keeps the stored key. Body: {providers: {...}, roles: {...}}"""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    merged = await _store_org_llm(user["org_id"], body)
    return {"ok": True, "llm": _plans.public_org_llm(merged)}


@router.delete("/llm")
async def clear_org_llm(user: dict = Depends(current_user)):
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    await db_module.update_org_settings(user["org_id"], {"llm": {"providers": {}, "roles": {}}})
    _llm.invalidate_org_overlay(user["org_id"])
    return {"ok": True}


@router.post("/llm/test")
async def test_org_llm(body: dict, user: dict = Depends(current_user)):
    """Round-trip a tiny completion through the org's effective provider for a role."""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    role = str((body or {}).get("role") or "default")
    await _llm.ensure_org_overlay(user["org_id"], force=True)
    try:
        provider, model = _llm.resolve(role, None, user["org_id"])
        text = await _llm.acomplete("Reply with the single word OK.", role=role, org_id=user["org_id"],
                                    max_tokens=5, timeout=30, surface="llm_test")
        return {"ok": True, "provider": provider.name, "model": model, "reply": text[:40]}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


# ---------------------------------------------------------------------------
# First-run LLM setup — "paste an API key" instead of editing .env
#
# The setup form (static/components/setup.js) needs three things: is an LLM
# usable right now, which models does this key offer, and save-it-if-it-works.
# The key ends up where Settings › LLM puts it: encrypted in orgs.settings.llm,
# read by both the server and the agent service. Nothing is written to .env or
# config.yaml.
# ---------------------------------------------------------------------------

LLM_PRESETS = [
    {"id": "openrouter", "label": "OpenRouter", "kind": "openai-compat",
     "base_url": "https://openrouter.ai/api/v1", "key_url": "https://openrouter.ai/keys",
     "key_check_url": "https://openrouter.ai/api/v1/key",
     "hint": "One key, most models. The simplest choice."},
    {"id": "anthropic", "label": "Anthropic (Claude)", "kind": "anthropic",
     "base_url": "", "key_url": "https://console.anthropic.com/settings/keys", "hint": ""},
    {"id": "openai", "label": "OpenAI", "kind": "openai-compat",
     "base_url": "https://api.openai.com/v1", "key_url": "https://platform.openai.com/api-keys", "hint": ""},
    {"id": "google", "label": "Google (Gemini)", "kind": "openai-compat",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "key_url": "https://aistudio.google.com/apikey", "hint": ""},
    # Go speaks every text model through its OpenAI-compatible path; llm.gateway_headers()
    # adds the session header it insists on.
    {"id": "opencode-go", "label": "OpenCode Go", "kind": "openai-compat",
     "base_url": "https://opencode.ai/inference/go/openai/v1",
     "key_url": "https://opencode.ai/console/go#api",
     "key_check_url": "https://opencode.ai/inference/go/v1/usage",
     "hint": "Low-cost subscription for open models. OpenCode intends it for coding agents and "
             "monitors usage. Avoid models named \"contributor\": their terms allow training on your prompts."},
    {"id": "custom", "label": "Other (OpenAI-compatible)", "kind": "openai-compat",
     "base_url": "", "key_url": "",
     "hint": "Any OpenAI-compatible endpoint: another provider, or a local Ollama / LM Studio."},
]
_PRESETS_BY_ID = {p["id"]: p for p in LLM_PRESETS}

# ids that are clearly not chat models — kept out of the model picker
_NOT_CHAT = ("embed", "tts", "whisper", "audio", "image", "dall-e", "moderation", "realtime",
             "transcribe", "rerank", "imagen", "veo", "aqa", "speech", "sora", "computer-use")
# a `type` some providers put on each entry (OpenCode: chat / decision / embedding)
_NOT_CHAT_TYPES = ("embedding", "decision", "image", "audio", "rerank", "moderation")


def _setup_target(body: dict) -> tuple[dict, str, str, str]:
    """(preset, kind, base_url, api_key) for a setup request, or 400."""
    preset = _PRESETS_BY_ID.get(str((body or {}).get("provider") or ""))
    if not preset:
        raise HTTPException(status_code=400, detail="unknown provider")
    base_url = preset["base_url"]
    if preset["id"] == "custom":
        base_url = str((body or {}).get("base_url") or "").strip().rstrip("/")
        if not base_url.lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Enter the provider's address, starting with https://")
    api_key = str((body or {}).get("api_key") or "").strip()
    if not api_key and preset["id"] != "custom":
        raise HTTPException(status_code=400, detail="Enter your API key")
    return preset, preset["kind"], base_url, api_key


async def _check_setup_url(base_url: str) -> None:
    """Same rule as _store_org_llm, applied before this server calls the address."""
    if base_url and await context.shared_deployment() and not await netguard.ais_public_url(base_url):
        raise HTTPException(status_code=400, detail="The address must be a public http(s) address on this server")


def _check_key(preset: dict, api_key: str) -> None:
    """Reject a bad key where the model list cannot: OpenRouter and OpenCode
    publish their model list without a key, so listing it proves nothing.
    Costs no tokens. Raises ValueError with a message for the user (blocking)."""
    url = preset.get("key_check_url")
    if not url:
        return
    import requests
    headers = {"Authorization": f"Bearer {api_key}", **_llm.gateway_headers(url)}
    resp = requests.get(url, headers=headers, timeout=15, allow_redirects=False)
    if resp.status_code == 401:
        raise ValueError("The provider rejected this API key.")
    if resp.status_code == 403:
        # e.g. "OpenCode Go subscription required." — the provider's own reason
        raise ValueError("The provider does not accept this key here: " + _llm._error_snippet(resp))


def _fetch_model_ids(kind: str, base_url: str, api_key: str) -> list[dict]:
    """Ask the provider which models this key can use (blocking)."""
    import requests
    if kind == "anthropic":
        url = (base_url or "https://api.anthropic.com").rstrip("/") + "/v1/models?limit=200"
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    else:
        url = base_url.rstrip("/") + "/models"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        headers.update(_llm.gateway_headers(base_url))
    resp = requests.get(url, headers=headers, timeout=15, allow_redirects=False)
    if resp.status_code in (401, 403):
        raise ValueError("The provider rejected this API key.")
    if resp.status_code >= 400:
        raise ValueError(f"The provider answered HTTP {resp.status_code}.")
    data = resp.json()
    items = (data.get("data") or data.get("models") or []) if isinstance(data, dict) else data
    out = []
    for m in items if isinstance(items, list) else []:
        if not isinstance(m, dict):
            continue
        mid = str(m.get("id") or m.get("name") or "").strip()
        if str(m.get("type") or "").lower() in _NOT_CHAT_TYPES:
            continue
        if mid and not any(x in mid.lower() for x in _NOT_CHAT):
            out.append({"id": mid, "created": m.get("created") or 0})
    return out


def _suggest_model(preset_id: str, models: list[dict]) -> str:
    """A reasonable default so a first-time user does not face a list of 300 ids.
    Only a suggestion — the form lets them pick any other."""
    ids = [m["id"] for m in models]
    if not ids:
        return ""
    low = {i: i.lower() for i in ids}
    if preset_id == "openrouter":
        platform = (((_config.get("llm") or {}).get("roles") or {}).get("default") or {}).get("model") or ""
        return platform if platform in ids else ids[0]
    if preset_id == "anthropic":                     # the API lists newest first
        return next((i for i in ids if "sonnet" in low[i]), ids[0])
    if preset_id == "openai":
        newest = [m["id"] for m in sorted(models, key=lambda m: m["created"] or 0, reverse=True)]
        gpt = [i for i in newest if low[i].startswith("gpt-")]
        return next((i for i in gpt if "mini" in low[i]), (gpt or newest)[0])
    if preset_id == "google":
        stable = [i for i in ids if "gemini" in low[i]
                  and not any(x in low[i] for x in ("preview", "exp", "lite", "latest", "8b", "thinking"))]
        flash = sorted(i for i in stable if "flash" in low[i])
        return (flash or sorted(stable) or ids)[-1]
    if preset_id == "opencode-go":
        # never suggest a model whose terms allow training on prompts, nor a
        # limited-time free one; kimi-k3 is the model OpenCode's own docs use
        safe = [i for i in ids if "contributor" not in low[i] and "free" not in low[i]]
        return "kimi-k3" if "kimi-k3" in safe else (safe or ids)[0]
    return ids[0]


def _friendly_llm_error(exc: Exception) -> str:
    text = str(exc)
    low = text.lower()
    if "subscription" in low:
        return "The key is valid, but the account has no active subscription for this provider. (" + text[:160] + ")"
    if "401" in text or "403" in text or "authentication" in low or "invalid api key" in low or "invalid x-api-key" in low:
        return "The provider rejected this API key. Check that it was copied completely."
    if "402" in text or "insufficient" in low or "credit" in low or "quota" in low or "billing" in low:
        return "The key is valid, but the account has no credit or quota left. (" + text[:160] + ")"
    if "404" in text or "not found" in low or "does not exist" in low or "not a valid model" in low:
        return "This model is not available for the key. Pick another model. (" + text[:160] + ")"
    return "The test request failed: " + text[:240]


async def _llm_readiness(org_id: int) -> dict:
    """Is there an LLM this workspace can use right now, and where does it come from?"""
    settings = await db_module.get_org_settings(org_id)
    block = settings.get("llm") or {}
    own = block.get("providers") or {}
    usable = [n for n, p in own.items() if not p.get("api_key") or _plans.key_readable(p["api_key"])]
    if usable:
        name = usable[0]
        model = ((block.get("roles") or {}).get("default") or {}).get("model") or ""
        return {"llm_ready": True, "source": "workspace", "provider": name, "model": model}
    if _plans.plan_of(settings) != _plans.PLAN_PREMIUM and _plans.enforce_plans(_config):
        return {"llm_ready": False, "source": None, "provider": "", "model": ""}
    try:
        provider, model = _llm.resolve("default")
        ready = provider.kind == "pi" or bool(provider.resolve_key())
        return {"llm_ready": ready, "source": "server" if ready else None,
                "provider": provider.name if ready else "", "model": model if ready else ""}
    except Exception:
        return {"llm_ready": False, "source": None, "provider": "", "model": ""}


@router.get("/setup/status")
async def setup_status(user: dict = Depends(current_user)):
    """Does this workspace still need an API key? Every page asks this once."""
    if not DB_AVAILABLE:
        raise HTTPException(status_code=503, detail="DB unavailable")
    out = await _llm_readiness(user["org_id"])
    out.update({
        "is_admin": user.get("role") == "admin",
        "can_store_keys": _plans.secret_key_configured(),
        "presets": [{k: v for k, v in p.items() if k != "key_check_url"} for p in LLM_PRESETS],
    })
    return out


@router.post("/setup/models")
async def setup_models(body: dict, user: dict = Depends(current_user)):
    """List the models a key can use. Nothing is stored. Body: {provider, api_key, base_url?}"""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    preset, kind, base_url, api_key = _setup_target(body)
    await _check_setup_url(base_url)
    loop = asyncio.get_running_loop()
    try:
        await loop.run_in_executor(None, _check_key, preset, api_key)
        models = await loop.run_in_executor(None, _fetch_model_ids, kind, base_url, api_key)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": "Could not reach the provider: " + " ".join(str(exc).split())[:200]}
    ids = [m["id"] for m in models]
    return {"ok": True, "models": ids, "suggested": _suggest_model(preset["id"], models)}


@router.post("/setup/llm")
async def setup_llm(body: dict, user: dict = Depends(current_user)):
    """Test a key with one tiny request and store it only if that works.
    Body: {provider, api_key, base_url?, model}"""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    if not DB_AVAILABLE:
        raise HTTPException(status_code=503, detail="DB unavailable")
    preset, kind, base_url, api_key = _setup_target(body)
    model = str((body or {}).get("model") or "").strip()[:120]
    if not model:
        raise HTTPException(status_code=400, detail="Choose a model")
    if not _plans.secret_key_configured():
        raise HTTPException(status_code=503, detail="This server has no encryption key yet, so it cannot store an API key safely.")
    await _check_setup_url(base_url)

    loop = asyncio.get_running_loop()
    try:
        reply = await loop.run_in_executor(None, _llm.probe, kind, base_url, api_key, model)
    except Exception as exc:
        return {"ok": False, "error": _friendly_llm_error(exc)}

    # one provider, used for everything — replaces whatever was stored before
    name = preset["id"]
    block = {"providers": {name: {"kind": kind, "base_url": base_url, "api_key": api_key}},
             "roles": {"default": {"provider": name, "model": model}}}
    await _store_org_llm(user["org_id"], block)
    return {"ok": True, "provider": name, "model": model, "reply": reply[:40]}


@router.get("/usage")
async def get_usage(days: int = 31, user: dict = Depends(current_user)):
    if not DB_AVAILABLE:
        raise HTTPException(status_code=503, detail="DB unavailable")
    return await db_module.llm_usage_summary(user["org_id"], days=min(max(days, 1), 366))
