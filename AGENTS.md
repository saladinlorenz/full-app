# AGENTS.md — A single main agent (the orchestrator)

> Established on 2026-11-22, after reading the actual code of each app.
> Architecture decision: **a single orchestrator in the gateway**; all other
> existing "agents" become **tools** of that orchestrator (nothing deleted,
> no app rewritten).

> **Status as of 2026-11-28**: the actual driver is `gateway/agent/chef.py` +
> `gateway/agent/planner.py` + `gateway/agent/workflow.py`. The 158 capabilities of
> the registry are exposed; `deep_research`, `taskflow`, `code_agent` and
> `aider_edit` are wired in as subordinate capabilities. See
> `ETAT_EXECUTION.md` for the current status and the evidence.

## 1. Actual inventory of the existing "agents"

| # | Agent | Location | What it ACTUALLY does | Actual interface |
|---|---|---|---|---|
| 1 | **aider** (pc_app) | `pc_app/server.py:1577` (`POST /api/agent`), binary `.aider-venv/Scripts/aider.exe` | Edits files in the pc_app workspace in "editor" mode (diff/apply). Takes a `prompt`, takes the global engine lock (`409` if busy), 900 s timeout, output read continuously into a log (500 lines). | `POST /api/agent {prompt}` + `GET /api/agent/status` + `POST /api/agent/stop` |
| 2 | **taskflow** (pc_app) | `pc_app/taskflow.py:95` (`class TaskFlow`) | Breaks a large task into subtasks (max 6, 420 s budget), executes each step via the LLM + web search, produces a report and writes it to `pc_app/workspace/taches/`. | `POST /api/tasks {task}` + `GET /api/tasks/status` + `POST /api/tasks/cancel` |
| 3 | **deep_research** (pc_app) | `pc_app/deep_research.py:1047` (`class Investigation`) | Model-driven OSINT investigation: loop of actions (web search, page reading, WHOIS, DNS, TLS, IP, archives) → notes, entities, timeline, contradictions, verdict, then a written dossier. Configurable missions. | `POST /api/research {query, mission}` + `GET /api/research/status` + `POST /api/research/cancel` |
| 4 | **code agent** (coderr) | `coderr/local-dev-agent/agent/core/session.py:151` (`CoreSession`) + `agent/roles/` (plan, build, general, router) | Router that picks a role (plan / build / general) according to the request, applies a **per-role tool whitelist**, edits files, runs commands/tests/git, with human validation for commands. | `POST /api/run {request}`, `POST /api/tool/run {tool,args}`, `POST /api/chat {message}`, `GET /api/status`, `POST /api/action/confirm` |
| 5 | **tool loop** (gateway) | `gateway/server.py` (`chat_completions`, `_execute_tool_func`, `_synthesize_tool_call`) | Server-side loop: the LLM requests a tool → the gateway executes it → returns the result to the LLM → until the final answer. Contains the safety net for small models (tool name written in plain text, repaired arguments JSON). | `POST /v1/chat/completions {messages, tools}` |

### Why they must no longer run concurrently

- 1, 2, 3 and 4 each take the **global engine lock** on the pc_app side: two of
  them running together block each other (`409`).
- 2 and 3 write their own reports into different folders, invisible to the
  other apps.
- 4 has its own tool vocabulary (`write_file`, `run_cmd`…) different from the
  gateway's (`code_write_file`, `pdf_export`…), so the LLM cannot chain
  naturally.

## 2. Decision: the orchestrator is unique and lives in the gateway

```
                        ┌───────────────────────────────┐
  Portal (tab           │  gateway :8000                │
  "Agent")  ───────▶    │  module  agent/               │
                        │   ├─ LLM loop (function      │
                        │   │   calling, iterations)   │
                        │   ├─ plan + tasks (SQLite)    │
                        │   ├─ pause / resume / stop    │
                        │   └─ SSE events               │
                        └───────────┬───────────────────┘
                                    │ real tools (HTTP)
        ┌───────────────┬───────────┼──────────────┬─────────────────┐
        ▼               ▼           ▼              ▼                 ▼
   pc_app :8080    pdfsurgeon   coderr :8787   studio :3000     shared/ (files)
   web_search      :5100        code agent     Remotion
   deep_research   (PDF)        (tool)         + editing
   taskflow
   pdf_extract
   (tools)
```

Agents 1–4 **remain untouched** and become **named tools** of the orchestrator,
exposed to the LLM in the same registry as `web_search`/`video_render`:

| Orchestrator tool | Delegates to | Actual route called |
|---|---|---|
| `deep_research` | agent 3 | `POST :8080/api/research` + polling `/api/research/status` |
| `taskflow` | agent 2 | `POST :8080/api/tasks` + polling `/api/tasks/status` |
| `code_agent` | agent 4 | `POST :8787/api/run` (or `/api/tool/run`) + polling `/api/status` |
| `aider_edit` | agent 1 | `POST :8080/api/agent` + polling `/api/agent/status` |

> Current status: all four are wired in. The orchestrator chief calls them like
> any other capability; it preserves their interfaces and their locks.
> `chef_run` can chain several capabilities into a single persistent workflow.

## 3. The portal

> The current portal (`portal/index.html`) exposes four unified views:
> **Discussion**, **History**, **Capabilities**, **Integrations**. The historical
> "Agent" page described below has been replaced by the Discussion view and the
> execution panel; the legacy routes `/v1/chat/completions`, `/tools`,
> `/status`, `/agent/journal` and `/jobs` remain available for compatibility.

- The old **Agent** page was native (`#agent-page`), with 3 columns
  (Plan / Conversation / Activity), status bars and Pause/Stop.
- It talks to the gateway orchestrator (`/v1/chat/completions`,
  `/tools`, `/status`, `/agent/journal`, `/shared`, `/jobs`).
- The **Code** tab remains coderr (`:8787`), unchanged; the coderr app remains
  usable on its own.

## 4. What changes / what does not change

**Changes**: a single server-side agent loop, a single tool registry, a single
log (`agent_events`), a single priority queue (`jobs` + engine queue).

**Does not change**: the code of the 4 apps, their interfaces, their routes,
their locks. No `.gguf`, no llama.cpp binary touched.

## 5. Orchestrator rules

1. Check that a model is loaded before starting (`GET :8080/api/status`);
   otherwise load the default model (`POST :8080/api/load`) or return
   "no model loaded".
2. An impossible task does not block the following ones (status `blocked` after
   3 failures).
3. Pause/Stop are cooperative: checked between two iterations and between two
   tasks.
4. Any long action becomes a **job** (`POST /jobs`) with real progress and
   real cancellation.
5. Never return a simulated value: an explicit error is always preferable to a
   false success.


## 6. Director agent (DirectorAgent) — historical

> The current entry point is `chef.py` (planning + persistent workflow).
> `DirectorAgent` remains an intent-analysis brick and its routes
> `/agent/intent` are still served; it is no longer the sole decision maker.

`gateway/agent/director.py` can, from a user message:

1. **Detect the intent** via `IntentAgent`: style (text, voice, video h/v, code,
   research, other), with at most one clarification question
2. **Decide the full workflow**: chained tools, parameters, output format
3. **List the required tools** according to the detected style, with typical
   parameters
4. **Propose video styles** from the catalog (horizontal 16:9, vertical 9:16,
   Full HD, 4K)
5. **Build a task** for `TaskFlow` or the orchestrator, with `titre`,
   `objectif`, `workflow_étapes`, `style_confidence`
6. **Return a complete action plan** usable immediately

**Associated endpoints** (all in the gateway `:8000`):

- `POST /agent/intent` — main entry: `{"message": "..."}` → returns style,
  title, objective, workflow_étapes, video catalog, taskflow_task
- `GET/POST /llm/switches` — local/cloud switches
- `GET /llm` — full configuration view
- `POST /llm/order` — swaps the trial order
- `POST /llm/routes` — routing table per action
- `GET/POST /services/...` — service control (start, stop, restart)

**Behavior examples**:

| User message | Detected style | Decided workflow |
|---|---|---|
| "Fais une vidéo sur l'IA" | `video_v` | Edit 9:16 video + export MP4 1080p |
| "Écrit une fonction Python" | `code` | Generate Python code + test it |
| "Recherche modèles LLM" | `recherche` | Web search + summarize |
| "Dis-moi une blague" | `texte` (after question) | "Voulais-tu une réponse texte, une vidéo, du code ou autre chose ?" |
| "Fais quelque chose" | `texte` (after question) | Same clarification question |

**Impact on the architecture** (AGENTS.md):

- The orchestrator chief (`chef.py`) is the **current entry point** for a
  request involving planning, output format or tool selection.
- `DirectorAgent` provides the intent analysis and the action plan; it is
  called by the legacy routes, without competing with the persistent workflow.
- All decision makers converge on `gateway/llm_hub.py` for switches and routing.
- The portal exposes **Discussion / History / Capabilities / Integrations**;
  LLM and service control remains accessible through the existing routes.

**Modified files** (non-exhaustive):

- `gateway/agent/director.py` — New (created as part of this enhancement)
- `gateway/agent/intent.py` — New (created as part of this enhancement)
- `gateway/llm_hub.py` — Modified (Phase A: single hub)
- `pc_app/taskflow.py` — Modified (enriched `_PLAN_PROMPT` prompt)
- `gateway/server.py` — Modified (new endpoints, hub facade)
- `portal/index.html` — Modified (Discussion / History / Capabilities /
  Integrations views, FR/EN/AR, multiple upload, execution tracking)

**No binary, no .gguf, no llama.cpp model is touched.** Only the decision logic
was centralized and moved into explicit Python files, with logging and explicit
errors everywhere.


## 7. Studio "theme → video" pipeline (Option A — MoneyPrinterTurbo logic)

> Established on 2026-11-27. Detailed documentation (steps, inputs, routes,
> examples): `youtube/youtube_clipper/ARCHITECTURE.md` § 12.

**Decision**: fold MoneyPrinterTurbo (https://github.com/harry0703/MoneyPrinterTurbo,
**MIT**) into the local video studio (`youtube/youtube_clipper`, port 3000)
**without installing it alongside**: the repo is cloned read-only into
`youtube/MoneyPrinterTurbo-ref/` (never executed, no pip dependency, no
Streamlit, no MPT file modified). Only the logic is reimplemented in the studio.

**What was added (Option A)**:

- `youtube/youtube_clipper/server-node/pipeline.ts` — new module:
  `planScript`/`buildPlan` (LLM script split into scenes + search keywords
  + publication metadata in JSON), `startPlan` (preview without rendering) and
  `startRun` (full run: script → voice → material → project → render → optional
  publication).
- `youtube/youtube_clipper/server.ts` — new registered routes:
  `POST /api/pipeline/plan`, `POST /api/pipeline/run`, `GET /api/pipeline/:jobId`,
  `POST /api/pipeline/:jobId/cancel`, `GET /api/pipeline/:jobId/file`,
  `GET /api/pipeline/:jobId/srt`.
- `youtube/youtube_clipper/ARCHITECTURE.md` — § 12 + routes line (§ 10) +
  `pipeline.ts` entry in the tree (§ 3).

**Strict reuse of the existing bricks** (no new engine):

| Step | Brick called |
|---|---|
| Script + metadata | `server-node/agent/llm.ts:chatCompletion` via `settings.llmConfig()` (local / Gemini / Groq) + `agent/proposals.ts:validateCopywriting` |
| Voice & subtitles | `tts.ts:synthesize` (Piper/Kokoro **local**) + `alignment.ts:alignScriptDetailed` (local whisper.cpp) + `captions.ts:wrapWords` |
| Material & music | `stock.ts:searchStock` + `importStockUrl` (Pexels/Pixabay/Unsplash/NASA/Archive/Freesound) |
| Editing | `library.ts:getProject` (templates `recit-cinematique` / `citation-horizontale`) + `validation.ts` + `agent/actions.ts:saveProjectFile` |
| Export & delivery | `render.ts:renderProjectToMp4` + `delivery.ts:srtFromProject` |
| Publication | `publish.ts:uploadVideo` (option `publish`, failure reported as `publish.ok:false`, never hidden) |
| Jobs & safeguards | `jobs.ts:createJob`, `budgets.ts` (`autopilot_runs`, `exports`, `llm_calls`, global stop), `logger.ts:logAgentEvent` |

**AGENTS.md rules respected**: TTS/STT 100% local (no Edge/Azure/ElevenLabs,
no automatic voice download); LLM local or cloud according to the studio
configuration, otherwise explicit `409`; long step = job with real progress and
real cancellation; no simulated value (a missing source becomes `skipped` with
the reason, not a fake success); no new dependency.

**Status verified on 2026-11-27**: the studio was restarted (`npm run dev`,
:3000) and serves the routes. `POST /api/pipeline/plan` produced a real plan
(job `e69fef8f5764`, 3 scenes, Gemini LLM). `npx tsc --noEmit -p
tsconfig.server.json` reports no error in `pipeline.ts` nor in the added routes
(remaining errors from `autopilot.ts`, `media-strategy.ts`, `tts.ts`,
`server.ts:719` = pre-existing).

**Gateway → studio bridge** (thin adapter; a targeted bug fix in `pipeline.ts`):

- Capability `video_pipeline` (158th in the registry): `action=plan` or
  `action=run`, subject/script, language, format, scenes, voice, stock, music,
  model; `publish` stays **false by default** and is only passed when explicitly
  `true`.
- Route `POST :8000/video/pipeline`: launches the studio job, waits for the
  end, verifies that the MP4 actually exists (`Path.is_file()`) before
  answering `ok:true`; otherwise returns the studio error as-is.
- Real bridge test: `POST /video/pipeline` with a provided script → `ok:true`,
  job `bf74668346b3`, 3 scenes, no publication.
- **Full render verified**: job `44b1386650cf`, MP4 H.264/AAC 1080x1920,
  8.7 s, 6 701 417 bytes, real audio track, 3/3 scenes illustrated, subtitles
  generated (6), publication `skipped`. ffprobe evidence. The planner now
  chooses `video_pipeline` for a video request (test `/chef/plan`), with
  `video_faceless` as fallback.
- **Bug fixed in the studio**: `startRun` passed the normalized input
  (`voiceId`) to `assertVoiceReady` which only read `voice_id`, hence a 409
  « fr_FR-gilles-low non installée » despite an explicit voice.
  `assertVoiceReady` now accepts both fields.

---

## 8. Integration of 7 complementary repositories (2026-11-27)

> Addition of 7 third-party apps into `E:\my full app\integrations\`, each
> connectable to the gateway (port 8000) via `LLM_BASE_URL` and usable as
> tools by the main agent.

**Decision**: integrate 7 repositories downloaded into `/app/a integrer`
without substantially modifying them; each app receives a mini server
(`server.py` or `server.js`) that exposes 4 standard API routes (`/status`,
`/jobs`, `/create`, `/health`) and reads `LLM_BASE_URL` from the environment.

| Repo | Type | Port | Exposed routes |
|---|---|---|---|
| `ai-employees-main` | Node.js (Claude Code kit) | 3003 | `/api/ai-employees/status`, `/jobs`, `/create`, `/health` |
| `artemis-job-agent-main` | Python FastAPI | 3004 | `/api/artemis-job-agent/status`, `/jobs`, `/create`, `/health` |
| `infinite-bookshelf-main` | Python (Streamlit) | 3005 | `/api/infinite-bookshelf/status`, `/jobs`, `/create`, `/health` |
| `Marketing-Agent-OS-main` | Python (multi-scripts) | 3006 | `/api/Marketing-Agent-OS/status`, `/jobs`, `/create`, `/health` |
| `OpenMAIC-main` | Node.js/TypeScript | 3007 | `/api/OpenMAIC/status`, `/jobs`, `/create`, `/health` |
| `OpenOutreach-main` | Python | 3008 | `/api/OpenOutreach/status`, `/jobs`, `/create`, `/health` |
| `superpowers-main` | Node.js | 3009 | `/api/superpowers/status`, `/jobs`, `/create`, `/health` |

**Configuration**:

- Each app reads `LLM_BASE_URL` (default `http://127.0.0.1:8000`)
- Ports 3003-3009 declared in `config.yaml` under `integration_apps:`
- The canonical launcher is `launcher.py` (there is no `start_all.py`
  nor `start_all.bot` in the repository)
- Any file produced goes into `shared/<app_name>` (system convention)

**Actual status verified on 2026-11-28 (correction after audit)**:

- 7 minimal wrappers do exist: `integrations/<name>/server.py` (6 apps) or
  `server.js` (superpowers). An eighth, `integrations/embeddings-main/server.py`,
  exists but is not declared in `config.yaml`.
- These wrappers are **demo skeletons**, not the real apps: `ai-employees /chat`
  returns `simulation:true`, `superpowers /execute` returns a fake execution
  string, and the `/health`, `/status`, `/jobs`, `/create` routes are incomplete
  depending on the repositories.
- The 7 `integration_apps` entries are therefore `enabled: false`. No port
  3003–3009 is served, none is exposed in `/services`, and none is callable by
  the agent.
- Enable them only after a real test of `/health`, `/status`, `/jobs` and
  `/create` without a `simulation:true` field, then explicit wiring into the
  capabilities registry.

**No binary, no .gguf, no llama.cpp model is touched.**


## 7. Studio "theme → video" pipeline (Option A — MoneyPrinterTurbo logic)

> Established on 2026-11-27. Detailed documentation (steps, inputs, routes,
> examples): `youtube/youtube_clipper/ARCHITECTURE.md` § 12.

**Decision**: fold MoneyPrinterTurbo (https://github.com/harry0703/MoneyPrinterTurbo,
**MIT**) into the local video studio (`youtube/youtube_clipper`, port 3000)
**without installing it alongside**: the repo is cloned read-only into
`youtube/MoneyPrinterTurbo-ref/` (never executed, no pip dependency, no
Streamlit, no MPT file modified). Only the logic is reimplemented in the studio.

**What was added (Option A)**:

- `youtube/youtube_clipper/server-node/pipeline.ts` — new module:
  `planScript`/`buildPlan` (LLM script split into scenes + search keywords
  + publication metadata in JSON), `startPlan` (preview without rendering) and
  `startRun` (full run: script → voice → material → project → render → optional
  publication).
- `youtube/youtube_clipper/server.ts` — new registered routes:
  `POST /api/pipeline/plan`, `POST /api/pipeline/run`, `GET /api/pipeline/:jobId`,
  `POST /api/pipeline/:jobId/cancel`, `GET /api/pipeline/:jobId/file`,
  `GET /api/pipeline/:jobId/srt`.
- `youtube/youtube_clipper/ARCHITECTURE.md` — § 12 + routes line (§ 10) +
  `pipeline.ts` entry in the tree (§ 3).

**Strict reuse of the existing bricks** (no new engine):

| Step | Brick called |
|---|---|
| Script + metadata | `server-node/agent/llm.ts:chatCompletion` via `settings.llmConfig()` (local / Gemini / Groq) + `agent/proposals.ts:validateCopywriting` |
| Voice & subtitles | `tts.ts:synthesize` (Piper/Kokoro **local**) + `alignment.ts:alignScriptDetailed` (local whisper.cpp) + `captions.ts:wrapWords` |
| Material & music | `stock.ts:searchStock` + `importStockUrl` (Pexels/Pixabay/Unsplash/NASA/Archive/Freesound) |
| Editing | `library.ts:getProject` (templates `recit-cinematique` / `citation-horizontale`) + `validation.ts` + `agent/actions.ts:saveProjectFile` |
| Export & delivery | `render.ts:renderProjectToMp4` + `delivery.ts:srtFromProject` |
| Publication | `publish.ts:uploadVideo` (option `publish`, failure reported as `publish.ok:false`, never hidden) |
| Jobs & safeguards | `jobs.ts:createJob`, `budgets.ts` (`autopilot_runs`, `exports`, `llm_calls`, global stop), `logger.ts:logAgentEvent` |

**AGENTS.md rules respected**: TTS/STT 100% local (no Edge/Azure/ElevenLabs,
no automatic voice download); LLM local or cloud according to the studio
configuration, otherwise explicit `409`; long step = job with real progress and
real cancellation; no simulated value (a missing source becomes `skipped` with
the reason, not a fake success); no new dependency.

**Status verified on 2026-11-27**: the studio was restarted (`npm run dev`,
:3000) and serves the routes. `POST /api/pipeline/plan` produced a real plan
(job `e69fef8f5764`, 3 scenes, Gemini LLM). `npx tsc --noEmit -p
tsconfig.server.json` reports no error in `pipeline.ts` nor in the added routes
(remaining errors from `autopilot.ts`, `media-strategy.ts`, `tts.ts`,
`server.ts:719` = pre-existing).

**Gateway → studio bridge** (thin adapter; a targeted bug fix in `pipeline.ts`):

- Capability `video_pipeline` (158th in the registry): `action=plan` or
  `action=run`, subject/script, language, format, scenes, voice, stock, music,
  model; `publish` stays **false by default** and is only passed when explicitly
  `true`.
- Route `POST :8000/video/pipeline`: launches the studio job, waits for the
  end, verifies that the MP4 actually exists (`Path.is_file()`) before
  answering `ok:true`; otherwise returns the studio error as-is.
- Real bridge test: `POST /video/pipeline` with a provided script → `ok:true`,
  job `bf74668346b3`, 3 scenes, no publication.
- **Full render verified**: job `44b1386650cf`, MP4 H.264/AAC 1080x1920,
  8.7 s, 6 701 417 bytes, real audio track, 3/3 scenes illustrated, subtitles
  generated (6), publication `skipped`. ffprobe evidence. The planner now
  chooses `video_pipeline` for a video request (test `/chef/plan`), with
  `video_faceless` as fallback.
- **Bug fixed in the studio**: `startRun` passed the normalized input
  (`voiceId`) to `assertVoiceReady` which only read `voice_id`, hence a 409
  « fr_FR-gilles-low non installée » despite an explicit voice.
  `assertVoiceReady` now accepts both fields.

---

## 9. HARNESS — computer-use engines (browser + Windows desktop)

> Established on 2026-12-01. Detail and evidence: `HARNESS_PHASE3_STATUS.md` and
> `HARNESS_PHASE4_STATUS.md`. Phase 4 transition: `HARNESS_PHASE4_TRANSITION.md`.

**Decision**: the "computer use" capabilities live in `gateway/harness/` and
are exposed to the single tool registry (no second agent, no second loop).
`_execute_tool_impl` routes to `harness_tools.execute(...)` via
`asyncio.to_thread`, with `mission_id = namespace` for isolation.

**Components**:

- `harness/runtime.py` — single execution gate, policy, routing, status.
- `harness/events.py` — SQLite log `runtime/harness.db` (events, approvals,
  artifacts with SHA-256).
- `harness/policies.py` — hard blocks (internal hosts, executable extensions,
  destructive commands) + single-use approval tokens bound to tool + mission +
  exact hash of the arguments.
- `harness/computer/browser/` — async Playwright on a dedicated loop: sessions
  isolated per mission (6 max), navigation, DOM observation, interaction,
  approved downloads, screenshots.
- `harness/computer/desktop/` — Windows UI Automation (`uiautomation`):
  windows, control tree, `ValuePattern` writes, structured clicks, Unicode
  keyboard, screenshots, dialog handling, sessions per mission.
- `harness/computer/system/` — **Phase 4**: workspace isolated per mission
  (`runtime/harness/workspaces/<mission_id>/`), confined write/read,
  `subprocess` execution with `shell=False` + explicit argv, whitelisted
  environment, hard timeout, process-tree kill, RAM/CPU/disk/output quotas,
  `runs.jsonl` history. 8 tools: `system_status`, `system_workspace`,
  `system_write_file`, `system_read_file`, `system_list_files`, `system_run`,
  `system_runs`, `system_kill`.

**Rules**:

1. Any state-modifying action (click, typing, closing, launching outside the
   whitelist, downloading, writing a system file, executing a command) requires
   human approval (`harness_approve` then `approval_token`), in addition to the
   existing ACOS gate.
2. `system_run` and `system_kill` additionally require an **already approved
   ACOS decision** (`acos_request_id`): `harness_approve` refuses to issue the
   token without it, and `/tools/run` requires the decision
   (`approval_request_id`) and the token together. No self-approval possible.
3. Every action returns a **post-action observation** and a `verified` field.
4. `desktop_close_session` only terminates PIDs launched by the mission;
   `system_kill` refuses any PID not owned by the mission.
5. Agent S is not the main engine: it would require a cloud VLM or a heavy
   local model, contrary to the constraints (MX130 2 GB, zero paid APIs).
6. The System Engine isolation is "directory + environment + quotas", **not**
   a kernel sandbox: the program keeps the Windows rights of the gateway
   account. Say so plainly in any response.
7. A long step (Phase 5+) does not start before the 8 Phase 4 acceptance
   criteria are re-measured (`HARNESS_PHASE4_STATUS.md` §3).

**Routes**: `/harness/status`, `/harness/tools`, `/harness/events`,
`/harness/sessions`, `/harness/verify`, `/harness/recover`, `/harness/approve`.

---

## 10. Revenue, blog and pro video loop (2026-12-02)

> Decision: the "make money" mandate is not a magic tool, it is a
> **measurable loop** wired into the single registry. No second agent, no paid
> service, no third-party account other than the user's own.

**Added modules**:

- `gateway/agent/revenue.py` — SQLite (`ventures`, `profile`, `opportunities`,
  `proposals`, `revenues`, `scans`), deterministic scoring, risk detection,
  proposal drafting from the verified profile, revenue report, weekly review
  with a stop rule, Playwright scan of public pages (with `storage_state` for
  an already logged-in account).
- `gateway/agent/revenue_tools.py` — 14 tools: `revenue_status`,
  `venture_create`, `profile_set`, `profile_get`, `opportunity_scan`,
  `opportunity_add`, `opportunity_list`, `opportunity_update`, `proposal_draft`,
  `proposal_list`, `proposal_mark_sent`, `revenue_record`, `revenue_report`,
  `venture_review`.
- `gateway/agent/blog.py` — real WordPress REST adapters (Application
  Password), Ghost Admin API (locally signed JWT HS256) and signed webhook;
  draft by default.
- `gateway/agent/blog_tools.py` — `blog_status`, `blog_post`, `blog_posts`;
  `status="publish"` requires an approved human decision for the tool and the
  exact arguments (900 s window).
- `gateway/agent/video_pro_tools.py` — `video_brief`, `video_produce`,
  `video_verify`, `video_frame`: LLM brief, full production by the connected
  studio (:3000), production folder (manifest, brief, SRT, SHA-256), ffprobe
  check, thumbnail extraction. Single retry on transient Chromium/Remotion
  failure, unique export name (the studio refuses to overwrite).
- Wiring: `TOOL_REGISTRY` (`revenue`, `blog`, `video_pro`),
  `_execute_tool_impl` dispatch, `CORE_TOOLS`, `_TASK_CORE`, `revenue` group of
  `tool_router.py`, `business` category and 17 `TOOL_META` entries.
- Planner: `business` category detected (missions, proposals, payments, blog)
  and wired to the real tools; a video requested "pro" goes to `video_produce`
  (fallback `video_pipeline`).

**Real evidence**:

- `runtime/proofs/revenue_proof.json` — 17/17: registry (17 tools), mandate,
  profile, opportunity scored 80.0, proposal (no invented experience), human
  send, payment of 200 EUR, report, review, draft received by a local blog,
  publication without decision refused (403 + request), approved decision,
  publication received, replay refused. The fake blog actually received both
  payloads (`draft` then `publish`).
- `runtime/proofs/video_pro_proof.json` — 10/10: LLM brief without render, MP4
  `preuve-video-pro-075025.mp4` H.264/AAC 1080x1920, 17.4 s, real audio,
  SHA-256 `6434e813…f6dcf` identical to the manifest, SRT + brief present,
  extracted PNG thumbnail.
- Folder: `shared/video/pro/20261202-075211-preuve-video-pro/` (manifest,
  brief, subtitles). The studio remains the only app that renders MP4s.

**Limits stated frankly**:

- `opportunity_scan` reads links and their visible context from a public page;
  it does not fill in offer details and bypasses no anti-bot.
- No automatic proposal sending: `proposal_mark_sent` records a human send. No
  payment/analytics connector for now: `revenue_record` records an observed
  payment.
- Article publication and video publication remain external acts subject to
  human decision; the draft, however, is free.
- The blog proof uses a local webhook receiver, not the user's real site:
  wiring `BLOG_PROVIDER`/`BLOG_*` to their WordPress or Ghost remains a
  configuration to do.
- The System Engine isolation remains "directory + environment + quotas", not
  a kernel sandbox (unchanged).
