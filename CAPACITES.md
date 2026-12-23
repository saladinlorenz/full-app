# CAPACITES.md — actual inventory of existing capabilities

> Established on 2026-11-22 by reading the actual code (not the docs) and by
> making real calls to the running services. Each "Proof" line is an observed
> output, not an assumption.
>
> Legend: **Reusable** = can be wired as-is; **Needs wrapping** = exists but
> requires an adapter (separate process, CLI, format); **Missing** = does not
> exist in the 4 apps.

## Current state as of 2026-11-27 (authoritative)

This section replaces the "missing / not exposed / dormant" verdicts of the
historical sections below.

- **158 capabilities** in `REGISTRY`: 78 HTTP, 78 tools, 2 connectors.
- **158 configured**, 0 unconfigured. The full registry is returned by
  `GET /capabilities`; `?query=` ranks, `?summary=1` counts.
- The planner recognizes **exact identifiers** and natural language. It never
  emits an identifier absent from the registry; 155/158 are routable by exact
  citation; the 2 connectors go through `connector_run` (action required) and
  `chef_run` is excluded (recursion).
- The **conductor** `gateway/agent/chef.py` runs persistent workflows
  (SQLite), with cancellation, resume, events and artifacts.
- The `deep_research`, `taskflow`, `code_agent` and `aider_edit` agents are
  wired in as subordinate capabilities, without modifying their apps.
- The previously dormant services have a real adapter: OpenWeatherMap,
  NewsAPI, Jina, LlamaParse, ElevenLabs, Moondream, Postiz. Google Maps falls
  back to **Nominatim + OSRM** when the Google APIs are not enabled; no data
  is simulated.
- The portal exposes Discussion / History / Capabilities / Integrations, in
  FR/EN/AR, with RTL, multiple upload, execution tracking and resume,
  downloads and masked key configuration.
- Security: local token required on non-GET methods (`403` without token),
  download paths confined to the workspace (`400` otherwise), social posting
  refused without `confirm=true`.

The following sections remain the dated inventory of the initial audit
(2026-11-22) and keep their traceability value; they must no longer be used as
implementation status.

## 0. Orchestrator prerequisites (verified)

| Prerequisite | State | File:line | Real proof |
|---|---|---|---|
| Server-side tool loop | OK | `gateway/server.py:772` (`chat_completions`), `gateway/agent/orchestrator.py:151` (`_run_task`) | `agent/start` run already validated: 5 iterations, `web_search` then `pdf_export` → `shared/pdf/aine-turk.pdf` |
| Real queue + detected slots | OK | `gateway/server.py:160` (`_dispatch_loop`), `:227` (`_detect_engine_slots`) | `GET /status` → `pending=0 active=0 slots=1` (the engine exposes 1 slot) |
| `/jobs` routes | OK | `gateway/server.py:1191` + `JOB_RUNNERS` `:1160` | `POST /jobs` 201, progress, `done`, cancellation; runner `http_probe` → 200 |
| Native Agent tab | OK | `portal/index.html:646` (`#agent-page`), `:1544` (`agEnter`) | SSE `/agent/events`, `/agent/state`, Pause/Stop wired (commits `6035b46`, `52e70ac`) |
| Adapters for the other agents | OK | `gateway/tools_agents.py` (taskflow, aider_edit, code_agent) | `code_agent` write_file → « Fichier écrit _adapt.txt » ; `run_cmd python --version` → `[exit 0] Python 3.12.10` ; `rm` refused by allowlist |
| Services online at the time of the inventory | OK | — | ports 8000/8080/8787/5100/3000/8900 → 200 (8787 and 5100 answer 404 on `/health`, which is normal: the app is alive) |

No prerequisite blocker: **step 0 requires no fix**.

## 1. Memory

| Location | What actually exists | Verdict |
|---|---|---|
| `coderr/local-dev-agent/agent/memory.py:204` (`ProjectMemory`) | 3 Markdown files (`PROJECT.md`, `DECISIONS.md`, `TASKS.md`); `load()` `:237`, `start_task()` `:333`, `record_step()` `:351`, `record_decision()` `:390`; **secret masking** (`redact`, `sk-…`, bearer, password rules) applied on every write/read | **Needs wrapping**: no dedicated HTTP API, coderr-only; the `redact` is reusable as a rule |
| `coderr/local-dev-agent/workspace/.agent/memory.md` | short runtime memory file | **Needs wrapping** |
| `pc_app/storage.py:83` (`init_db`) + `server.py:2365` (`/api/conversations`) | SQLite conversations (`pc_app/data/localchat.db`), CRUD + import | **Reusable** for reading history, but **not** a facts/lessons memory |
| Gateway `agent_events` (`gateway/server.py:90`, `:820`) | tool-call log (ts, app, tool, args, duration, status, result) | **Reusable** as an episodic memory base (already fed by the loop) |
| Working memory / exact resume | **Missing** | to add (SQLite + `shared/missions/<id>/JOURNAL/`) |
| Long-term memory with mandatory sources, deduplication, consolidation | **Missing** | to add |
| Procedural memory (replayable recipes) | **Missing** (coderr has git checkpoints, not recipes) | to add |

**Proof**: `cat coderr/.../workspace/.agent/memory.md` → empty memory (sections
only); `GET /api/conversations` → real « bonjour » conversation; `agent_events`
table fed by the loop (see `/agent/journal`).

## 2. Document search / RAG

| Location | What actually exists | Verdict |
|---|---|---|
| `coderr/local-dev-agent/agent/rag/indexer.py:29` (`index_docs`) | 800-character chunks, SQLite `workspace/.agent/rag.db`, extensions `.md .txt .py .json` | **Needs wrapping** (CLI `main.py index-docs`) |
| `coderr/local-dev-agent/agent/rag/search.py:29` (`search_docs`) | hybrid keyword + TF-IDF search, **no embeddings** | **Needs wrapping** (CLI `main.py search-docs`) |
| `youtube/youtube_clipper/knowledge/index.json` + `server-node/retrieval.ts:29/77` | JSON BM25 index, 108 documents/chunks, used by the studio agent | **Reusable** via HTTP |
| `youtube/.../knowledge/agent_index.sqlite3` | secondary SQLite index | **Needs wrapping** |
| llama-server embeddings | **Not available** | see §9 |

**Real proofs**:
- `python main.py index-docs` (with `DOCS_ROOT` fixed) → `11 chunks indexés depuis 4 fichier(s)` ;
  `python main.py search-docs "agent"` → extracts from `windows_shell_guide.md`, `adb_guide.md`, `project_brief.md`.
- ⚠️ **Real defect found**: `coderr/local-dev-agent/.env` contains obsolete
  paths (`E:\coderr\local-dev-agent\...`), so without corrective environment
  variables the command answers `dossier docs introuvable`. The app launched by
  `start_all.py` works, but this `.env` is a trap to document.
- `POST :3000/api/agent/search {"query":"hook","limit":3}` → `engine=bm25-json`,
  real hit `bible\04_RENDU_CLI_NODE_LAMBDA_PLAYER.md` (score 1).

## 3. Web search and deep research

| Location | What actually exists | Verdict |
|---|---|---|
| `pc_app/web_search.py:1881` (`search`), `:2039` (`public_payload`) | multi-engine without API key, RRF, BM25, extraction, anti-SSRF, anti prompt-injection | **Reusable** |
| `pc_app/server.py:1795` (`GET /api/web/search?q=`) | real HTTP route | **Reusable** |
| `pc_app/deep_research.py:1047` (`Investigation`), `:428` (`run`); `server.py:1813` | multi-action OSINT investigation with notes, entities, timeline, verdict | **Reusable** via `POST /api/research` + `/api/research/status` |
| Gateway `gateway/server.py:450` (`_tool_web_search`), `:467` (`_tool_deep_research`) | real adapters already wired | **Reusable** |

**Real proofs**:
- `GET :8080/api/web/search?q=test+python` → `provider=bing+wikipedia`,
  8 sources with URLs and extracts (Wikipedia, etc.).
- The orchestrator has already run `web_search` (8 sources) then `deep_research`
  (investigation `inv-…` tracked) — see commit `5526097`.

## 4. Planning

| Location | What actually exists | Verdict |
|---|---|---|
| `pc_app/taskflow.py:95` (`TaskFlow`), `:300` (`run`); `server.py:1894` (`POST /api/tasks`) | LLM breakdown into ≤ 6 subtasks, execution, report in `pc_app/workspace/taches/` | **Reusable as a tool** (already wired `taskflow`) |
| `coderr/.../agent/planner.py:1` | plan-then-execute Markdown (OBJECTIF/FICHIERS/MODIFICATIONS/COMMANDES/TESTS/RISQUES), human validation | **Needs wrapping** (CLI/HTTP `/api/plan/apply`) |
| `coderr/.../agent/checkpoint.py:1` | local git checkpoints, `/undo`, `/diff` | **Reusable** for backup before writing |
| Gateway `Orchestrator._plan()` (`orchestrator.py:303`) | short JSON plan (≤ 8 tasks) for a run | **Reusable** for a simple day plan |
| Durable multi-day plan, dependencies, success criterion | **Missing** | to add |

**Real proof**: `POST :8080/api/tasks {"task":"Calcule 2+2..."}` →
`status=running`, then `tasks:[{"title":"Calculer 2+2","status":"done","result":"2 + 2 = 4"}]`,
`done_count=1`, final synthesis in progress. No simulation.

## 5. Code execution, files, git, tests

| Location | What actually exists | Verdict |
|---|---|---|
| `coderr/.../agent/tools/__init__.py:10` (`TOOLS`) | 39 real tools: files (`write_file`, `str_replace`, `delete_file`…), shell (`run_cmd`, `run_powershell`), git (`git_status`, `git_commit`, `git_diff`…), Python/venv/pip, tests (`run_pytest`, `run_specific_test`…), ADB | **Needs wrapping** (already via `code_agent` + `/api/tool/run`) |
| `coderr/.../agent/executor.py:274` (`_process_actions`) | execution + confirmation of sensitive tools | **Reusable** |
| Gateway `code_list_files` / `code_read_file` / `code_write_file` (`server.py:635`) | access confined to `shared/` | **Reusable** |

**Real proofs**: `code_agent` → `write_file` « Fichier écrit _adapt.txt » ;
`run_cmd python --version` → `[exit 0] Python 3.12.10` ; `rm …` refused by
allowlist ; `read_file` → `ok adapt`.

## 6. Document reading / OCR

| Location | What actually exists | Verdict |
|---|---|---|
| `pc_app/pdf_extract.py:212` (`extract`) ; `server.py:2262` (`POST /api/pdf/extract`) and `:2290` (jobs) | text extraction + OCR (tesseract ar/fra), auto/text/ocr mode, pages, DPI, cancellable jobs | **Reusable** (body = raw PDF bytes, not a path) |
| `edit pdf/pdfsurgeon/app.py:405+` | PDFSurgeon: OCR, search, annotation, rotation, merge, optimization, sanitize, batch | **Reusable** via HTTP; `gateway/tools_pdf.py` adapter already written |
| Gateway `pdf_extract_text` / `pdf_export` (`server.py:635`) | pypdf/fitz extraction + reportlab generation | **Reusable** |

**Real proofs**:
- `POST :8080/api/pdf/extract?name=bench.pdf&mode=text&pages=1` with the file
  as body → `{"ok":true,"text":"Bench\ntest","chars":10,"pages_text":1,"ms":5048.8}`.
- The PDFSurgeon adapter has already produced: OCR confidence 93.4, replacement
  « Test »→« Essai », merge of 2 PDFs / 2 pages.

## 7. Video and knowledge bases

| Location | What actually exists | Verdict |
|---|---|---|
| `youtube/youtube_clipper/server.ts` | Remotion studio: projects, media, exports, editing, jobs, batch | **Reusable** via `gateway/video_studio.py` |
| `youtube/.../knowledge/*` + `/api/agent/search`, `/api/agent/index` (`server.ts:873`,`:908`) | BM25 knowledge base (108 docs) | **Reusable** via HTTP |
| `youtube/.../podcast_db/` | CSV catalog + outputs, routes `/api/podcast/stats` | **Needs wrapping** (little content: `catalog.csv` = 53 bytes) |
| Gateway `video_create_project` / `video_render` / `video_montage` | real Remotion render + ffprobe | **Reusable** |

**Real proofs**: render `quote_cinematic` 1080×1920, 150 frames, 5 s,
184 KB; edit of 2 clips 9.087 s with aac audio; knowledge search → 3 BM25
hits.

## 8. What is really missing for a long-running mission (summary)

| Block | Existing | Missing to build |
|---|---|---|
| Memory | `agent_events` log, pc_app conversations, coderr files | single facade, working/resume memory, sourced facts, consolidation, recipes, FTS |
| Durable planning | taskflow, coderr planner, `_plan()` | missions/plans/tasks/experiences/metrics tables, rolling N-day plan |
| Autonomous cycle | nothing persistent | SQLite scheduler, daily cycle, resume after interruption, ceilings, drift, watchdog |
| Connectors | `code_agent` (local whitelist), git checkpoints | SSH/HTTP allowlist framework, secrets out of logs, dry-run, audit, approvals, imported metrics |
| Rigor | `web_search`/`deep_research` | refusal of a fact/figure without a source, draft→validated→published pipeline |
| Models | `config.yaml:agent_llm` | planner/executor/summarizer roles, free_providers fallback |
| Interface | Agent tab | Missions tab |
| Tests | `tests/e2e.py`, `tests/tool_calling_bench.py` | `tests/agent_longrun.py` (3 accelerated days) |

## 9. llama-server embeddings — real test

```
POST http://127.0.0.1:8900/v1/embeddings {"input":"test","model":"local"}
→ HTTP 501
{"error":{"code":501,"message":"This server does not support embeddings.
 Start it with `--embeddings`","type":"not_supported_error"}}
```

**Conclusion**: embeddings are **not** available on the current engine.
Memory search will therefore use **SQLite FTS5** + the existing lexical RAG;
no embedding call will be coded "just in case".

## 9bis. Function calling / JSON / llama-server grammar — real test (2026-11-25)

Probe: `tests/engine_capabilities.py`, local engine `Qwen_Qwen3-0.6B-Q4_K_M.gguf`
(Q4_K_M, `n_ctx=16384`, 1 slot, `chat_format=peg-native`). The five requests
were sent to the real `POST /v1/chat/completions`; the raw answers are in
`tests/engine_capabilities_latest.json`.

| Capability | Real request | Observed result |
|---|---|---|
| Basic chat | `max_tokens=16` | HTTP 200; `usage.prompt_tokens=15`, `completion_tokens=16` |
| `tools` + `tool_choice="required"` | `echo` tool, 160 budget | HTTP 200; **1 tool_call**, `finish_reason="tool_calls"` |
| `response_format={"type":"json_object"}` | 160 budget | HTTP 200; content `{"ok": true}`, valid JSON |
| `response_format={"type":"json_schema",...}` | `ok:boolean` schema | HTTP 200; content `{"ok": true}`, valid JSON |
| `grammar` GBNF | `root ::= "OUI" \| "NON"` | HTTP 200; content `OUI` |

**Conclusion**: the engine actually accepts and enforces `tool_choice`,
`response_format` (object and schema) and GBNF grammar. The first attempt at
80 tokens returned empty content: this was not a capability refusal, but an
insufficient generation budget for this 0.6 B model. Any support measurement
must therefore leave at least ~160 tokens.

**Limitation**: `grammar` is a llama-server extension, not a standard OpenAI
field; the gateway does not yet pass it to clients. Grammars will be used later
to constrain JSON outputs, not to replace application validation.

## 10. Observed defects/limitations (honest)

1. `coderr/local-dev-agent/.env` points to `E:\coderr\...`: CLI RAG fails
   without an environment override. Not fixed here (outside step 0 scope, the
   app launched by `start_all.py` works); noted in PROGRESS.md.
2. `pc_app /api/pdf/extract` expects the PDF in the request body (bytes),
   not a path: the gateway adapter `pdf_extract_text` reads the file itself,
   which avoids the trap.
3. The engine exposes only **1 slot** (`/props total_slots=1`), even though
   `config.yaml` announces 4: any real parallelism is therefore limited to 1.
4. Local embeddings are absent from the current engine; external embeddings go
   through Jina (`JINA_API_KEY`). Without a key, the error is explicit and
   FTS5 lexical search remains available.
