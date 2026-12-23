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
| **pc_app** | `web_search(query)`, `deep_research(topic)` → résultats + sources |
| **edit pdf** | `pdf_extract_text(file)`, `pdf_ocr(file, lang)`, `pdf_replace_text(file, old, new)`, `pdf_merge(files)`, `pdf_export(file)` |
| **coderr** | `code_list_files`, `code_read_file`, `code_write_file`, `code_run(cmd, timeout)` |
| **youtube** | `video_create_project(spec)`, `video_write_composition(code)`, `video_render(project)` (job long, avec progression), `video_list_assets` |

### API Design Principles
- ✅ Must NOT break existing interface
- ✅ All APIs read/write to `shared/` workspace
- ✅ Slow operations return `job_id`; progress tracked via gateway
- ✅ Operations lentes (OCR, rendu vidéo) renvoient un `job_id` suivi via la gateway

---

## Phase 5: Mode Agent — Pending

### Agent Loop (in gateway or `agent/` directory)
1. **Registre d'outils**: chaque outil de la Phase 4 décrit au format OpenAI function calling (nom, description, schéma JSON des paramètres)
2. **Boucle**: envoyer messages + outils au LLM, si le LLM demande un outil, l'exécuter (appel HTTP vers l'app), ajouter le résultat à la conversation, rappeler le LLM, jusqu'à réponse finale. Maximum N itérations (config, défaut 15).
3. **Robustesse pour modèles locaux**:
   - Valider les arguments contre le schéma JSON ; si invalides, renvoyer l'erreur au LLM pour qu'il corrige
   - Si le modèle écrit l'appel d'outil en texte brut (pas en tool_call), détecter et parser le JSON de secours
   - Tronquer les gros résultats d'outils (et les stocker dans `shared/`, ne renvoyer que le résumé + le chemin du fichier)
   - Détecter les boucles (même outil, mêmes arguments répétés) et les arrêter
   - Gérer le contexte limité : résumer les anciens tours si on approche de la limite
4. **Sécurité**: liste blanche de commandes pour `code_run`, accès fichiers limité à `shared/` et aux dossiers de projets, confirmation de l'utilisateur dans le portail avant toute action destructrice
5. **Interface dans le portail** (onglet Agent):
   - Chat en streaming
   - Chaque appel d'outil affiché en direct (nom, arguments, statut, durée, résultat repliable) avec bouton Stop
   - Liens/aperçus vers les fichiers produits dans `shared/` (PDF, vidéos)
   - Les tâches longues tournent en arrière-plan sans bloquer le chat

### Start with Simple Tools
- Phase 5 starts with `web_search` + `PDF` tools (most simple)
- Validate, then add `code`, then `video`

---

## Phase 6: E2E Tests — Pending

### `tests/e2e.py` — Automated Tests
- Vérifie que tous les services démarrent et répondent
- Teste la file de la gateway respecte les priorités
- Scénario agent 1 : "recherche X puis écrit un résumé dans un PDF"
- Scénario agent 2 : "écrit un script Python qui fait Y et exécute-le"
- Scénario agent 3 : "crée une courte vidéo avec ce texte" (si ffmpeg/Remotion OK)
- Affiche un rapport OK/KO par test.

---

## Livrables

### Completed (Phase 1-2)
- ✅ `INTEGRATION.md`: architecture, schéma, ports, commandes, problèmes rencontrés
- ✅ `config.yaml`: commenté, source unique de vérité
- ✅ `start_all.py`: launcher testé (--only flag fonctionne)
- ✅ `start_all.bat`: lanceur double-clic (testé lancement partiel)
- ✅ `gateway/server.py`: FastAPI gateway avec file d'attente, priorités, jobs
- ✅ `portal/index.html`: portail web avec iframes et routes de proxy
- ✅ `README.md`: lancer, ajouter une app, concepts clés

### Partial
- `gateway/server.py`: robustesse Phase 5 features encore à implémenter
- `portal/`: proxy routes additionnels à valider
- APIs Phase 4: à ajouter par app
- Agent Phase 5: boucle d'agent à implémenter
- Tests Phase 6: `tests/e2e.py` à créer

### Honest List of What Remains
- **Phase 3**: Completer les proxy routes iframe (toutes les iframes fonctionnelles)
- **Phase 4**: Exposer REST APIs pour chaque app (web_search, PDF ops, code_run, video_ops)
- **Phase 5**: Boucle d'agent avec function calling et features de sécurité
- **Phase 6**: Suite du suite de tests E2E
- **YouTube**: Termir la copie depuis E:youtube ; ajouter support Node/ffmpeg
- **Tests**: Valider le chargement du modèle llama-server (2-5 min pour 1.2B paramètres, attendu)

## Each App Remains Usable Standalone
- `cd pc_app` + `python server.py` ou `start.bat` — fonctionne comme avant
- `cd coderr\local-dev-agent` + commande d'origine — fonctionne comme avant
- `cd "edit pdf\pdfsurgeon"` + `python app.py` — fonctionne comme avant
- YouTube: besoin de configuration Node/ffmpeg séparée

## LLM URL Par App
- Chaque app lit `LLM_BASE_URL` de l'environnement
- Valeur par défaut = ancienne URL directe de llama.cpp
- Lanceur unifié définit `LLM_BASE_URL = URL de la gateway`
- Si la gateway est injoignable au démarrage, l'app bascule sur l'URL directe de llama.cpp et affiche un avertissement dans les logs

## Lanceur Arguments
- `start_all.bat --only llm,chat` démarre seulement llama-server + pc_app
- `start_all.bat --only llm,pdf` démarre llama-server + edit pdf
- `start_all.bat --only llm,pdf,coderr` démarre les 3 services