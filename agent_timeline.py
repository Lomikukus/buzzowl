"""Agents timeline — turns agent_runs rows into lanes, steps and lineage.

Pure functions over what db.list_timeline_runs() returns; no I/O here, so the
assembly is unit-tested without a database.

One run is two rows (db._NOT_MIRROR_RUN): the server's row, which the timeline
shows, and the agent service's own row (trigger_type 'external_service'), which
holds the complete tool calls once the run ends and which documents point at.
Both are folded into one lane.

Lineage, in order of trust:
  1. recorded: agent_runs.parent_run_id / merge_run_ids (migration 014);
  2. a trigger_run / trigger_research tool call whose result names the child's
     run id ("... (run_id: 123)");
  3. a heartbeat job's output.triggered[].run_id;
  4. a monitor's output.stale_clients and the research runs queued right after;
  5. a contact extraction right after an enrichment / people search of the
     same subject;
  6. a match_synthesis run after the research and news runs of its client
     (a merge: both reports feed the brief and the match).
Links found by 2–6 are marked inferred.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

TERMINAL = {"done", "failed", "cancelled", "timeout"}

KB_TOOLS = {
    "search_kb", "get_client", "search_clients", "list_clients", "get_recent_findings",
    "get_client_timeline", "get_contact_log", "get_nba_queue", "get_deals",
    "get_system_status", "kb_search",
}
FETCH_TOOLS = {
    "fetch_page", "fetch_page_browser", "fetch_url", "linkedin_jobs", "linkedin_job",
    "fetch_youtube_transcript",
}
SEARCH_TOOLS = {"web_search", "search", "news_search"}
SPAWN_TOOLS = {"trigger_run", "trigger_research", "enqueue_task"}
ACTION_TOOLS = {
    "create_client", "update_client", "create_contact", "create_task", "draft_outreach",
    "update_deal_stage", "find_people",
}
WRITE_TOOLS = {"write_document", "write_finding", "save_document"}

_RUN_ID_RE = re.compile(r"run_id:\s*(\d+)")
_DOC_ID_RE = re.compile(r"document #(\d+)")
_TASK_SUBJECT_RES = (
    re.compile(r"^Subject:\s*(.+)$", re.M),
    re.compile(r"^(?:Research orchestration|Research|OSINT sweep|OSINT|Match|News)\s*:\s*(.+)$", re.I),
    re.compile(r"\bfor\s+([A-Z][^\n.,:;]{1,60}?)\.?\s*$"),
)
# jobs that work across the whole workspace rather than on one client
ORG_LEVEL_TYPES = {
    "monitor", "source_monitor", "market_monitor", "focus_osint", "match_monitor", "jobs_monitor",
    "quality_digest", "org", "weekly_digest", "stale_clients", "nba_queue", "research_qa",
    "system", "outreach_monitor",
}
_HIDDEN_OUTPUT_KEYS = {"service_run_id", "service_url", "_pi_brain", "_pi_model", "refired"}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _ts(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() if d else None


def _trim(value: Any, n: int) -> str:
    s = value if isinstance(value, str) else ("" if value is None else str(value))
    s = s.replace("\x00", "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _short_url(url: str) -> str:
    m = re.match(r"^[a-z]+://(?:www\.)?([^/?#]+)([^?#]*)", url or "", re.I)
    if not m:
        return url or ""
    path = m.group(2).rstrip("/")
    return m.group(1) + (path[:40] if path else "")


def tool_kind(tool: str) -> str:
    """Bucket a tool name for colour and filtering on the timeline."""
    t = (tool or "").lower()
    if t.startswith("queue:"):
        t = t[6:]
        if t in ("web_search", "profile_lookup"):
            return "search"
        if t == "fetch_url":
            return "fetch"
        if t in ("aggregate", "summarise"):
            return "write"
        return "think"
    if t in WRITE_TOOLS or t == "document":
        return "write"
    if t in SEARCH_TOOLS:
        return "search"
    if t in FETCH_TOOLS:
        return "fetch"
    if t in KB_TOOLS:
        return "kb"
    if t in SPAWN_TOOLS:
        return "spawn"
    if t in ACTION_TOOLS:
        return "action"
    if t in ("steering", "write_document_returned"):
        return "steer"
    return "other"


def step_label(tool: str, args: Any, result: Any = None) -> str:
    """A short human label for one tool call (query, page, title …)."""
    a = args if isinstance(args, dict) else {}
    for key in ("query", "q"):
        if a.get(key):
            return _trim(a[key], 90)
    if a.get("url"):
        return _trim(_short_url(str(a["url"])), 90)
    if a.get("title"):
        prefix = f"[{a['type']}] " if a.get("type") else ""
        return _trim(prefix + str(a["title"]), 90)
    if tool in SPAWN_TOOLS and (a.get("subject") or a.get("agent_type")):
        return _trim(f"{a.get('agent_type') or 'research'} → {a.get('subject') or ''}", 90)
    for key in ("partial_name", "name", "client", "client_name", "subject", "company"):
        if a.get(key):
            return _trim(a[key], 90)
    if tool in ("steering", "write_document_returned"):
        return _trim(result, 90)
    if isinstance(result, dict):
        if "count" in result:
            return f"{result['count']} results"
        return _trim(", ".join(f"{k}={v}" for k, v in list(result.items())[:3]), 90)
    return _trim(result, 60) if result else ""


def _slim_args(args: Any, n: int = 400) -> dict:
    if not isinstance(args, dict):
        return {}
    out = {}
    for k, v in list(args.items())[:20]:
        if isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        else:
            out[k] = _trim(v if isinstance(v, str) else str(v), 160 if k == "content" else n)
    return out


def summarize_output(output: Any) -> dict:
    """Scalars and short lists of a run's output, without plumbing fields."""
    if not isinstance(output, dict):
        return {}
    out: dict = {}
    for k, v in output.items():
        if k in _HIDDEN_OUTPUT_KEYS or k.startswith("_"):
            continue
        if isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, str):
            out[k] = _trim(v, 200)
        elif isinstance(v, list):
            if all(isinstance(x, (str, int, float)) for x in v):
                out[k] = [_trim(x, 60) for x in v[:8]] + ([f"+{len(v) - 8} more"] if len(v) > 8 else [])
            else:
                out[k] = f"{len(v)} items"
        elif isinstance(v, dict):
            out[k] = f"{len(v)} fields"
        if len(out) >= 14:
            break
    return out


def infer_subject(run: dict, client_names: Iterable[str], doc_clients: list) -> Optional[str]:
    """What a run is about: recorded subject, output, a client named in the task,
    the client its documents link to, or a pattern in the task text."""
    subj = (run.get("subject") or "").strip()
    if subj:
        return subj
    out = run.get("output") if isinstance(run.get("output"), dict) else {}
    for key in ("subject", "client", "client_name"):
        if isinstance(out.get(key), str) and out[key].strip():
            return out[key].strip()
    task = run.get("task") or ""
    head = task[:600].lower()
    best = None
    for name in client_names:
        n = (name or "").strip()
        if len(n) < 3:
            continue
        idx = head.find(n.lower())
        if idx < 0:
            continue
        before = head[idx - 1] if idx > 0 else " "
        after = head[idx + len(n)] if idx + len(n) < len(head) else " "
        if before.isalnum() or after.isalnum():
            continue
        if best is None or len(n) > len(best):
            best = n
    if best:
        return best
    if doc_clients:
        return max(set(doc_clients), key=doc_clients.count)
    first = task.strip().splitlines()[0] if task.strip() else ""
    for rx in _TASK_SUBJECT_RES:
        m = rx.search(task if rx.flags & re.M else first)
        if m:
            return _trim(m.group(1).strip(), 80)
    if run.get("agent_type") in ORG_LEVEL_TYPES or isinstance(out.get("triggered"), list):
        return "org"
    return None


# ---------------------------------------------------------------------------
# assembly
# ---------------------------------------------------------------------------

def _tool_calls(run: dict, mirror: Optional[dict]) -> list:
    own = run.get("tool_calls") if isinstance(run.get("tool_calls"), list) else []
    if mirror:
        theirs = mirror.get("tool_calls") if isinstance(mirror.get("tool_calls"), list) else []
        if len(theirs) > len(own):
            return theirs
    return own


def _build_steps(run: dict, calls: list, tasks: list, docs: list, start: datetime,
                 end: datetime, full: bool) -> list:
    docs_by_id = {int(d["id"]): d for d in docs}
    used_docs: set = set()
    raw: list = []
    for tc in calls:
        if not isinstance(tc, dict):
            continue
        tool = str(tc.get("tool") or tc.get("name") or "")
        args = tc.get("args") if tc.get("args") is not None else tc.get("arguments")
        result = tc.get("result")
        step = {
            "tool": tool,
            "kind": tool_kind(tool),
            "label": step_label(tool, args, result),
            "ts": _ts(tc.get("ts")),
        }
        if step["kind"] == "write":
            m = _DOC_ID_RE.search(str(result or ""))
            doc = docs_by_id.get(int(m.group(1))) if m else None
            if doc is None and isinstance(args, dict) and args.get("title"):
                title = str(args["title"])
                doc = next((d for d in docs if int(d["id"]) not in used_docs
                            and (d["title"] == title or d["title"] == f"{title} [Pi]")), None)
            if doc is not None:
                used_docs.add(int(doc["id"]))
                step["doc"] = _doc_ref(doc)
        if step["kind"] == "spawn":
            m = _RUN_ID_RE.search(str(result or ""))
            if m:
                step["child_run_id"] = int(m.group(1))
        if full:
            step["args"] = _slim_args(args)
            step["result"] = _trim(result if isinstance(result, str) else
                                   ("" if result is None else str(result)), 600)
        raw.append(step)

    # Tool calls without timestamps (the Python agent loop) are spread evenly.
    missing = [s for s in raw if s["ts"] is None]
    if missing:
        span = max((end - start).total_seconds(), 1.0)
        for i, s in enumerate(missing):
            s["ts"] = start + timedelta(seconds=span * (i + 1) / (len(missing) + 1))

    for t in tasks:
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        tool = f"queue:{t.get('task_type') or 'task'}"
        step = {
            "tool": tool,
            "kind": tool_kind(tool),
            "label": step_label(tool, p) or str(t.get("task_type") or ""),
            "ts": _ts(t.get("created_at")) or start,
            "task_status": t.get("status"),
        }
        if full:
            step["args"] = _slim_args(p)
            step["result"] = ""
        raw.append(step)

    for d in docs:
        if int(d["id"]) in used_docs:
            continue
        step = {"tool": "document", "kind": "write", "label": _trim(f"[{d['type']}] {d['title']}", 90),
                "ts": _ts(d.get("created_at")) or end, "doc": _doc_ref(d)}
        if full:
            step["args"], step["result"] = {}, ""
        raw.append(step)

    raw.sort(key=lambda s: s["ts"])
    for i, s in enumerate(raw):
        s["i"] = i
        s["ts"] = _iso(s["ts"])
    return raw


def _doc_ref(d: dict) -> dict:
    return {"id": int(d["id"]), "doc_id": d.get("doc_id"), "title": _trim(d.get("title"), 160),
            "type": d.get("type"), "client": d.get("client_name"),
            "source_url": d.get("source_url") or None}


def assemble_timeline(data: dict, now: Optional[datetime] = None, full: bool = False,
                      max_steps: int = 400) -> list[dict]:
    """Lanes for the timeline from db.list_timeline_runs() output."""
    now = now or datetime.now(timezone.utc)
    runs = data.get("runs") or []
    mirrors = {int(m["id"]): m for m in (data.get("mirrors") or [])}
    client_names = list(data.get("clients") or [])
    client_by_lower = {c.lower(): c for c in client_names}

    docs_by_run: dict[int, list] = {}
    for d in data.get("docs") or []:
        if d.get("agent_run_id") is not None:
            docs_by_run.setdefault(int(d["agent_run_id"]), []).append(d)
    tasks_by_run: dict[int, list] = {}
    for t in data.get("tasks") or []:
        if t.get("assigned_agent_run_id") is not None:
            tasks_by_run.setdefault(int(t["assigned_agent_run_id"]), []).append(t)

    lanes: dict[int, dict] = {}
    for r in runs:
        rid = int(r["id"])
        out = r.get("output") if isinstance(r.get("output"), dict) else {}
        mirror = None
        try:
            sid = out.get("service_run_id")
            if sid is not None and r.get("trigger_type") != "external_service":
                mirror = mirrors.get(int(sid))
        except (TypeError, ValueError):
            mirror = None
        docs = list(docs_by_run.get(rid, []))
        if mirror:
            docs += docs_by_run.get(int(mirror["id"]), [])
        start = _ts(r.get("created_at")) or now
        status = str(r.get("status") or "pending")
        if status == "queued":
            status = "pending"
        if status == "timeout":
            status = "failed"
        completed = _ts(r.get("completed_at"))
        if status not in TERMINAL and mirror and mirror.get("status") in TERMINAL:
            # the agent service finished, the server has not caught up yet
            status = "failed" if mirror["status"] in ("timeout",) else mirror["status"]
            completed = _ts(mirror.get("completed_at")) or completed
        end = completed if (status in TERMINAL and completed) else now
        if status in TERMINAL and not completed:
            end = start
        calls = _tool_calls(r, mirror)
        steps = _build_steps(r, calls, tasks_by_run.get(rid, []), docs, start, end, full)
        truncated = 0
        if not full and len(steps) > max_steps:
            keep = [s for s in steps if s.get("doc") or s["kind"] == "spawn"]
            rest = [s for s in steps if not (s.get("doc") or s["kind"] == "spawn")]
            room = max(max_steps - len(keep), 0)
            stride = max(len(rest) / room, 1) if room else len(rest) + 1
            sampled = [rest[int(i * stride)] for i in range(room) if int(i * stride) < len(rest)]
            truncated = len(steps) - len(keep) - len(sampled)
            steps = sorted(keep + sampled, key=lambda s: s["i"])
        subject = infer_subject(r, client_names, [d["client_name"] for d in docs if d.get("client_name")])
        error = r.get("error") or (mirror or {}).get("error")
        lane = {
            "id": rid,
            "agent_type": r.get("agent_type") or "agent",
            "status": status,
            "trigger_type": r.get("trigger_type"),
            "subject": subject,
            "client": client_by_lower.get((subject or "").lower()),
            "created_at": _iso(start),
            "completed_at": _iso(completed) if status in TERMINAL else None,
            "duration_s": max(int((end - start).total_seconds()), 0),
            "error": _trim(error, 2000 if full else 300) if error else None,
            "task": _trim(r.get("task"), 8000 if full else 400),
            "output": summarize_output({**(mirror or {}).get("output", {}), **out}
                                       if isinstance((mirror or {}).get("output"), dict) else out),
            "service_run_id": mirror["id"] if mirror else None,
            "steps": steps,
            "step_count": len(calls) + len(tasks_by_run.get(rid, [])),
            "steps_truncated": truncated,
            "docs": [_doc_ref(d) for d in docs],
            "parent_id": None,
            "fork_ts": None,
            "merge_ids": [],
            "inferred": [],
            "children": [],
            "_rec_parent": r.get("parent_run_id"),
            "_rec_merges": list(r.get("merge_run_ids") or []),
            "_out": out,
            "_start": start,
            "_end": end,
        }
        lanes[rid] = lane

    _link(lanes)

    for lane in lanes.values():
        for k in ("_rec_parent", "_rec_merges", "_out", "_start", "_end"):
            lane.pop(k, None)
    return sorted(lanes.values(), key=lambda l: (l["created_at"] or "", l["id"]), reverse=True)


def _set_parent(lanes: dict, child: dict, parent: dict, fork: Optional[datetime],
                how: Optional[str]) -> bool:
    if child["parent_id"] is not None or child["id"] == parent["id"]:
        return False
    if parent["_start"] > child["_start"] + timedelta(seconds=5):
        return False           # a parent starts before its child
    # no cycles: walk up from the parent
    seen, cur = {child["id"]}, parent
    while cur is not None:
        if cur["id"] in seen:
            return False
        seen.add(cur["id"])
        cur = None if cur["parent_id"] is None else lanes.get(cur["parent_id"])
    f = fork or child["_start"]
    f = min(max(f, parent["_start"]), parent["_end"])
    child["parent_id"] = parent["id"]
    child["fork_ts"] = _iso(f)
    if how:
        child["inferred"].append("parent")
    return True


def _link(lanes: dict) -> None:
    by_start = sorted(lanes.values(), key=lambda l: l["_start"])

    # 1. recorded
    for lane in by_start:
        p = lane["_rec_parent"]
        if p is not None and int(p) in lanes:
            _set_parent(lanes, lane, lanes[int(p)], None, None)
        lane["merge_ids"] = [int(m) for m in lane["_rec_merges"]
                             if int(m) in lanes and int(m) != lane["id"]]

    # 2. spawn tool calls naming the child run
    for lane in by_start:
        for s in lane["steps"]:
            cid = s.get("child_run_id")
            if cid in lanes:
                _set_parent(lanes, lanes[cid], lane, _ts(s["ts"]), "tool")

    # 3. heartbeat jobs listing the runs they fired
    for lane in by_start:
        trig = lane["_out"].get("triggered")
        if isinstance(trig, list):
            for t in trig:
                cid = t.get("run_id") if isinstance(t, dict) else None
                try:
                    cid = int(cid) if cid is not None else None
                except (TypeError, ValueError):
                    cid = None
                if cid in lanes:
                    _set_parent(lanes, lanes[cid], lane, None, "output")

    # 4. monitor → research for the stale clients it reported
    for lane in by_start:
        stale = lane["_out"].get("stale_clients")
        if lane["agent_type"] != "monitor" or not isinstance(stale, list) or not stale:
            continue
        names = {str(s).lower() for s in stale}
        for child in by_start:
            if (child["parent_id"] is None and child["agent_type"] == "research"
                    and (child["subject"] or "").lower() in names
                    and lane["_end"] - timedelta(minutes=1) <= child["_start"]
                    <= lane["_end"] + timedelta(minutes=10)):
                _set_parent(lanes, child, lane, lane["_end"], "monitor")

    # 5. contact extraction after an enrichment / people search
    for child in by_start:
        if child["agent_type"] != "contact_extraction" or child["parent_id"] is not None:
            continue
        cands = [l for l in by_start if l["agent_type"] in ("enrichment", "people_search")
                 and (l["subject"] or "").lower() == (child["subject"] or "").lower()
                 and l["status"] in TERMINAL
                 and child["_start"] - timedelta(minutes=15) <= l["_end"] <= child["_start"] + timedelta(minutes=1)]
        if cands:
            p = max(cands, key=lambda l: l["_end"])
            _set_parent(lanes, child, p, p["_end"], "follow-up")

    # 6. match after the research + news runs of the same client (merge)
    for child in by_start:
        if child["agent_type"] != "match_synthesis" or child["merge_ids"] or not child["subject"]:
            continue
        picked = []
        for kind in ("research", "osint"):
            cands = [l for l in by_start if l["agent_type"] == kind and l["id"] != child["id"]
                     and (l["subject"] or "").lower() == child["subject"].lower()
                     and l["status"] in TERMINAL
                     and child["_start"] - timedelta(hours=3) <= l["_end"] <= child["_start"] + timedelta(minutes=1)]
            if cands:
                picked.append(max(cands, key=lambda l: l["_end"])["id"])
        if picked:
            child["merge_ids"] = sorted(picked)
            child["inferred"].append("merge")

    for lane in lanes.values():
        if lane["parent_id"] is not None:
            lanes[lane["parent_id"]]["children"].append(lane["id"])
    for lane in lanes.values():
        lane["children"].sort()
