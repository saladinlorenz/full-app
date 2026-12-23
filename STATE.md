# STATE.md — état réel mesuré du système

> Établi le 2026-12-03 (bloc 2). Chaque ligne s'appuie sur du code lu et des
> traces réelles ; aucune capacité n'est dite « opérationnelle » sur la seule
> base d'un import ou d'un test unitaire. Statuts utilisés :
> **IMPORTABLE** (le module se charge), **EXÉCUTABLE** (une route/outil l'appelle
> réellement), **VÉRIFIÉ** (une preuve datée existe dans `runtime/proofs/` ou
> `runtime/bench/`).

## 1. Autorité unique (prouvée par le code)

```
Portail ──► POST /chef/run ──► chef.plan() ──► planner.plan()
                                   │              │
                                   │              ├─ tool_index (FTS5 + embeddings) → présélection
                                   │              ├─ registre + schéma → validation stricte
                                   │              └─ _is_underspecified() → UNE question
                                   ▼
                            WorkflowEngine (gateway/agent/workflow.py)
                                   │  état persistant : gateway/jobs.db, mission tasks
                                   │  fin de tâche : evaluation.evaluate() (sans LLM)
                                   ▼
                        outils du registre unique (gateway/server.py
                        _execute_tool_impl) ──► apps locales (:8080, :8787,
                        :5100, :3000…), HARNESS, revenu, blog, vidéo
```

**Faits vérifiés** :

- `gateway/agent/chef.py` importe **uniquement** `planner`, `module_usage`,
  `capabilities.REGISTRY`, `http_caps` et `WorkflowEngine` (lignes 24-28).
  Aucune importation de `brain`, `acos`, `sovereign_core`, `metacognition`,
  `autonomous_loop` ou `research_engine` : ce ne sont pas des décideurs.
- `planner.plan()` est déterministe avant tout LLM : catégories, candidats
  contraints au registre, validation stricte (`_has`), et depuis le
  2026-12-03 une question unique si la demande n'a pas d'objet.
- `workflow.py` persiste l'état (`gateway/jobs.db`) et sert les routes
  `/chef/jobs`, `/chef/jobs/{id}/events`, `/cancel`, `/resume` utilisées par le
  portail (lignes 552-1145 de `portal/index.html`).
- `brain.py` reste servi par les routes historiques `/brain/*` mais n'est **pas**
  sur le chemin `/chef` et n'est **pas** appelé par le portail. Statut : legacy
  hors décision, instrumenté (`module_usage`) pour mesurer s'il sert un jour.
- `acos.py` est sur le chemin d'exécution : `/tools/run` consulte
  `acos.permissions.gate(...)` (server.py:2910). Il est donc **nécessaire**,
  même sans appel LLM.
- `sovereign_core`, `world_model`, `anticipatory_intelligence`,
  `autonomous_goal_system`, `autonomous_loop`, `metacognition`,
  `research_engine`, `genesis`, `environmental_intelligence`,
  `experience_learning` : **aucune référence** depuis `server.py`, `chef.py`,
  `planner.py`, `workflow.py`, `http_caps.py` ou `toolbox.py`. Ils sont classés
  **expérimentaux, désactivés par défaut** (`module_usage.EXPERIMENTAL`),
  activables par `EXPERIMENTAL_MODULES`, jamais supprimés.

## 2. État par composant

| Composant | Statut | Preuve / limite |
|---|---|---|
| Registre unique (`/tools`) | VÉRIFIÉ | 292 outils, un seul dispatch (`_execute_tool_impl`) |
| Index d'outils (`tool_index.py`) | VÉRIFIÉ | 292/292 vecteurs ; self-check `tool_preselect` OK ; `/routing/replay` 20/20 |
| Planificateur (`planner.py`) | VÉRIFIÉ | présélection mesurée 20/20, plan 20/20 ; S6 clarification ; définition → réponse directe |
| Livrables versionnés (`deliverables.py`) | VÉRIFIÉ | S10 : `shared/documents/<stamp>-<slug>/v1.md` + `v2.md` + `versions.json` |
| Auto-évaluation (`evaluation.py`) | EXÉCUTABLE | appelée par `WorkflowEngine._finalize` ; verdict stocké dans `workflows.result` |
| Obstacles + casebook (`obstacles.py`) | VÉRIFIÉ | self-check 6/6 erreurs classées, casebook aller-retour ; base `runtime/obstacles.db` |
| Fabrique d'outils (`tool_factory.py`) | VÉRIFIÉ | outil Python créé + exécuté dans `runtime/agent_sandbox_venv` ; route OpenAPI importée et appelée |
| Bibliothèque de compétences (`skills_tools.py`) | VÉRIFIÉ | self-check : succès 2 → 3 sur une compétence réelle |
| Manuels (`shared/manuals/`) | VÉRIFIÉ | `GET /manuals/document_write` → 1 401 car., SHA-256 `f6a2d96e…` |
| Extraction web (`browse.py`) | VÉRIFIÉ | self-check : titre/table/lien/formulaire/schéma + injection signalée |
| Navigateur dernier recours (`browse_task`) | VÉRIFIÉ | page réelle chargée ; clic sans jeton → `requires_approval` ; hôte interne bloqué |
| Boucle client (`client_loop.py`) | VÉRIFIÉ | self-check : RSS 2 nouveaux puis 2 doublons, CSV, page, CRM, preuve SHA-256, qualité FR/EN/AR |
| CRM + sources + preuves | VÉRIFIÉ | base `runtime/client_loop.db` ; `automation_allowed` refusé à `true` |
| Contrôle qualité (`quality_check`) | VÉRIFIÉ | document 68 mots OK / 2 mots refusé « trop court » ; vidéo 1080x1920 audio présent |
| Chef d'orchestre (`chef.py`) | VÉRIFIÉ | `/chef/run` exécuté par le banc (S1, S7) |
| Workflow persistant (`workflow.py`) | EXÉCUTABLE | `gateway/jobs.db`, routes `/chef/jobs/*` |
| Superviseur (`supervisor.py`) | VÉRIFIÉ | a relancé `miniverse` puis `gateway` (incidents en base) |
| Sondes services (`service_probes.py`) | VÉRIFIÉ | `/services` 0,00 s, `/apps` 0,05 s (contre 18,9 s) |
| Chemins sûrs (`paths.py`) | VÉRIFIÉ | `paths_check` PASS, 2 évasions refusées |
| UTF-8 (`utf8.py`) | VÉRIFIÉ | self-check `utf8` : stdout=utf8, PYTHONUTF8=1 |
| Compteur LLM (`llm_stats.py`) | VÉRIFIÉ | `GET /llm/stats` (local/cloud/total, since) |
| Revenu (`revenue.py`) | VÉRIFIÉ | `runtime/proofs/revenue_proof.json` 17/17, données `proof` |
| Blog (`blog.py`) | EXÉCUTABLE | adaptateurs réels ; **non configuré** (`BLOG_*` absents) |
| Vidéo pro (`video_pro_tools.py`) | VÉRIFIÉ | `runtime/proofs/video_pro_proof.json` 10/10 |
| HARNESS navigateur/bureau/système | VÉRIFIÉ | `HARNESS_PHASE3_STATUS.md`, `HARNESS_PHASE4_STATUS.md` |
| ACOS (approbations) | VÉRIFIÉ | `/tools/run` refuse sans décision approuvée |
| Brain (`/brain/*`) | EXÉCUTABLE | legacy : hors chemin `/chef`, non utilisé par le portail |
| Modules SOVEREIGN/GENESIS/… | IMPORTABLE | expérimentaux, non démarrés, sans référence critique |

## 3. Banc de scénarios (S1..S10)

Exécution : `POST /bench/run` ou `python -m gateway.agent.bench`.
Résultats complets : `runtime/bench/last.json`.

| # | Scénario | Mesure (banc `bloc6-complet`, 20261204-091050) |
|---|---|---|
| S1 | recherche → document PDF | **OK** 26,8 s, 0 appel LLM, PDF réel |
| S2 | PDF scanné arabe : OCR + extraction | **OK** 12,6 s |
| S3 | vidéo pro verticale | **OK** 231,0 s, MP4 vérifié, 0 appel LLM |
| S4 | article en brouillon | **BLOQUÉ** : blog non configuré (`BLOG_*` absent), refus explicite |
| S5 | mission multi-étapes + reprise | **OK** 1,9 s (mission + 2 tâches, état relu) |
| S6 | demande ambiguë | **OK** 1,1 s : une question, zéro outil |
| S7 | panne d'un service | **OK** 65,5 s : service arrêté, système répond, superviseur relance |
| S8 | format inconnu | **OK** 0,0 s : erreur explicite, gateway intacte |
| S9 | 10 sites → tableau | **OK** 10,8 s, extraction déterministe sans navigateur |
| S10 | révision d'un livrable | **OK** 6,8 s : v1 → v2 sur disque |

> Résultat global : **9/10 vérifiés** (S4 bloqué par configuration, pas par un
> bug). Durée totale mesurée : 356,9 s, 0 appel LLM sur les 10 scénarios
> (le LLM n'est pas nécessaire aux chemins testés). Vérification après
> redémarrage complet (bloc 7) : S6 1,5 s, S9 12,4 s, S10 10,4 s, 3/3 OK.

> Le premier passage de S1/S2/S10 a mesuré une panne réelle : le redémarrage de
> l'hôte avait arrêté le moteur LLM et 7 services. Le banc ne l'a pas masqué —
> c'est précisément son rôle.

## 4. Ablation (bloc 2)

| Module | Références hors de lui-même | Décision |
|---|---|---|
| `acos` | `server.py` (porte `/tools/run`) | **actif** (fonction nécessaire) |
| `planner`, `chef`, `workflow` | chaîne `/chef` | **actifs** (chemin critique) |
| `brain` | routes `/brain/*` uniquement | legacy, hors décision, instrumenté |
| `sovereign_core` | `autonomous_goal_system`, `anticipatory_intelligence` | expérimental |
| `world_model` | `acos.py:80`, `discovery.py` | expérimental (seul ACOS l'instancie, non utilisé par la porte) |
| `autonomous_loop` | 0 | expérimental |
| `autonomous_goal_system` | 0 | expérimental |
| `metacognition` | 0 | expérimental |
| `research_engine` | 0 | expérimental |
| `anticipatory_intelligence` | 0 | expérimental |
| `genesis` | 0 | expérimental |

Aucun module n'a été supprimé. Aucun n'est appelé artificiellement pour
« prouver » son usage.

**Appels réels sur 30 jours** (`module_audit`, 2026-12-04) : `chef` 37 appels
(plan 28, start 5, run 4), `harness` 68 appels, `paths` 1 ; tout le reste
« unused », y compris `acos` et `planner` — leur instrumentation ne couvre pas
leurs points d'entrée, ce n'est donc pas une preuve d'inutilité.

## 4bis. Routage mesuré (bloc 3)

Rejeu déterministe : `GET /routing/replay` (20 demandes FR/EN/AR, aucun LLM).
Index : `POST /tools/index`, état `GET /tools/index`.

| Étape | Présélection | Plan |
|---|---|---|
| routage par mots-clés seul | 15/20 | 11/20 |
| + synonymes FR/EN/AR, mots vides, préfixes FTS | 20/20 | 17/20 |
| + présélection dans `planner.plan` | 20/20 | 19/20 |
| + règle d'écart 2× et points d'entrée | **20/20** | **20/20** |

Cas corrigés (mesurés, pas supposés) : « Quels services sont en panne ? »
(→ `services_status`), « Combien ai-je encaissé ? » (→ `revenue_report`),
« Transcris cet audio » (→ `transcribe`), « Écris un article de blog »
(→ `blog_post`), « Raccourcis mon document » (→ `document_revise`),
« Trouve des missions freelance » (→ `opportunity_scan`),
« Que peux-tu faire ? » (→ `self_model`).

## 4ter. Nettoyage mesuré (bloc 7, 2026-12-04)

| Action | Volume | Preuve |
|---|---|---|
| Base RAG obsolète archivée | 15 441 920 octets | `runtime/archive/db-2026-12-04/MANIFEST.json`, SHA-256 `fbee0981…` |
| Dossiers `__pycache__` supprimés | 1 241 → 0 immédiatement | recomptage après suppression, 0 échec ; 28 recréés à l'import lors du redémarrage (normal) |
| Tempêtes de test supprimées | `runtime/smoke`, `.pytest-tmp`, `.pytest_cache` | recréés à la demande par les tests |
| Modules orphelins déplacés | 3 (`app_manager`, `mode_ombre`, `reflexion`) | 0 référence mesurée ; `gateway/agent/experimental/README.md` |

Vérification : arrêt complet puis `python launcher.py start` → **12/12 services
sains + superviseur**, gateway PID 11624 ; auto-contrôles `tool_preselect`,
`obstacles`, `tool_factory`, `browse_extract`, `client_loop` **tous OK** ;
banc S6/S9/S10 **3/3 OK** ; présélection **20/20**, plan **20/20** ; 292 outils.
Aucun module supprimé, aucune base active déplacée.

## 5. Limites connues (dites franchement)

- L'isolation du System Engine HARNESS est « répertoire + environnement +
  quotas », pas une sandbox noyau.
- Le blog réel exige `BLOG_PROVIDER`/`BLOG_*` (WordPress/Ghost/webhook).
- Les sondes de services ont un âge (cycle 8 s) : `/services` indique l'heure de
  la mesure, il ne prétend pas être temps réel.
- La présélection FTS5+embeddings existe (bloc 3, 2026-12-04) mais son signal
  sémantique est faible sur des descriptions d'outils courtes (cosinus
  0,15-0,51) : le lexical et les synonymes déclarés portent l'essentiel.
- Les 20 cas de `routing_cases.py` sont écrits à la main : ils couvrent les
  familles connues, pas les demandes inédites.
- `module_usage` ne mesure que les points d'entrée instrumentés : `acos` et
  `planner` apparaissent « unused » alors qu'ils sont sur le chemin critique.
- Aucun connecteur de paiement/analytics : le revenu est constaté, pas perçu.
- La boucle client lit et stocke seulement : aucun envoi de message, aucune
  facturation, aucun connecteur de messagerie. Le CRM ne fusionne pas les
  doublons de contacts.
- L'extraction `browse_extract` ne rend pas les pages construites en JavaScript
  (c'est le rôle de `browse_task`) et ne contourne aucun anti-bot ; la détection
  d'injection est un motif, pas une garantie.
- Les intégrations `integrations/*` restent des squelettes (`simulation:true`),
  donc `enabled: false` : elles ne sont ni servies ni appelées.
- `tool_index.build()` ne ré-embedde que les outils modifiés : le compteur
  « ajoutés ce passage » peut être 0 alors que la base contient 292 vecteurs
  (le self-check affiche désormais le total et les ajouts séparément).
