"""Which agent run is executing right now — the parent of runs started from it.

db.create_agent_run() records the current run as parent_run_id (migration 014),
so a heartbeat job firing per-client runs, a callback queueing follow-ups or a
watcher starting a contact extraction link their children without every call
site passing an id. asyncio tasks copy the context when they are created: a
value set inside a task never leaks back to the code that spawned it. Code that
is awaited inline (not its own task) must reset() what it set.
"""

from __future__ import annotations

import contextvars
from typing import Optional

_current: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "buzzowl_current_run", default=None)


def set_current(run_id: Optional[int]) -> contextvars.Token:
    """Make run_id the parent of runs created from here on, in this context."""
    try:
        rid = int(run_id) if run_id is not None else None
    except (TypeError, ValueError):
        rid = None
    return _current.set(rid if rid and rid > 0 else None)


def reset(token: contextvars.Token) -> None:
    try:
        _current.reset(token)
    except ValueError:      # token from another context — nothing to undo here
        pass


def current() -> Optional[int]:
    return _current.get()
