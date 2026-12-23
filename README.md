# LLM Pilot — Unified Local LLM System

A portal where the LLM pilots all your local apps: chat, code, PDF editing, video creation, and more — all through a single gateway with queued request processing.

> **Démarrage canonique (2026-11-28)** : `start.bat` → `stop.bat` → `status.bat`.
> Ordre : llama-server → embeddings → FreeLLMAPI → Chat2API → gateway → apps → RAG.
> Tests courants : `python -m pytest smoke -q` (8 tests, ~15 s).
> Les anciens tests de `tests/` (68 fichiers) sont archivés dans le tag git `archive-tests`
> et dans `_corbeille/TESTS_ARCHIVE_2026-11-28/` ; ne pas les relancer (certains modifient
> l'identité réelle).

## Quick Start

### 1. Install dependencies
```bash
cd E:\my full app
pip install pyyaml requests psutil fastapi uvicorn httpx
```

### 2. Start the system
```bat
start.bat
```

Pour un service précis : `python launcher.py start --only gateway,chat2api,rag`.
`start_all.bat` reste un lanceur historique, conservé le temps de la validation.

This will start:
- **llama-server** (port 8900) — the LLM engine with `--jinja` flag for function calling
- **Gateway** (FastAPI, port 8000) — mediates all app-LLM communication with priority queue
- **pc_app** (chat + web search, port 8080) — the main chat interface
- **edit pdf** (PDF editor, port 5100) — edit and OCR PDFs

Access the portal at `http://127.0.0.1:8000`

### 3. Start all services (incl. coderr & youtube - when ready)
```bash
python start_all.py    # or start_all.bat
```

`start_all.py` lance aussi **`supervise.py`**, un superviseur *externe* :
si la gateway meurt (crash, kill), il la relance seul en quelques secondes.
Le watchdog interne de la gateway ne peut pas le faire, puisqu'il meurt avec elle.

```bash
python supervise.py --only gateway        # gateway seule (défaut : gateway + studio)
python supervise.py --all                 # + pc_app, coderr, PDF, Postiz, FreeLLMAPI
python supervise.py --once --dry-run      # diagnostic, aucune action
```

Il journalise dans `shared/_supervisor.log` (10 relances/heure/service maximum).

### 4. Access the portal
Open `http://127.0.0.1:8000` (ou `/portal`) dans le navigateur.

### Chef d'orchestre unifié

Le portail ne se limite plus à des iframes : il parle au chef d'orchestre
`gateway/agent/chef.py`, qui planifie puis exécute des étapes réelles.

- `POST /chef/run` lance un workflow persistant (`wait=false` pour un job) ;
- `GET /chef/jobs`, `GET /chef/jobs/{id}`, `/events` suivent le run ;
- `POST /chef/jobs/{id}/cancel` et `/resume` annulent ou reprennent ;
- `GET /capabilities` expose les **158** capacités ; `?query=` les classe ;
- `GET /integrations` et `POST /integrations` configurent les clés sans les
  réafficher ; `POST /uploads` accepte plusieurs fichiers.

Le planificateur reconnaît les identifiants exacts de capacités et les demandes
en langage naturel. Il ne peut pas inventer un outil absent du registre ; si une
information manque, il pose une question au lieu de deviner.

### Santé et sécurité locale

- `GET /health` → `{"status":"ready"}` si la gateway **et** le moteur répondent,
  `{"status":"degraded"}` si le moteur est absent (HTTP 200 dans les deux cas).
- `GET /v1/models` → liste réelle du moteur, ou **503** explicite s'il est
  injoignable (plus de faux modèles).
- CORS limité à `http://127.0.0.1:8000` et `http://localhost:8000`.
- Jeton local optionnel : définir `GATEWAY_LOCAL_TOKEN=...` avant de lancer la
  gateway. Toute requête non-GET doit alors envoyer `X-Gateway-Token` (le portail
  servi par la gateway l'injecte automatiquement). Sans cette variable, rien ne
  change.

### Agent durable : reprise, garde-fous, mémoire

- **Runs durables** : chaque run est écrit dans `agent_runs` (SQLite
  `gateway/agent.db`) au démarrage, à chaque tâche et à chaque transition.
  Après un crash/redémarrage, le dernier run interrompu est restauré **en pause**
  (aucune exécution surprise) ; `POST /agent/resume` relance réellement la boucle.
  `GET /agent/runs` liste l’historique. Une tâche `doing` est remise en `todo` ;
  l’idempotence (`gateway/idem.py`) empêche de rejouer un effet déjà réussi.
- **Garde-fous d’outils** : validation JSON-schema (requis, types, enums) *avant*
  tout effet de bord ; timeout central par outil (600 s par défaut, 900–1800 s
  pour OCR/rendu/recherche) ; résultat vide = erreur explicite ; arguments JSON
  cassés réparés par `_repair_tool_args` au lieu de perdre l’appel. Le filet
  petits modèles accepte aussi `{"name":...,"arguments":{...}}` et, quand un
  seul outil est exposé, un JSON d’arguments explicite sans nom d’outil — sans
  jamais inventer une valeur requise.
- **Boucle saine** : mêmes outil+arguments 3 fois → `ÉCHEC: boucle d’outils` sans
  rejouer le 3e appel ; plafond d’itérations et délai de tâche (3600 s) → statut
  `blocked` honnête, jamais un faux `done` ; 3 tentatives sur erreur moteur
  réseau/5xx ; contexte tronqué pour garder la tâche visible au petit modèle.
- **Outils par tâche** : `tools_for_task()` classifie la demande (vidéo, document,
  social, recherche, code, rigueur, mémoire, missions, système, fichiers) et
  n’expose que le groupe utile + les outils transverses ; tâche générale = les
  22 outils « agent ». `GET /tools?task=...` expose ce routage réel (utilisé
  par le benchmark et l’UI), sans charger les 158 capacités (156 schémas d’outils
  + 2 connecteurs) à chaque appel.
- **Mémoire automatique** : `memory_search` est interrogée avant chaque tâche et
  avant la planification, puis injectée comme *données* (jamais comme instructions).
- **Intégrité** : `PRAGMA quick_check` au démarrage ; sauvegardes
  quotidiennes `backups/agent-*.db` (rotation 7), **vérifiées** (quick_check +
  tables clés) avant conservation ; une copie invalide est supprimée, jamais
  proposée comme restauration. `GET /agent/backups` liste et vérifie,
  `GET /agent/backups/verify` rouvre une **copie** de la dernière sauvegarde
  (preuve de restauration, sans toucher la base live), `POST /agent/backup` en
  crée une à la demande.
- **Missions durables** : un cycle `running` interrompu est repris
  automatiquement au démarrage (même sans attendre son créneau) ; un cycle d’un
  jour passé, d’une mission inactive ou en double est clos `interrupted` /
  `superseded`, jamais faussement `done`. Le watchdog et l’audit des clés
  tournent dans une boucle **indépendante** : un cycle de plusieurs heures ne
  bloque plus la surveillance des services.

Réglages dans `config.yaml` : `gateway.tool_timeout_seconds`,
`agent_llm.max_iterations_per_task`, `max_task_attempts`, `tool_loop_limit`,
`max_task_seconds`, `temperature`, `max_tokens`.

Tests dédiés : `python tests/tool_guard_check.py` (38 contrôles),
`python tests/agent_durable_check.py` (14 contrôles),
`python tests/scheduler_check.py` (34 contrôles),
`python tests/memory_check.py` (25 contrôles),
`python tests/status_check.py` (14 contrôles).
- **Benchmark 50 tâches** : `python tests/benchmark_50.py`. 35 scénarios LLM
  réels (fichiers, PDF, mémoire, missions, recherche, système, multi-étapes,
  sécurité) + 15 contrats déterministes (écriture/lecture, traversée de chemin,
  validation avant effet de bord, redaction de secret, sauvegarde/restauration).
  Chaque scénario LLM vérifie l’artefact ou la réponse finale ; aucun succès
  simulé. Rapport JSON : `tests/bench50_results_<run>.json`.

The portal features:
- **Unified views**: Discussion, Historique, Capacités, Intégrations
- **FR / EN / AR** with RTL Arabic and persisted language choice
- **Multiple uploads** in one request, removable before sending
- **Live workflow tracking**: steps, events, cancel, resume, artifacts and downloads
- **Capability registry**: all 158 capabilities, search, configured/missing stats
- **Integration keys**: grouped fields, masked values, clear/rotate support
- **Connectors**: each declared HTTP/SSH connector is listed with its allowlist and a guarded dry-run test
- **Responsive layout** down to mobile, with the composer always reachable
- **Reverse proxy**: `/chat`, `/code`, `/video`, `/pdf`, `/llm` on the same origin
- **Shared workspace**: `shared/` folder for PDFs, videos, code, docs

## Architecture Phases

| Phase | Status | Description |
|-------|--------|-------------|
| 0: Audit | ✅ Complete | Documented all 4 apps: languages, ports, LLM integration, dependencies, conflicts |
| 1: Config + Launcher | ✅ Complete | `config.yaml`, `start_all.py`, `start_all.bat` — single source of truth, unified launcher |
| 2: Gateway | ✅ Implemented | FastAPI gateway with priority queue, anti-famine promotion, job management, reverse proxy routes |
| 3: Portal | ✅ Implemented | Unified portal: chat, history, capability registry, integrations/connectors, workflow tracking, FR/EN/AR, mobile |
| 4: API Tools | ✅ Implemented | 78 HTTP capabilities + 76 tool schemas routed through one registry |
| 5: Agent Mode | ✅ Implemented | `chef.py` + planner + persistent workflow, function calling and safety checks |
| 6: E2E Tests | ⚪ Not run in this mission | Existing suites remain; no new test campaign or benchmark was launched |

## Core Concepts

### Priority Queue
- **HIGH** (0): chat interactive (pc_app user) — never waits
- **MEDIUM** (1): code assistant (coderr) — normal priority
- **LOW** (2): long tasks (pdf, video, research) — may be promoted via anti-famine

Anti-famine: low-priority jobs waiting >300s get promoted to MEDIUM.

### Gateway (`LLM_BASE_URL = http://127.0.0.1:8000`)
All apps read `LLM_BASE_URL` from environment. The unified launcher sets this to the gateway URL. If the gateway is down, apps fall back to direct llama.cpp URL with a warning log.

### Each App's Independence
- `cd pc_app` + `python server.py` or `start.bat` — works as before
- `cd coderr\local-dev-agent` + original launch — works as before  
- `cd "edit pdf\pdfsurgeon"` + `python app.py` — works as before
- YouTube: needs separate Node.js/ffmpeg setup

### Ports
| Service | Port |
|---------|------|
| llama-engine (llama-server) | 8900 |
| Gateway (FastAPI) | 8000 |
| pc_app (chat) | 8080 |
| coderr (code) | 8787 |
| edit pdf | 5100 |
| youtube (Vite) | 5173 |

## Usage

### Starting specific services
```bash
python start_all.py --only llm           # llama-server only
python start_all.py --only pc_app        # llama-server + pc_app
python start_all.py --only llm,pdf       # llama-server + edit pdf
python start_all.py --only llm,coderr    # llama-server + coderr
python start_all.py --only all            # everything
```

### Using the portal
1. Open `http://127.0.0.1:8000`
2. Click sidebar tabs to switch between apps
3. Each app runs in an iframe, themed dark, responsive
4. The Agent tab lets the LLM call tools (search, PDF, code, video)
5. Status page shows service health + gateway queue

### API — OpenAI-compatible (via gateway)
```bash
# List models
curl http://127.0.0.1:8000/v1/models

# Chat completion (SSE streaming)
curl -N -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-App-Name: pc_app" \
  -d '{"model":"local","messages":[{"role":"user","content":"Hello"}],"stream":true}'

# Submit a long job
curl -X POST http://127.0.0.1:8000/jobs \
  -F "app_name=pc_app" -F "priority=high" -F "task_type=deep_research" -F "spec={}"

# Check job status
curl http://127.0.0.1:8000/jobs/job_123456789

# Gateway status
curl http://127.0.0.1:8000/status
```

## What Works Today
- ✅ Llama-server starts with `--jinja` flag
- ✅ Gateway mediates LLM requests with priority queuing
- ✅ Portal UI with iframes and reverse proxy routes
- ✅ Each app starts independently with its own interpreter
- ✅ Fallback to direct llama.cpp if gateway unavailable
- ✅ Config.yaml as single source of truth

## Roadmap (Remaining)
- **Phase 3**: Complete portal reverse proxy (all iframes working)
- **Phase 4**: Expose REST APIs for each app (web_search, PDF ops, code_run, video_ops)
- **Phase 5**: Agent loop with function calling and safety
- **Phase 6**: E2E test suite
- **YouTube**: Complete copy from E:youtube; add Node/ffmpeg support
- **Documentation**: Full README + INTEGRATION.md

## Notes
- Model loading takes 2-5 minutes for 1.2B+ parameter models — this is expected
- No .gguf files or llama.cpp binaries are moved or copied
- Each app uses its own Python venv or system interpreter
- If gateway is unreachable at startup, apps fall back to direct llama.cpp URL
- Ctrl+C in the launcher window stops all processes cleanly