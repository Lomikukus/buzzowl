"""
agents/research_log.py — In-memory ring buffer for research pipeline events.

Stores the last MAX_ENTRIES structured log entries, queryable via
GET /api/research/log. Also emits to the WebSocket feed.

Every entry carries the org it belongs to; get_recent() returns only that
org's entries (subjects are client names, so a shared view would leak them
across workspaces).
"""

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Optional

MAX_ENTRIES = 500

_lock = threading.Lock()
_entries: deque = deque(maxlen=MAX_ENTRIES)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


def push(org_id: int, level: str, component: str, subject: str, message: str, detail: Optional[str] = None) -> None:
    entry = {
        "org_id": org_id,
        "ts": _now(),
        "level": level,           # info | warn | error | debug
        "component": component,   # delegator | orchestrator | worker | aggregator | runner
        "subject": subject,
        "message": message,
        "detail": detail,
    }
    with _lock:
        _entries.append(entry)


def get_recent(org_id: int, n: int = 100, subject: Optional[str] = None) -> list[dict]:
    with _lock:
        entries = [e for e in _entries if e.get("org_id") == org_id]
    if subject:
        entries = [e for e in entries if e["subject"].lower() == subject.lower()]
    return entries[-n:]


def info(org_id: int, component: str, subject: str, message: str, detail: Optional[str] = None) -> None:
    push(org_id, "info", component, subject, message, detail)


def warn(org_id: int, component: str, subject: str, message: str, detail: Optional[str] = None) -> None:
    push(org_id, "warn", component, subject, message, detail)


def error(org_id: int, component: str, subject: str, message: str, detail: Optional[str] = None) -> None:
    push(org_id, "error", component, subject, message, detail)
