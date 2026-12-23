# Full-App — Local Unified LLM-Driven System

> **One agent, one loop, one gateway.** A local portal that drives real
> applications (chat, code, PDF, video, research, social media) through a single
> orchestrator with **158 capabilities**, cancellable jobs, and **no mandatory
> paid API**: models run locally (llama.cpp), the cloud is an optional fallback.

- 🧠 **Single orchestrator**: `gateway/agent/chef.py` plans and runs persistent workflows
- 🔌 **158 capabilities** exposed to the agent (78 HTTP, 78 Python tools, 2 connectors)
- 🖥️ **Computer-use**: browser (Playwright) + Windows desktop (UI Automation) under human approval
- 💰 **Revenue loop**: opportunities, proposals, payments, blog and "pro" video — no automatic sending
- 🎬 **Video studio**: theme → script → voice → edit → MP4, fully local (local TTS/STT)
- 🔒 **No secrets in the repo**: keys live in `.env` / the local vault, never in git

**Canonical startup**: `start.bat` → `status.bat` → `stop.bat`.

---

## Table of contents

1. [Architecture](#architecture)
2. [Integrated applications](#integrated-applications)
3. [Requirements](#requirements)
4. [Quick start](#quick-start)
5. [Configuration and secrets](#configuration-and-secrets)
6. [The portal](#the-portal)
7. [The agent orchestrator](#the-agent-orchestrator)
8. [Main API](#main-api)
9. [Advanced systems](#advanced-systems)
10. [Third-party integrations](#third-party-integrations)
11. [Tests](#tests)
12. [Project structure](#project-structure)
13. [What is never in this repository](#what-is-never-in-this-repository)
14. [Documentation](#documentation)
15. [Known limitations](#known-limitations)

---

## Architecture

```
                        ┌─────────────────────────────────────┐
   Portal (:8000) ────▶ │  gateway (FastAPI, port 8000)       │
   Discussion /         │   ├─ agent/chef.py  (orchestrator)  │
   History /            │   ├─ agent/planner.py (steps)       │
   Capabilities /       │   ├─ agent/workflow.py (SQLite)     │
   Integrations         │   ├─ registry: 158 capabilities     │
                        │   └─ priority queue + jobs          │
                        └──────────────┬──────────────────────┘
                                       │ real HTTP calls
      ┌───────────────┬────────────────┼───────────────┬─────────────────┐
      ▼               ▼                ▼               ▼                 ▼
 pc_app :8080    coderr :8787     studio :3000    pdfsurgeon :5100   shared/
 chat + search    code agent       Remotion video  PDF edit/OCR      files
 deep_research    (plan/build/     TTS Piper/      pdf_extract       (PDF, video,
 taskflow         general roles)   Kokoro local                     docs, code)
 aider_edit
      │
      ▼
 llama-server :8900 (local engine, --jinja)  ←  FreeLLMAPI :3001  ←  RAG (embeddings)
```

**Golden rule**: the 4 existing apps stay intact and independent; they become
*named tools* of the orchestrator (`deep_research`, `taskflow`, `code_agent`,
`aider_edit`) without losing their interfaces or their locks.

## Integrated applications

| App | Port | Role | Interface |
|---|---|---|---|
| **gateway** | 8000 | Orchestrator, priority queue, portal, OpenAI-compatible API | `POST /v1/chat/completions`, `/chef/run`, `/capabilities` |
| **llama-server** | 8900 | Local LLM engine (`.gguf` files, never versioned) | `--jinja` for function calling |
| **FreeLLMAPI** | 3001 | Provider router: local + cloud, encrypted keys | OpenAI-compatible |
| **pc_app** | 8080 | Chat, web search, PDF, OSINT, taskflow, deep research | `POST /api/agent`, `/api/tasks`, `/api/research` |
| **coderr** | 8787 | Code agent (plan / build / general roles, human validation) | `POST /api/run`, `/api/chat` |
| **video studio** | 3000 | Theme → video pipeline (Remotion + Whisper.cpp + local TTS) | `POST /api/pipeline/run` |
| **pdfsurgeon** | 5100 | PDF editing, Arabic OCR, merge, annotation | `POST /api/...` |
| **Chat2API** | 8082 | Electron gateway to chat interfaces | `GET /health` |
| **Postiz** | 8002 | Social media post scheduling | `POST /api/...` |
| **Miniverse** | 4321 | Visualization | `GET /` |
| **RAG** | auto | SQLite semantic index (FTS5 + embeddings) | internal to the gateway |
| **Integrations** | 3003–3009 | 7 third-party apps (disabled by default, see below) | `/api/<name>/status` |

## Requirements

- **Windows** (desktop/UIA engines and the launcher are Windows)
- **Python 3.11+** with: `pip install pyyaml requests psutil fastapi uvicorn httpx`
- **Node.js** for the video studio (already bundled in `youtube/_tools/node/`)
- **A `.gguf` model**: no model is included in this repository (rule: never
  move `.gguf` files or llama.cpp). Place them as described in `config.yaml`
  and `pc_app/config.json`.

## Quick start

```bat
:: 1. Python dependencies
pip install pyyaml requests psutil fastapi uvicorn httpx

:: 2. start everything (llm → embeddings → freellm → gateway → apps → rag)
start.bat

:: 3. check status
status.bat

:: 4. open the portal
start http://127.0.0.1:8000

:: 5. clean shutdown
stop.bat
```

Individual services:

```bat
python launcher.py start --only gateway,pc_app
python launcher.py status
python launcher.py restart --only gateway
python launcher.py install-boot        :: start with Windows (optional)
```

External supervisor (restarts the gateway if it crashes):

```bat
python supervisor.py --only gateway     :: default: gateway + studio
python supervisor.py --once --dry-run   :: diagnostics, no action
```

## Configuration and secrets

- **`config.yaml`** — single source of truth: ports, models, LLM routing,
  timeouts, budgets. Secrets are referenced by **environment variable name**
  (`api_key_env: "FREELLM_API_KEY"`), never by value.
- **`.env`** — actual keys (Google Maps, cloud providers…). **Ignored by git.**
- **Local vault** — encrypted provider keys in `freellmapi/data/` and the
  gateway vault (`gateway/agent/vault.py`). Never versioned.
- **Repository policy** (see `.gitignore`): `.env`, `*.gguf`, `*.db` databases,
  `runtime/`, `shared/` (except `shared/ui/`), logs, venvs, workspaces.

To add a key without revealing it: portal → **Integrations** tab, grouped
fields, masked values, rotation supported.

## The portal

`http://127.0.0.1:8000` — four views:

- **Discussion** — talk to the agent, live execution tracking (steps, events,
  cancel/resume, downloadable artifacts)
- **History** — past runs, persistent workflows, backups
- **Capabilities** — the 158 capabilities, search, configured/missing stats
- **Integrations** — service keys, HTTP/SSH connectors with `dry-run` test

FR / EN / AR interface (with Arabic RTL), responsive down to mobile, multiple
uploads, reverse proxy `/chat`, `/code`, `/video`, `/pdf`, `/llm`.

## The agent orchestrator

Entry point is `POST /chef/run`:

1. **`Planner.compose()`** turns the request into real steps (never invents a
   tool outside the registry; if information is missing, it asks a question
   instead of guessing).
2. **`Workflow`** persists plan, statuses, events and artifacts in SQLite
   (`gateway/agent.db`) — crash recovery, restored paused.
3. Each step calls a **capability** from the registry: local HTTP, Python tool,
   connector, or the `chef_run` macro-tool (chaining).
4. Errors trigger the planned fallback; **no success is ever faked** — a
   missing source yields `skipped` or `blocked` with the reason.

**Guardrails**: JSON-schema validation before any side effect, centralized
timeouts, idempotency (no double effects), tool-loop detection, iteration
ceiling → honest `blocked` status, memory queried before every task (injected
as *data*, never as instructions).

Settings: `config.yaml` → `gateway.tool_timeout_seconds`,
`agent_llm.max_iterations_per_task`, `max_task_seconds`, `temperature`, etc.

## Main API

```bash
# Health (gateway + engine)
curl http://127.0.0.1:8000/health

# Real model list (explicit 503 if the engine is absent)
curl http://127.0.0.1:8000/v1/models

# OpenAI-compatible chat (SSE streaming)
curl -N -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-App-Name: pc_app" \
  -d '{"model":"local","messages":[{"role":"user","content":"Hello"}],"stream":true}'

# Launch a workflow
curl -X POST http://127.0.0.1:8000/chef/run \
  -H "Content-Type: application/json" \
  -d '{"message":"Summarize this PDF and export it"}'

# Track, cancel, resume
curl http://127.0.0.1:8000/chef/jobs
curl -X POST http://127.0.0.1:8000/chef/jobs/<id>/cancel

# Capability registry
curl "http://127.0.0.1:8000/capabilities?query=video"
```

Local security: CORS restricted to `127.0.0.1:8000`; optional token
`GATEWAY_LOCAL_TOKEN` (`X-Gateway-Token` header on every non-GET request).

## Advanced systems

### Computer-use (harness)

`gateway/harness/` — "computer" capabilities exposed to the same registry:

- **Browser** (async Playwright): per-mission isolated sessions, navigation,
  DOM observation, approved downloads, screenshots.
- **Windows desktop** (UI Automation): windows, control tree, input, clicks,
  Unicode keyboard, screenshots.
- **System**: per-mission isolated workspace, `subprocess` execution without a
  shell, whitelisted environment, RAM/CPU/disk quotas.

**Every state-modifying action requires human approval**
(`harness_approve` → single-use token) on top of the ACOS policy. Every action
returns a post-action observation and a `verified` field. Details:
`HARNESS_PHASE3_STATUS.md`, `HARNESS_PHASE4_STATUS.md`.

### Revenue, blog and pro-video loop

`gateway/agent/revenue.py` + `blog.py` + `video_pro_tools.py` — a
**measurable loop**, not a magic tool:

- **14 revenue tools**: mandate, verified profile, opportunity scanning
  (public pages only, no anti-bot bypass), deterministic scoring, proposals
  written from the profile, payments, report, weekly review.
- **Blog**: WordPress REST / Ghost Admin / signed webhook — **draft by
  default**; `status="publish"` requires an approved human decision.
- **Pro video**: LLM brief → studio production → proof dossier (manifest,
  SHA-256, ffprobe) → thumbnail. Single retry on transient Chromium/Remotion
  failure.

No automatic sending of proposals, publications or payments.

### Theme → video pipeline

`youtube/youtube_clipper` (studio, port 3000) — MoneyPrinterTurbo logic
**re-implemented** (MIT, reference repo kept read-only, never executed):

LLM script → local TTS voice (Piper/Kokoro) → subtitles (local whisper.cpp) →
stock footage (Pexels/Pixabay/NASA/…) → editing (Remotion) → MP4 → optional
publishing (`publish: false` by default, failures reported, never hidden).
Gateway bridge: `POST :8000/video/pipeline`.

## Third-party integrations

Seven apps in `integrations/` (each mini-server exposes `/status`, `/jobs`,
`/create`, `/health` and reads `LLM_BASE_URL`):

`ai-employees` (:3003) · `artemis-job-agent` (:3004) · `infinite-bookshelf`
(:3005) · `Marketing-Agent-OS` (:3006) · `OpenMAIC` (:3007) · `OpenOutreach`
(:3008) · `superpowers` (:3009)

> ⚠️ **All are `enabled: false`** in `config.yaml`: the current wrappers are
> demonstration skeletons (some routes return `simulation: true`). Only enable
> them after a real test of their 4 routes, then an explicit hookup in the
> capability registry.

## Tests

```bat
python -m pytest smoke -q           :: fast suite (~15 s)
python tests/tool_guard_check.py    :: 38 tool guardrail checks
python tests/agent_durable_check.py :: 14 durable-run checks
python tests/scheduler_check.py     :: 34 scheduler checks
python tests/memory_check.py        :: 25 memory checks
python tests/benchmark_50.py        :: 50-task benchmark (JSON report)
```

No simulated success: every scenario verifies the real artifact or the final
answer. Archived legacy tests (tag `archive-tests`) are not rerun.

## Project structure

```
full-app/
├── launcher.py / start.bat / stop.bat / status.bat   # canonical startup
├── supervisor.py                                     # external watchdog
├── config.yaml                                       # single source of truth
├── gateway/                                          # :8000 — the core
│   ├── server.py            # FastAPI, portal, OpenAI API, jobs
│   ├── agent/               # chef, planner, workflow, 158 capabilities
│   │   ├── revenue.py / blog.py / video_pro_tools.py # money loop
│   │   └── vault.py / permissions.py / acos.py       # security
│   └── harness/             # computer-use: browser / desktop / system
├── pc_app/                   # :8080 — chat, search, PDF, OSINT, taskflow
├── coderr/local-dev-agent/   # :8787 — code agent (roles)
├── edit pdf/pdfsurgeon/      # :5100 — PDF edit/OCR (fonts included)
├── freellmapi/               # :3001 — provider router, encrypted vault
├── youtube/                  # video studio :3000 + bundled node tools
├── postiz/                   # :8002 — social media
├── integrations/             # 7 third-party apps (disabled)
├── manifests/                # service descriptions (ports, health)
├── portal/                   # portal index.html
├── shared/                   # agent workspace (not versioned except
│                             #  shared/ui/: themes)
├── smoke/ + tests/           # tests and benchmarks
└── docs/ + *.md              # documentation (see section below)
```

## What is never in this repository

| Excluded | Reason |
|---|---|
| `.env`, keys, vaults | secrets |
| `*.gguf`, `llama_bin/` | large models and binaries (project rule) |
| `*.db`, `runtime/`, logs | generated state and proofs |
| `shared/` (except `shared/ui/`) | app outputs: videos, PDFs, documents, benchmarks |
| `pc_app/.aider-venv/`, `.venv`, `node_modules/` | virtual environments |
| `pc_app/workspace/`, coderr workspaces | agent working files |
| `youtube/youtube_clipper/` | separate git repository (own history) |
| `app a integrer/` | read-only reference clones |
| git author history | pushed with a `noreply` identity (see local branch `backup-historique-2026-12-23`) |

## Documentation

| File | Content |
|---|---|
| `AGENTS.md` | **Architecture charter**: decisions, agent inventory, rules |
| `ETAT_EXECUTION.md` | Current measured state (capabilities, proofs, real numbers) |
| `INVENTAIRE.md` / `CAPACITES.md` | App and capability inventory |
| `HARNESS_PHASE*_STATUS.md` | Computer-use: phases, acceptance criteria, proofs |
| `youtube/youtube_clipper/ARCHITECTURE.md` | Video studio (§12: theme → video pipeline) |
| `CONNEXIONS.md` / `INTEGRATION.md` | App and integration hookup |
| `KEYS_TODO.md` | Keys still to obtain (human actions only) |

## Known limitations

- **Windows only** for desktop (UI Automation) and the launcher.
- System Engine isolation is "directory + environment + quotas", **not** a
  kernel sandbox: programs keep the account's Windows rights.
- Third-party integrations are disabled skeletons (see above).
- `youtube/_tools/node/node.exe` (83 MB) exceeds GitHub's recommended file
  size (< 50 MB); acceptable, but a candidate for Git LFS.
- No license is attached to this repository yet: add one before any third-party
  use.

---

*Local autonomous agent — transparency first: an absence is reported as
"unknown" or "failure", never papered over. See `IDENTITY.md`.*
