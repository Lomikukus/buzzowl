"""
screens.py — which top-level screens a workspace (and each person) shows.

Two layers, both plain lists of screen keys:

  orgs.settings["ui"]["hidden_screens"]   set by an admin, applies to everyone
  users.settings["hidden_screens"]        set by each person, only for them

A screen is hidden for a person when either list names it. A person cannot
bring back a screen the workspace turned off. Settings and Clients can never be
hidden: Settings is where screens are turned back on, and every client and
contact page hangs off Clients.

A workspace that never saved a choice gets DEFAULT_HIDDEN — screens that repeat
another screen or stay empty until other work has been done (see the report in
docs and the Settings › Screens copy). Saving an empty list shows everything.

The navbar (static/components/navbar.js, LINKS) mirrors SCREENS: same keys,
same groups. Keep the two in step.
"""

from __future__ import annotations

from typing import Iterable, Optional

# key, label, group, one-line purpose, admin_only, hideable
SCREENS: list[dict] = [
    {"key": "home",          "label": "Home",          "group": "primary",
     "description": "Your day at a glance: top contacts, tasks, drafts, news and a chat box."},
    {"key": "today",         "label": "Today",         "group": "primary",
     "description": "The full ranked list of who to contact today, with the reason for each."},
    {"key": "clients",       "label": "Clients",       "group": "primary", "hideable": False,
     "description": "Every client and contact. Client pages hang off this screen, so it stays on."},
    {"key": "knowledge",     "label": "Knowledge",     "group": "primary",
     "description": "Ask questions across meetings, research and contacts."},
    {"key": "pipeline",      "label": "Pipeline",      "group": "primary",
     "description": "Deals by stage, with totals and CSV import/export."},
    {"key": "agents",        "label": "Agents",        "group": "primary", "admin_only": True,
     "description": "What the research agents are doing and have done."},
    {"key": "record",        "label": "Record",        "group": "work",
     "description": "Paste or record a meeting transcript and get a summary."},
    {"key": "outreach",      "label": "Outreach",      "group": "work",
     "description": "Mail drafts waiting for approval, sent mail and replies."},
    {"key": "news",          "label": "News",          "group": "work",
     "description": "News and signals about your clients."},
    {"key": "ranking",       "label": "Ranking",       "group": "work",
     "description": "Clients ranked by chance to win. Overlaps with Today."},
    {"key": "products",      "label": "Products",      "group": "sell",
     "description": "Your own product catalogue, used for matching and bulk mail."},
    {"key": "match",         "label": "Match",         "group": "sell",
     "description": "Which of your products fits which client, and mail from that."},
    {"key": "opportunities", "label": "Opportunities", "group": "sell",
     "description": "Clients grouped by product fit. Empty until product matches exist."},
    {"key": "research",      "label": "Research",      "group": "insight", "admin_only": True,
     "description": "A flat list of every research report and finding. Also on each client page."},
    {"key": "insights",      "label": "Insights",      "group": "insight", "admin_only": True,
     "description": "Usage analytics for the workspace (logins, actions, outreach funnel)."},
    {"key": "settings",      "label": "Settings",      "group": "insight", "hideable": False,
     "description": "Workspace and personal settings. Always on."},
]

GROUPS: dict[str, str] = {
    "primary": "Main",
    "work": "Daily work",
    "sell": "Products & matching",
    "insight": "Research & admin",
}

_BY_KEY = {s["key"]: s for s in SCREENS}

# Fresh-workspace defaults. Each repeats a screen that stays on, or is empty
# until other work exists:
#   ranking       — a second "who to contact" list next to Home and Today
#   opportunities — derived from Match; blank until products are matched
#   research      — the same reports as each client's Documents tab and Knowledge
#   insights      — usage analytics for whoever evaluates the rollout
DEFAULT_HIDDEN: tuple[str, ...] = ("ranking", "opportunities", "research", "insights")


def is_hideable(key: str) -> bool:
    s = _BY_KEY.get(key)
    return bool(s) and s.get("hideable", True)


def clean(keys: Optional[Iterable]) -> list[str]:
    """Known, hideable keys only, deduplicated, in catalogue order."""
    wanted = {str(k) for k in (keys or []) if isinstance(k, str)}
    return [s["key"] for s in SCREENS if s["key"] in wanted and s.get("hideable", True)]


def unknown(keys: Optional[Iterable]) -> list[str]:
    """Keys that are not screens, or that can never be hidden."""
    return [str(k) for k in (keys or []) if not is_hideable(str(k))]


def workspace_hidden(org_settings: Optional[dict]) -> list[str]:
    """The admin's list, or DEFAULT_HIDDEN while the workspace never saved one."""
    ui = (org_settings or {}).get("ui")
    if isinstance(ui, dict) and isinstance(ui.get("hidden_screens"), list):
        return clean(ui["hidden_screens"])
    return list(DEFAULT_HIDDEN)


def user_hidden(user_settings: Optional[dict]) -> list[str]:
    raw = (user_settings or {}).get("hidden_screens")
    return clean(raw) if isinstance(raw, list) else []


def effective_hidden(org_settings: Optional[dict], user_settings: Optional[dict]) -> list[str]:
    ws = set(workspace_hidden(org_settings))
    me = set(user_hidden(user_settings))
    return [s["key"] for s in SCREENS if s["key"] in ws | me]


def state(org_settings: Optional[dict], user_settings: Optional[dict], role: str = "member") -> dict:
    """Everything Settings › Screens and the navbar need, for one person."""
    ws = workspace_hidden(org_settings)
    me = user_hidden(user_settings)
    ui = (org_settings or {}).get("ui")
    customised = isinstance(ui, dict) and isinstance(ui.get("hidden_screens"), list)
    return {
        "screens": [
            {"key": s["key"], "label": s["label"], "group": s["group"],
             "group_label": GROUPS[s["group"]], "description": s["description"],
             "admin_only": bool(s.get("admin_only")), "hideable": s.get("hideable", True)}
            for s in SCREENS
        ],
        "workspace_hidden": ws,
        "user_hidden": me,
        "hidden": effective_hidden(org_settings, user_settings),
        "defaults": list(DEFAULT_HIDDEN),
        "workspace_customised": customised,
        "can_edit_workspace": role == "admin",
    }
