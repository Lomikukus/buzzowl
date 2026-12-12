"""
monitoring.py — per-client watch level: "check client X more often".

A client's watch level lives in clients.metadata.watch_level (absent = normal).
It changes what the heartbeat scheduler actually runs for that client:

  level     page checks (no LLM)          news/OSINT refresh (agent run)        how
  -------   ---------------------------   -----------------------------------   ------------------------------
  paused    none                          none                                  left out of every client sweep
  normal    daily Source Monitor sweep    the regular research/OSINT            unchanged behaviour
                                          heartbeats (focus or stale clients)
  high      every 6 h                     at most every 72 h, plus on change    own cron job (client_watch)
  intense   every 2 h                     at most every 24 h, plus on change    own cron job (client_watch)

high and intense clients also count as focus clients when the research/OSINT
heartbeats pick their candidates, so they are never left to the stale trickle.

A high/intense client gets its own row in `heartbeats` (agent_type
'client_watch', client linked by clients.metadata.watch_hb_id), so the extra
checks show up — and can be paused or retimed — in the Cron view like any
other job. The minute is spread by client id so watched clients don't all
fire at once.

Interaction with autonomy guardrails (orgs.settings, autonomy.py):

  * kill switch  — a client_watch job does nothing while it is on (no page
                   checks, no runs). Paused clients are never touched anyway.
  * daily cap    — every agent run a watch job starts is stamped
                   trigger_type='watch' and counts against
                   max_autonomous_runs_per_day, the same budget autonomous
                   runs use. Cap reached ⇒ pages are still fingerprinted and
                   changes flagged (news_pending), but no run starts.
  * cooldown     — no watch run within cooldown_hours of the client's last
                   watch or autonomous run. The effective news interval is
                   therefore max(level interval, cooldown_hours): an admin who
                   wants `intense` to mean more than once a day lowers the
                   cooldown.

Fingerprinting pages costs no model calls, so it is not budgeted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

LEVELS = ("paused", "normal", "high", "intense")
DEFAULT_LEVEL = "normal"
WATCH_TYPE = "client_watch"       # heartbeats.agent_type of the per-client job
WATCH_TRIGGER = "watch"           # agent_runs.trigger_type of runs a watch job starts


@dataclass(frozen=True)
class LevelSpec:
    name: str
    label: str
    description: str
    cron_hours: Optional[int]      # own client_watch job every N hours (None = no own job)
    sources_every_h: Optional[int]  # how often the watched pages are fingerprinted
    news_every_h: Optional[int]     # min hours between watch-started news refreshes
    admin_only: bool = False


SPECS: dict[str, LevelSpec] = {
    "paused": LevelSpec(
        "paused", "Paused",
        "No scheduled page checks, research or OSINT runs for this client.",
        None, None, None),
    "normal": LevelSpec(
        "normal", "Normal",
        "Daily page check; research and OSINT through the regular heartbeats.",
        None, 24, None),
    "high": LevelSpec(
        "high", "High",
        "Pages checked every 6 hours; news refreshed at least every 3 days and on change.",
        6, 6, 72),
    "intense": LevelSpec(
        "intense", "Intense",
        "Pages checked every 2 hours; news refreshed daily and on change.",
        2, 2, 24, admin_only=True),
}

_SYNONYMS = {
    "pause": "paused", "paused": "paused", "off": "paused", "stop": "paused", "none": "paused",
    "normal": "normal", "default": "normal", "standard": "normal", "regular": "normal",
    "high": "high", "more": "high", "often": "high", "frequent": "high", "higher": "high",
    "intense": "intense", "intensive": "intense", "max": "intense", "maximum": "intense",
    "very high": "intense", "highest": "intense",
}


def normalize_level(value: Any) -> Optional[str]:
    """'Intensive' → 'intense', 'off' → 'paused'. None when not a level."""
    key = str(value or "").strip().lower()
    return _SYNONYMS.get(key)


def _meta(client_or_meta: Optional[dict]) -> dict:
    """Accepts a client row (uses its metadata) or a metadata dict itself."""
    if not client_or_meta:
        return {}
    meta = client_or_meta["metadata"] if "metadata" in client_or_meta else client_or_meta
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}
    return meta if isinstance(meta, dict) else {}


def watch_level(client_or_meta: Optional[dict]) -> str:
    level = _meta(client_or_meta).get("watch_level")
    return level if level in SPECS else DEFAULT_LEVEL


def is_paused(client: Optional[dict]) -> bool:
    return watch_level(client) == "paused"


def is_boosted(client: Optional[dict]) -> bool:
    """high/intense: treated like a focus client by the research/OSINT heartbeats."""
    return watch_level(client) in ("high", "intense")


def watch_cron(client_id: int, level: str) -> Optional[str]:
    """Cron of the client's own watch job, or None when the level has none."""
    spec = SPECS.get(level)
    if not spec or not spec.cron_hours:
        return None
    return f"{int(client_id) % 60} */{spec.cron_hours} * * *"


def watch_task_text(client_name: str, level: str) -> str:
    spec = SPECS[level]
    return (f"Watch {client_name} ({spec.label.lower()}): fingerprint the watched pages every "
            f"{spec.sources_every_h} h; start a news refresh on change or at least every "
            f"{spec.news_every_h} h (daily cap, cooldown and kill switch apply).")


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def next_fire(cron_expr: Optional[str], not_before: Optional[datetime] = None) -> Optional[datetime]:
    """First time the 5-part cron fires at or after `not_before`. Evaluated in the
    running scheduler's timezone (that is how the jobs fire), UTC without one.
    None if the expression is invalid."""
    if not cron_expr or len(cron_expr.split()) != 5:
        return None
    try:
        from apscheduler.triggers.cron import CronTrigger
        import context
        tz = getattr(getattr(context, "_scheduler", None), "timezone", None) or "UTC"
        trig = CronTrigger.from_crontab(cron_expr, timezone=tz)
    except Exception:
        return None
    start = not_before or datetime.now(timezone.utc)
    return trig.get_next_fire_time(None, start)


def last_watch_run(meta: dict) -> Optional[datetime]:
    """Latest unattended run on the client (watch or autonomous) — drives the cooldown."""
    times = [t for t in (_parse_dt(meta.get("last_watch_run_at")),
                         _parse_dt(meta.get("last_autonomous_run_at"))) if t]
    return max(times) if times else None


def effective_news_hours(level: str, cooldown_hours: float) -> Optional[float]:
    spec = SPECS.get(level)
    if not spec or not spec.news_every_h:
        return None
    return max(float(spec.news_every_h), float(cooldown_hours or 0))


def news_due_at(meta: dict, level: str, cooldown_hours: float) -> Optional[datetime]:
    """When the next watch news refresh becomes due. None = no refresh at this
    level; a time in the past (or epoch) = due now."""
    hours = effective_news_hours(level, cooldown_hours)
    if hours is None:
        return None
    last_news = _parse_dt(meta.get("last_watch_news_at"))
    due = (last_news + timedelta(hours=hours)) if last_news else datetime.min.replace(tzinfo=timezone.utc)
    last_run = last_watch_run(meta)
    if last_run:
        due = max(due, last_run + timedelta(hours=float(cooldown_hours or 0)))
    return due


def watch_decision(meta: dict, level: str, cooldown_hours: float, changed: list,
                   now: Optional[datetime] = None) -> tuple[bool, str]:
    """Should a watch job start a news run now? Pure — budget is checked by the caller.
    Returns (fire, reason)."""
    now = now or datetime.now(timezone.utc)
    if level not in ("high", "intense"):
        return False, f"level {level} has no watch runs"
    last_run = last_watch_run(meta)
    if last_run and now < last_run + timedelta(hours=float(cooldown_hours or 0)):
        until = last_run + timedelta(hours=float(cooldown_hours or 0))
        return False, f"client cooldown until {until.isoformat(timespec='minutes')}"
    if changed:
        return True, "watched pages changed: " + ", ".join(str(c) for c in changed[:4])
    due = news_due_at(meta, level, cooldown_hours)
    if due is not None and now >= due:
        return True, "news refresh due"
    return False, "nothing changed and no refresh due"


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def _owner_ids(meta: dict) -> set:
    out = set()
    for key in ("owner_ids", "focus_user_ids"):
        for v in meta.get(key) or []:
            try:
                out.add(int(v))
            except (TypeError, ValueError):
                pass
    return out


def edit_denied_reason(user: dict, client: dict, new_level: Optional[str] = None) -> Optional[str]:
    """None when `user` may change this client's monitoring, else why not.

    Admins may change any client. Members may change clients they own
    (primary owner, co-owner, or their own focus star) — except the intense
    level, which spends the most model budget and is admin-only."""
    if user.get("role") == "admin":
        return None
    if new_level and SPECS.get(new_level) and SPECS[new_level].admin_only:
        return f"Only an admin can set the {new_level} level (it spends the most model budget)."
    uid = user.get("id")
    meta = _meta(client)
    if client.get("created_by") == uid or uid in _owner_ids(meta):
        return None
    return "Only the client's owner or an admin can change its monitoring."


# ---------------------------------------------------------------------------
# Effective schedule
# ---------------------------------------------------------------------------

def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def compute_schedule(
    client: dict,
    *,
    settings: dict,
    watch_hb: Optional[dict] = None,
    org_heartbeats: Optional[list] = None,
    budget_ok: bool = True,
    budget_reason: str = "",
    now: Optional[datetime] = None,
) -> dict:
    """What will run for this client next, and why (or why not)."""
    now = now or datetime.now(timezone.utc)
    meta = _meta(client)
    level = watch_level(client)
    spec = SPECS[level]
    cooldown = float(settings.get("cooldown_hours", 24) or 0)
    kill = bool(settings.get("kill_switch"))
    hbs = [h for h in (org_heartbeats or []) if h.get("enabled")]
    out: dict = {
        "level": level, "label": spec.label, "description": spec.description,
        "sources_every_hours": spec.sources_every_h,
        "news_every_hours": effective_news_hours(level, cooldown),
        "next_source_check": None, "source_check_via": None,
        "next_news_refresh": None, "news_refresh_via": None,
        "watch_job": None, "blocked": None, "notes": [],
    }

    if level == "paused":
        out["notes"].append("Paused: this client is left out of every scheduled sweep.")
        return out

    if level == "normal":
        src = next((h for h in hbs if h.get("agent_type") == "source_monitor"), None)
        if src:
            out["next_source_check"] = _iso(next_fire(src["cron_expr"], now))
            out["source_check_via"] = "Source Monitor (daily sweep)"
        else:
            out["notes"].append("The Source Monitor heartbeat is disabled — pages are not checked.")
        types = ("osint", "focus_osint") if meta.get("is_focus") else ("osint",)
        fires = [(next_fire(h["cron_expr"], now), h["agent_type"]) for h in hbs if h.get("agent_type") in types]
        fires = [f for f in fires if f[0]]
        if fires:
            at, kind = min(fires)
            out["next_news_refresh"] = _iso(at)
            out["news_refresh_via"] = ("Focus Client OSINT" if kind == "focus_osint" else "Daily OSINT") + \
                " heartbeat — if this client is selected (focus, or no new documents for 14 days) and its news changed"
        if kill:
            out["blocked"] = "Kill switch is on — agent runs are paused."
        return out

    # high / intense: own watch job
    if not watch_hb:
        out["notes"].append("Watch job missing — set the level again to recreate it.")
        return out
    out["watch_job"] = {
        "heartbeat_id": watch_hb.get("id"), "cron_expr": watch_hb.get("cron_expr"),
        "enabled": bool(watch_hb.get("enabled")),
        "last_run_at": _iso(_parse_dt(watch_hb.get("last_run_at"))),
    }
    if not watch_hb.get("enabled"):
        out["notes"].append("The watch job is disabled in the Cron view — no extra checks run.")
        return out
    cron = watch_hb.get("cron_expr")
    nxt = next_fire(cron, now)
    out["next_source_check"] = _iso(nxt)
    out["source_check_via"] = f"Client Watch job ({cron})"
    due = news_due_at(meta, level, cooldown)
    if due is not None:
        out["next_news_refresh"] = _iso(next_fire(cron, max(now, due)))
        out["news_refresh_via"] = "Client Watch job — earlier if a watched page changes"
    if kill:
        out["blocked"] = "Kill switch is on — the watch job checks nothing until it is turned off."
    elif not budget_ok:
        out["blocked"] = f"No watch runs right now: {budget_reason}. Pages are still checked."
    if not (meta.get("monitored_sources") or []):
        out["notes"].append("No watched pages yet — only the news search is checked.")
    return out
