# AGENTS.md — Un seul agent principal (orchestrateur)

> Établi le 2026-11-22, après lecture du code réel de chaque app.
> Décision d'architecture : **un orchestrateur unique dans la gateway** ; tous les
> autres « agents » existants deviennent des **outils** de celui-ci (aucune
> suppression, aucune réécriture des apps).

> **État au 2026-11-28** : le conducteur réel est `gateway/agent/chef.py` +
> `gateway/agent/planner.py` + `gateway/agent/workflow.py`. Les 158 capacités du
> registre sont exposées ; `deep_research`, `taskflow`, `code_agent` et
> `aider_edit` sont branchés comme capacités subordonnées. Voir
> `ETAT_EXECUTION.md` pour l'état courant et les preuves.

## 1. Inventaire réel des « agents » existants

| # | Agent | Emplacement | Ce qu'il fait RÉELLEMENT | Interface réelle |
|---|---|---|---|---|
| 1 | **aider** (pc_app) | `pc_app/server.py:1577` (`POST /api/agent`), binaire `.aider-venv/Scripts/aider.exe` | Modifie des fichiers du workspace pc_app en mode « éditeur » (diff/apply). Prend un `prompt`, prend le verrou global du moteur (`409` si occupé), timeout 900 s, sortie lue en continu dans un journal (500 lignes). | `POST /api/agent {prompt}` + `GET /api/agent/status` + `POST /api/agent/stop` |
| 2 | **taskflow** (pc_app) | `pc_app/taskflow.py:95` (`class TaskFlow`) | Décompose une grande tâche en sous-tâches (max 6, budget 420 s), exécute chaque étape via le LLM + recherche web, produit un rapport et l'écrit dans `pc_app/workspace/taches/`. | `POST /api/tasks {task}` + `GET /api/tasks/status` + `POST /api/tasks/cancel` |
| 3 | **deep_research** (pc_app) | `pc_app/deep_research.py:1047` (`class Investigation`) | Enquête OSINT dirigée par le modèle : boucle d'actions (recherche web, lecture de pages, WHOIS, DNS, TLS, IP, archives) → notes, entités, chronologie, contradictions, verdict, puis dossier rédigé. Missions configurables. | `POST /api/research {query, mission}` + `GET /api/research/status` + `POST /api/research/cancel` |
| 4 | **agent de code** (coderr) | `coderr/local-dev-agent/agent/core/session.py:151` (`CoreSession`) + `agent/roles/` (plan, build, general, router) | Routeur qui choisit un rôle (plan / build / general) selon la demande, applique une **liste blanche d'outils par rôle**, modifie des fichiers, lance commandes/tests/git, avec validation humaine pour les commandes. | `POST /api/run {request}`, `POST /api/tool/run {tool,args}`, `POST /api/chat {message}`, `GET /api/status`, `POST /api/action/confirm` |
| 5 | **boucle d'outils** (gateway) | `gateway/server.py` (`chat_completions`, `_execute_tool_func`, `_synthesize_tool_call`) | Boucle serveur : le LLM demande un outil → la gateway l'exécute → renvoie le résultat au LLM → jusqu'à la réponse finale. Contient le filet pour les petits modèles (nom d'outil écrit en texte, JSON d'arguments réparé). | `POST /v1/chat/completions {messages, tools}` |

### Pourquoi ils ne doivent plus être concurrents

- 1, 2, 3 et 4 prennent chacun le **verrou global du moteur** côté pc_app : deux
  d'entre eux lancés ensemble se bloquent (`409`).
- 2 et 3 écrivent leurs propres rapports dans des dossiers différents, invisibles
  pour les autres apps.
- 4 a son propre vocabulaire d'outils (`write_file`, `run_cmd`…) différent de celui
  de la gateway (`code_write_file`, `pdf_export`…), donc le LLM ne peut pas
  enchaîner naturellement.

## 2. Décision : l'orchestrateur est unique et vit dans la gateway

```
                        ┌───────────────────────────────┐
  Portail (onglet       │  gateway :8000                │
  « Agent »)  ───────▶  │  module  agent/               │
                        │   ├─ boucle LLM (function     │
                        │   │   calling, itérations)    │
                        │   ├─ plan + tâches (SQLite)   │
                        │   ├─ pause / reprise / stop   │
                        │   └─ SSE d'événements         │
                        └───────────┬───────────────────┘
                                    │ outils réels (HTTP)
        ┌───────────────┬───────────┼──────────────┬─────────────────┐
        ▼               ▼           ▼              ▼                 ▼
   pc_app :8080    pdfsurgeon   coderr :8787   studio :3000     shared/ (fichiers)
   web_search      :5100        agent de code  Remotion
   deep_research   (PDF)        (outil)        + montage
   taskflow
   pdf_extract
   (outils)
```

Les agents 1–4 **restent intacts** et deviennent des **outils nommés** de
l'orchestrateur, exposés au LLM dans le même registre que `web_search`/`video_render` :

| Outil orchestrateur | Délègue à | Route réelle appelée |
|---|---|---|
| `deep_research` | agent 3 | `POST :8080/api/research` + suivi `/api/research/status` |
| `taskflow` | agent 2 | `POST :8080/api/tasks` + suivi `/api/tasks/status` |
| `code_agent` | agent 4 | `POST :8787/api/run` (ou `/api/tool/run`) + suivi `/api/status` |
| `aider_edit` | agent 1 | `POST :8080/api/agent` + suivi `/api/agent/status` |

> État actuel : les quatre sont branchés. Le chef d'orchestre les appelle comme
> n'importe quelle capacité ; il conserve leurs interfaces et leurs verrous.
> `chef_run` permet d'enchaîner plusieurs capacités dans un seul workflow
> persistant.

## 3. Le portail

> Le portail actuel (`portal/index.html`) expose quatre vues unifiées :
> **Discussion**, **Historique**, **Capacités**, **Intégrations**. La page
> historique « Agent » décrite ci-dessous a été remplacée par la Discussion et le
> panneau d'exécution ; les anciennes routes `/v1/chat/completions`, `/tools`,
> `/status`, `/agent/journal` et `/jobs` restent disponibles pour compatibilité.

- L'ancienne page **Agent** était native (`#agent-page`), avec 3 colonnes
  (Plan / Conversation / Activité), barres d'état et Pause/Stop.
- Il parle à l'orchestrateur de la gateway (`/v1/chat/completions`,
  `/tools`, `/status`, `/agent/journal`, `/shared`, `/jobs`).
- L'onglet **Code** reste coderr (`:8787`), inchangé ; l'app coderr reste utilisable
  seule.

## 4. Ce qui change / ce qui ne change pas

**Change** : une seule boucle d'agent côté serveur, un seul registre d'outils, un
seul journal (`agent_events`), une seule file prioritaire (`jobs` + file moteur).

**Ne change pas** : le code des 4 apps, leurs interfaces, leurs routes, leurs
verrous. Aucun `.gguf`, aucun binaire llama.cpp touché.

## 5. Règles de l'orchestrateur

1. Vérifier qu'un modèle est chargé avant de démarrer (`GET :8080/api/status`) ;
   sinon charger le modèle par défaut (`POST :8080/api/load`) ou renvoyer
   « aucun modèle chargé ».
2. Une tâche impossible ne bloque pas les suivantes (statut `blocked` après 3 échecs).
3. Pause/Stop sont coopératifs : vérifiés entre deux itérations et entre deux tâches.
4. Toute action longue devient un **job** (`POST /jobs`) avec progression et
   annulation réelles.
5. Ne jamais renvoyer de valeur simulée : une erreur explicite est toujours
   préférable à une fausse réussite.


## 6. Agent réalisateur (DirectorAgent) — historique

> Le point d'entrée courant est `chef.py` (planification + workflow persistant).
> `DirectorAgent` reste une brique d'analyse d'intention et ses routes
> `/agent/intent` restent servies ; il n'est plus le seul décideur.

`gateway/agent/director.py` permet, à partir d'un message utilisateur :

1. **Détecte l'intention** via `IntentAgent` : style (texte, voix, vidéo h/v, code, recherche, autre), avec au maximum une question de clarification
2. **Décide de la workflow complète** : outils en chaîne, paramètres, format de sortie
3. **Liste les outils nécessaires** selon le style détecté, avec paramètres types
4. **Propose les styles vidéo** depuis le catalogue (horizontale 16:9, verticale 9:16, Full HD, 4K)
5. **Construit une tâche** pour `TaskFlow` ou l'orchestrateur, avec `titre`, `objectif`, `workflow_étapes`, `style_confidence`
6. **Retourne un plan d'action complet** utilisable immédiatement

**Endpoints associés** (tous dans la gateway `:8000`) :

- `POST /agent/intent` — entrée principale : `{"message": "..."}` → renvoie style, titre, objectif, workflow_étapes, catalogue vidéo, taskflow_task
- `GET/POST /llm/switches` — interrupteurs local/cloud
- `GET /llm` — vue complète configuration
- `POST /llm/order` — permute ordre d'essai
- `POST /llm/routes` — table de routage par action
- `GET/POST /services/...` — contrôle des services (démarrage, arrêt, redémarrage)

**Exemples de comportement** :

| Message utilisateur | Style détecté | Workflow décidé |
|---|---|---|
| "Fais une vidéo sur l'IA" | `video_v` | Monter vidéo 9:16 + exporter MP4 1080p |
| "Écrit une fonction Python" | `code` | Générer code Python + tester |
| "Recherche modèles LLM" | `recherche` | Web search + résumer |
| "Dis-moi une blague" | `texte` (après question) | "Voulais-tu une réponse texte, une vidéo, du code ou autre chose ?" |
| "Fais quelque chose" | `texte` (après question) | Même question de clarification |

**Impact sur l'architecture** (AGENTS.md) :

- Le chef d'orchestre (`chef.py`) est le **point d'entrée courant** pour une demande impliquant planification, format de sortie ou sélection d'outils.
- `DirectorAgent` fournit l'analyse d'intention et le plan d'action ; il est appelé par les routes historiques, sans concurrencer le workflow persistant.
- Tous les décideurs convergent vers `gateway/llm_hub.py` pour les interrupteurs et le routage.
- Le portail expose **Discussion / Historique / Capacités / Intégrations** ; le pilotage LLM et services reste accessible par les routes existantes.

**Fichiers modifiés** (non exhaustifs) :

- `gateway/agent/director.py` — Nouveau (créé dans le cadre de cette enhancement)
- `gateway/agent/intent.py` — Nouveau (créé dans le cadre de cette enhancement)
- `gateway/llm_hub.py` — Modifié (Phase A : hub unique)
- `pc_app/taskflow.py` — Modifié (prompt `_PLAN_PROMPT` enrichi)
- `gateway/server.py` — Modifié (nouveaux endpoints, façade hub)
- `portal/index.html` — Modifié (vues Discussion / Historique / Capacités / Intégrations, FR/EN/AR, upload multiple, suivi d'exécution)

**Aucun binaire, aucun .gguf, aucun modèle llama.cpp n'est touché.** Seule la logique de décision a été centralisée et déplacée dans des fichiers Python explicites, avec journalisation et erreurs explicites partout.


## 7. Pipeline « thème → vidéo » du studio (Option A — logique MoneyPrinterTurbo)

> Établi le 2026-11-27. Documentation détaillée (étapes, entrées, routes, exemples) :
> `youtube/youtube_clipper/ARCHITECTURE.md` § 12.

**Décision** : fondre MoneyPrinterTurbo (https://github.com/harry0703/MoneyPrinterTurbo, **MIT**)
dans le studio vidéo local (`youtube/youtube_clipper`, port 3000) **sans l'installer à côté** :
le repo est cloné en lecture seule dans `youtube/MoneyPrinterTurbo-ref/` (jamais exécuté,
aucune dépendance pip, aucun Streamlit, aucun fichier MPT modifié). Seule la logique est
réimplémentée dans le studio.

**Ce qui a été ajouté (Option A)** :

- `youtube/youtube_clipper/server-node/pipeline.ts` — nouveau module :
  `planScript`/`buildPlan` (script LLM découpé en scènes + mots-clés de recherche
  + métadonnées de publication en JSON), `startPlan` (aperçu sans rendu) et `startRun`
  (run complet : script → voix → matière → projet → rendu → publication optionnelle).
- `youtube/youtube_clipper/server.ts` — nouvelles routes enregistrées :
  `POST /api/pipeline/plan`, `POST /api/pipeline/run`, `GET /api/pipeline/:jobId`,
  `POST /api/pipeline/:jobId/cancel`, `GET /api/pipeline/:jobId/file`,
  `GET /api/pipeline/:jobId/srt`.
- `youtube/youtube_clipper/ARCHITECTURE.md` — § 12 + ligne des routes (§ 10) +
  entrée `pipeline.ts` dans l'arborescence (§ 3).

**Réutilisation stricte des briques existantes** (aucun nouveau moteur) :

| Étape | Brique appelée |
|---|---|
| Script + métadonnées | `server-node/agent/llm.ts:chatCompletion` via `settings.llmConfig()` (local / Gemini / Groq) + `agent/proposals.ts:validateCopywriting` |
| Voix & sous-titres | `tts.ts:synthesize` (Piper/Kokoro **locaux**) + `alignment.ts:alignScriptDetailed` (whisper.cpp local) + `captions.ts:wrapWords` |
| Matière & musique | `stock.ts:searchStock` + `importStockUrl` (Pexels/Pixabay/Unsplash/NASA/Archive/Freesound) |
| Montage | `library.ts:getProject` (modèles `recit-cinematique` / `citation-horizontale`) + `validation.ts` + `agent/actions.ts:saveProjectFile` |
| Export & livraison | `render.ts:renderProjectToMp4` + `delivery.ts:srtFromProject` |
| Publication | `publish.ts:uploadVideo` (option `publish`, échec rapporté `publish.ok:false`, jamais masqué) |
| Jobs & garde-fous | `jobs.ts:createJob`, `budgets.ts` (`autopilot_runs`, `exports`, `llm_calls`, arrêt global), `logger.ts:logAgentEvent` |

**Règles AGENTS.md respectées** : TTS/STT 100 % locaux (aucun Edge/Azure/ElevenLabs,
aucun téléchargement de voix automatique) ; LLM local ou cloud selon la configuration du
studio, sinon `409` explicite ; étape longue = job avec progression et annulation réelles ;
aucune valeur simulée (une source absente fait `skipped` avec la raison, pas un faux succès) ;
aucune nouvelle dépendance.

**État vérifié le 2026-11-27** : le studio a été redémarré (`npm run dev`, :3000) et sert
les routes. `POST /api/pipeline/plan` a produit un vrai plan (job `e69fef8f5764`,
3 scènes, LLM Gemini). `npx tsc --noEmit -p tsconfig.server.json` ne remonte aucune
erreur dans `pipeline.ts` ni les routes ajoutées (erreurs restantes d'`autopilot.ts`,
`media-strategy.ts`, `tts.ts`, `server.ts:719` = préexistantes).

**Pont gateway → studio** (adaptateur mince ; une correction de bug ciblée dans `pipeline.ts`) :

- Capacité `video_pipeline` (158e du registre) : `action=plan` ou `action=run`,
  sujet/script, langue, format, scènes, voix, stock, musique, modèle ;
  `publish` reste **false par défaut** et n'est transmis que si explicitement `true`.
- Route `POST :8000/video/pipeline` : lance le job studio, attend la fin, vérifie que
  le MP4 existe réellement (`Path.is_file()`) avant de répondre `ok:true` ; sinon
  renvoie l'erreur du studio telle quelle.
- Test réel du pont : `POST /video/pipeline` avec un script fourni → `ok:true`,
  job `bf74668346b3`, 3 scènes, aucune publication.
- **Rendu complet vérifié** : job `44b1386650cf`, MP4 H.264/AAC 1080x1920,
  8,7 s, 6 701 417 octets, piste audio réelle, 3/3 scènes illustrées, sous-titres
  générés (6), publication `skipped`. Preuve ffprobe. Le planificateur choisit
  désormais `video_pipeline` pour une demande vidéo (test `/chef/plan`), avec
  repli `video_faceless`.
- **Bug corrigé dans le studio** : `startRun` passait l'entrée normalisée
  (`voiceId`) à `assertVoiceReady` qui ne lisait que `voice_id`, d'où un 409
  « fr_FR-gilles-low non installée » malgré une voix explicite. `assertVoiceReady`
  accepte maintenant les deux champs.

---

## 8. Intégration de 7 repositories complémentaires (2026-11-27)

> Ajout de 7 apps tierces dans `E:\my full app\integrations\`, chacune connectable
> à la gateway (port 8000) via `LLM_BASE_URL` et utilisables comme outils par
> l'agent principal.

**Decision** : intégrer 7 repositories téléchargés dans `/app/a integrer` sans
les modifier substantiellement ; chaque app reçoit un serveur minire (`server.py`
ou `server.js`) qui expose 4 routes API standards (`/status`, `/jobs`, `/create`,
`/health`) et lit `LLM_BASE_URL` depuis l'environnement.

| Répo | Type | Port | Routes exposées |
|---|---|---|---|
| `ai-employees-main` | Node.js (kit Claude Code) | 3003 | `/api/ai-employees/status`, `/jobs`, `/create`, `/health` |
| `artemis-job-agent-main` | Python FastAPI | 3004 | `/api/artemis-job-agent/status`, `/jobs`, `/create`, `/health` |
| `infinite-bookshelf-main` | Python (Streamlit) | 3005 | `/api/infinite-bookshelf/status`, `/jobs`, `/create`, `/health` |
| `Marketing-Agent-OS-main` | Python (multi-scripts) | 3006 | `/api/Marketing-Agent-OS/status`, `/jobs`, `/create`, `/health` |
| `OpenMAIC-main` | Node.js/TypeScript | 3007 | `/api/OpenMAIC/status`, `/jobs`, `/create`, `/health` |
| `OpenOutreach-main` | Python | 3008 | `/api/OpenOutreach/status`, `/jobs`, `/create`, `/health` |
| `superpowers-main` | Node.js | 3009 | `/api/superpowers/status`, `/jobs`, `/create`, `/health` |

**Configuration** :

- Chaque app lit `LLM_BASE_URL` (défaut `http://127.0.0.1:8000`)
- Ports 3003-3009 déclarés dans `config.yaml` sous `integration_apps:`
- Le lanceur canonique est `launcher.py` (il n'existe pas de `start_all.py`
  ni de `start_all.bot` dans le dépôt)
- Tout fichier produit dans `shared/<nom_app>` (convention système)

**État réel vérifié le 2026-11-28 (correction après audit)** :

- 7 wrappers minimaux existent bien : `integrations/<nom>/server.py` (6 apps)
  ou `server.js` (superpowers). Un huitième, `integrations/embeddings-main/server.py`,
  existe mais n'est pas déclaré dans `config.yaml`.
- Ces wrappers sont des **squelettes de démonstration**, pas les vraies apps :
  `ai-employees /chat` renvoie `simulation:true`, `superpowers /execute` renvoie
  une chaîne d'exécution factice, et les routes `/health`, `/status`, `/jobs`,
  `/create` sont incomplètes selon les dépôts.
- Les 7 entrées `integration_apps` sont donc `enabled: false`. Aucun port
  3003–3009 n'est servi et aucune n'est exposée dans `/services` ni appelable
  par l'agent.
- Ne les activer qu'après un test réel de `/health`, `/status`, `/jobs` et
  `/create` sans champ `simulation:true`, puis branchement explicite dans le
  registre des capacités.

**Aucun binaire, aucun .gguf, aucun modèle llama.cpp n'est touché.**


## 7. Pipeline « thème → vidéo » du studio (Option A — logique MoneyPrinterTurbo)

> Établi le 2026-11-27. Documentation détaillée (étapes, entrées, routes, exemples) :
> `youtube/youtube_clipper/ARCHITECTURE.md` § 12.

**Décision** : fondre MoneyPrinterTurbo (https://github.com/harry0703/MoneyPrinterTurbo, **MIT**)
dans le studio vidéo local (`youtube/youtube_clipper`, port 3000) **sans l'installer à côté** :
le repo est cloné en lecture seule dans `youtube/MoneyPrinterTurbo-ref/` (jamais exécuté,
aucune dépendance pip, aucun Streamlit, aucun fichier MPT modifié). Seule la logique est
réimplémentée dans le studio.

**Ce qui a été ajouté (Option A)** :

- `youtube/youtube_clipper/server-node/pipeline.ts` — nouveau module :
  `planScript`/`buildPlan` (script LLM découpé en scènes + mots-clés de recherche
  + métadonnées de publication en JSON), `startPlan` (aperçu sans rendu) et `startRun`
  (run complet : script → voix → matière → projet → rendu → publication optionnelle).
- `youtube/youtube_clipper/server.ts` — nouvelles routes enregistrées :
  `POST /api/pipeline/plan`, `POST /api/pipeline/run`, `GET /api/pipeline/:jobId`,
  `POST /api/pipeline/:jobId/cancel`, `GET /api/pipeline/:jobId/file`,
  `GET /api/pipeline/:jobId/srt`.
- `youtube/youtube_clipper/ARCHITECTURE.md` — § 12 + ligne des routes (§ 10) +
  entrée `pipeline.ts` dans l'arborescence (§ 3).

**Réutilisation stricte des briques existantes** (aucun nouveau moteur) :

| Étape | Brique appelée |
|---|---|
| Script + métadonnées | `server-node/agent/llm.ts:chatCompletion` via `settings.llmConfig()` (local / Gemini / Groq) + `agent/proposals.ts:validateCopywriting` |
| Voix & sous-titres | `tts.ts:synthesize` (Piper/Kokoro **locaux**) + `alignment.ts:alignScriptDetailed` (whisper.cpp local) + `captions.ts:wrapWords` |
| Matière & musique | `stock.ts:searchStock` + `importStockUrl` (Pexels/Pixabay/Unsplash/NASA/Archive/Freesound) |
| Montage | `library.ts:getProject` (modèles `recit-cinematique` / `citation-horizontale`) + `validation.ts` + `agent/actions.ts:saveProjectFile` |
| Export & livraison | `render.ts:renderProjectToMp4` + `delivery.ts:srtFromProject` |
| Publication | `publish.ts:uploadVideo` (option `publish`, échec rapporté `publish.ok:false`, jamais masqué) |
| Jobs & garde-fous | `jobs.ts:createJob`, `budgets.ts` (`autopilot_runs`, `exports`, `llm_calls`, arrêt global), `logger.ts:logAgentEvent` |

**Règles AGENTS.md respectées** : TTS/STT 100 % locaux (aucun Edge/Azure/ElevenLabs,
aucun téléchargement de voix automatique) ; LLM local ou cloud selon la configuration du
studio, sinon `409` explicite ; étape longue = job avec progression et annulation réelles ;
aucune valeur simulée (une source absente fait `skipped` avec la raison, pas un faux succès) ;
aucune nouvelle dépendance.

**État vérifié le 2026-11-27** : le studio a été redémarré (`npm run dev`, :3000) et sert
les routes. `POST /api/pipeline/plan` a produit un vrai plan (job `e69fef8f5764`,
3 scènes, LLM Gemini). `npx tsc --noEmit -p tsconfig.server.json` ne remonte aucune
erreur dans `pipeline.ts` ni les routes ajoutées (erreurs restantes d'`autopilot.ts`,
`media-strategy.ts`, `tts.ts`, `server.ts:719` = préexistantes).

**Pont gateway → studio** (adaptateur mince ; une correction de bug ciblée dans `pipeline.ts`) :

- Capacité `video_pipeline` (158e du registre) : `action=plan` ou `action=run`,
  sujet/script, langue, format, scènes, voix, stock, musique, modèle ;
  `publish` reste **false par défaut** et n'est transmis que si explicitement `true`.
- Route `POST :8000/video/pipeline` : lance le job studio, attend la fin, vérifie que
  le MP4 existe réellement (`Path.is_file()`) avant de répondre `ok:true` ; sinon
  renvoie l'erreur du studio telle quelle.
- Test réel du pont : `POST /video/pipeline` avec un script fourni → `ok:true`,
  job `bf74668346b3`, 3 scènes, aucune publication.
- **Rendu complet vérifié** : job `44b1386650cf`, MP4 H.264/AAC 1080x1920,
  8,7 s, 6 701 417 octets, piste audio réelle, 3/3 scènes illustrées, sous-titres
  générés (6), publication `skipped`. Preuve ffprobe. Le planificateur choisit
  désormais `video_pipeline` pour une demande vidéo (test `/chef/plan`), avec
  repli `video_faceless`.
- **Bug corrigé dans le studio** : `startRun` passait l'entrée normalisée
  (`voiceId`) à `assertVoiceReady` qui ne lisait que `voice_id`, d'où un 409
  « fr_FR-gilles-low non installée » malgré une voix explicite. `assertVoiceReady`
  accepte maintenant les deux champs.

---

## 9. HARNESS — moteurs computer-use (browser + bureau Windows)

> Établi le 2026-12-01. Détail et preuves : `HARNESS_PHASE3_STATUS.md` et
> `HARNESS_PHASE4_STATUS.md`. Transition Phase 4 : `HARNESS_PHASE4_TRANSITION.md`.

**Décision** : les capacité « computer use » vivent dans `gateway/harness/` et
sont exposées au registre d'outils unique (aucun second agent, aucune seconde
boucle). `_execute_tool_impl` route vers `harness_tools.execute(...)` via
`asyncio.to_thread`, avec `mission_id = namespace` pour l'isolation.

**Composants** :

- `harness/runtime.py` — porte d'exécution unique, politique, routage, statut.
- `harness/events.py` — journal SQLite `runtime/harness.db` (événements,
  approbations, artefacts avec SHA-256).
- `harness/policies.py` — blocages durs (hôtes internes, extensions exécutables,
  commandes destructrices) + jetons d'approbation à usage unique liés à
  outil + mission + hachage exact des arguments.
- `harness/computer/browser/` — Playwright async sur boucle dédiée : sessions
  isolées par mission (6 max), navigation, observation DOM, interaction,
  téléchargements approuvés, captures.
- `harness/computer/desktop/` — Windows UI Automation (`uiautomation`) :
  fenêtres, arbre de contrôles, écriture `ValuePattern`, clics structurés,
  clavier Unicode, captures, gestion des dialogues, sessions par mission.
- `harness/computer/system/` — **Phase 4** : workspace isolé par mission
  (`runtime/harness/workspaces/<mission_id>/`), écriture/lecture confinées,
  exécution `subprocess` `shell=False` + argv explicite, environnement sur
  liste blanche, timeout dur, arrêt de l'arbre de processus, quotas
  RAM/CPU/disque/sortie, historique `runs.jsonl`. 8 outils : `system_status`,
  `system_workspace`, `system_write_file`, `system_read_file`,
  `system_list_files`, `system_run`, `system_runs`, `system_kill`.

**Règles** :

1. Une action qui modifie l'état (clic, frappe, fermeture, lancement hors liste
   blanche, téléchargement, écriture de fichier système, exécution de commande)
   exige une approbation humaine (`harness_approve` puis `approval_token`), en
   plus de la porte ACOS existante.
2. `system_run` et `system_kill` exigent **en plus** une décision ACOS déjà
   approuvée (`acos_request_id`) : `harness_approve` refuse d'émettre le jeton
   sans elle, et `/tools/run` exige la décision (`approval_request_id`) et le
   jeton ensemble. Aucun auto-approbation possible.
3. Chaque action renvoie une **observation post-action** et un champ `verified`.
4. `desktop_close_session` ne termine que les PIDs lancés par la mission ;
   `system_kill` refuse tout PID non possédé par la mission.
5. Agent S n'est pas le moteur principal : il exigerait un VLM cloud ou un
   modèle local lourd, contraires aux contraintes (MX130 2 Go, zéro API payante).
6. L'isolation du System Engine est « répertoire + environnement + quotas »,
   **pas** une sandbox noyau : le programme garde les droits Windows du compte
   de la gateway. Le dire tel quel dans toute réponse.
7. Une étape longue (Phase 5+) ne démarre pas avant que les 8 critères
   d'acceptation Phase 4 soient re-mesurés (`HARNESS_PHASE4_STATUS.md` §3).

**Routes** : `/harness/status`, `/harness/tools`, `/harness/events`,
`/harness/sessions`, `/harness/verify`, `/harness/recover`, `/harness/approve`.

---

## 10. Boucle revenu, blog et vidéo pro (2026-12-02)

> Décision : le mandat « gagne de l'argent » n'est pas un outil magique, c'est une
> **boucle mesurable** branchée dans le registre unique. Aucun second agent, aucun
> service payant, aucun compte tiers autre que ceux de l'utilisateur.

**Modules ajoutés** :

- `gateway/agent/revenue.py` — SQLite (`ventures`, `profile`, `opportunities`,
  `proposals`, `revenues`, `scans`), scoring déterministe, détection de risque,
  rédaction de propositions à partir du profil vérifié, rapport de revenu, revue
  hebdomadaire avec règle d'arrêt, scan Playwright de pages publiques (avec
  `storage_state` pour un compte déjà connecté).
- `gateway/agent/revenue_tools.py` — 14 outils : `revenue_status`,
  `venture_create`, `profile_set`, `profile_get`, `opportunity_scan`,
  `opportunity_add`, `opportunity_list`, `opportunity_update`, `proposal_draft`,
  `proposal_list`, `proposal_mark_sent`, `revenue_record`, `revenue_report`,
  `venture_review`.
- `gateway/agent/blog.py` — adaptateurs réels WordPress REST (Application
  Password), Ghost Admin API (JWT HS256 signé localement) et webhook signé ;
  brouillon par défaut.
- `gateway/agent/blog_tools.py` — `blog_status`, `blog_post`, `blog_posts` ;
  `status="publish"` exige une décision humaine approuvée pour l'outil et les
  arguments exacts (fenêtre 900 s).
- `gateway/agent/video_pro_tools.py` — `video_brief`, `video_produce`,
  `video_verify`, `video_frame` : brief LLM, production complète par le studio
  connecté (:3000), dossier de production (manifeste, brief, SRT, SHA-256),
  contrôle ffprobe, extraction de miniature. Relance unique sur panne
  transitoire Chromium/Remotion, nom d'export unique (le studio refuse d'écraser).
- Câblage : `TOOL_REGISTRY` (`revenue`, `blog`, `video_pro`), dispatch
  `_execute_tool_impl`, `CORE_TOOLS`, `_TASK_CORE`, groupe `revenue` de
  `tool_router.py`, catégorie `business` et 17 entrées `TOOL_META`.
- Planificateur : catégorie `business` détectée (missions, propositions,
  encaissements, blog) et branchée sur les outils réels ; une vidéo demandée
  « pro » part sur `video_produce` (repli `video_pipeline`).

**Preuves réelles** :

- `runtime/proofs/revenue_proof.json` — 17/17 : registre (17 outils), mandat,
  profil, opportunité notée 80.0, proposition (aucune expérience inventée),
  envoi humain, encaissement 200 EUR, rapport, revue, brouillon reçu par un blog
  local, publication sans décision refusée (403 + demande), décision approuvée,
  publication reçue, rejeu refusé. Le faux blog a réellement reçu les deux
  payloads (`draft` puis `publish`).
- `runtime/proofs/video_pro_proof.json` — 10/10 : brief LLM sans rendu, MP4
  `preuve-video-pro-075025.mp4` H.264/AAC 1080x1920, 17,4 s, audio réel,
  SHA-256 `6434e813…f6dcf` identique au manifeste, SRT + brief présents,
  miniature PNG extraite.
- Dossier : `shared/video/pro/20261202-075211-preuve-video-pro/` (manifeste,
  brief, sous-titres). Le studio reste la seule app qui rend les MP4.

**Limites dites franchement** :

- `opportunity_scan` lit les liens et leur contexte visible d'une page publique ;
  il ne remplit pas les détails d'une offre et ne contourne aucun anti-bot.
- Aucun envoi automatique de proposition : `proposal_mark_sent` enregistre un
  envoi humain. Aucun connecteur de paiement/analytics pour l'instant :
  `revenue_record` enregistre un encaissement constaté.
- La publication d'article et la publication vidéo restent des actes externes
  soumis à décision humaine ; le brouillon, lui, est libre.
- La preuve blog utilise un récepteur webhook local, pas le site réel de
  l'utilisateur : brancher `BLOG_PROVIDER`/`BLOG_*` sur son WordPress ou Ghost
  reste une configuration à faire.
- L'isolation du System Engine reste « répertoire + environnement + quotas »,
  pas une sandbox noyau (inchangé).
