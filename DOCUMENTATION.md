# DOCUMENTATION.md — Fonctionnement détaillé du projet « LLM Pilot »

> Ce document décrit **exclusivement** ce qui existe dans le code du dépôt `E:\my full app`
> au moment de sa rédaction. Aucune fonctionnalité n'est inventée ; les points d'attention
> signalés sont des observations directes du code source.

---

## 1. Vue d'ensemble

**LLM Pilot** est un système local qui unifie plusieurs applications desktop autour d'un
seul moteur LLM local (llama.cpp / `llama-server`). L'objectif est que le chat LLM
« pilote » les applications : chat, assistant de code, éditeur PDF, studio vidéo —
toutes accessibles via un portail web unique et une passerelle (gateway) FastAPI.

Le projet est organisé en **phases** (0 à 6), documentées dans `README.md`,
`INTEGRATION.md` et `SUMMARY.md` :

| Phase | Contenu | État d'après SUMMARY.md |
|-------|---------|------------------------|
| 0 — Audit | Inventaire des 4 apps (langages, ports, LLM, dépendances) | ✅ Complet |
| 1 — Config + Launcher | `config.yaml`, `start_all.py`, `start_all.bat` | ✅ Complet |
| 2 — Gateway avec file d'attente | `gateway/server.py` | ✅ Implémenté |
| 3 — Portail web | `portal/index.html` | ✅ Complet (à valider) |
| 4 — API outils par app | REST APIs (`web_search`, PDF, code, vidéo) | 📋 En attente |
| 5 — Mode agent | Boucle function calling complète | 📋 En attente |
| 6 — Tests E2E | `tests/e2e.py` | 📋 Squelette existant |

---

## 2. Arborescence du dépôt

```
E:\my full app\
├── config.yaml              ← Source unique de vérité (ports, URLs, chemins, concurrence)
├── start_all.py             ← Lanceur unifié (Python)
├── start_all.bat            ← Lanceur double-clic (Windows, enveloppe de start_all.py)
├── INTEGRATION.md           ← Architecture + statut d'intégration
├── README.md                ← Démarrage rapide + roadmap
├── SUMMARY.md               ← Résumé d'implémentation des phases
├── DOCUMENTATION.md         ← (ce fichier)
├── gateway\
│   ├── server.py            ← Gateway FastAPI (527 lignes)
│   ├── jobs.db              ← Base SQLite (jobs + logs de requêtes)
│   └── __init__.py, _init__.py
├── portal\
│   └── index.html           ← Portail web (sidebar + iframes)
├── pc_app\                  ← « Local Chat » (FastAPI, port 8080)
│   ├── server.py            ← Serveur principal (2508 lignes)
│   ├── config.json          ← Configuration runtime de pc_app
│   ├── web_search.py        ← Recherche web sans clé API
│   ├── deep_research.py     ← Recherche approfondie itérative
│   ├── taskflow.py          ← Orchestrateur de tâches
│   ├── pdf_extract.py       ← Extraction texte PDF (+ OCR arabe RapidOCR)
│   ├── osint_tools.py       ← Outils OSINT réseau (WHOIS, DNS, CT, archives)
│   ├── storage.py           ← Persistance SQLite autonome
│   ├── system_info.py       ← Infos matériel (psutil)
│   ├── static\              ← Frontend (index.html, app.js, ui.js, sw.js… PWA)
│   ├── models\              ← Modèles .gguf
│   ├── workspace\           ← Espace de travail de l'agent
│   └── data\                ← localchat.db
├── coderr\
│   └── local-dev-agent\     ← Agent de développement local (Typer CLI + web, port 8787)
├── edit pdf\
│   └── pdfsurgeon\          ← Éditeur PDF local (Flask, port 5100)
├── youtube\
│   └── youtube_clipper\     ← « shorts-studio » (Node/Remotion/Express, port 5173)
├── tests\
│   └── e2e.py               ← Squelette de tests bout-en-bout
├── test_gateway_import.py, test_gateway_proxy.py
├── test_launcher.py, test_llama.bat, test_llama_start.py
└── fy                       ← Rapport final de statut d'implémentation (texte)
```

---

## 3. Architecture générale

### 3.1 Composants et ports

| Composant | Port | Rôle |
|-----------|------|------|
| `llama-server` (moteur llama.cpp) | 8900 | Inférence LLM locale, lancé avec `--jinja` (function calling) |
| **Gateway** (FastAPI) | 8000 | File d'attente prioritaire, proxy inverse, API OpenAI-compatible, portail |
| **pc_app** (« Local Chat », FastAPI) | 8080 | Chat web, recherche web, deep research, agent (aider), PWA |
| **coderr** (Typer/FastAPI) | 8787 | Agent de développement local |
| **edit pdf** (PDFSurgeon, Flask) | 5100 | Éditeur/OCR de PDF 100 % local |
| **youtube** (shorts-studio) | 5173 | Studio vidéo Remotion/Express |

Aucun conflit de ports : tous les services utilisent des ports distincts (audit Phase 0).

### 3.2 Flux des requêtes

```
Navigateur
   │
   ▼
Portail (http://127.0.0.1:8000  →  gateway/server.py sert portal/index.html)
   │  iframes vers /agent /chat /code /video /pdf
   ▼
Gateway (port 8000)
   ├── /chat/*  ──proxy──▶ pc_app (8080)
   ├── /code/* et /agent/* ──proxy──▶ coderr (8787)
   ├── /video/* ──proxy──▶ youtube_clipper (5173)
   ├── /pdf/*   ──proxy──▶ pdfsurgeon (5100)
   ├── /llm     ──proxy──▶ moteur LLM (LLM_BASE_URL)
   └── /v1/*    ──▶ moteur LLM (LLM_BASE_URL, env défini par start_all.py = port 8900)

Chaque app lit LLM_BASE_URL ; si la gateway est injoignable, elle retombe
sur l'URL directe du moteur llama.cpp avec un warning dans les logs.
```

### 3.3 Priorités et anti-famine

Définies dans `config.yaml` et codées dans `gateway/server.py`
(`APP_PRIORITY_MAP`) :

| Priorité | Valeur | Apps |
|----------|--------|------|
| HIGH | 0 | `pc_app` (chat interactif) |
| MEDIUM | 1 | `coderr` |
| LOW | 2 | `edit pdf`, `youtube`, inconnu |

Anti-famine : un job basse priorité qui attend trop longtemps (300 s configurables,
`anti_famine_promote_seconds`) est promu d'un niveau (prévu dans la config).

---

## 4. `config.yaml` — source unique de vérité

Commenté, chargé par `start_all.py` **et** `gateway/server.py`. Sections :

- **`llm`** : `gateway_base_url` (http://127.0.0.1:8000), `legacy_base_url`
  (http://127.0.0.1:8900, repli), `engine_port` (8900), `models_dir`
  (`E:/my full app/pc_app/models`), `bin_dir` (`E:/llm chat app/llama_bin` — les
  binaires et .gguf ne sont **jamais** déplacés/copiés), `default_model`
  (`Qwen_Qwen3-0.6B-Q4_K_M.gguf`), `use_jinja: true`, `parallel_slots: 4`,
  `max_ctx_size: 32768`, `default_temperature: 0.2`, `default_max_tokens: 768`.
- **`ports`** : `pc_app: 8080`, `coderr: 8787`, `"edit pdf": 5100`, `youtube: 5173`.
- **`data`** : chemins des workspaces et données de chaque app
  (workspace/models/static/db de pc_app, workspace+docs de coderr, `shared/` pour
  les PDF, clips/exports/models de youtube).
- **`gateway`** : `port: 8000`, priorités, `anti_famine_promote_seconds: 300`,
  `max_retries: 3`, `request_timeout: 120`, `jobs_db: gateway/jobs.db`.
- **`portal`** : `port: 8000`, dossier `shared/`, origines autorisées pour les iframes.
- **`concurrency`** : `max_slots: 4`, `request_timeout_seconds: 120`,
  `agent_max_iterations: 15`.

---

## 5. `start_all.py` + `start_all.bat` — le lanceur unifié

### 5.1 Ce que fait `start_all.py`

1. Charge `config.yaml` (défauts si absent). Dépendances requises : `pyyaml`,
   `requests`, `psutil` (le script quitte avec un message explicite sinon).
2. Démarre les services **dans l'ordre**, en fonction de l'option `--only`
   (`llm`, `pc_app`, `coderr`, `edit pdf`, `youtube`, `all`) :

   - **llama-server** (`start_llama_server`) : construit la ligne de commande
     `llama-server.exe --model <gguf> --port 8900 --parallel <slots> --no-webui
     --host 127.0.0.1 [--jinja]`, cwd = bin_dir. Sélection du modèle : paramètre
     explicite > `default_model` du config > premier `.gguf` trié de `models_dir`.
     Attend `/health` jusqu'à **300 s** (chargement du modèle 2–5 min, attendu).
   - **Gateway** (`start_gateway`) : lance `python -m uvicorn
     gateway.server:app --host 127.0.0.1 --port 8000` avec
     `LLM_BASE_URL = http://127.0.0.1:8900` (le moteur, PAS la gateway elle-même),
     plus `PS_PORT`/`PS_HOST`. Attend `/health` 30 s.
   - **pc_app** (`start_pc_app`) : `python server.py` dans `pc_app/` avec
     `LLM_BASE_URL = http://127.0.0.1:8000` (la gateway). Attend `/health` 30 s.
   - **coderr** (`start_coderr`) : `python main.py serve` dans
     `coderr/local-dev-agent/` avec `LLM_BASE_URL` = gateway. Sondé via `/api/status`.
   - **edit pdf** (`start_edit_pdf`) : `python app.py` dans `edit pdf/pdfsurgeon/`
     avec `LLM_BASE_URL` et `PS_PORT`. Simple attente de 3 s.
   - **youtube** (`start_youtube`) : **placeholder** — affiche qu'il faut
     Node.js + ffmpeg et ne démarre rien.

3. **Règle d'ownership du moteur** : si `pc_app` est demandé, le lanceur ne démarre
   PAS llama-server lui-même — l'utilisateur choisit et charge le modèle depuis
   l'interface web de pc_app, qui possède alors le moteur sur le port 8900 (un
   second moteur bloquerait le port). Sinon, `--only llm` (ou coderr/pdf)
   démarre le moteur en mode autonome.
4. Si la gateway n'a pas démarré, `llm_base_url` retombe sur l'URL directe du moteur.
5. Affiche un résumé des URLs, ouvre le navigateur (pc_app d'abord, puis portail).
6. Boucle de veille : surveille que llama-server autonome ne meurt pas.
7. **Ctrl+C / SIGTERM** : `cleanup()` tue l'arbre de tous les processus enfants via
   `psutil` (`kill_tree`), arrêt propre garanti.

### 5.2 `start_all.bat`

Enveloppe CMD : `chcp 65001` (UTF-8), `cd /d "E:\my full app"`, vérifie
`import yaml, requests, psutil` (installe via pip sinon), puis exécute
`python start_all.py %*` (les arguments comme `--only llm,chat,pdf` sont passés).

---

## 6. `gateway/server.py` — la passerelle (527 lignes)

### 6.1 Configuration au chargement

- `LLM_BASE_URL` : variable d'env, **défaut `http://127.0.0.1:8080`** si non défini
  (start_all.py la fixe à l'URL du moteur).
- `PARALLEL_SLOTS` (défaut 4, via config/env), `REQUEST_TIMEOUT` (120 s),
  `JOBS_DB_PATH` (`gateway/jobs.db`), `PORTAL_DIR` (`portal/`).
- `APP_CONFIG` : hôte/port des 4 apps (`pc_app` 8080, `coderr` 8787,
  `edit pdf` 5100, `youtube` 5173).
- Middleware CORS : `allow_origins=["*"]`.
- **SQLite** : deux tables créées à l'import — `jobs` (id, status, priority,
  app_name, created/started/completed, result_text, error_text, progress,
  output_path, metadata) et `request_logs` (app_name, priority, wait_time,
  duration, tokens_in, tokens_out, created).
- **État mémoire** : `llm_semaphore` (Semaphore de `PARALLEL_SLOTS`),
  `pending_queue` (deque de tuples `(priorité, timestamp, request_id, app_name,
  payload)`), `in_flight` (set).

### 6.2 Registre d'outils (function calling, format OpenAI)

`TOOL_REGISTRY` déclare les outils prévus par app (Phase 4/5) :

- **pc_app** : `web_search(query)`, `deep_research(topic)`
- **coderr** : `code_list_files(path)`, `code_read_file(path)`,
  `code_write_file(path, content)`, `code_run(cmd, timeout)`
- **edit pdf** : `pdf_extract_text(file)`, `pdf_ocr(file, lang)`,
  `pdf_replace_text(file, old, new)`, `pdf_merge(files)`, `pdf_export(file)`
- **youtube** : `video_create_project(spec)`, `video_write_composition(code)`,
  `video_render(project)`, `video_list_assets()`

### 6.3 Robustesse agent implémentée

- `_parse_tool_args_fallback` : parse de secours d'un appel d'outil écrit en texte
  brut (gère les blocs ```` ``` ````).
- `_validate_tool_args` : validation minimale par outil —
  `web_search/deep_research` exigent `query`/`topic` ; les outils code exigent
  `path` et le préfixent `shared/` si absent ; `code_run` n'accepte que des
  préfixes sûrs (`echo `, `dir `, `ls `, `cat `) et rejette les commandes
  contenant `rm`, `del`, `>`, `|`, `&`, `;` ; les outils PDF exigent `file` et le
  préfixent `shared/`.
- `_truncate_result` : résultats > 2000 caractères tronqués en gardant
  500 premiers + 500 derniers caractères.
- `_execute_tool_func` : exécute l'outil — `web_search`/`deep_research` appelent
  réellement `POST http://127.0.0.1:8000/web/search` (proxy vers pc_app) ; les
  autres outils renvoient actuellement des **réponses factices** de type
  `[code_tool] read — <path>` (les vraies APIs d'app sont la Phase 4).

### 6.4 Endpoints

| Méthode | Route | Comportement réel dans le code |
|---------|-------|-------------------------------|
| GET | `/health` | Interroge `{LLM_BASE_URL}/v1/models` ; retourne `healthy` ou `degraded` |
| GET | `/v1/models` | Liste les modèles via le moteur ; repli sur `local` / `qwen-0.6b` si le moteur ne répond pas |
| POST | `/v1/chat/completions` | Deux modes, voir §6.5 |
| — | `/jobs`, `/jobs/{id}` | **Routes HTTP non implémentées** dans `gateway/server.py` (contrairement à README/INTEGRATION.md qui les annoncent) : seule la table SQLite `jobs` est créée |
| GET | `/status` | Sondage HTTP de chaque backend (pc_app, coderr, edit_pdf, youtube_clipper, llm_engine) + timestamp |
| GET | `/agent`, `/agent/{path}` | Proxy UI coderr (port 8787) |
| GET | `/chat`, `/chat/{path}` | Proxy UI pc_app (port 8080) |
| GET | `/code`, `/code/{path}` | Proxy UI coderr (port 8787) |
| GET | `/video`, `/video/{path}` | Proxy UI youtube_clipper (5173) |
| GET | `/pdf`, `/pdf/{path}` | Proxy UI pdfsurgeon (5100) |
| toute | `/chat/api/*`, `/code/api/*`, `/video/api/*`, `/pdf/api/*` | Proxy API JSON vers le backend correspondant |
| toute | `/llm` | Proxy vers `{LLM_BASE_URL}/v1/chat/completions` |
| GET/POST | `/web/search`, `/research` | Proxy vers pc_app `/api/web/search` et `/api/research` |
| GET | `/`, `/portal` | Sert `portal/index.html` (404 JSON si absent) |

Le proxy générique `_proxy_route` : transfère la méthode, le corps et les
en-têtes (hors `host`, `content-length`, `transfer-encoding`), suit les
redirections, supprime les en-têtes hop-by-hop de la réponse
(`transfer-encoding`, `content-encoding`, `content-length`, `connection`),
502 en cas d'erreur backend.

### 6.5 Comportement de `/v1/chat/completions` (important, tel qu'écrit)

Deux branches selon le dernier message :

1. **Si le dernier message contient `tool_calls`** (boucle agent) :
   parse + validation des arguments (avec fallback et troncature), exécution des
   outils via `_execute_tool_func`, ajout des messages `role: "tool"` à la
   conversation, puis **re-appel HTTP à lui-même** (`POST
   http://127.0.0.1:8000/v1/chat/completions`) avec `stream: false`. Selon la
   réponse : `{"response": ..., "final": true}` si plus d'appels d'outil, sinon
   `{"response": ..., "intermediate": true, "tool_calls": [...]}`.

2. **Sinon** (requête normale) : la requête est empilée dans `pending_queue`
   avec sa priorité et un `request_id` `"{app}_{timestamp_ms}"`, et la fonction
   renvoie immédiatement une réponse JSON canonique avec `content: ""` et
   `finish_reason: "unknown"`.

Points d'attention observés dans le code actuel (état réel, non modifié) :

- `_truncate_result` est défini **deux fois** avec le même corps (l.147 et l.240) — code mort inoffensif.
- Aucun worker ne consomme `pending_queue` dans ce fichier : la file et le
  sémaphore existent mais ne relaient pas encore les requêtes vers le moteur ;
  la réponse normale contient un contenu vide.
- La branche tool-calls appelle sa propre URL (`:8000`), donc elle repasse par la
  branche 1 ci-dessus — ce qui constitue la boucle d'agent côté client.
- `_execute_tool_func` n'exécute réellement que la recherche web ; les autres
  outils renvoient des messages simulés (Phase 4 en attente).

---

## 7. `portal/index.html` — le portail

- Thème sombre (variables CSS : `--bg #0d1117`, accent `#ff6b6b`…), sidebar
  60 px avec boutons SVG : **Agent, Chat, Code, Vidéo, PDF, Statut**.
- Onglet actif persisté dans `localStorage` (`llm-pilot-tab`), chargé au démarrage.
- Un seul iframe `#app-frame` (`sandbox="allow-scripts allow-same-origin
  allow-popups allow-forms"`) ; `switchTab()` change `frame.src` vers :
  `{gatewayUrl}/agent`, `/chat`, `/code`, `/video`, `/pdf`, et `/status` pour l'onglet Statut.
- `gatewayUrl` est codé en dur à `http://127.0.0.1:8000`.
- CSS d'une page statut (cartes de service, badges online/offline, explorateur de
  fichiers `shared/`) est présent dans le fichier.

---

## 8. `pc_app` — « Local Chat » (cœur du chat, 2508 lignes)

### 8.1 Rôle

Interface web ultra-légère pour llama.cpp : sert un frontend statique (PWA dans
`static/`) et pilote **un unique processus llama-server**. Tout reste en local.

### 8.2 Configuration

- `config.json` au niveau du dossier (fusible : `sys.frozen` pour l'exécutable
  PyInstaller, `localchat.spec` présent). Valeurs : host `0.0.0.0`, port 8080,
  `engine_port` 8900, `models_dir: "models"`, `bin_dir: "E:\\llm chat app\\llama_bin"`,
  workspace `workspace/`, `pin` (optionnel), modèle par défaut
  `Qwen_Qwen3-0.6B-Q4_K_M.gguf` avec `mmproj-BF16.gguf` (vision),
  system prompt français, `temperature: 0.2`, `max_tokens: 768`, `top_p: 0.95`,
  `history_messages: 24`, limites d'upload 20 Mo / PDF 50 Mo, logs 500 lignes,
  recherche web (SearXNG optionnel, relay `r.jina.ai`, depth 2, 8 résultats,
  planificateur activé, research_rounds 4, budget 240 s),
  `taskflow_max_tasks: 6`, `taskflow_budget: 420`.

### 8.3 Lancement des apps sœurs

`APP_LAUNCHERS` intégré : pc_app peut **démarrer/arrêter** le portail (uvicorn
gateway.server:app), coderr (`main.py serve`), edit_pdf (`app.py`) et youtube
(`npm run dev`) depuis son UI (endpoints `/api/apps`, `/api/apps/{name}/start|stop`).

### 8.4 Endpoints FastAPI (liste exhaustive extraite du code)

- **Système/état** : `GET /health`, `GET /api/info`, `GET /api/status`,
  `GET /api/stats`, `GET /api/system`, `GET /api/logs`, `DELETE /api/logs`.
- **Auth** : `POST /api/auth` (PIN optionnel, anti-bruteforce via `FAILS`).
- **Config** : `GET/PUT /api/config`, `GET/PUT /api/settings`.
- **Modèle** : `GET /api/models`, `POST /api/load` (chargement gguf,
  warmup, mmproj vision), `POST /api/unload`, `POST /api/restart`.
- **Chat** : `POST /api/chat` — cœur du chat : verrou `LOCK` non bloquant
  (409 si occupé), normalisation des messages, gestion du *thinking*
  (`chat_template_kwargs.enable_thinking` pour modèles reasoning), recherche web
  optionnelle injectée en contexte système (`web_search.search` +
  `build_context`), support images (mmproj), streaming SSE vers le frontend.
- **Agent (aider)** : `GET /api/agent/status`, `POST /api/agent/stop`,
  `POST /api/agent` — lance `aider` en sous-processus avec
  `--openai-api-base http://127.0.0.1:{PORT}/api/agent/v1`, prompt écrit dans un
  fichier temporaire `.md`, contrainte de travailler uniquement dans le workspace,
  timeout 900 s (`AGENT_TIMEOUT_S`), sortie lignée dans `AGENT_STATE.lines`
  (500 max) ; `POST /api/agent/v1/chat/completions` sert de proxy OpenAI-compatible
  pour aider (charge le modèle au besoin, désactive le thinking).
  `GET /api/agent/v1/models` liste le modèle actif.
- **Recherche web / deep research** : `GET /api/web/search`,
  `GET /api/web/searxng/test`, `POST /api/research`,
  `GET /api/research/status`, `POST /api/research/cancel`.
- **Taskflow** : `POST /api/tasks`, `GET /api/tasks/status`,
  `POST /api/tasks/cancel`.
- **Fichiers workspace** : `GET /api/files`, `GET /api/files/content`,
  `POST /api/files/save`, `POST /api/files/upload`, `DELETE /api/files`,
  `GET /api/files/download`, `POST /api/files/folder`,
  `POST /api/workspace/git/init`.
- **PDF** : `GET /api/pdf/status`, `POST /api/pdf/extract`,
  `POST /api/pdf/jobs` (202, job asynchrone), `GET /api/pdf/jobs/{job_id}`,
  `DELETE /api/pdf/jobs/{job_id}`.
- **Conversations** : CRUD complet via `storage.py`
  (`GET/PUT/DELETE /api/conversations...`, `POST /api/conversations/import`).
- **Frontend** : `GET /` (static/index.html), `/manifest.webmanifest`, `/sw.js`,
  `/icon.svg` (PWA).

### 8.5 Modules internes

| Module | Rôle |
|--------|------|
| `web_search.py` | Recherche web **sans clé API** : SearXNG, DuckDuckGo (HTML+Lite), Bing, Mojeek, Wikipedia + relais `r.jina.ai` en secours, profondeur configurable, planificateur LLM optionnel |
| `deep_research.py` | Recherche approfondie itérative pilotée par le modèle : question précisée → équation de recherche → tours (recherche/lecture/notes sourcées) → analyse des lacunes → croisement multi-domaines → rapport (constats, comparaison, recommandation, incertitudes, sources) |
| `taskflow.py` | Orchestrateur : le modèle décide de décomposer ou non une tâche ; exécution séquentielle, plan « vivant » (sous-tâches ajoutées/ignorées en cours) ; sous-tâches « rechercher » appellent web_search |
| `pdf_extract.py` | Extraction texte locale (PyMuPDF), pages scannées rendues puis passées à **RapidOCR** (modèle arabe PP-OCRv5) ; aucun document ne quitte la machine |
| `osint_tools.py` | Outils d'enquête réseau sans clé API : WHOIS/RDAP (rdap.org), DNS, TLS/crt.sh, IP (ipapi/ipinfo), Wayback Machine ; erreurs portées par la clé `error` |
| `storage.py` | SQLite autonome (jamais d'import de server.py pour éviter les cycles), une connexion par opération |
| `system_info.py` | Infos matériel stdlib + psutil, détection GPU optionnelle (nvidia-smi) |

---

## 9. `coderr/local-dev-agent` — agent de développement

- **CLI Typer** (`main.py`) : commandes `chat`, `ask`, `run`, `plan`,
  `index-docs`, `search-docs`, `files`, `config`, `doctor`, `serve` (mode web,
  port 8787), plus commandes de chat `/add /context /memory /docs /files /read
  /write /create /delete /rename /search /shell /cmd /powershell /git /adb /test
  /checkpoint`.
- Client **pur** d'une API OpenAI-compatible (`POST /v1/chat/completions`) ;
  conçu pour un petit modèle (~2B) : contexte court, résumés automatiques,
  travail fichier par fichier, **RAG local par mots-clés** (SQLite, sans embeddings).
- Modules : `agent/` (checkpoint, planner, rag, ui, config, executor, memory,
  roles : BuildAgent/GeneralAgent/PlanAgent avec router/dispatch, tools : adb,
  files, git, shell, tests), `web/` (UI web), `docs/`, `workspace/`.
- Forçage UTF-8 au démarrage (PowerShell 852/437 → texte cassé).
- Le lanceur et la gateway le démarrent via `python main.py serve` sur 8787.

---

## 10. `edit pdf/pdfsurgeon` — éditeur PDF

- **Flask mono-processus** sur `127.0.0.1:5100`, frontend vanilla JS (`static/`).
- Règles de confidentialité documentées dans le docstring de `app.py` :
  - fichiers dans un dossier par session sous le temp système ;
  - **aucun appel réseau sortant** ;
  - chaque requête mutante porte un jeton CSRF par session ;
  - l'upload original n'est jamais écrasé avant téléchargement.
- Un seul document de travail par session, snapshots pour undo (annuler),
  OCR/édition en **jobs de fond** (`ThreadPoolExecutor`).
- Modules `core/` : `annotate`, `forms`, `ocr`, `optimize`, `pages`, `security`,
  `text_edit`, `fonts` (FontRegistry), `scan_edit` (ScanEditor avec MODES).
- Dépendances : Flask, pymupdf, Pillow, opencv, numpy, pytesseract, ocrmypdf ;
  binaire tesseract/ghostscript requis sur le système (non fournis).

---

## 11. `youtube/youtube_clipper` — « shorts-studio »

- Studio vidéo local complet : React 18 + Remotion 4.0.539 + Express + Vite
  (`tsx server.ts`, dev port 5173), Python 3.12 côté outils, badge « 467 tests passed »
  dans son README.
- Dépendances notables : `@google/genai` (GenAI cloud, optionnel),
  `@remotion/*` (bundler/cli/player/renderer), `adm-zip`, `multer`, `express`,
  `react-router-dom`, `tailwind-merge`, `lucide-react`.
- Dossiers : `batch/`, `brands/`, `clips/`, `downloads/`, `exports/`, `knowledge/`,
  `logs/`, `media/`, `models/`, `moments/`, `podcast_db/`, `projects/`,
  `server/`, `server-node/`, `web/`.
- Lancement : `npm run dev` (le launcher `start_youtube` de start_all.py est un
  placeholder — Node.js + ffmpeg requis).
- Contenu racine du projet aussi : `_verif_audio_export.py`,
  `_verif_batch/`, `_verif_fond_sonore.wav` (scripts de vérification).

---

## 12. Tests et fichiers de test à la racine

| Fichier | Contenu |
|---------|---------|
| `tests/e2e.py` | Squelette E2E : 1) démarrage des services (`start_all.py --only llm` + polling `/health`), 2) respect des priorités de la queue, 3) scénario agent « recherche puis PDF », 4) exécution de code, 5) création vidéo (si ffmpeg) |
| `test_gateway_import.py` | Vérifie que `gateway.server` s'importe |
| `test_gateway_proxy.py` | Test des routes proxy de la gateway |
| `test_launcher.py` | Test du lanceur |
| `test_llama_start.py` / `test_llama.bat` | Test de démarrage de llama-server |

---

## 13. Variables d'environnement

| Variable | Posée par | Lu par | Signification |
|----------|-----------|--------|---------------|
| `LLM_BASE_URL` | `start_all.py` (moteur pour la gateway, gateway pour les apps) | gateway, pc_app, coderr, edit pdf | URL du point LLM à utiliser ; défauts codés dans chaque lecteur |
| `PS_PORT`, `PS_HOST` | `start_all.py` | edit pdf (pdfsurgeon) | Port/hôte de l'app PDF |
| `PARALLEL_SLOTS`, `REQUEST_TIMEOUT`, `JOBS_DB_PATH`, `PORTAL_DIR` | (optionnels) | `gateway/server.py` | Surcharges de config gateway |

Règle d'indépendance : chaque app peut être lancée **seule** (pc_app : `python
server.py` ou `start.bat` ; coderr : commande d'origine ; pdfsurgeon :
`python app.py`) — dans ce cas elle lit son URL LLM par défaut.

---

## 14. Règles absolues respectées (rappelées dans INTEGRATION.md / fy)

- Aucun `.gguf` ni binaire llama.cpp n'est déplacé ou copié
  (`bin_dir: E:/llm chat app/llama_bin`).
- Chaque app garde son propre interpréteur/environnement.
- `LLM_BASE_URL` lu depuis l'environnement, avec repli sur l'URL directe du
  moteur + warning si la gateway est injoignable.
- Ctrl+C dans le lanceur arrête tous les processus proprement (psutil).

---

## 15. État réel et travaux restants (d'après le code et SUMMARY.md)

- **Fonctionnel aujourd'hui** : lanceur unifié, chargement du modèle depuis
  l'UI pc_app, chat complet avec recherche web/deep research/taskflow/PDF/agent
  aider, gateway + portail + proxys UI, job store SQLite.
- **En attente (Phase 4/5/6)** : les vraies APIs REST outils par app (la gateway
  simule déjà la plupart des outils), la consommation effective de la file
  prioritaire par un worker, les scénarios e2e complets.
- **youtube** : copie présente mais nécessite Node.js + ffmpeg ; non démarré
  par le lanceur.
- **Portail** : l'onglet Statut affiche le JSON brut de `/status` dans l'iframe ;
  l'explorateur de fichiers `shared/` est stylé en CSS mais le dossier `shared/`
  n'existe pas encore à la racine du dépôt.
