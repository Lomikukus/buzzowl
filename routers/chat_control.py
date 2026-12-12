"""
routers/chat_control.py — chat tools that change the app ("check client X more often").

Each tool runs server-side with the signed-in user's identity and goes through
the same service function — and so the same permission checks — as the REST
endpoint for that change. The prompt never authorizes anything:

  set_client_monitoring / add_watched_source / remove_watched_source
      → routers.monitoring.apply_change (owner or admin; intense admin-only; SSRF guard)
  list_monitoring          → routers.monitoring.get_state / list_state (read-only)
  pause_agents / resume_agents / set_autonomy_level
      → routers.org_settings.save_settings (admin only)
  run_match                → routers.match.run_match
  create_client            → routers.knowledge.create_client
  draft_outreach           → routers.outreach._create_draft — a DRAFT only

There is deliberately no tool that submits, approves or sends outreach: those
state transitions are human-only (outreach.py) and stay in the Outreach page.

run_control_tool() returns (result_text, action). `action` is
{"tool", "summary", "ok"} for state-changing tools — the chat API returns these
as `actions` so the UI can show what changed — and None for read-only ones.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import HTTPException

import monitoring
import netguard
from context import DB_AVAILABLE, db_module

logger = logging.getLogger("whisper.chat.control")


def _fn(name: str, description: str, properties: dict, required: Optional[list] = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or []},
    }}


_CLIENT = {"type": "string", "description": "Client name as the user said it (fuzzy-matched)"}

CONTROL_TOOLS = [
    _fn("set_client_monitoring",
        "Change how often a client is checked. Levels: 'paused' (no scheduled checks or runs), "
        "'normal' (daily page check + regular research/OSINT heartbeats), 'high' (pages every 6 h, "
        "news refresh at least every 3 days and on change), 'intense' (pages every 2 h, daily news "
        "refresh and on change; admin only). Use when the user says e.g. 'check X more often', "
        "'watch X closely', 'stop monitoring X'. 'more often' = high unless they ask for the maximum.",
        {"client": _CLIENT,
         "level": {"type": "string", "enum": list(monitoring.LEVELS)}},
        ["client", "level"]),
    _fn("add_watched_source",
        "Watch a web page (news/press/investor page) of a client for changes. A change can start a "
        "news refresh. Give the full https:// URL.",
        {"client": _CLIENT, "url": {"type": "string"},
         "label": {"type": "string", "description": "Optional short label"}},
        ["client", "url"]),
    _fn("remove_watched_source",
        "Stop watching a page of a client. url may be the full URL or a unique part of it (e.g. the host).",
        {"client": _CLIENT, "url": {"type": "string"}},
        ["client", "url"]),
    _fn("list_monitoring",
        "Show monitoring: with a client, its level, watched pages and next scheduled checks; "
        "without one, every client whose level is not normal plus the autonomy status.",
        {"client": {"type": "string", "description": "Optional client name"}}),
    _fn("pause_agents",
        "Turn the autonomy kill switch ON: scheduled agent runs, client watch jobs and autonomous "
        "actions stop until resumed. Admin only.", {}),
    _fn("resume_agents", "Turn the autonomy kill switch OFF again. Admin only.", {}),
    _fn("set_autonomy_level",
        "Set the org's autonomy level: 0 off, 1 observe (log decisions only), 2 act (may start "
        "research/OSINT/match runs on its own), 3 outreach (may additionally DRAFT outreach — "
        "sending always needs a human). Admin only.",
        {"level": {"type": "integer", "enum": [0, 1, 2, 3]}}, ["level"]),
    _fn("run_match",
        "Match the seller's products against a client from what is on file (one model call). "
        "A client with nothing on file is researched first.",
        {"client": _CLIENT}, ["client"]),
    _fn("create_client",
        "Add a new client (company). Its research and news runs start automatically. If similar "
        "clients exist the tool asks back — only pass confirm=true after the user confirmed it is new.",
        {"name": {"type": "string"}, "website": {"type": "string", "description": "Optional homepage"},
         "confirm": {"type": "boolean"}},
        ["name"]),
    _fn("draft_outreach",
        "Save an outreach email as a DRAFT for a client. It is never sent from chat: a person "
        "reviews, approves and sends it on the Outreach page.",
        {"client": _CLIENT, "subject": {"type": "string"}, "body": {"type": "string"},
         "to_email": {"type": "string", "description": "Optional recipient address"}},
        ["client", "subject", "body"]),
]

CONTROL_TOOL_NAMES = {t["function"]["name"] for t in CONTROL_TOOLS}
READ_ONLY_TOOLS = {"list_monitoring"}

# Chat tools from routers/chat.py that change state — reported in `actions` too.
LEGACY_STATE_TOOLS = {"trigger_research", "find_people", "create_task", "update_product_verification"}

_FAIL_PREFIXES = ("failed", "no ", "could not", "database unavailable", "db unavailable",
                  "unknown", "not ", "error")


def legacy_action(name: str, result: str) -> Optional[dict]:
    """Action chip for the older state-changing chat tools (they return plain text)."""
    if name not in LEGACY_STATE_TOOLS:
        return None
    text = (result or "").strip()
    ok = bool(text) and not text.lower().startswith(_FAIL_PREFIXES)
    return {"tool": name, "summary": _short(text), "ok": ok}


def _short(text: str, n: int = 160) -> str:
    text = " ".join((text or "").split())
    first = text.split(". ")[0]
    out = first if len(first) <= n else first[: n - 1] + "…"
    return out


def _act(tool: str, ok: bool, summary: str) -> dict:
    return {"tool": tool, "summary": _short(summary), "ok": bool(ok)}


async def resolve_client(org_id: int, name: str) -> tuple[Optional[dict], Optional[str]]:
    """Fuzzy client lookup. Returns (client, None) or (None, message to relay).
    Several plausible matches → ask back instead of guessing."""
    name = (name or "").strip()
    if not name:
        return None, "No client name given — ask the user which client they mean."
    hits = await db_module.search_clients(org_id, name, limit=6)
    exact = [h for h in hits if h["name"].strip().lower() == name.lower()]
    if len(exact) == 1:
        chosen = exact[0]
    elif len(hits) == 1:
        chosen = hits[0]
    elif len(hits) > 1:
        names = ", ".join(h["name"] for h in hits)
        return None, (f"'{name}' matches several clients: {names}. Nothing was changed — "
                      "ask the user which one they mean.")
    else:
        chosen = await db_module.get_client(org_id, name)   # trigram similarity (typos)
        if not chosen:
            return None, f"No client matches '{name}'. Nothing was changed."
    full = await db_module.get_client_by_id(org_id, chosen["id"])
    if not full:
        return None, f"No client matches '{name}'. Nothing was changed."
    return full, None


def _fmt_time(iso: Optional[str]) -> str:
    return f"{iso[:16].replace('T', ' ')} UTC" if iso else "—"


def _fmt_state(state: dict) -> str:
    sch = state["schedule"]
    lines = [f"{state['client_name']}: monitoring level {state['level']} — {sch['description']}"]
    lines.append(f"  Next page check: {_fmt_time(sch['next_source_check'])}"
                 + (f" via {sch['source_check_via']}" if sch.get("source_check_via") else ""))
    lines.append(f"  Next news refresh: {_fmt_time(sch['next_news_refresh'])}"
                 + (f" via {sch['news_refresh_via']}" if sch.get("news_refresh_via") else ""))
    if sch.get("blocked"):
        lines.append(f"  Blocked: {sch['blocked']}")
    for note in sch.get("notes") or []:
        lines.append(f"  Note: {note}")
    if state["sources"]:
        lines.append(f"  Watched pages ({len(state['sources'])}/{state['max_sources']}):")
        lines += [f"    - {s['url']}" for s in state["sources"]]
    else:
        lines.append("  Watched pages: none")
    return "\n".join(lines)


def _detail(exc: Exception) -> str:
    return getattr(exc, "detail", None) or str(exc)


async def _org_settings_change(user: dict, patch: dict) -> dict:
    """Same function as POST /api/org/settings — admin check included."""
    from routers.org_settings import save_settings
    return await save_settings(patch, user)


async def run_control_tool(name: str, args: dict, user: dict) -> tuple[str, Optional[dict]]:
    """Execute one control tool for `user`. Never raises."""
    try:
        return await _run(name, args or {}, user)
    except Exception as exc:   # degrade gracefully: the chat answer goes on
        logger.warning("chat control tool %s failed: %s", name, exc)
        msg = f"{name} failed: {_detail(exc)}"
        return msg, (None if name in READ_ONLY_TOOLS else _act(name, False, msg))


async def _run(name: str, args: dict, user: dict) -> tuple[str, Optional[dict]]:
    from routers import monitoring as mon

    if not DB_AVAILABLE or db_module is None:
        msg = "Database unavailable — nothing was changed."
        return msg, (None if name in READ_ONLY_TOOLS else _act(name, False, msg))
    org_id = user["org_id"]

    if name in ("set_client_monitoring", "add_watched_source", "remove_watched_source"):
        client, problem = await resolve_client(org_id, args.get("client", ""))
        if problem:
            return problem, _act(name, False, problem)
        kwargs: dict = {}
        if name == "set_client_monitoring":
            kwargs["level"] = args.get("level")
            if not monitoring.normalize_level(args.get("level")):
                msg = f"Unknown level '{args.get('level')}'. Use one of: {', '.join(monitoring.LEVELS)}."
                return msg, _act(name, False, msg)
        elif name == "add_watched_source":
            url = (args.get("url") or "").strip()
            if url and not url.startswith(("http://", "https://")):
                url = "https://" + url
            kwargs["add_sources"] = [{"url": url, "label": args.get("label") or ""}]
        else:
            kwargs["remove_sources"] = [(args.get("url") or "").strip()]
        try:
            state = await mon.apply_change(user, client, **kwargs)
        except mon.MonitoringError as exc:
            msg = f"Not changed for {client['name']}: {exc.detail}"
            return msg, _act(name, False, msg)
        changes = state.get("changes") or []
        if changes:
            summary = f"{client['name']}: " + "; ".join(changes)
        else:
            summary = f"{client['name']}: already as requested (level {state['level']})"
        return f"Done. {summary}.\n\n{_fmt_state(state)}", _act(name, True, summary)

    if name == "list_monitoring":
        if (args.get("client") or "").strip():
            client, problem = await resolve_client(org_id, args["client"])
            if problem:
                return problem, None
            return _fmt_state(await mon.get_state(org_id, client)), None
        import autonomy
        s = await autonomy.settings(org_id)
        rows = await mon.list_state(org_id)
        lines = [f"Autonomy: {autonomy.describe(s)}."]
        if not rows:
            lines.append("Every client is on the normal monitoring level.")
        for r in rows:
            lines.append(f"- {r['client_name']}: {r['level']}, next page check "
                         f"{_fmt_time(r['next_source_check'])}, next news refresh "
                         f"{_fmt_time(r['next_news_refresh'])}"
                         + (f" (blocked: {r['blocked']})" if r.get("blocked") else ""))
        return "\n".join(lines), None

    if name in ("pause_agents", "resume_agents"):
        on = name == "pause_agents"
        try:
            await _org_settings_change(user, {"kill_switch": on})
        except HTTPException as exc:
            msg = f"Not changed: {_detail(exc)}"
            return msg, _act(name, False, msg)
        msg = ("Kill switch ON — scheduled agent runs, client watch jobs and autonomous actions are paused."
               if on else "Kill switch OFF — scheduled agent runs and watch jobs resume on their next tick.")
        return msg, _act(name, True, msg)

    if name == "set_autonomy_level":
        try:
            lv = int(args.get("level"))
        except (TypeError, ValueError):
            msg = "Autonomy level must be 0, 1, 2 or 3."
            return msg, _act(name, False, msg)
        try:
            s = await _org_settings_change(user, {"autonomy_level": lv})
        except HTTPException as exc:
            msg = f"Not changed: {_detail(exc)}"
            return msg, _act(name, False, msg)
        import autonomy
        msg = f"Autonomy set to {autonomy.describe(s)}."
        return msg, _act(name, True, msg)

    if name == "run_match":
        client, problem = await resolve_client(org_id, args.get("client", ""))
        if problem:
            return problem, _act(name, False, problem)
        from routers.match import MatchRunRequest, run_match
        try:
            res = await run_match(MatchRunRequest(client_name=client["name"]), user)
        except HTTPException as exc:
            msg = f"Match not started for {client['name']}: {_detail(exc)}"
            return msg, _act(name, False, msg)
        if res.get("mode") == "research_first":
            msg = (f"Match for {client['name']}: nothing on file yet, so research and news runs started "
                   "first; the match follows when they finish")
        else:
            msg = f"Match started for {client['name']} (run #{res.get('run_id')}) from what is on file"
        return msg + ". Results appear on the Match page.", _act(name, True, msg)

    if name == "create_client":
        new_name = " ".join((args.get("name") or "").split())
        if not new_name:
            msg = "No client name given."
            return msg, _act(name, False, msg)
        hits = await db_module.search_clients(org_id, new_name, limit=6)
        exact = [h for h in hits if h["name"].strip().lower() == new_name.lower()]
        if exact:
            msg = f"{exact[0]['name']} already exists — nothing was created."
            return msg, _act(name, False, msg)
        if hits and not args.get("confirm"):
            names = ", ".join(h["name"] for h in hits)
            msg = (f"Similar clients already exist: {names}. Nothing was created — ask the user whether "
                   f"'{new_name}' is a different company, then call again with confirm=true.")
            return msg, _act(name, False, f"Not created: similar clients exist ({names})")
        metadata: dict = {}
        website = (args.get("website") or "").strip()
        if website:
            if not website.startswith(("http://", "https://")):
                website = "https://" + website
            try:
                await netguard.acheck_public_url(website)
            except Exception as exc:
                msg = f"Website refused ({website[:80]}): {exc}. Nothing was created."
                return msg, _act(name, False, msg)
            metadata["website"] = website
        from routers.knowledge import create_client
        try:
            res = await create_client({"name": new_name, "metadata": metadata}, user)
        except HTTPException as exc:
            msg = f"Client not created: {_detail(exc)}"
            return msg, _act(name, False, msg)
        msg = (f"Created client {new_name}" + (f" ({website})" if website else "")
               + "; research and news runs started")
        return msg + ".", _act(name, True, msg)

    if name == "draft_outreach":
        client, problem = await resolve_client(org_id, args.get("client", ""))
        if problem:
            return problem, _act(name, False, problem)
        subject = (args.get("subject") or "").strip()
        body = (args.get("body") or "").strip()
        if not subject or not body:
            msg = "A draft needs a subject and a body."
            return msg, _act(name, False, msg)
        from routers.outreach import _create_draft
        draft = await _create_draft(
            org_id, client=client["name"], subject=subject[:200], content=body,
            to_email=(args.get("to_email") or "").strip(),
            sender_user_id=user.get("id"), created_by=user.get("id"),
            source="agent", purpose="chat",
        )
        msg = (f"Saved a draft for {client['name']} (\"{subject[:80]}\"). It is NOT sent — review, "
               "approve and send it on the Outreach page")
        return msg + f" (draft #{draft.get('id')}).", _act(name, True, msg)

    return f"Unknown tool: {name}", None
