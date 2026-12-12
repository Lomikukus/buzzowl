"""
routers/monitoring.py — per-client monitoring intensity (watch level) + watched pages.

  GET /api/clients/{id}/monitoring   (member)            level, watched pages, next checks
  PUT /api/clients/{id}/monitoring   (owner or admin)    {level?, add_sources?, remove_sources?}
  GET /api/monitoring                (member)            clients whose level is not normal

Levels and how they map to schedules: monitoring.py. The service functions
here (get_state, apply_change, list_state) are also what the chat control
tools call, so chat changes go through exactly the same checks as the REST
endpoints.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException

import autonomy
import monitoring
import netguard
from context import DB_AVAILABLE, cache_clear, console, db_module
from routers.auth import current_user

router = APIRouter()

MAX_SOURCES = 6   # same cap as PUT /api/clients/{name}/sources and source discovery


class MonitoringError(Exception):
    """A refused change: status is the HTTP code the REST layer answers with."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _norm_url(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def _source_view(s: dict) -> dict:
    return {
        "url": s.get("url"),
        "label": s.get("label") or urlparse(s.get("url") or "").netloc,
        "added": s.get("added"),
        "last_checked_at": s.get("last_checked_at"),
        "last_changed_at": s.get("last_changed_at"),
    }


async def load_client(org_id: int, client_id: int) -> dict:
    """The client, scoped to the org. Another org's client is simply not found."""
    if not DB_AVAILABLE or db_module is None:
        raise MonitoringError(503, "DB unavailable")
    client = await db_module.get_client_by_id(org_id, int(client_id))
    if not client:
        raise MonitoringError(404, "Client not found")
    return client


async def _watch_heartbeat(org_id: int, client: dict) -> Optional[dict]:
    hb_id = (client.get("metadata") or {}).get("watch_hb_id")
    if not hb_id:
        return None
    try:
        hb = await db_module.get_heartbeat(int(hb_id), org_id)
    except (TypeError, ValueError):
        return None
    return hb if hb and hb.get("agent_type") == monitoring.WATCH_TYPE else None


async def get_state(org_id: int, client: dict) -> dict:
    """Level, watched pages and the effective schedule for one client."""
    settings = await autonomy.settings(org_id)
    budget_ok, budget_reason = True, ""
    try:
        budget = await autonomy.check_budget(org_id)
        budget_ok, budget_reason = budget.ok, budget.reason
    except Exception:
        pass
    try:
        org_hbs = await db_module.list_all_heartbeats(org_id)
    except Exception:
        org_hbs = []
    schedule = monitoring.compute_schedule(
        client, settings=settings, watch_hb=await _watch_heartbeat(org_id, client),
        org_heartbeats=org_hbs, budget_ok=budget_ok, budget_reason=budget_reason,
    )
    meta = client.get("metadata") or {}
    return {
        "client_id": client["id"],
        "client_name": client["name"],
        "level": monitoring.watch_level(client),
        "levels": [{"value": k, "label": v.label, "description": v.description,
                    "admin_only": v.admin_only} for k, v in monitoring.SPECS.items()],
        "sources": [_source_view(s) for s in (meta.get("monitored_sources") or [])],
        "max_sources": MAX_SOURCES,
        "schedule": schedule,
        "last_watch": meta.get("last_watch_summary"),
        "autonomy": {"kill_switch": bool(settings.get("kill_switch")),
                     "cooldown_hours": settings.get("cooldown_hours"),
                     "max_runs_per_day": settings.get("max_autonomous_runs_per_day")},
    }


async def sync_watch_job(org_id: int, client: dict, level: str, *, enable: bool = True) -> Optional[dict]:
    """Make the client's watch job (heartbeats row + APScheduler job) match its level.
    high/intense → one row with the level's cron; normal/paused → no row."""
    from routers import pipeline
    existing = await _watch_heartbeat(org_id, client)
    cron = monitoring.watch_cron(client["id"], level)
    if cron is None:
        if existing:
            await db_module.delete_heartbeat(existing["id"], org_id)
            pipeline._unschedule_heartbeat(existing["id"])
        if (client.get("metadata") or {}).get("watch_hb_id"):
            await db_module.update_client_metadata(org_id, client["name"], {"watch_hb_id": None})
        return None
    task = monitoring.watch_task_text(client["name"], level)
    if existing:
        hb = await db_module.update_heartbeat(
            existing["id"], org_id, monitoring.WATCH_TYPE, cron, task,
            True if enable else bool(existing.get("enabled")),
        )
    else:
        hb = await db_module.create_heartbeat(org_id, monitoring.WATCH_TYPE, cron, task, True)
        await db_module.update_client_metadata(org_id, client["name"], {"watch_hb_id": hb["id"]})
    if hb:
        pipeline._schedule_heartbeat(hb)
    return hb


async def reconcile_watch_jobs(org_id: int) -> int:
    """At boot: give every high/intense client whose watch row is gone a new one.
    A row the user disabled in the Cron view stays disabled. Returns rows created."""
    restored = 0
    for c in await db_module.list_watch_level_clients(org_id):
        level = monitoring.watch_level(c)
        if level not in ("high", "intense"):
            continue
        if await _watch_heartbeat(org_id, c):
            continue
        await sync_watch_job(org_id, c, level)
        restored += 1
    return restored


async def apply_change(
    user: dict,
    client: dict,
    *,
    level=None,
    add_sources: Optional[list] = None,
    remove_sources: Optional[list] = None,
) -> dict:
    """Change a client's watch level and/or watched pages. Raises MonitoringError.

    Checks, in order: permission (owner or admin; intense is admin-only),
    level validity, every added URL through the SSRF guard, the page cap."""
    org_id = user["org_id"]
    new_level = None
    if level is not None and str(level).strip() != "":
        new_level = monitoring.normalize_level(level)
        if not new_level:
            raise MonitoringError(400, f"level must be one of: {', '.join(monitoring.LEVELS)}")
    denied = monitoring.edit_denied_reason(user, client, new_level)
    if denied:
        raise MonitoringError(403, denied)

    meta = client.get("metadata") or {}
    sources = [dict(s) for s in (meta.get("monitored_sources") or [])]
    changes: list[str] = []

    for raw in remove_sources or []:
        target = raw.get("url") if isinstance(raw, dict) else raw
        norm = _norm_url(str(target or ""))
        if not norm:
            continue
        keep = [s for s in sources if _norm_url(s.get("url", "")) != norm]
        if len(keep) == len(sources):
            # chat users say "remove the heise page": match a unique host/label substring
            hits = [s for s in sources if norm in _norm_url(s.get("url", ""))
                    or norm in (s.get("label") or "").lower()]
            if len(hits) == 1:
                keep = [s for s in sources if s is not hits[0]]
            elif len(hits) > 1:
                raise MonitoringError(400, f"'{target}' matches several watched pages: "
                                      + ", ".join(h.get("url", "") for h in hits))
            else:
                raise MonitoringError(404, f"'{target}' is not a watched page of {client['name']}")
        removed = [s for s in sources if s not in keep]
        sources = keep
        changes += [f"stopped watching {s.get('url')}" for s in removed]

    now_iso = datetime.now(timezone.utc).isoformat()
    for raw in add_sources or []:
        url = (raw.get("url") if isinstance(raw, dict) else raw) or ""
        url = str(url).strip()
        label = (raw.get("label") if isinstance(raw, dict) else "") or ""
        if not url.startswith(("http://", "https://")):
            raise MonitoringError(400, f"Invalid URL (needs http:// or https://): {url[:80]}")
        try:
            await netguard.acheck_public_url(url)
        except netguard.BlockedURLError as exc:
            raise MonitoringError(400, f"URL refused: {url[:80]} — {exc}")
        except Exception as exc:   # DNS failure and the like
            raise MonitoringError(400, f"URL could not be checked: {url[:80]} — {exc}")
        if any(_norm_url(s.get("url", "")) == _norm_url(url) for s in sources):
            continue
        if len(sources) >= MAX_SOURCES:
            raise MonitoringError(400, f"At most {MAX_SOURCES} watched pages per client")
        sources.append({"url": url, "label": label.strip() or urlparse(url).netloc,
                        "added": now_iso, "last_fp": None,
                        "last_changed_at": None, "last_checked_at": None})
        changes.append(f"watching {url}")

    patch: dict = {}
    if add_sources or remove_sources:
        patch["monitored_sources"] = sources
    old_level = monitoring.watch_level(client)
    if new_level and new_level != old_level:
        patch["watch_level"] = new_level
        patch["watch_level_set_by"] = user.get("id")
        patch["watch_level_set_at"] = now_iso
        changes.append(f"level {old_level} → {new_level}")
    if patch:
        updated = await db_module.update_client_metadata(org_id, client["name"], patch)
        if not updated:
            raise MonitoringError(404, "Client not found")
        client = {**client, "metadata": updated.get("metadata") or {**meta, **patch}}
        try:
            cache_clear(org_id)
        except Exception:
            pass
    if new_level:
        # also repairs a missing/disabled watch job when the level is re-selected
        try:
            await sync_watch_job(org_id, client, new_level)
        except Exception as exc:
            console.print(f"[yellow]monitoring: watch job sync failed for '{client['name']}': {exc}[/yellow]")
            raise MonitoringError(500, f"Level saved, but the watch job could not be scheduled: {exc}")
        client = await db_module.get_client_by_id(org_id, client["id"]) or client
    state = await get_state(org_id, client)
    state["changes"] = changes
    return state


async def list_state(org_id: int) -> list[dict]:
    """Every client whose level is not normal, with its next checks."""
    out = []
    for c in await db_module.list_watch_level_clients(org_id):
        st = await get_state(org_id, c)
        out.append({"client_id": c["id"], "client_name": c["name"], "level": st["level"],
                    "sources": len(st["sources"]),
                    "next_source_check": st["schedule"]["next_source_check"],
                    "next_news_refresh": st["schedule"]["next_news_refresh"],
                    "blocked": st["schedule"]["blocked"]})
    return out


def _http(exc: MonitoringError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


@router.get("/api/clients/{client_id:int}/monitoring")
async def get_client_monitoring(client_id: int, user: dict = Depends(current_user)):
    try:
        client = await load_client(user["org_id"], client_id)
        state = await get_state(user["org_id"], client)
    except MonitoringError as exc:
        raise _http(exc)
    state["can_edit"] = monitoring.edit_denied_reason(user, client) is None
    state["is_admin"] = user.get("role") == "admin"
    return state


@router.put("/api/clients/{client_id:int}/monitoring")
async def put_client_monitoring(client_id: int, body: dict, user: dict = Depends(current_user)):
    body = body or {}
    for key in ("add_sources", "remove_sources"):
        if body.get(key) is not None and not isinstance(body.get(key), list):
            raise HTTPException(status_code=400, detail=f"{key} must be a list")
    try:
        client = await load_client(user["org_id"], client_id)
        state = await apply_change(
            user, client, level=body.get("level"),
            add_sources=body.get("add_sources"), remove_sources=body.get("remove_sources"),
        )
    except MonitoringError as exc:
        raise _http(exc)
    state["can_edit"] = True
    state["is_admin"] = user.get("role") == "admin"
    return state


@router.get("/api/monitoring")
async def get_org_monitoring(user: dict = Depends(current_user)):
    if not DB_AVAILABLE or db_module is None:
        return {"clients": []}
    return {"clients": await list_state(user["org_id"])}
