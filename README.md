# Buzzowl

[![CI](https://img.shields.io/github/actions/workflow/status/Lomikukus/buzzowl/ci.yml?branch=main&label=CI)](https://github.com/Lomikukus/buzzowl/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/Lomikukus/buzzowl)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/Lomikukus/buzzowl)](https://github.com/Lomikukus/buzzowl/releases)
[![Stars](https://img.shields.io/github/stars/Lomikukus/buzzowl?style=social)](https://github.com/Lomikukus/buzzowl/stargazers)

[buzzowl.app](https://buzzowl.app) · self-hostable

An agentic research and knowledge platform for sales teams. Buzzowl turns
meetings into structured, searchable client knowledge, keeps that knowledge fresh
through autonomous research agents, and tells each rep who to contact next and why.

The core loop:

1. **Capture** — meeting audio becomes a diarized transcript and an AI summary;
   clients, contacts, and commitments are extracted into a knowledge base.
2. **Enrich** — autonomous agents research each client (web search, news and OSINT
   sources, company signals) and write source-linked findings back into the same store.
3. **Act** — the platform matches products to client pain points, ranks a
   next-best-action queue ("who to contact today and why"), and drafts outreach
   emails grounded in the stored knowledge.

Everything lives in PostgreSQL as documents with hybrid (vector + full-text) search
on top, is rendered by the web UI, and is exposed via MCP so external agents can
read and write the same knowledge base.

## Screenshots

![The daily queue: who to contact today, ranked, each entry with the reason and the research behind it](docs/images/today.png)

| | |
|---|---|
| ![A client profile with agent-written research, signals, and linked sources](docs/images/client-detail.png) | ![Hybrid search across meetings, research, clients, and contacts](docs/images/knowledge.png) |
| Client detail — research, signals, sources | Knowledge — hybrid search across everything |

## Contents

- [Features](#features)
- [Quickstart (Docker)](#quickstart-docker)
- [Bring your own LLM](#bring-your-own-llm)
- [Architecture overview](#architecture-overview)
- [Transcription](#transcription)
- [Configuration](#configuration)
- [Running it in practice](#running-it-in-practice)
- [Development](#development)
- [Roadmap](ROADMAP.md)
- [Community](#community)
- [Star History](#star-history)
- [License](#license)

## Features

- **Meeting capture** — live transcription plus a high-quality post-pass with
  speaker diarization; sessions become reviewable knowledge documents
- **Autonomous client research** — scheduled agent runs (heartbeats) per client;
  every agent-written document carries its sources
- **Signal monitoring** — news and press pages are watched for changes; relevant
  signals can escalate into deeper research automatically
- **Product–client matching** — two-stage research + reasoning that connects your
  product catalog to client pain points
- **Next-best-action queue** — a daily ranked list per rep, with deterministic
  scoring and LLM-written reasoning on top
- **Outreach drafts and rep digests** — email drafts and per-rep summaries for
  admin review (or automatic sending via SMTP)
- **Hybrid search** — pgvector + full-text search across sessions, clients,
  contacts, and research
- **MCP server** — the knowledge base is usable as a tool server by any
  MCP-compatible agent
- **Multi-tenant** — organizations, users, roles, and invite keys built in
- **CRM essentials** — deals with stage history, a per-client activity
  timeline, recurring reminders, a pipeline board, CSV import/export
- **Shared clients** — two reps (in one deployment or on separate installs)
  share a client and research it together; research, findings, signals and the
  profile sync, contacts/notes/mails/deals stay private. Across installs the
  sync runs end-to-end encrypted over Matrix — see `docs/federation.md`
- **Hosted plans** — light (bring your own LLM key, encrypted at rest) or
  premium (platform providers, metered against a monthly budget)

See [ROADMAP.md](ROADMAP.md) for what's next.

## Quickstart (Docker)

**You need:** Docker with Compose v2 (or Podman with compose) · ~8 GB RAM free (the default stack reserves
about 4 GB across six containers) · ~15 GB disk · an LLM credential (an
[OpenRouter](https://openrouter.ai) key is the shortest path, see
[Bring your own LLM](#bring-your-own-llm)). Runs on macOS and Linux, and on Windows through Docker Desktop; Apple Silicon / ARM and x86_64.

```bash
git clone https://github.com/Lomikukus/buzzowl.git
cd buzzowl
./install.sh
```

That is the whole install. `install.sh` generates the secrets the containers
share (you never open `.env`), builds and starts everything with Docker or
Podman, waits until the app answers, and prints a one-time link to create your
account. After that the app asks for your AI model key. Run it again any time to
start it (after a `git pull` it also rebuilds, which is how you update);
`./install.sh stop` stops it and keeps your data.

**Windows:** install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/)
and [Git](https://git-scm.com), clone the repository, and double-click
`install.cmd` (or run `powershell -ExecutionPolicy Bypass -File install.ps1`). It
does the same steps as `install.sh`; `install.cmd stop` stops it. The Windows
installer is new: it is tested with PowerShell on Linux, not yet on a Windows
machine — please open an issue if it trips.

On a Linux server you can skip the clone:

```bash
curl -fsSL https://raw.githubusercontent.com/Lomikukus/buzzowl/main/install.sh | bash
```

To serve a team over the internet, `./install.sh --domain buzzowl.example.com`
adds HTTPS with an automatic certificate. [docs/oracle-cloud.md](docs/oracle-cloud.md)
walks through a free Oracle Cloud server from creating it to the first login.

The first start also builds the hardened browser image the agents fetch pages
with, from its upstream MIT repo — that adds ~2.5 GB and a few minutes to the
first start only; every later start reuses the image. `./install.sh --no-browser`
skips it (agents then read pages over plain HTTP).

Prefer to do it by hand? `cp .env.example .env`, set `AGENT_SERVICE_TOKEN` and
`BUZZOWL_SECRET_KEY` (`openssl rand -hex 32` each; on x86_64 also
`CAMOFOX_ARCH=x86_64` and `CAMOFOX_BUILD_ARCH=x86_64`), then `docker compose up -d`.

Two optional shortcuts:

```bash
./scripts/build-browser.sh                        # build the browser image up front,
                                                  # so `up -d` starts immediately
docker compose up -d db searxng server agent-pi   # skip the browser entirely —
                                                  # agents fall back to plain HTTP fetching
```

An empty workspace is a poor first impression, so there is a demo dataset —
fictional companies with agent-written research, deals, tasks and an outreach
draft — to look around in before your first real research run finishes:

```bash
docker compose exec server python scripts/seed_demo.py     # log in as demo / demo-password
docker compose exec server python scripts/seed_demo.py --drop   # remove it again
```

A fresh install has no account. Creating the first one works one of two ways:

- **Setup link** (the default) — `./install.sh` prints a one-time link,
  `http://localhost:8000/login#setup=…`, that opens "create your account". If you
  started the containers yourself, the same link is in `docker compose logs server`,
  and `./install.sh link` prints it again.
- **Env-based admin** (for automation) — set `ADMIN_USERNAME` and `ADMIN_PASSWORD`
  in `.env` before the first start; the server creates that admin account on boot.

After logging in, invite further users from the Settings panel (admins can create
member/admin accounts and invite keys).

## Bring your own LLM

All chat/completion calls go through a single provider layer configured by the
`llm:` block in `config.yaml`. Two adapter kinds cover every provider:

- `openai-compat` — any OpenAI-compatible endpoint: OpenRouter, OpenAI, Ollama,
  LM Studio, vLLM, LiteLLM, ...
- `anthropic` — the Anthropic API

```yaml
llm:
  providers:
    openrouter:
      kind: openai-compat
      base_url: https://openrouter.ai/api/v1
      api_key_env: OPENROUTER_API_KEY
    anthropic:
      kind: anthropic
      api_key_env: ANTHROPIC_API_KEY
    ollama:
      kind: openai-compat
      base_url: http://localhost:11434/v1
      api_key: local          # local servers need a non-empty dummy key
  roles:
    default:  {provider: openrouter, model: <model-id>}
    chat:     {provider: openrouter, model: <model-id>}
    # research / pipeline / match / summary / triage ... — per-task routing
```

Options, in increasing order of setup effort:

- **OpenRouter (recommended default)** — one API key, any hosted model. There is a
  connect button in the web UI Settings that walks through linking an OpenRouter
  key; alternatively set the key in `.env`.
- **Anthropic / OpenAI API keys** — point a provider at `kind: anthropic` or an
  OpenAI-compatible `base_url` and supply the key via env.
- **Fully local** — run Ollama or LM Studio on the host and point `base_url` at it.
  No data leaves your machine, at the cost of model quality/speed.
- **Subscription logins (on by default — read the warning)** — you can drive
  Buzzowl from a ChatGPT or GitHub Copilot *subscription* instead of an API key:
  Settings → LLM Providers → Subscription logins.

  > ⚠ **Neither OpenAI nor GitHub permits this for third-party apps without a
  > whitelist.** It works today, but you are using your personal subscription
  > outside its intended client, and the realistic worst case is that *your*
  > account is rate-limited, suspended or terminated. Fine for trying Buzzowl on
  > your own machine — for anything you rely on, and for any install other people
  > use, connect an API key and set `llm_oauth_gray_flows: false` in `config.yaml`.

  Anthropic blocks Claude subscription use by third-party apps, so a Claude
  subscription login is never offered at any setting — use an Anthropic API key
  (or reach Claude models through OpenRouter).

Embeddings are configured separately (`embed_backend` / `embed_url` /
`embed_model`) and also accept any OpenAI-compatible endpoint or local Ollama.
Changing the embedding model changes the vector space — re-embed with
`python scripts/backfill_embeddings.py --all` afterwards.

## Architecture overview

Docker Compose runs the platform as a set of services:

| Service | Role |
|---|---|
| `server` | FastAPI app — web UI, knowledge API, pipeline, scheduler, MCP server |
| `db` | PostgreSQL 16 + pgvector — the single store (documents, clients, contacts, runs) |
| `searxng` | Self-hosted metasearch — primary web search for agents |
| `agent-pi` | TypeScript agent runtime — executes research/OSINT/match/chat agent tasks |
| `camofox` + `browser-service` | Hardened Firefox + Playwright service — browser-based fetching for agents |
| `pgweb` | DB browser UI for local debugging (host port 5433, `--profile debug`) |
| `cloudflared` | Tunnel for exposing an instance publicly (`--profile tunnel`) |
| `synapse` | Matrix homeserver for cross-install sharing (`--profile federation`, see [docs/federation.md](docs/federation.md)) |

All of them come up with `docker compose up -d`. `camofox` is the only one built
from a third-party source (the MIT-licensed
[jo-inc/camofox-browser](https://github.com/jo-inc/camofox-browser), pinned to a
tag in `docker-compose.yml`), which is why the first start takes a few minutes;
`./scripts/build-browser.sh` does that build separately if you would rather not
wait during `up`.

Design in one paragraph: the schema is document-oriented — meetings, research,
notes, and signals are all rows in a universal `documents` table with a `type`
field and JSONB metadata; every table carries an `org_id` for tenant isolation;
every agent-written document records its agent run and a `## Sources` section.
Agents follow an observe → plan → act → reflect → write loop and run on heartbeat
schedules with change-detection so quiet clients cost nothing.

Full system design, schema DDL, and agent patterns: see
[ARCHITECTURE.md](ARCHITECTURE.md).

## Transcription

The Docker deployment does **not** transcribe audio by default — it ingests text:

- **App mode (default, `transcription_mode: app`)** — a native macOS companion app
  records and transcribes locally on Apple Silicon, then posts finished transcripts
  to `POST /api/transcript/ingest` (authenticated with a per-user token from
  Settings). The server does no Whisper inference.
- **In-Docker live transcription (optional)** — set `INSTALL_TRANSCRIBE=1` and
  `TRANSCRIPTION_MODE=local` in `.env`, then `docker compose up -d --build server`:
  the browser microphone streams to faster-whisper inside the container (CPU only,
  no WhisperX post-pass). It is a build argument, not a Compose profile.
- **Local mode (`transcription_mode: local`)** — run `python server.py` directly on
  a Mac: browser mic → faster-whisper live transcription, then a WhisperX post-pass
  with speaker diarization (requires a HuggingFace token for the pyannote models,
  set as `hf_token` or the `HFTOKEN` env var).

There is also a CLI for batch work:

```bash
python transcribe.py path/to/audio.mp4 --language en
# flags: --model large-v2, --no-diarize, --no-summary
```

## Configuration

Two places:

- **`config.yaml`** — models and providers (`llm:` block, embeddings), agent
  scheduling and throttling, next-best-action weights, SMTP for digests,
  `public_url` for outbound links. Every key is commented in the file itself.
- **`config.local.yaml`** (optional, gitignored) — an overlay merged on top of
  `config.yaml`. Put machine-specific choices there (a different model per role,
  a local Ollama) and leave the tracked file alone. Nested keys merge, so
  overriding one role does not repeat the block.
- **`.env`** (from `.env.example`) — secrets and per-deployment values:
  `AGENT_SERVICE_TOKEN` (required, shared secret between server and agent
  service), LLM/API keys, optional `ADMIN_USERNAME`/`ADMIN_PASSWORD` bootstrap,
  optional `HFTOKEN`, SMTP and Telegram credentials.

Precedence: environment variables override `config.yaml` where both exist.

## Running it in practice

| | |
|---|---|
| [docs/troubleshooting.md](docs/troubleshooting.md) | it will not start, or an agent does nothing |
| [docs/agents.md](docs/agents.md) | what the agents do, autonomy levels, watching runs |
| [docs/backup-restore.md](docs/backup-restore.md) | backing up and restoring the database |
| [docs/upgrading.md](docs/upgrading.md) | pulling a new version, migrations |
| [docs/outreach.md](docs/outreach.md) | supervised outreach: SMTP, approval, replies |
| [docs/federation.md](docs/federation.md) | sharing clients with another install |
| [docs/privacy.md](docs/privacy.md) | what data goes where, GDPR for operators |
| [docs/adding-an-org.md](docs/adding-an-org.md) | more users, invite keys |

## Development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-ci.txt   # everything except the heavy WhisperX stack

# run the server against a local Docker Postgres
docker compose up -d db
python server.py

# the suite CI runs on every push (two files need a live test database and are
# excluded here — see CONTRIBUTING.md)
pytest -q --ignore=tests/test_search_integration.py --ignore=tests/test_db.py
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full setup and
[SECURITY.md](SECURITY.md) to report a vulnerability.

Conventions:

- Work on a branch, open a pull request against `main`, keep CI green.
- The schema is document-oriented: new content types are new `type` values on the
  `documents` table, never new tables. Attributes go into JSONB `metadata`.
- Graceful degradation everywhere: LLM offline → skip summary; DB index fails →
  promotion still succeeds; agent fails → log and continue.

## Community

If Buzzowl is useful to you, a ⭐ helps other people find it.

- [Discussions](https://github.com/Lomikukus/buzzowl/discussions) — questions, ideas, and what you built with it
- [Issues](https://github.com/Lomikukus/buzzowl/issues) — bugs and install problems
- [SECURITY.md](SECURITY.md) — report a vulnerability privately
- hello@buzzowl.app — anything else

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=Lomikukus/buzzowl&type=Date)](https://star-history.com/#Lomikukus/buzzowl&Date)

## License

Buzzowl is licensed under the **GNU Affero General Public License v3.0** (AGPL-3.0) — see [LICENSE](LICENSE).

In short: you may use, modify, and self-host Buzzowl freely. If you modify it and offer it to others over a network (e.g. as a hosted service), you must make your modified source available under the same license. Commercial licensing for closed hosted offerings is available on request.
