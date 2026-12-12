# Buzzowl

Self-hostable, multi-tenant, AGPL-3.0 research and knowledge platform for sales teams.
Core loop: **capture** meetings (transcript + summary) → **enrich** clients with
autonomous research agents → **act** (product matching, a ranked "who to contact
today" queue, outreach drafts that a human approves).

`README.md` is accurate. `ARCHITECTURE.md` is partly stale (it still describes the
removed Obsidian vault, Python agent classes and Brave/Puppeteer MCP servers) —
trust the code and `docs/agents.md` over it.

## Services (docker-compose.yml)

| Service | What it is |
|---|---|
| `server` | FastAPI app on :8000 — web UI, API, heartbeat scheduler, pipeline (`server.py`, `routers/`, `db.py`) |
| `db` | PostgreSQL 16 + pgvector — the only store |
| `agent-pi` | TypeScript agent runtime on :8001, built on the Pi engine (`agent_service_ts/`) |
| `searxng` | Self-hosted web search for agents |
| `camofox` + `browser-service` | Hardened Firefox + Playwright page fetching (`browser_service/`) |
| `pgweb`, `cloudflared`, `synapse` | Optional profiles: `debug`, `tunnel`, `federation` |

## Where things live

- `server.py` — thin entry point; mounts routers, starts the scheduler and workers.
- `context.py` — shared singletons: config, DB handle, rate limiter.
- `db.py` — all SQL (raw, via an asyncpg pool, ~5,000 lines). `schema.sql` is v1; later changes are `migrations/NNN_name.sql`, applied on boot.
- `routers/` — one file per area. `pipeline.py` also holds the heartbeat scheduler and its dispatcher; `agents.py` fires and watches agent runs; `internal.py` is the token-authenticated API the agent service calls back into.
- `agent_service_ts/src/` — `agent.ts` (`PROMPTS`, `AGENT_TOOL_ALLOWLIST`), `tools.ts` (all agent tools), `runner.ts` (in-memory run queue), `search.ts` (SearXNG + page fetch), `db.ts` (direct Postgres access).
- `agents/` — older Python agent loop. Still live for manual `/api/agents/run`, the deep-research queue (`research_runner.py`, `delegator.py`, `workers.py`), org hygiene and research QA. `agents/_legacy/` is fallback or dead.
- `llm.py` — single provider layer (`openai-compat` and `anthropic` adapters), per-role model routing, usage metering. `plans.py` — hosted plans and budgets.
- `autonomy.py` — autonomy levels 0–3, daily cap, per-client cooldown, kill switch.
- `mcp_server.py` — stdio MCP server exposing the knowledge base.
- `static/` — vanilla-JS pages, no build step. Third-party libraries are vendored in `static/vendor/` (no CDN; the CSP allows only `'self'` scripts).

## How an agent run flows

Trigger (UI, heartbeat cron row, new-client hook, or another agent) → `routers/agents.py`
POSTs to `agent-pi /runs` → Pi runs the prompt with its allow-listed tools → tools read
Postgres directly and write through `write_document` or `/api/internal/*` → Pi posts a
one-shot callback to `/api/agents/callback`, which fires follow-up runs.

A workspace's API key is entered in the UI (first-run dialog, `static/components/setup.js`
→ `/api/org/setup/*` in `routers/org_settings.py`), tested once, and stored encrypted in
`orgs.settings.llm`. Both services read it from there and run the model the workspace
chose, not the platform default (`llm.resolve`, `orgModelFor` in `config.ts`). The provider list is
`LLM_PRESETS` in `routers/org_settings.py`; headers a provider demands beyond the key (OpenCode's
session header) come from `llm.gateway_headers` and `gatewayHeaders` in `config.ts` — keep the two in step.

`agent_service_ts/src/reach.ts` holds platform connectors in Agent-Reach's result format;
today LinkedIn public job listings (`linkedin_jobs`, `linkedin_job`), fetched through the
browser stack with the self-hosted search as fallback.

A new client gets two runs with two jobs: `research` writes the general summary, `osint` the newest news
(`_default_task` in `routers/agents.py`). Runs are steered, not capped: `steering.ts` tells the agent to
narrow down after `AGENT_STEER_AFTER_TOOL_CALLS` (200) and to write up near `AGENT_MAX_RUN_MINUTES` (60),
the only hard stop. One run is two `agent_runs` rows (the server's and the agent service's mirror);
lists use `db._NOT_MIRROR_RUN` to show it once.

When both runs have finished (`_brief_then_match` waits for the sibling), the server fills in industry and
contacts from the reports (`_fill_client_profile`), writes the brief, and matches the products. The match is
retrieval, not research: `matching.py` pulls the client's stored documents per product (full-text, plus
vectors when the install has embeddings) and one `match_synthesis` call writes the report from them
(`fire_match_from_knowledge`). `pain_point_research` only runs when a user ticks "research the web first".

A fresh install has no account: the server makes a one-time registration key on first boot and
`install.sh` turns it into a setup link (`/login#setup=<key>`, handled in `static/login.html`;
`/api/auth/signup-status` reports `first_run`). `install.sh` never replaces an existing `.env` value, and
never adds `BUZZOWL_SECRET_KEY` to an install that ran without one (saved keys would become unreadable).
`./install.sh --domain <name>` turns on `docker-compose.https.yml` (via `COMPOSE_FILE` in `.env`): Caddy in the
server container's network namespace, so port 8000 stays on loopback and the app sees the proxy as 127.0.0.1
— do not widen `FORWARDED_ALLOW_IPS` for it. `scripts/deploy-to-server.sh` rsyncs a checkout to a server
(never `.env` or `data/`, see `scripts/deploy-exclude.txt`).
`install.ps1` mirrors `install.sh` step for step (except `--domain`, which is for Linux servers) — change both together. It must stay plain ASCII and
Windows PowerShell 5.1 compatible; `.gitattributes` keeps the scripts that run in containers on LF.

People sign in with their email (`_login_candidates` in `routers/auth.py`; the username still works). The
thank-you bar in `navbar.js` shows only when `/api/auth/me` returns `thanks_banner` (an ibm.com address). The
Telegram bot token is saved in Settings › Notifications (encrypted in the single workspace's
`orgs.settings.telegram`, loaded by `notifications.refresh_stored_token`); `TELEGRAMBOT` in the env wins.

Model calls without an `org_id` run on the install's only workspace (`llm.effective_org`); with two or
more orgs there is no default, so pass `org_id` in new code.

To add an agent type: prompt in `PROMPTS`, entry in `AGENT_TOOL_ALLOWLIST` (both in
`agent.ts`). To add a tool: define it in `tools.ts` `buildTools`, allow-list it, mention
it in the prompts that should use it, and add a backend (`search.ts`, `db.ts`, or a new
`routers/internal.py` endpoint guarded by `_check_token`).

## Commands

```bash
# full stack — writes .env (generated secrets), builds, starts, prints the link
./install.sh           # also: stop | status | link, --no-browser, --env-only
                       # Windows: install.cmd (starts install.ps1, same steps)
# by hand instead: cp .env.example .env, set AGENT_SERVICE_TOKEN + BUZZOWL_SECRET_KEY, docker compose up -d

# server development
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-ci.txt
docker compose up -d db
python server.py

# tests (what CI runs; test_db.py and test_search_integration.py need a live Postgres)
python -m pytest -q -p no:cacheprovider --ignore=tests/test_search_integration.py --ignore=tests/test_db.py

# agent service
cd agent_service_ts && npm ci && npm run build   # npm run dev to watch
```

## Rules

- **Every query is scoped by `org_id`.** Isolation is by convention, not row-level security — a missing filter is a tenant leak.
- **New content types are new `type` values on `documents`**, with attributes in JSONB `metadata`. Do not add tables for content.
- **Schema changes are a new numbered file in `migrations/`**, idempotent and additive. Never edit `schema.sql` or an applied migration.
- **Agent-written documents need a `## Sources` section**; unsourced claims are marked `(unconfirmed)`.
- **Degrade gracefully**: LLM or index failure must not fail the primary operation.
- **Outreach is never sent without a human approving it.** Write tools are gated server-side, not by the prompt.
- **Markdown reaches the page only through `renderMarkdown()`** (`static/components/safe-markdown.js`). Agent-written content is untrusted; never assign `marked.parse()` output to `innerHTML`.
- **URLs from users or agents are fetched only through the SSRF guard**: `netguard.py` in Python, `agent_service_ts/src/urlguard.ts` in the agent service. Keep the two in step.
- **Service-token endpoints use `check_service_token()`** (`routers/auth.py`); a blank token means disabled, never open. Deployment-wide settings use `require_platform_admin()`.
- Config precedence: env vars > `config.local.yaml` > `config.yaml` (`context.py`). Exception: `hf_token` and `agent_service_token` take the YAML value when it is non-blank.
- Commit style: short imperative subject, often `Topic: detail` (see `git log --oneline`).
