# Full-App — Système local unifié piloté par LLM

> **Un seul agent, une seule boucle, une seule gateway.** Un portail local qui
> pilote des applications réelles (chat, code, PDF, vidéo, recherche, réseaux
> sociaux) par un orchestrateur unique, avec **158 capacités**, des jobs
> annulables, et **zéro API payante obligatoire** : les modèles tournent en
> local (llama.cpp), le cloud reste un secours optionnel.

- 🧠 **Orchestrateur unique** : `gateway/agent/chef.py` planifie et exécute des workflows persistants
- 🔌 **158 capacités** exposées à l'agent (78 HTTP, 78 outils Python, 2 connecteurs)
- 🖥️ **Computer-use** : navigateur (Playwright) + bureau Windows (UI Automation) sous approbation humaine
- 💰 **Boucle revenu** : opportunités, propositions, encaissements, blog et vidéo « pro » — sans envoi automatique
- 🎬 **Studio vidéo** : thème → script → voix → montage → MP4, entièrement local (TTS/STT locaux)
- 🔒 **Aucun secret dans le dépôt** : les clés vivent dans `.env` / le coffre vault, jamais en git

**Démarrage canonique** : `start.bat` → `status.bat` → `stop.bat`.

---

## Table des matières

1. [Architecture](#architecture)
2. [Applications intégrées](#applications-intégrées)
3. [Prérequis](#prérequis)
4. [Démarrage rapide](#démarrage-rapide)
5. [Configuration et secrets](#configuration-et-secrets)
6. [Le portail](#le-portail)
7. [L'agent orchestrateur](#lagent-orchestrateur)
8. [API principale](#api-principale)
9. [Systèmes avancés](#systèmes-avancés)
10. [Intégrations tierces](#intégrations-tierces)
11. [Tests](#tests)
12. [Arborescence](#arborescence)
13. [Ce qui n'est jamais dans ce dépôt](#ce-qui-nest-jamais-dans-ce-dépôt)
14. [Documentation](#documentation)
15. [Limites connues](#limites-connues)

---

## Architecture

```
                        ┌─────────────────────────────────────┐
   Portail (:8000) ───▶ │  gateway (FastAPI, port 8000)       │
   Discussion /         │   ├─ agent/chef.py  (orchestrateur) │
   Historique /         │   ├─ agent/planner.py (étapes)      │
   Capacités /          │   ├─ agent/workflow.py (SQLite)     │
   Intégrations         │   ├─ registre : 158 capacités       │
                        │   └─ file prioritaire + jobs        │
                        └──────────────┬──────────────────────┘
                                       │ appels HTTP réels
      ┌───────────────┬────────────────┼───────────────┬─────────────────┐
      ▼               ▼                ▼               ▼                 ▼
 pc_app :8080    coderr :8787     studio :3000    pdfsurgeon :5100   shared/
 chat + recherche  agent de code   vidéo Remotion   édition/OCR PDF   fichiers
 deep_research     (rôle plan/     TTS Piper/       pdf_extract       (PDF, vidéo,
 taskflow          build/general)  Kokoro local                     docs, code)
 aider_edit
      │
      ▼
 llama-server :8900 (moteur local, --jinja)  ←  FreeLLMAPI :3001  ←  RAG (embeddings)
```

**Règle d'or** : les 4 apps existantes restent intactes et indépendantes ; elles
deviennent des *outils nommés* de l'orchestrateur (`deep_research`, `taskflow`,
`code_agent`, `aider_edit`) sans perdre leurs interfaces ni leurs verrous.

## Applications intégrées

| App | Port | Rôle | Interface |
|---|---|---|---|
| **gateway** | 8000 | Orchestrateur, file prioritaire, portail, API OpenAI-compatible | `POST /v1/chat/completions`, `/chef/run`, `/capabilities` |
| **llama-server** | 8900 | Moteur LLM local (fichiers `.gguf`, jamais versionnés) | `--jinja` pour le function calling |
| **FreeLLMAPI** | 3001 | Routeur de providers : local + cloud, clés chiffrées | OpenAI-compatible |
| **pc_app** | 8080 | Chat, recherche web, PDF, OSINT, taskflow, deep research | `POST /api/agent`, `/api/tasks`, `/api/research` |
| **coderr** | 8787 | Agent de code (rôles plan / build / général, validation humaine) | `POST /api/run`, `/api/chat` |
| **studio vidéo** | 3000 | Pipeline thème → vidéo (Remotion + Whisper.cpp + TTS local) | `POST /api/pipeline/run` |
| **pdfsurgeon** | 5100 | Édition, OCR arabe, fusion, annotation de PDF | `POST /api/...` |
| **Chat2API** | 8082 | Passerelle Electron vers les interfaces de chat | `GET /health` |
| **Postiz** | 8002 | Programmation de posts réseaux sociaux | `POST /api/...` |
| **Miniverse** | 4321 | Visualisation | `GET /` |
| **RAG** | auto | Index sémantique SQLite (FTS5 + embeddings) | interne à la gateway |
| **Intégrations** | 3003–3009 | 7 apps tierces (désactivées par défaut, voir plus bas) | `/api/<nom>/status` |

## Prérequis

- **Windows** (les moteurs desktop/UIA et le lanceur sont Windows)
- **Python 3.11+** avec : `pip install pyyaml requests psutil fastapi uvicorn httpx`
- **Node.js** pour le studio vidéo (déjà embarqué dans `youtube/_tools/node/`)
- **Un modèle `.gguf`** : aucun modèle n'est inclus dans ce dépôt (règle :
  ne jamais déplacer les `.gguf` ni llama.cpp). Place-les selon `config.yaml`
  et `pc_app/config.json`.

## Démarrage rapide

```bat
:: 1. dépendances Python
pip install pyyaml requests psutil fastapi uvicorn httpx

:: 2. démarrer tout (llm → embeddings → freellm → gateway → apps → rag)
start.bat

:: 3. vérifier l'état
status.bat

:: 4. ouvrir le portail
start http://127.0.0.1:8000

:: 5. arrêter proprement
stop.bat
```

Services individuels :

```bat
python launcher.py start --only gateway,pc_app
python launcher.py status
python launcher.py restart --only gateway
python launcher.py install-boot        :: démarrage avec Windows (optionnel)
```

Superviseur externe (relance la gateway si elle crash) :

```bat
python supervisor.py --only gateway     :: défaut : gateway + studio
python supervisor.py --once --dry-run   :: diagnostic, aucune action
```

## Configuration et secrets

- **`config.yaml`** — source de vérité unique : ports, modèles, routage LLM,
  timeouts, budgets. Les secrets y sont référencés par **nom de variable
  d'environnement** (`api_key_env: "FREELLM_API_KEY"`), jamais par valeur.
- **`.env`** — clés réelles (Google Maps, providers cloud…). **Ignoré par git.**
- **Coffre local** — clés providers chiffrées dans `freellmapi/data/` et le
  vault de la gateway (`gateway/agent/vault.py`). Jamais versionnés.
- **Politique du dépôt** (voir `.gitignore`) : `.env`, `*.gguf`, bases `*.db`,
  `runtime/`, `shared/` (sauf `shared/ui/`), logs, venv, espaces de travail.

Pour ajouter une clé sans la révéler : le portail, onglet **Intégrations**,
champs groupés, valeurs masquées, rotation possible.

## Le portail

`http://127.0.0.1:8000` — quatre vues :

- **Discussion** — conversation avec l'agent, suivi d'exécution en direct
  (étapes, événements, annuler/reprendre, artefacts téléchargeables)
- **Historique** — runs passés, workflows persistants, sauvegardes
- **Capacités** — les 158 capacités, recherche, stats configurées/manquantes
- **Intégrations** — clés de services, connecteurs HTTP/SSH avec test `dry-run`

Interface FR / EN / AR (avec RTL), responsive jusqu'au mobile, uploads
multiples, reverse proxy `/chat`, `/code`, `/video`, `/pdf`, `/llm`.

## L'agent orchestrateur

Le point d'entrée est `POST /chef/run` :

1. **`Planner.compose()`** transforme la demande en étapes réelles (jamais
   d'outil inventé hors registre ; s'il manque une information, il pose une
   question au lieu de deviner).
2. **`Workflow`** persiste plan, statuts, événements et artefacts en SQLite
   (`gateway/agent.db`) — reprise après crash, pause à la restauration.
3. Chaque étape appelle une **capacité** du registre : HTTP local, outil
   Python, connecteur, ou macro-outil `chef_run` (chaînage).
4. Les erreurs déclenchent le fallback prévu ; **aucune réussite n'est simulée** —
   une source absente produit `skipped` ou `blocked` avec la raison.

**Garde-fous** : validation JSON-schema avant tout effet de bord, timeouts
centrés, idempotence (pas de double effet), détection de boucle d'outils,
plafond d'itérations → statut `blocked` honnête, mémoire interrogée avant
chaque tâche (injectée comme *données*, jamais comme instructions).

Réglages : `config.yaml` → `gateway.tool_timeout_seconds`,
`agent_llm.max_iterations_per_task`, `max_task_seconds`, `temperature`, etc.

## API principale

```bash
# Santé (gateway + moteur)
curl http://127.0.0.1:8000/health

# Liste réelle des modèles (503 explicite si le moteur est absent)
curl http://127.0.0.1:8000/v1/models

# Chat compatible OpenAI (streaming SSE)
curl -N -X POST http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-App-Name: pc_app" \
  -d '{"model":"local","messages":[{"role":"user","content":"Bonjour"}],"stream":true}'

# Lancer un workflow
curl -X POST http://127.0.0.1:8000/chef/run \
  -H "Content-Type: application/json" \
  -d '{"message":"Résume ce PDF et exporte-le"}'

# Suivre, annuler, reprendre
curl http://127.0.0.1:8000/chef/jobs
curl -X POST http://127.0.0.1:8000/chef/jobs/<id>/cancel

# Registre de capacités
curl "http://127.0.0.1:8000/capabilities?query=video"
```

Sécurité locale : CORS limité à `127.0.0.1:8000` ; jeton optionnel
`GATEWAY_LOCAL_TOKEN` (en-tête `X-Gateway-Token` pour toute requête non-GET).

## Systèmes avancés

### Computer-use (harness)

`gateway/harness/` — capacités « ordinateur » exposées au même registre :

- **Navigateur** (Playwright async) : sessions isolées par mission, navigation,
  observation DOM, téléchargements approuvés, captures.
- **Bureau Windows** (UI Automation) : fenêtres, arbre de contrôles, saisie,
  clics, clavier Unicode, captures.
- **Système** : espace de travail isolé par mission, exécution `subprocess`
  sans shell, environnement sur liste blanche, quotas RAM/CPU/disque.

**Toute action qui modifie l'état exige une approbation humaine**
(`harness_approve` → jeton à usage unique) en plus de la politique ACOS.
Chaque action renvoie une observation post-action et un champ `verified`.
Détails : `HARNESS_PHASE3_STATUS.md`, `HARNESS_PHASE4_STATUS.md`.

### Boucle revenu, blog, vidéo pro

`gateway/agent/revenue.py` + `blog.py` + `video_pro_tools.py` — une boucle
**mesurable**, pas un outil magique :

- **14 outils revenu** : mandat, profil vérifié, scan d'opportunités (pages
  publiques, sans contournement d'anti-bot), scoring déterministe, propositions
  rédigées à partir du profil, encaissements, rapport, revue hebdomadaire.
- **Blog** : WordPress REST / Ghost Admin / webhook signé — **brouillon par
  défaut** ; `status="publish"` exige une décision humaine approuvée.
- **Vidéo pro** : brief LLM → production studio → dossier de preuve (manifeste,
  SHA-256, ffprobe) → miniature. Relance unique sur panne transitoire.

Aucun envoi automatique de proposition, de publication ni de paiement.

### Pipeline vidéo « thème → vidéo »

`youtube/youtube_clipper` (studio, port 3000) — logique MoneyPrinterTurbo
**réimplémentée** (MIT, repo de référence en lecture seule, jamais exécuté) :

script LLM → voix TTS **locale** (Piper/Kokoro) → sous-titres (whisper.cpp
local) → matière libre (Pexels/Pixabay/NASA/…) → montage (Remotion) → MP4 →
publication optionnelle (`publish: false` par défaut, échec rapporté, jamais
masqué). Passerelle gateway : `POST :8000/video/pipeline`.

## Intégrations tierces

Sept apps de `integrations/` (chaque mini-serveur expose `/status`, `/jobs`,
`/create`, `/health` et lit `LLM_BASE_URL`) :

`ai-employees` (:3003) · `artemis-job-agent` (:3004) · `infinite-bookshelf`
(:3005) · `Marketing-Agent-OS` (:3006) · `OpenMAIC` (:3007) · `OpenOutreach`
(:3008) · `superpowers` (:3009)

> ⚠️ **Toutes sont `enabled: false`** dans `config.yaml` : les wrappers actuels
> sont des squelettes de démonstration (certaines routes renvoient
> `simulation: true`). Ne les activer qu'après test réel de leurs 4 routes,
> puis branchement explicite dans le registre des capacités.

## Tests

```bat
python -m pytest smoke -q          :: suite rapide (~15 s)
python tests/tool_guard_check.py   :: 38 contrôles garde-fous outils
python tests/agent_durable_check.py:: 14 contrôles runs durables
python tests/scheduler_check.py    :: 34 contrôles planification
python tests/memory_check.py       :: 25 contrôles mémoire
python tests/benchmark_50.py       :: benchmark 50 tâches (rapport JSON)
```

Aucun succès simulé : chaque scénario vérifie l'artefact réel ou la réponse
finale. Les anciens tests archivés (tag `archive-tests`) ne sont pas relancés.

## Arborescence

```
full-app/
├── launcher.py / start.bat / stop.bat / status.bat   # démarrage canonique
├── supervisor.py                                     # watchdog externe
├── config.yaml                                       # source de vérité
├── gateway/                                          # :8000 — le cœur
│   ├── server.py            # FastAPI, portail, API OpenAI, jobs
│   ├── agent/               # chef, planner, workflow, 158 capacités
│   │   ├── revenue.py / blog.py / video_pro_tools.py # boucle argent
│   │   └── vault.py / permissions.py / acos.py       # sécurité
│   └── harness/             # computer-use : browser / desktop / system
├── pc_app/                   # :8080 — chat, recherche, PDF, OSINT, taskflow
├── coderr/local-dev-agent/   # :8787 — agent de code (rôles)
├── edit pdf/pdfsurgeon/      # :5100 — édition/OCR PDF (fonts incluses)
├── freellmapi/               # :3001 — routeur providers, coffre chiffré
├── youtube/                  # studio vidéo :3000 + outils node embarqués
├── postiz/                   # :8002 — réseaux sociaux
├── integrations/             # 7 apps tierces (désactivées)
├── manifests/                # description de chaque service (ports, health)
├── portal/                   # index.html du portail
├── shared/                   # espace de travail de l'agent (non versionné
│                             #  sauf shared/ui/ : thèmes)
├── smoke/ + tests/           # tests et benchmarks
└── docs/ + *.md              # documentation (voir section suivante)
```

## Ce qui n'est jamais dans ce dépôt

| Exclu | Raison |
|---|---|
| `.env`, clés, coffres | secrets |
| `*.gguf`, `llama_bin/` | modèles et binaires volumineux (règle du projet) |
| `*.db`, `runtime/`, logs | état et preuves générés |
| `shared/` (sauf `shared/ui/`) | sorties de l'app : vidéos, PDF, documents, benchmarks |
| `pc_app/.aider-venv/`, `.venv`, `node_modules/` | environnements virtuels |
| `pc_app/workspace/`, espaces coderr | fichiers de travail de l'agent |
| `youtube/youtube_clipper/` | dépôt git séparé (historique propre) |
| `app a integrer/` | clones de référence en lecture seule |
| historique git d'auteur | poussé en identité `noreply` (voir `backup-historique-2026-12-23` en local) |

## Documentation

| Fichier | Contenu |
|---|---|
| `AGENTS.md` | **Charte d'architecture** : décisions, inventaire des agents, règles |
| `ETAT_EXECUTION.md` | État courant mesuré (capacités, preuves, chiffres réels) |
| `INVENTAIRE.md` / `CAPACITES.md` | Inventaire des apps et capacités |
| `HARNESS_PHASE*_STATUS.md` | Ordinateur : phases, critères d'acceptation, preuves |
| `youtube/youtube_clipper/ARCHITECTURE.md` | Studio vidéo (§12 : pipeline thème → vidéo) |
| `CONNEXIONS.md` / `INTEGRATION.md` | Branchement des apps et intégrations |
| `KEYS_TODO.md` | Clés restant à obtenir (actions humaines uniquement) |

## Limites connues

- **Windows uniquement** pour le bureau (UI Automation) et le lanceur.
- L'isolation du System Engine est « répertoire + environnement + quotas »,
  **pas** une sandbox noyau : les programmes gardent les droits du compte.
- Les intégrations tierces sont des squelettes désactivés (voir plus haut).
- `youtube/_tools/node/node.exe` (83 Mo) dépasse la taille recommandée par
  GitHub (< 50 Mo) ; acceptable, mais candidat à Git LFS.
- Aucune licence n'est encore attachée au dépôt : ajoutez-en une avant tout
  usage tiers.

---

*Agent local et autonome — transparence d'abord : une absence est dite
« inconnu » ou « échec », jamais comblée. Voir `IDENTITY.md`.*
