# CAPACITES.md — inventaire réel des capacités existantes

> Établi le 2026-11-22 par lecture du code réel (pas des docs) et par appels
> réels aux services en cours d'exécution. Chaque ligne « Preuve » est une
> sortie observée, pas une supposition.
>
> Légende : **Réutilisable** = branchable tel quel ; **À envelopper** = existe
> mais demande un adaptateur (processus séparé, CLI, format) ; **Manquant** =
> n'existe pas dans les 4 apps.

## État courant au 2026-11-27 (autoritatif)

Cette section remplace les verdicts « manquant / non exposé / dormant » des
sections historiques ci-dessous.

- **158 capacités** dans `REGISTRY` : 78 HTTP, 78 outils, 2 connecteurs.
- **158 configurées**, 0 non configurée. Le registre complet est renvoyé par
  `GET /capabilities`; `?query=` classe, `?summary=1` compte.
- Le planificateur reconnaît les **identifiants exacts** et le langage naturel.
  Il n'émet jamais un identifiant absent du registre ; 155/158 sont routables par citation exacte ; les 2 connecteurs passent par
  `connector_run` (action obligatoire) et `chef_run` est exclu (récursion).
- Le **chef d'orchestre** `gateway/agent/chef.py` exécute des workflows
  persistants (SQLite), avec annulation, reprise, événements et artefacts.
- Les agents `deep_research`, `taskflow`, `code_agent` et `aider_edit` sont
  branchés comme capacités subordonnées, sans modification de leurs apps.
- Les services auparavant dormants ont un adaptateur réel : OpenWeatherMap,
  NewsAPI, Jina, LlamaParse, ElevenLabs, Moondream, Postiz. Google Maps bascule
  sur **Nominatim + OSRM** quand les APIs Google ne sont pas activées ; aucune
  donnée n'est simulée.
- Le portail expose Discussion / Historique / Capacités / Intégrations, en
  FR/EN/AR, avec RTL, téléversement multiple, suivi et reprise d'exécution,
  téléchargements et configuration masquée des clés.
- Sécurité : jeton local exigé sur les méthodes non-GET (`403` sans jeton),
  chemins de téléchargement confinés au workspace (`400` sinon), publication
  sociale refusée sans `confirm=true`.

Les sections suivantes restent l'inventaire daté de l'audit initial (2026-11-22)
et gardent leur valeur de traçabilité ; elles ne doivent plus servir de statut
d'implémentation.

## 0. Prérequis de l'orchestrateur (vérifiés)

| Prérequis | État | Fichier:ligne | Preuve réelle |
|---|---|---|---|
| Boucle d'outils serveur | OK | `gateway/server.py:772` (`chat_completions`), `gateway/agent/orchestrator.py:151` (`_run_task`) | run `agent/start` déjà validé : 5 itérations, `web_search` puis `pdf_export` → `shared/pdf/aine-turk.pdf` |
| File d'attente réelle + slots détectés | OK | `gateway/server.py:160` (`_dispatch_loop`), `:227` (`_detect_engine_slots`) | `GET /status` → `pending=0 active=0 slots=1` (le moteur expose 1 slot) |
| Routes `/jobs` | OK | `gateway/server.py:1191` + `JOB_RUNNERS` `:1160` | `POST /jobs` 201, progression, `done`, annulation ; runner `http_probe` → 200 |
| Onglet Agent natif | OK | `portal/index.html:646` (`#agent-page`), `:1544` (`agEnter`) | SSE `/agent/events`, `/agent/state`, Pause/Stop câblés (commits `6035b46`, `52e70ac`) |
| Adaptateurs des autres agents | OK | `gateway/tools_agents.py` (taskflow, aider_edit, code_agent) | `code_agent` write_file → « Fichier écrit _adapt.txt » ; `run_cmd python --version` → `[exit 0] Python 3.12.10` ; `rm` refusé par liste blanche |
| Services en ligne au moment de l'inventaire | OK | — | ports 8000/8080/8787/5100/3000/8900 → 200 (8787 et 5100 répondent 404 sur `/health`, ce qui est normal : l'app est vivante) |

Aucun blocage de prérequis : **l'étape 0 ne nécessite aucune correction**.

## 1. Mémoire

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `coderr/local-dev-agent/agent/memory.py:204` (`ProjectMemory`) | 3 fichiers Markdown (`PROJECT.md`, `DECISIONS.md`, `TASKS.md`) ; `load()` `:237`, `start_task()` `:333`, `record_step()` `:351`, `record_decision()` `:390` ; **masquage des secrets** (`redact`, règles `sk-…`, bearer, password) appliqué à chaque écriture/lecture | **À envelopper** : pas d'API HTTP dédiée, réservé à coderr ; le `redact` est réutilisable comme règle |
| `coderr/local-dev-agent/workspace/.agent/memory.md` | fichier de mémoire runtime court | **À envelopper** |
| `pc_app/storage.py:83` (`init_db`) + `server.py:2365` (`/api/conversations`) | conversations SQLite (`pc_app/data/localchat.db`), CRUD + import | **Réutilisable** en lecture pour l'historique, mais **pas** une mémoire de faits/leçons |
| Gateway `agent_events` (`gateway/server.py:90`, `:820`) | journal d'appels d'outils (ts, app, tool, args, durée, statut, résultat) | **Réutilisable** comme base de mémoire épisodique (déjà alimenté par la boucle) |
| Mémoire de travail / reprise exacte | **Manquant** | à ajouter (SQLite + `shared/missions/<id>/JOURNAL/`) |
| Mémoire de long terme avec source obligatoire, dédoublonnage, consolidation | **Manquant** | à ajouter |
| Mémoire procédurale (recettes rejouables) | **Manquant** (coderr a des checkpoints git, pas des recettes) | à ajouter |

**Preuve** : `cat coderr/.../workspace/.agent/memory.md` → mémoire vide (sections
seulement) ; `GET /api/conversations` → conversation « bonjour » réelle ; table
`agent_events` alimentée par la boucle (voir `/agent/journal`).

## 2. Recherche documentaire / RAG

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `coderr/local-dev-agent/agent/rag/indexer.py:29` (`index_docs`) | chunks de 800 caractères, SQLite `workspace/.agent/rag.db`, extensions `.md .txt .py .json` | **À envelopper** (CLI `main.py index-docs`) |
| `coderr/local-dev-agent/agent/rag/search.py:29` (`search_docs`) | recherche hybride mots-clés + TF-IDF, **sans embeddings** | **À envelopper** (CLI `main.py search-docs`) |
| `youtube/youtube_clipper/knowledge/index.json` + `server-node/retrieval.ts:29/77` | index BM25 JSON, 108 documents/chunks, utilisé par l'agent du studio | **Réutilisable** via HTTP |
| `youtube/.../knowledge/agent_index.sqlite3` | index SQLite secondaire | **À envelopper** |
| Embeddings llama-server | **Non disponible** | voir §9 |

**Preuves réelles** :
- `python main.py index-docs` (avec `DOCS_ROOT` corrigé) → `11 chunks indexés depuis 4 fichier(s)` ;
  `python main.py search-docs "agent"` → extraits `windows_shell_guide.md`, `adb_guide.md`, `project_brief.md`.
- ⚠️ **Défaut réel trouvé** : `coderr/local-dev-agent/.env` contient des chemins
  obsolètes (`E:\coderr\local-dev-agent\...`), donc sans variables d'environnement
  correctives la commande répond `dossier docs introuvable`. L'app lancée par
  `start_all.py` fonctionne, mais ce `.env` est un piège à documenter.
- `POST :3000/api/agent/search {"query":"hook","limit":3}` → `engine=bm25-json`,
  passage réel `bible\04_RENDU_CLI_NODE_LAMBDA_PLAYER.md` (score 1).

## 3. Recherche web et recherche approfondie

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `pc_app/web_search.py:1881` (`search`), `:2039` (`public_payload`) | multi-moteurs sans clé API, RRF, BM25, extraction, anti-SSRF, anti prompt-injection | **Réutilisable** |
| `pc_app/server.py:1795` (`GET /api/web/search?q=`) | route HTTP réelle | **Réutilisable** |
| `pc_app/deep_research.py:1047` (`Investigation`), `:428` (`run`) ; `server.py:1813` | enquête OSINT multi-actions avec notes, entités, chronologie, verdict | **Réutilisable** via `POST /api/research` + `/api/research/status` |
| Gateway `gateway/server.py:450` (`_tool_web_search`), `:467` (`_tool_deep_research`) | adaptateurs réels déjà branchés | **Réutilisable** |

**Preuves réelles** :
- `GET :8080/api/web/search?q=test+python` → `provider=bing+wikipedia`,
  8 sources avec URL et extraits (Wikipédia, etc.).
- L'orchestrateur a déjà exécuté `web_search` (8 sources) puis `deep_research`
  (enquête `inv-…` suivie) — voir commit `5526097`.

## 4. Planification

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `pc_app/taskflow.py:95` (`TaskFlow`), `:300` (`run`) ; `server.py:1894` (`POST /api/tasks`) | décomposition LLM en ≤ 6 sous-tâches, exécution, rapport dans `pc_app/workspace/taches/` | **Réutilisable comme outil** (déjà branché `taskflow`) |
| `coderr/.../agent/planner.py:1` | plan-then-execute Markdown (OBJECTIF/FICHIERS/MODIFICATIONS/COMMANDES/TESTS/RISQUES), validation humaine | **À envelopper** (CLI/HTTP `/api/plan/apply`) |
| `coderr/.../agent/checkpoint.py:1` | checkpoints git locaux, `/undo`, `/diff` | **Réutilisable** pour la sauvegarde avant écriture |
| Gateway `Orchestrator._plan()` (`orchestrator.py:303`) | plan JSON court (≤ 8 tâches) pour un run | **Réutilisable** pour un plan de journée simple |
| Plan durable multi-jours, dépendances, critère de réussite | **Manquant** | à ajouter |

**Preuve réelle** : `POST :8080/api/tasks {"task":"Calcule 2+2..."}` →
`status=running`, puis `tasks:[{"title":"Calculer 2+2","status":"done","result":"2 + 2 = 4"}]`,
`done_count=1`, synthèse finale en cours. Aucune simulation.

## 5. Exécution de code, fichiers, git, tests

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `coderr/.../agent/tools/__init__.py:10` (`TOOLS`) | 39 outils réels : fichiers (`write_file`, `str_replace`, `delete_file`…), shell (`run_cmd`, `run_powershell`), git (`git_status`, `git_commit`, `git_diff`…), Python/venv/pip, tests (`run_pytest`, `run_specific_test`…), ADB | **À envelopper** (déjà via `code_agent` + `/api/tool/run`) |
| `coderr/.../agent/executor.py:274` (`_process_actions`) | exécution + confirmation des outils sensibles | **Réutilisable** |
| Gateway `code_list_files` / `code_read_file` / `code_write_file` (`server.py:635`) | accès confiné à `shared/` | **Réutilisable** |

**Preuves réelles** : `code_agent` → `write_file` « Fichier écrit _adapt.txt » ;
`run_cmd python --version` → `[exit 0] Python 3.12.10` ; `rm …` refusé par
liste blanche ; `read_file` → `ok adapt`.

## 6. Lecture / OCR de documents

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `pc_app/pdf_extract.py:212` (`extract`) ; `server.py:2262` (`POST /api/pdf/extract`) et `:2290` (jobs) | extraction texte + OCR (tesseract ar/fra), mode auto/text/ocr, pages, DPI, jobs annulables | **Réutilisable** (corps = octets PDF bruts, pas un chemin) |
| `edit pdf/pdfsurgeon/app.py:405+` | PDFSurgeon : OCR, recherche, annotation, rotation, fusion, optimisation, sanitize, batch | **Réutilisable** via HTTP ; adaptateur `gateway/tools_pdf.py` déjà écrit |
| Gateway `pdf_extract_text` / `pdf_export` (`server.py:635`) | extraction pypdf/fitz + génération reportlab | **Réutilisable** |

**Preuves réelles** :
- `POST :8080/api/pdf/extract?name=bench.pdf&mode=text&pages=1` avec le fichier
  en corps → `{"ok":true,"text":"Bench\ntest","chars":10,"pages_text":1,"ms":5048.8}`.
- L'adaptateur PDFSurgeon a déjà produit : OCR confiance 93.4, remplacement
  « Test »→« Essai », fusion 2 PDF / 2 pages.

## 7. Vidéo et bases de connaissances

| Emplacement | Ce qui existe réellement | Verdict |
|---|---|---|
| `youtube/youtube_clipper/server.ts` | studio Remotion : projets, médias, exports, montage, jobs, batch | **Réutilisable** via `gateway/video_studio.py` |
| `youtube/.../knowledge/*` + `/api/agent/search`, `/api/agent/index` (`server.ts:873`,`:908`) | base de connaissances BM25 (108 docs) | **Réutilisable** via HTTP |
| `youtube/.../podcast_db/` | catalogue CSV + sorties, routes `/api/podcast/stats` | **À envelopper** (peu de contenu : `catalog.csv` = 53 octets) |
| Gateway `video_create_project` / `video_render` / `video_montage` | rendu réel Remotion + ffprobe | **Réutilisable** |

**Preuves réelles** : rendu `quote_cinematic` 1080×1920, 150 frames, 5 s,
184 Ko ; montage 2 clips 9,087 s avec audio aac ; recherche knowledge → 3
passages BM25.

## 8. Ce qui manque réellement pour une mission longue (synthèse)

| Bloc | Existant | Manquant à construire |
|---|---|---|
| Mémoire | journal `agent_events`, conversations pc_app, fichiers coderr | façade unique, mémoire de travail/reprise, faits sourcés, consolidation, recettes, FTS |
| Planification durable | taskflow, planner coderr, `_plan()` | tables missions/plans/tâches/expériences/métriques, plan glissant N jours |
| Cycle autonome | rien de persistant | planificateur SQLite, cycle quotidien, reprise après coupure, plafonds, dérive, watchdog |
| Connecteurs | `code_agent` (whitelist locale), checkpoints git | cadre SSH/HTTP whitelist, secrets hors logs, dry-run, audit, approbations, métriques importées |
| Rigueur | `web_search`/`deep_research` | refus d'un fait/chiffre sans source, circuit brouillon→validé→publié |
| Modèles | `config.yaml:agent_llm` | rôles planificateur/exécutant/résumeur, secours free_providers |
| Interface | onglet Agent | onglet Missions |
| Tests | `tests/e2e.py`, `tests/tool_calling_bench.py` | `tests/agent_longrun.py` (3 jours accélérés) |

## 9. Embeddings llama-server — test réel

```
POST http://127.0.0.1:8900/v1/embeddings {"input":"test","model":"local"}
→ HTTP 501
{"error":{"code":501,"message":"This server does not support embeddings.
 Start it with `--embeddings`","type":"not_supported_error"}}
```

**Conclusion** : les embeddings ne sont **pas** disponibles sur le moteur
actuel. La recherche mémoire utilisera donc **SQLite FTS5** + le RAG
lexical existant ; aucun appel d'embedding ne sera codé « au cas où ».

## 9bis. Function calling / JSON / grammaire llama-server — test réel (2026-11-25)

Sonde : `tests/engine_capabilities.py`, moteur local `Qwen_Qwen3-0.6B-Q4_K_M.gguf`
(Q4_K_M, `n_ctx=16384`, 1 slot, `chat_format=peg-native`). Les cinq requêtes
ont été envoyées au vrai `POST /v1/chat/completions` ; les réponses brutes sont
dans `tests/engine_capabilities_latest.json`.

| Capacité | Requête réelle | Résultat observé |
|---|---|---|
| Chat de base | `max_tokens=16` | HTTP 200 ; `usage.prompt_tokens=15`, `completion_tokens=16` |
| `tools` + `tool_choice="required"` | outil `echo`, budget 160 | HTTP 200 ; **1 tool_call**, `finish_reason="tool_calls"` |
| `response_format={"type":"json_object"}` | budget 160 | HTTP 200 ; contenu `{"ok": true}`, JSON valide |
| `response_format={"type":"json_schema",...}` | schéma `ok:boolean` | HTTP 200 ; contenu `{"ok": true}`, JSON valide |
| `grammar` GBNF | `root ::= "OUI" \| "NON"` | HTTP 200 ; contenu `OUI` |

**Conclusion** : le moteur accepte et applique réellement `tool_choice`,
`response_format` (objet et schéma) et la grammaire GBNF. Le premier essai à
80 tokens avait renvoyé un contenu vide : ce n'était pas un refus de capacité,
mais un budget de génération insuffisant pour ce modèle 0,6 B. Toute mesure de
support doit donc laisser au moins ~160 tokens.

**Limite** : `grammar` est une extension llama-server, pas un champ OpenAI
standard ; la gateway ne le transmet pas encore aux clients. Les grammaires
seront utilisées plus tard pour contraindre les sorties JSON, pas pour remplacer
la validation applicative.

## 10. Défauts/limites constatés (honnêtes)

1. `coderr/local-dev-agent/.env` pointe vers `E:\coderr\...` : le RAG CLI échoue
   sans surcharge d'environnement. Non corrigé ici (hors périmètre de l'étape 0,
   l'app lancée par `start_all.py` fonctionne) ; noté dans PROGRESS.md.
2. `pc_app /api/pdf/extract` attend le PDF dans le corps de la requête (octets),
   pas un chemin : l'adaptateur gateway `pdf_extract_text` lit le fichier
   lui-même, ce qui évite le piège.
3. Le moteur n'expose qu'**1 slot** (`/props total_slots=1`), même si
   `config.yaml` annonce 4 : toute parallélisation réelle est donc limitée à 1.
4. Les embeddings locaux sont absents du moteur actuel ; les embeddings
   externes passent par Jina (`JINA_API_KEY`). Sans clé, l'erreur est explicite
   et la recherche lexicale FTS5 reste disponible.