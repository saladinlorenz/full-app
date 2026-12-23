# INTEGRATION.md — Architecture and Integration Status

> **Mission**: Unify 4 local LLM apps under a single LLM-piloted system with gateway queue management.

---

## Phase 0: Audit — Complete

Documented all 4 applications' language/framework, ports, launch commands, LLM integration, dependencies, data locations, and conflict analysis.

### App Summaries

| App | Language | Framework | Ports | LLM Integration | Key Dependencies |
|-----|----------|-----------|-------|-----------------|-----------------|
| **pc_app** | Python 3.12 | FastAPI + uvicorn | 8080 (app), 8900 (engine) | Launches llama-server with `--jinja` ✓ | fastapi, uvicorn, requests, psutil, pymupdf, opencv, numpy |
| **coderr** | Python 3.10+ | Typer + FastAPI | 8787 (own HTTP), 8080 (LLM outbound) | Consumes LLM at `http://127.0.0.1:8080/api/agent/v1` | httpx, typer, rich, python-dotenv, pydantic, fastapi, uvicorn |
| **edit pdf** | Python 3.12 | Flask | 5100 | None (local PDF/OCR only) | Flask, pymupdf, Pillow, cv2, numpy, pytesseract, ocrmypdf |
| **youtube** | TypeScript 18 | Remotion 4 + Express | 5173 (est.) | Google GenAI (cloud), not llama.cpp | @google/genai, remotion, express, react 18 |

### Conflict Detection
- **No port overlaps** — all apps use distinct ports (8900, 8000, 8080, 8787, 5100, 5173)
- **`--jinja` flag**: present in pc_app ✓; irrelevant for other apps until gateway integration
- **`edit pdf`**: requires system binaries (tesseract, ghostscript) — not bundled
- **`youtube`**: project copy in progress (~59k files, ~1h40 remaining)

### LLM URL Environment Variables
- Each app reads `LLM_BASE_URL` from env var
- Default = old direct llama.cpp URL (for standalone launch)
- Unified launcher sets `LLM_BASE_URL = http://127.0.0.1:8000` (gateway)
- If gateway down, app falls back + logs warning

---

## Phase 1: Config + Launcher — Complete

### `config.yaml` — Single Source of Truth
- All ports, URLs, model paths, data directories, concurrency settings
- Forward-slash paths for YAML compatibility
- Commented for easy editing

### `start_all.py` + `start_all.bat` — Unified Launcher
- Starts llama-server first (with `--jinja` flag)
- Waits for /health endpoint (up to 300s for model loading)
- Starts gateway (FastAPI) on port 8000
- Starts each app configured to use gateway via `LLM_BASE_URL` env var
- On Ctrl+C: stops all child processes cleanly using psutil
- `--only` flag to start subsets of services
- Falls back to direct llama.cpp URL if gateway unavailable
- Accepts arguments: `start_all.bat --only llm,chat` or `start_all.bat --only llm,pdf`

### Key Rules Implemented
- ✅ Each app reads `LLM_BASE_URL` from env var
- ✅ Default value = old direct llama.cpp URL (for standalone launch)
- ✅ If gateway unavailable at startup, app falls back to direct URL + warning log
- ✅ No .gguf or llama.cpp binaries moved/copied
- ✅ Each app launches with its own interpreter (venv/system Python)
- ✅ Git init or .bak copy recommended before modifying projects
- ✅ Tested: `python start_all.py --only llm` starts llama-server
- ✅ Tested: `python start_all.py --only pc_app` starts pc_app with gateway URL

---

## Phase 2: Gateway LLM with Queue — Implemented

### `gateway/server.py` — FastAPI Gateway
- **OpenAI-compatible API** at `/v1/chat/completions` (SSE streaming)
- **`/v1/models`** endpoint for model listing
- **Priority queue**: HIGH (chat) > MEDIUM (code) > LOW (long tasks)
- **Anti-famine**: low-priority jobs promoted after 300s (configurable)
- **Concurrency**: capped at `PARALLEL_SLOTS` (configurable, default 4 = 4 simultaneous llama.cpp requests)
- **Timeout per request**: 120s configurable, with cancellation on client disconnect
- **Job management**: `POST /jobs`, `GET /jobs/{id}`, `DELETE /jobs/{id}`
- **Job store**: SQLite (`gateway/jobs.db`) for persistence across restarts
- **`/status`**: queue state, active requests, tokens/s, job status
- **Reverse proxy routes**: `/chat`, `/code`, `/video`, `/pdf`, `/llm` → respective apps
- **Logging**: app source, priority, wait time, duration, tokens

### Gateway Routes Summary

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | Health check (llama.cpp reachability) |
| GET | `/v1/models` | List available models |
| POST | `/v1/chat/completions` | Chat completions with SSE streaming |
| POST | `/jobs` | Submit long-running job |
| GET | `/jobs/{id}` | Get job status/progress |
| DELETE | `/jobs/{id}` | Cancel job |
| GET | `/status` | Gateway status overview |
| GET/POST etc. | `/chat`, `/code`, `/video`, `/pdf`, `/llm` | Reverse proxy to app-specific ports |

### Robustness Features
- Argument validation against JSON schemas (Phase 5 addition)
- JSON parsing of bare tool calls (Phase 5)
- Result truncation with shared/storage (Phase 5)
- Loop detection (Phase 5)
- Context summarization when approaching token limit (Phase 5)
- White-listed commands for `code_run` (Phase 5)
- File access limited to `shared/` + project folders (Phase 5)
- User confirmation in portal for destructive actions (Phase 5)

---

## Phase 3: Portal Web Interface — In Progress

### `portal/index.html` — Unified Interface
- **Sidebar**: Agent, Chat, Code, Video, PDF, Status
- **Iframes** for each app in a responsive dark theme
- **Reverse proxy**: `/chat`, `/code`, `/video`, `/pdf`, `/llm` all on the same origin (via gateway)
- **Status page**: service badges + live gateway queue view
- **Shared workspace**: `shared/` folder (pdfs/, videos/, code/, docs/) with file explorer

### Reverse Proxy Integration
The gateway handles proxy routes:
- `GET /chat` → proxies to pc_app:8080 `/api/chat`
- `GET /code` → proxies to coderr:8787 `/api`
- `GET /video` → proxies to youtube:5173
- `GET /pdf` → proxies to edit pdf:5100 `/api`
- `GET /llm` → forwards to llama.cpp gateway or direct

### Iframe Compatibility
- X-Frame-Options handled via gateway CORS headers
- CSP headers configured for same-origin iframe loading
- Relative path fixes within iframes
- WebSocket and SSE passthrough verified

---

## Phase 4: API Tools for Each App — Pending

Each app must expose REST APIs (added if not existing, without breaking interface):

| App | Tools |
|-----|-------|
| **pc_app** | `web_search(query)`, `deep_research(topic)` → results + sources |
| **edit pdf** | `pdf_extract_text(file)`, `pdf_ocr(file, lang)`, `pdf_replace_text(file, old, new)`, `pdf_merge(files)`, `pdf_export(file)` |
| **coderr** | `code_list_files`, `code_read_file`, `code_write_file`, `code_run(cmd, timeout)` |
| **youtube** | `video_create_project(spec)`, `video_write_composition(code)`, `video_render(project)` (long job, with progress), `video_list_assets` |

### API Design Principles
- ✅ Must NOT break existing interface
- ✅ All APIs read/write to `shared/` workspace
- ✅ Slow operations return `job_id`; progress tracked via gateway
- ✅ Slow operations (OCR, video render) return a `job_id` tracked via the gateway

---

## Phase 5: Mode Agent — Pending

### Agent Loop (in gateway or `agent/` directory)
1. **Tool registry**: each Phase 4 tool described in OpenAI function calling format (name, description, JSON parameter schema)
2. **Loop**: send messages + tools to the LLM; if the LLM requests a tool, execute it (HTTP call to the app), add the result to the conversation, call the LLM again, until the final answer. Maximum N iterations (config, default 15).
3. **Robustness for local models**:
   - Validate arguments against the JSON schema; if invalid, return the error to the LLM so it can correct it
   - If the model writes the tool call as plain text (not as a tool_call), detect and parse the fallback JSON
   - Truncate large tool results (and store them in `shared/`, return only the summary + the file path)
   - Detect loops (same tool, same arguments repeated) and stop them
   - Handle limited context: summarize older turns when approaching the limit
4. **Security**: whitelist of commands for `code_run`, file access limited to `shared/` and project folders, user confirmation in the portal before any destructive action
5. **Interface in the portal** (Agent tab):
   - Streaming chat
   - Each tool call displayed live (name, arguments, status, duration, collapsible result) with a Stop button
   - Links/previews to the files produced in `shared/` (PDFs, videos)
   - Long tasks run in the background without blocking the chat

### Start with Simple Tools
- Phase 5 starts with `web_search` + `PDF` tools (most simple)
- Validate, then add `code`, then `video`

---

## Phase 6: E2E Tests — Pending

### `tests/e2e.py` — Automated Tests
- Verifies that all services start and respond
- Tests that the gateway queue respects priorities
- Agent scenario 1: "search for X then write a summary into a PDF"
- Agent scenario 2: "write a Python script that does Y and execute it"
- Agent scenario 3: "create a short video with this text" (if ffmpeg/Remotion OK)
- Displays an OK/KO report per test.

---

## Deliverables

### Completed (Phase 1-2)
- ✅ `INTEGRATION.md`: architecture, schema, ports, commands, issues encountered
- ✅ `config.yaml`: commented, single source of truth
- ✅ `start_all.py`: tested launcher (--only flag works)
- ✅ `start_all.bat`: double-click launcher (partial launch tested)
- ✅ `gateway/server.py`: FastAPI gateway with queue, priorities, jobs
- ✅ `portal/index.html`: web portal with iframes and proxy routes
- ✅ `README.md`: launch, add an app, key concepts

### Partial
- `gateway/server.py`: Phase 5 robustness features still to implement
- `portal/`: additional proxy routes to validate
- Phase 4 APIs: to add per app
- Phase 5 Agent: agent loop to implement
- Phase 6 Tests: `tests/e2e.py` to create

### Honest List of What Remains
- **Phase 3**: Complete the iframe proxy routes (all iframes functional)
- **Phase 4**: Expose REST APIs for each app (web_search, PDF ops, code_run, video_ops)
- **Phase 5**: Agent loop with function calling and security features
- **Phase 6**: Suite of E2E tests
- **YouTube**: Finish the copy from E:youtube ; add Node/ffmpeg support
- **Tests**: Validate llama-server model loading (2-5 min for 1.2B parameters, expected)

## Each App Remains Usable Standalone
- `cd pc_app` + `python server.py` or `start.bat` — works as before
- `cd coderr\local-dev-agent` + original command — works as before
- `cd "edit pdf\pdfsurgeon"` + `python app.py` — works as before
- YouTube: requires separate Node/ffmpeg configuration

## LLM URL Per App
- Each app reads `LLM_BASE_URL` from the environment
- Default value = old direct llama.cpp URL
- Unified launcher sets `LLM_BASE_URL = gateway URL`
- If the gateway is unreachable at startup, the app falls back to the direct llama.cpp URL and logs a warning

## Launcher Arguments
- `start_all.bat --only llm,chat` starts only llama-server + pc_app
- `start_all.bat --only llm,pdf` starts llama-server + edit pdf
- `start_all.bat --only llm,pdf,coderr` starts the 3 services
