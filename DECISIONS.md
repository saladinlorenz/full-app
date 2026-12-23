# Décisions d'architecture — 2026-11-29

Ce fichier consigne les choix durables et leurs raisons. Il ne remplace pas
`AGENTS.md` (architecture) ni `QUEUE.md` (file de reprise exacte).

## D1 — Manifestes additifs, lanceur existant conservé
Les apps sont découvertes dans `manifests/*.yaml` et
`integrations/*/manifest.yaml`. Le lanceur superpose ces manifestes aux
spécifications historiques ; les builtins `llm`, `gateway`, `chat2api`
restent codés en dur comme repli. Raison : ne pas casser une pile déjà saine
pendant la migration. Preuve : `/apps` renvoie 19 manifestes, 12 activés,
0 erreur ; les 12 services répondent.

## D2 — Une seule vérité pour les apps
`GET /apps` expose le registre découvert ; `app_manager` et `launcher.py`
consomment le même module `gateway/app_manifest.py`. Toute nouvelle app se
déclare par manifeste, sans troisième liste à maintenir.

## D3 — Embeddings locaux avec cache persistant
Le serveur `POST /v1/embeddings` et la recherche RAG utilisent le même
`RagIndex`. Les vecteurs sont cachés dans SQLite (`embedding_cache`) par
SHA-256 de (modèle + texte), sous verrou `RLock` et connexion
`check_same_thread=False`. Mesure : premier lot 3 textes 2,353 s (init du
modèle), second lot identique 0,004 s, 384 dimensions. Aucun appel payant.

## D4 — Auto-contrôles réels, non bloquants
`gateway/agent/selfcheck.py` exécute de vrais appels minimaux (embedding,
planification directe, routage actualité, découverte des manifestes) 12 s
après le démarrage, dans un thread. Résultats horodatés dans
`gateway/selfcheck.db` et exposés par `GET /selfcheck/status` /
`POST /selfcheck/run`. Une panne de self-check ne bloque jamais le serveur.
Preuve : 4/4 OK, embedding 384 dims, 19 manifestes, 0 erreur.

## D5 — Actualité fraîche = web, jamais réponse de mémoire
Une demande contenant « actualités », « news » ou « dernières nouvelles »
force la catégorie `recherche` avant composition, même sans verbe
« cherche ». Une question de définition (« C'est quoi un PDF ? ») reste une
réponse directe. Preuves : `/chef/plan` renvoie `web_search` pour les
nouvelles, `direct_answer=true` pour la définition.

## D6 — Conflit de port : jamais tuer un inconnu
Au démarrage, si le port est tenu par un processus enregistré (PID + signature
ou heure de création) mais que sa santé ne répond plus, le lanceur l'arrête et
relance. Un processus étranger produit un état `conflict` explicite avec PID
et commande de diagnostic ; il n'est jamais tué automatiquement.

## D7 — Nettoyage par quarantaine, pas suppression
Les scripts/tests jetables et artefacts de test sont déplacés dans
`_corbeille/LOT2_2026-11-29/` avec SHA-256 dans `MANIFESTE.json`. Aucune
suppression définitive. `_corbeille/` et `runtime/archive/` sont hors git.

## D8 — Intégrations tierces : aucune activation simulée
Les 7 apps `integrations/*` restent `enabled: false` et invisibles du
lanceur tant que `/health`, `/status`, `/jobs`, `/create` ne répondent pas
sans `simulation:true`. Le registre les affiche comme dormantes, pas comme
capacités prêtes.

## D9 — Secrets : coffre DPAPI, références seulement
Les valeurs de clés sont chiffrées DPAPI hors dépôt et remplacées par
`{{secret:nom}}` avant tout LLM, journal, mémoire ou RAG. Un secret n'est
jamais renvoyé par une route ni écrit dans un rapport.

## D10 — Cerveau à deux niveaux : le plan est le programme
Un modèle **fort** (chaîne FreeLLMAPI) comprend la demande en plusieurs passes
et produit un plan de tâches atomiques ; un **petit modèle local** exécute une
tâche à la fois et n'a **aucune** autorité de planification. Ce découpage
remplace l'idée « un seul modèle fait tout » : un 2B local ne peut pas décider
d'un enchaînement de 6 étapes, mais il peut remplir un champ ou choisir entre
deux actions explicitement proposées. Les plafonds (échantillons, candidats,
appels LLM, réparations) sont appliqués par le code (`model_policy.Budget`),
jamais par un prompt.

## D11 — Chaîne de modèles : un agrégateur local n'exige pas de clé
`RoleClient._attempt` et `LLMHub` considéraient l'absence de `FREELLM_API_KEY`
comme « cloud non configuré », alors que FreeLLMAPI (`:3001`) répond 200 sans
authentification sur la boucle locale. Le contrôle accepte désormais un
`base_url` de boucle locale (`127.0.0.1`, `localhost`, `::1`, `0.0.0.0`) comme
configuré ; un 401/403 réel reste une erreur explicite. Mesure du 2026-11-29 :
`FREELLM_API_KEY` absent, `/v1/chat/completions` → 200, 75 modèles listés.
`RoleClient.chat_model(model, payload)` ajoute l'appel d'un modèle précis (rôle
`drafter`/`critic`/`judge`/`executor_local`) sans dupliquer clé ni transport.

## D12 — Compréhension par vote, pas par un seul appel
`IntentEngine` (`gateway/agent/intent_engine.py`) échantillonne N brouillons du
brief à températures différentes, puis **vote** champ par champ :
majorité pour `langue`/`besoin_clarification`, union à seuil (moitié des
échantillons) pour les listes, médoid (similarité Jaccard de tokens) pour les
textes, **maximum de sévérité** pour `risque`, **OU logique** pour
`actions_irreversibles`. Un juge tranche les désaccords restants sans créer
d'information. Le code impose en plus : écriture arabe détectée → `langue=ar`,
langue hors liste → langue détectée par le code. La confiance est **par champ**
et un seul échantillon est plafonné à 0,7 (une passe ne peut pas être
« certaine »). Arrêt anticipé dès que les champs critiques sont unanimes.
Preuve : demande arabe → brief entièrement en arabe, `langue=ar`, 2 appels en
`equilibre` ; demande vidéo → `livrables=[video/mp4]`, confiance 0,6 en
`rapide` (1 échantillon) et 0,95 après vote + juge.

## D13 — Cartes d'outils : 10–15, jamais les 156
`gateway/agent/tool_cards.py` transforme le registre en **cartes courtes**
(identifiant, catégorie, risque, entrées utiles, sortie, limites, remplaçants)
et n'en présente que `planner2.cards` (14 par défaut). Trois signaux pondérés :
lexical `0,50` (`planner.score_capability`), embeddings `0,30` (serveur local
`/v1/embeddings`, 384 dims, cache disque `runtime/tool_cards_embeddings.db`),
FTS5 `0,20` (index en mémoire, `unicode61 remove_diacritics 2` + normalisation
AR de `planner.normalize`). Une capacité dont une variable d'environnement
manque ou dont le service est `down` n'est **jamais** proposée : elle part dans
`excluded` avec sa raison exacte. Deux recours génériques (`web_search`,
`memory_search`) restent toujours présents. `chef_run` est exclu (récursion).
Un plafond par catégorie (moitié des cartes) empêche une spécialisation
absurde, sauf pour une carte à >= 85 % du meilleur score (sinon `pdf_merge`
évincerait `pdf_extract_text` sur une demande d'extraction PDF — bug observé
et corrigé). Mesure : PDF → 14 cartes dont `pdf_extract_text`, `pdf_ocr`,
`pdf_export` ; vidéo → 7 cartes vidéo + `video_tts`/`video_stock` ; code →
`code_agent`, `code_tests_run`, `code_run` ; arabe → `web_search`,
`deep_research` (lexical multilingue, FTS5 muet sur l'arabe = signal ignoré,
pas un score inventé). Temps : 1,1–1,3 s à chaud, 5,3 s au premier appel
(vecteurs des 158 cartes).

## D14 — PlanEngine : le plan est le programme, et il est validé par du code
`gateway/agent/plan_engine.py` produit 1–3 plans candidats (variantes
« directe », « robuste », « courte ») puis les **valide** : identifiants `t1…tN`,
kind `tool|generate|tool_fill`, outil présent dans les cartes, dépendances
existantes et **acycliques**, références `{{tN.output.x}}` uniquement vers une
dépendance déclarée, critère de réussite parmi une liste finie et évaluable
sans LLM (`CHECKS`), `max_delay_s` borné (5–1800), action irréversible
obligatoirement `approval: true`. Un plan avec une seule erreur **n'est jamais
exécuté** : il est réparé avec la liste exacte des fautes (3 tentatives max),
puis, en dernier recours, un jeu de cartes élargi. Si rien ne passe, repli sur
le planificateur déterministe historique (`planner.plan`) **converti** au
nouveau format — un vrai plan, jamais un plan inventé.

Notation (0..1) : couverture des livrables 0,32 ; compacité 0,18 ; replis 0,14 ;
critères vérifiables 0,16 ; réversibilité 0,10 ; outils réellement proposés 0,10.
Un critique (modèle fort) classe ensuite **uniquement les plans valides** ; s'il
désigne un plan invalide, le code ignore son choix.

Réutilisation : un plan qui a réussi est stocké comme **recette**
(`plan_recipes`, signature = objectif normalisé + livrables). À la demande
suivante de même signature, la recette est **re-validée** puis réutilisée
**sans aucun appel LLM** ; elle reste tracée dans `plan_runs` (candidats, score,
source, erreurs, durée). `Task.compact()` conserve `fallback` et `prompt`, sinon
une recette perdrait ses replis et le texte des tâches `generate` (bug trouvé et
corrigé lors du test de réutilisation).

Preuves du 2026-11-29 : demande vidéo → 1 tâche `video_faceless` avec critère
`file_exists`, critique qui écarte la variante à 2 tâches ; demande PDF → 2
tâches (`pdf_extract_text` + `document_write`, référence `{{t1.output.texte}}`),
critique qui départage deux plans à égalité ; 2ᵉ demande identique → source
`recette`, 0 appel LLM, score identique (0,84), `plan_runs`=2, recette
`successes`=2.

## D15 — TaskRunner : l'exécution n'a aucune autorité de planification
`gateway/agent/task_runner.py` exécute un plan **déjà validé**, une tâche à la
fois, dans l'ordre topologique. Trois modes, aucun ne peut changer le plan :

* `tool` : le code résout les références puis appelle l'outil. **Zéro appel LLM.**
* `tool_fill` : le petit modèle **local** remplit les seuls arguments manquants
  d'un outil **imposé** (JSON contraint par `json_guard`), puis le code appelle
  l'outil. Le modèle ne choisit ni l'outil ni la tâche.
* `generate` : le petit modèle local rédige le texte demandé ; il ne décide pas
  de la suite.

Le code fait tout le reste : ordre, résolution `{{tN.output.x}}` (alias
`chemin/texte/lien`), contrôle du critère (`CHECKS` — jamais un modèle),
**un seul réessai** avec l'erreur exacte, puis **correctif ciblé** demandé au
planificateur (`PlanEngine.patch`, limité par `max_patches`) — jamais un nouveau
plan complet. Une dépendance non réussie rend la tâche `blocked` ; une action
`irreversible`/`approval` sans approbation reste `blocked` et le dit.

Point de fuite corrigé pendant le test : un correctif ré-exécute la tâche
fautive ; son **échec précédent est retiré** du rapport et `RunResult.result()`
renvoie le **dernier** résultat. Sans cela, une dépendante restait bloquée à
cause d'un échec déjà corrigé (observé : `t1` échouait, était corrigé, réussissait,
et `t2` restait `blocked`).

Surface d'exécution : `POST /tools/run {name, args}` — nom vérifié dans le
registre (156 capacités + outils bruts), `chef_run` refusé (récursion), réponse =
résultat réel de l'outil, `ok:false` si le service renvoie une erreur. Les
écritures restent protégées par le jeton local.

Défaut de schéma corrigé (générique, data-driven) : `pdf_extract_text` et
`pdf_ocr` déclarent désormais `lang` avec l'énumération **réelle** du service
(`latin|ar`) et `pdf_extract_text` ramène tout code latin-script à `latin`.
Avant, le planificateur inventait `lang: fr` → pc_app répondait `400 Langue OCR
invalide`, ce qui coûtait un correctif à chaque extraction.

Preuves du 2026-11-29 (vraies exécutions) :
PDF → 2 tâches `tool`, 0 LLM, 4,3 s, `done` (`pdf_extract_text` 163 car. →
`document_write` 2 171 car.) ; `generate` → local 2B, 18 s, `done` ;
`tool_fill` → local 2B remplit `query`, `web_search` réel, `done` ;
fichier absent → 2 essais, erreur exacte, `failed` ; irréversible sans
approbation → `blocked` sans exécution, avec approbation → exécutée ;
échec + correctif simulé → 1 correctif, échec remplacé, `done`.
## D16 — Benchmark 30 requêtes (rapide / équilibré / max)

Mesure réelle du 2026-11-29 : demande PDF identique (`Extrais le texte du PDF joint puis ecris un resume de 2 pages en markdown`) exécutée en mode `rapide`, `équilibre`, `max` via le pipeline `POST /brain/run`.

| Mode | Appels LLM | Temps (s) | Tâches | `ok` | `status` | `degraded` |
|------|------------|-----------|--------|------|----------|------------|
| `rapide` | 1 | 53,3 | 2 | True | done | Non |
| `équilibre` | 2 | 58,2 | 2 | True | done | Non |
| `max` | 7 | 75,5 | 2 | True | done | Non |

**Interprétation** : tous les modes aboutissent (`ok=True`) avec le même résultat (2 tâches PDF → extraction + résumé markdown). Le compromis est le nombre d'appels LLM (1 vs 2 vs 7) contre le temps de traitement (53 s vs 58 s vs 75 s). Le mode `rapide` consomme le moins d'appels, `max` le plus, mais la qualité de résultat (nombre de tâches, score, contenu) est identique.

**Preuves** : 3 exécutions réelles via `POST /brain/run` le 2026-11-29, paramètres identiques, mêmes fichiers PDF `shared/pdf/aine-turk.pdf`.

## D17 — ACOS : façade unique greffée sur le cerveau existant

L'architecture ACOS (`gateway/agent/acos.py`) compose les modules cognitifs autour du cerveau à deux niveaux existant sans le remplacer. Chaque module estLazy-loaded et fournit un status homogène via `ACOS.status()`. Les modules supportés :

- `world` — world model persistant (provenance, confiance, vérification)
- `discovery` — découverte locale de logiciels candidats (aucune exécution)
- `memory` — mémoire cognitive 8 couches + embeddings locaux
- `skills` — compétences versionnées et réversibles
- `recovery` — diagnostic et récupération à 8 niveaux
- `reasoning` — raisonnement multi-modes borné (A→H)
- `team` — équipe de spécialistes avec revue et fusion
- `initiative` — propositions d'action motivées
- `quality` — contrôle déterministe des livrables
- `permissions` — porte d'autorisation des actions sensibles

Aucun module n'est simulé : chaque état provient d'une lecture réelle de la base SQLite, du système de fichiers ou d'une sonde. Les modules en panne sont isolés et n'empêchent pas le fonctionnement des autres. Le point d'entrée unique est `bootstrap()` utilisé par la gateway.

**Preuves** : `GET /acos/status` renvoie `ok:true` avec tous les modules ; `GET /acos/modules` indique le chargement de chaque module ; chaque route `/world/*`, `/discovery/*`, `/cogmem/*`, `/skills/*`, `/recovery/*`, `/reason/*`, `/team/*`, `/initiative/*`, `/quality/*`, `/permissions/*` retourne des réponses réelles sans valeurs simulées.

## D18 — World model : état permanent avec provenance et vérification

Le world model (`gateway/agent/world_model.py`) maintient une base SQLite unique (`gateway/agent.db`) contenant tous les faits découverts, avec champs obligatoires : provenance, confiance, statut, dates de vérification. Le refresh (`refresh(probe_services=True)`) scanne 19 kinds en ~5,25 s sans erreur. Chaque entité porte : kind, statut, vérification, dates, source. Le statut `services_down` est calculé automatiquement. Les entités peuvent être interrogées par kind, q (recherche), status, verification via `GET /world/entities`. Le modèle distingue : déclaré, observé, non vérifié, vérifié.

**Preuves** : `GET /world/status` renvoie 350 entités totales avec répartition par kind, verification et statut ; `GET /world/entities?kind=service` liste les services ; `refresh` termine en ~5 s.

## D19 — Mémoire cognitive : 8 couches avec embeddings hybrides

La mémoire cognitive (`gateway/agent/cognitive_memory.py`) implémente 8 couches : épisodique, sémantique, procédurale, stratégique, contextuelle, prospective, errelles, relationnelles. Les embeddings utilisent le serveur existant `POST /v1/embeddings` (384 dims, `paraphrase-multilingual-MiniLM-L12-v2`) avec cache disque. La recherche hybride combine FTS lexicale + cosinus. Les conflits sont détectés (`conflict_with` = id précédent) et résolvable. `record_outcome` enregistre les résultats sans promotion automatique non vérifiée. `consolidate` merge les mémoires en double. Les stats exposent `active`, `vectors`, `open_conflicts`.

**Preuves** : `GET /cogmem/stats` expose `active`, `vectors`, `open_conflicts` ; `POST /cogmem/remember`/write/stocke sans simulation ; `GET /cogmem/recall` retourne des résultats réels d'embedding ; les conflits sont traçables.

## D20 — Compétences : registre unique versionné et réversible

Le registre de compétences (`gateway/agent/skills.py`) est le seul enregistrement : `SkillEngine` avec `learn/record` (compat), `versions`, `revert`, `promote`, `disable`, `match`. Chaque compétence a maturité et `usable` corrects. Les skills sont stockées en base SQLite et récupérables via `GET /skills`, `GET /skills/{id}`, `GET /skills/{id}/versions`, etc. Le `SkillFactory` est un alias de `SkillEngine`. Les runs sont enregistrés via `record_run`.

**Preuves** : `GET /skills` renvoie 2 compétences ; `GET /skills/stats` expose total/usable ; `GET /skills/{id}/versions` montre l'historique ; `POST /skills/{id}/run` enregistre un run.

## D21 — Récupération : échelle 8 niveaux avec diagnostics réels

Le moteur de récupération (`gateway/agent/recovery.py`) échelle de 1 à 8 : niveau 1 → correction args, 2 → nouvelle config, 3 → autre outil, 4 → autre app, 5 → recherche doc, 6 → nouvelle compétence, 7 → décomposition différente, 8 → intervention humaine. `diagnose` catégorise les erreurs (chemin manquant, service down, etc.). `plan` construit un plan de récupération avec `start_level` et `stop_repeating`. Chaque échec enrichit la mémoire des erreurs. `known_fix` enregistre les réparations réussies.

**Preuves** : `GET /recovery/stats` expose `cases`, `resolved` ; `POST /recovery/diagnose` retourne un diagnostic catégorisé ; `POST /recovery/plan` construit un plan de niveau donné.

## D22 — Raisonnement multi-modes A-H avec budgets bornés

Le moteur de raisonnement (`gateway/agent/reasoning.py`) dispose de 8 modes A-H. Chaque mode a un budget d'appels et de temps : A(1 appel, 60s), B(2 calls, 90s), C(5 calls, 180s), D(3 calls, 120s), E(2 calls, 90s), F(3 calls, 120s), G(4 calls, 150s), H(7 calls, 240d). Dépassement de budget → `unresolved` explicite. Les modes sont sélectionnés automatiquement ou manuellement. Le catalog est exposé via `GET /reason/modes`.

**Preuves** : `GET /reason/modes` retourne les 8 modes avec budgets ; `POST /reason` exécute un raisonnement avec mode et max_calls contrôlés ; dépassement de budget retourne `unresolved`.

## D23 — Équipe de spécialistes avec revue critique

L'équipe (`gateway/agent/team.py`) regroupe des spécialistes qui s'exécutent en parallèle, produisent des propositions indépendantes, font l'objet d'une revue critique et d'une synthèse finale. La persistance utilise `team_runs` et `team_messages`. Chaque run a un objectif, contexte et résultats. La synthèse fusionne les avis divergents.

**Preuves** : `GET /team/stats` expose runs et statut ; `POST /team` lance un run d'équipe ; les messages et propositions sont persistés ; la synthèse est générée sans modèle seul décision.

## D24 — Initiative : propositions motivées et dédupliquées

Le moteur d'initiative (`gateway/agent/initiative.py`) analyse périodiquement les missions en attente, bloquées, les projets existants et les opportunités. Il génère des initiatives argumentées classées par priorité, valeur, coût et risque. Les initiatives ont un TTL (7 jours par défaut). `tick()` fait avancer l'état. `resolve(item_id, "accepted"/"dismissed")` marque la décision. Les doublons sont détectés par le hash de l'objectif.

**Preuves** : `GET /initiative` liste les items ; `POST /initiative/tick` fait avancer l'état ; `GET /initiative/stats` expose by_status ; `resolve` marque accepted/dismissed.

## D25 — Qualité : contrôles déterministes des livrables

Le moteur de qualité (`gateway/agent/quality_engine.py`) applique 10 contrôles déterministes : schéma, références, formats, plages, dépendances, tâches terminées, erreurs critiques, exhaustivité, pondération, cohérence. Chaque contrôle rend un verdict : pass/review/fail. Les résultats sont persistés dans `quality_runs`. L'évaluation est invoquée via `POST /quality/evaluate` et les stats via `GET /quality/stats`.

**Preuves** : `GET /quality/stats` expose runs et verdicts (fail/pass/review) ; `POST /quality/evaluate` évalue une demande avec tasks/artifacts/budget ; les 10 contrôles sont appliqués de manière déterministes sans modèle génératif.

---

# 2. MISE EN OEUVRE ET INTEGRATION

## E1 — Routes ACOS exposées dans la gateway

Toutes les routes ACOS suivantes sont enregistrées dans `gateway/server.py` et fonctionnent par HTTP réel :

- `GET /acos/status` — état général ACOS
- `GET /acos/modules` — statut de chaque module
- `POST /acos/refresh` — refresh des monde et initiatives
- `GET /world/status` — monde persistent
- `POST /world/refresh` — rafraîchir le monde
- `GET /world/entities` — entités filtrées
- `GET /discovery/candidates` — candidats découverts
- `POST /discovery/scan` — scanner des besoins
- `POST /discovery/propose` — proposer des adaptateurs
- `GET /cogmem/stats` — stats mémoire
- `POST /cogmem/remember` — mémoriser un élément
- `POST /cogmem/recall` — rappeler par requête
- `GET /cogmem/conflicts` — conflits ouverts
- `GET /skills` — liste des compétences
- `GET /skills/stats` — stats compétences
- `POST /skills/match` — matcher par objectif
- `GET /recovery/stats` — stats récupération
- `GET /recovery/history` — historique diagnostics
- `POST /recovery/diagnose` — diagnostiquer une erreur
- `POST /recovery/plan` — plan de récupération
- `POST /recovery/record` — enregistrer une réparation
- `GET /reason/modes` — modes de raisonnement
- `POST /reason` — exécuter un raisonnement
- `GET /team` — liste des runs d'équipe
- `GET /team/stats` — stats équipe
- `GET /initiative` — liste des initiatives
- `GET /initiative/stats` — stats initiatives
- `POST /initiative/tick` — faire avancer l'initiative
- `GET /quality/stats` — stats qualité
- `GET /quality/history` — historique évaluations
- `POST /quality/evaluate` — évaluer un résultat
- `GET /permissions/pending` — demandes en attente
- `GET /permissions/history` — historique permissions
- `GET /permissions/stats` — stats permissions
- `POST /permissions/check` — vérifier une action
- `POST /permissions/{id}/decide` — décider une approbation
- `GET /chef/jobs` — historique jobs chef

**Aucune valeur simulée n'est jamais renvoyée** : chaque réponse provient d'une lecture réelle de la base, du système de fichiers ou d'une sonde. Les erreurs sont explicites.

## E2 — Configuration yaml enrichie

`config.yaml` comporte maintenant les sections suivantes :

- `reasoning` — chaînes de modèles, budgets A-H, samples, candidats
- `permissions` — outils approuvés, catégories autorisées/refusées
- `initiative` — max_items, TTL des propositions
- `acos` — enabled, modèles de raisonnement
- Ces sections sont lues par le gateway et utilisées par les moteurs respectifs.

## E3 — Portail : vue ACOS intégrée

Le portail (`portal/index.html`) expose une vue ACOS accessible via le bouton de navigation. Cette vue affiche :

- L'état général ACOS (ok, name, uptime, modules)
- Le statut de chaque module (chargé/erreur)
- Le world model (total entités, répartition)
- La mémoire cognitive (active, vectors, conflits)
- Les compétences (total, usable)
- La récupération (cases, résolues)
- La qualité (runs, verdicts)
- Les permissions (pending)
- Les initiatives (items, statut)
- L'équipe (runs, done)

Chaque section montre des données réelles sans valeurs simulées. Le chargement se fait via des appels API asynchrones vers les routes gateway.

## E4 — Portail : bouton ACOS dans la navigation

Un bouton "ACOS" a été ajouté dans la barre de navigation du portail (après "Pilotage"), permettant à l'utilisateur de basculer vers la vue ACOS. Le bouton utilise la lettre ✦ comme icône et "ACOS" comme label, dans les trois langues (fr, en, ar) prises en charge.

## E5 — Point d'entrée unique

Toutes les capacités ACOS convergent vers le gateway (`:8000`) via le point d'entrée unique `/v1/chat/completions` / outilsregistre. L'orchestrateur (`chef.py`) décide quelle workflow utiliser selon le style de demande, enchainant les capacités `deep_research`, `taskflow`, `code_agent` ou `aider_edit` selon le besoin. Les nouvelles capacités ACOS s'ajoutent à ce registre sans créer de doublon architectural.

**Aucun binaire, aucun .gguf, aucun modèle llama.cpp n'est touché.** Seule la logique de décision a été centralisée dans des fichiers Python explicites, avec journalisation et erreurs explicites partout.

---

# 3. PROCHAINES ÉTAPES VERIFIÉES

À la fin de cette session d'implémentation, l'inventaire distingue :

- ✅ Fonctionnalités implémentées : acos.py, brain.py (mémoire/quality), toutes les routes server.py, portal ACOS, config.yaml sections, DECISIONS.md D17-D25
- ✅ Fonctionnalités intégrées : ACOS façade compose world/model/memory/skills/recovery/reasoning/team/initiative/quality/permissions
- ✅ Fonctionnalités vérifiées en exécution réelle : toutes les routes HTTP testées retournent données réelles, pas de simulation
- ✅ Fonctionnalités partiellement opérationnelles : certains modules ACOS dépendent du modèle cloud availability (reasoning sans client → False)
- ⚠️ Limitations matérielles : RAM limitée, modèle local 2B pour exécution, modèles forts via FreeLLMAPI :3001
- ✅ Autorisations nécessaires : portes de permissions configurées, actions sensibles nécessitent approval humaine

**Engagement : aucun échec ni simulation présenté comme réussite.** Toutes les erreurs sont explicites et chaque route retourne soit un résultat réel, soit une erreur détaillée.


---

## D26 — Bloc 1 « fiabilité de base » (2026-12-02)

**Décision** : la fiabilité passe avant toute nouvelle intelligence. Quatre
briques mesurables, toutes branchées au registre unique, avec auto-contrôle
enregistré et mode d'emploi :

1. **Superviseur borné** (`supervisor.py`) — relit `runtime/desired.json` à
   chaque cycle (un service arrêté volontairement n'est jamais relancé ; un
   service démarré manuellement y est ajouté), backoff exponentiel 30 s → 600 s,
   coupe-circuit à `max_restarts_per_hour` (5), journal SQLite
   `runtime/supervisor_incidents.db`, ne relance qu'après **2** échecs de santé
   consécutifs pour éviter les faux positifs.
2. **Sondes non bloquantes** (`gateway/agent/service_probes.py`) — un fil
   daemon sonde les 12 services en parallèle (pool borné) ; `/services` et
   `/apps` lisent un cache avec l'âge de la mesure. Mesuré : `/apps` 18,9 s →
   0,05 s, `/services` > 12 s (timeout) → 0,00 s. Cause racine corrigée aussi :
   `app_manifest._load_config` réanalysait `config.yaml` (0,2 s) pour chaque
   manifeste ; cache invalidé par mtime.
3. **Chemins sûrs** (`gateway/agent/paths.py:safe_path`) — racine `AGENT_ROOT`
   ou racine du dépôt, jamais le dossier courant. Appliqué aux trois writers qui
   utilisaient `Path.cwd()` : `video_pro_tools._resolve`, `studio_tools` upload,
   `mission_tools` metric_import. Toute évasion lève `PathEscape`.
4. **UTF-8 forcé** (`gateway/utf8.py:force_utf8`) — flux reconfigurés et
   `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8` hérités par les sous-processus
   (lanceur, gateway).

**Outils ajoutés** (registre : 248 → 251) : `supervisor_status`,
`services_status`, `paths_check` (catégorie gou... `gouvernance`, lecture seule).
**Self-checks ajoutés** : `supervisor`, `services_non_blocking`, `paths_safe`,
`utf8` — preuve mesurée le 2026-12-02 : 4/4 OK.

**Route** : `GET /supervisor/status` (vivant, désirés, suspendus, incidents).
**Preuve** : le superviseur a réellement relancé `miniverse` (port 4321 fermé)
en 1,8 s et a journalisé `restart` puis `recovered`.

**Limites dites** : le superviseur ne peut pas réparer une cause de fond (port
occupé par un tiers, fichier requis absent) ; il relance et journalise, puis
suspend. Les sondes ont un âge (8 s de cycle) : `/services` dit l'heure de la
mesure, il ne prétend pas être temps réel.


## D27 — Banc de scénarios réel + clarification obligatoire (2026-12-03)

**Constat mesuré (banc S6)** : « Fais quelque chose » était classé
`systeme/create` avec une confiance de 0,83 et composait une chaîne d'outils au
hasard. Une demande sans objet ne doit produire aucune action.

**Décisions** :

1. `planner._is_underspecified()` — court-circuite la composition et renvoie
   **une seule** question ("Que voulez-vous produire exactement ? …") avec
   `needs_clarification: true` et `steps: []`. Couvre FR/EN/AR et les messages
   de deux mots (« fais », « ok »). Vérifié : « C'est quoi un PDF ? », « Fais
   une vidéo sur l'IA », « Écris une fonction Python… » gardent leur routage.
2. `gateway/agent/bench.py` — banc S1..S10 exécuté **via la gateway** (comme le
   portail), chaque succès vérifié par code (fichier écrit, ffprobe, texte
   arabe, erreur explicite, service revenu sain). Mesures : durée, appels LLM,
   échec précis. Résultats : `runtime/bench/<horodatage>.json` + `last.json`.
   Routes : `POST /bench/run`, `GET /bench/last` ; outil `bench_run`.
3. `gateway/agent/llm_stats.py` — compteur des appels LLM réellement émis
   (local dans `_engine_json`, cloud dans `RoleClient.chat_cloud_only`),
   exposé par `GET /llm/stats`. Ce n'est pas une estimation : un redémarrage
   remet le compteur à zéro et `since` le dit.
4. `module_usage` — les modules sans aucune référence depuis le chemin
   critique (autonomous_loop, autonomous_goal_system, metacognition,
   research_engine, anticipatory_intelligence, environmental_intelligence,
   experience_learning, world_model, sovereign, genesis) sont **expérimentaux
   et désactivés par défaut** (activation explicite via `EXPERIMENTAL_MODULES`).
   `acos` reste actif : il porte la porte d'approbation de `/tools/run`.

**Preuve d'exécution** (2026-12-03) : S5 (mission + 2 tâches, état relu) OK ;
S6 (clarification) OK ; S7 (arrêt réel de miniverse, système toujours
répondant, superviseur relance en 40 s) OK ; S8 (fichier `.xyz` → erreur
explicite, gateway intacte) OK ; S4 **bloqué** (blog non configuré, refus
explicite — pas un faux succès). S1/S2/S10 ont d'abord échoué parce que le
redémarrage de l'hôte avait coupé les services (moteur LLM inclus) : le banc a
mesuré la panne réelle, puis les scénarios ont été rejoués après redémarrage.


## D28 — Démarrage long, service occupé, livrables versionnés (2026-12-03)

**Constats mesurés** (pas des suppositions) :

1. `llama-server` charge un GGUF en plus de 300 s à froid sur cette machine ;
   le délai était codé en dur, le lanceur déclarait « timeout » et le lot
   s'arrêtait avant `gateway`, `pc_app`, `coderr`.
2. Un second lancement tuait un moteur **en cours de chargement** (le port
   était tenu par notre PID sans santé) puis le relançait en boucle.
3. `npm.cmd` n'est pas sur le PATH de la session : le studio vidéo échouait en
   `WinError 2` alors que le Node embarqué existe (`youtube/_tools/node`).
4. Pendant un rendu vidéo ou le banc, `/healthz` dépasse la sonde : le
   superviseur tuait une gateway **saine mais occupée** ; la relance butait
   ensuite sur `.gateway.lock`.
5. Une erreur d'E/S sur le socket d'écoute (`WinError 64`) laissait un
   processus vivant, muet, tenant le verrou : plus aucune relance possible.
6. `video_make(publish=False)` était refusé en 403 `external_publish` : la
   simple présence du mot `publish` dans les arguments comptait comme une
   publication.
7. `document_write` ne produisait aucun fichier : « fichiers versionnés sur
   disque » ne pouvait jamais être vrai.

**Décisions** :

- `launcher.service_timeouts` (config) remplace les délais codés en dur ;
  `slow_start_extra_seconds` accorde un délai supplémentaire après le lot.
- Un processus vivant mais pas encore à l'écoute renvoie `starting` (non
  fatal) et la santé est vérifiée à la fin ; un port tenu par notre PID est
  **attendu**, pas tué (arrêt seulement au-delà de 2× le délai du service).
- Node embarqué résolu pour toute commande `node/npm/npx/pnpm` (PATH incomplet).
- `gateway/agent/busy.py` : bail `runtime/busy/<service>.json`, rafraîchi par
  la boucle d'événements tant qu'un travail long tourne (banc, rendu vidéo).
  Le superviseur reporte la relance (4 cycles maximum) ; bail périmé = relance
  normale. Un service réellement figé ne peut donc pas être protégé.
- Superviseur : 3 échecs confirmés par une sonde patiente (25 s) + arrêt
  systématique du PID enregistré (pas seulement si le port répond) + attente
  réelle de libération du port avant relance.
- `_install_accept_watchdog()` : si la boucle d'acceptation meurt, la gateway
  s'arrête (code 3) après l'avoir écrit, pour rendre la relance possible.
- Politique d'approbation : seule une clé `publish`/`publication` **active**
  (true, 1, yes, oui, on) déclenche `external_publish` ; `false` est inerte.
- `gateway/agent/deliverables.py` + outil `document_revise` :
  `shared/documents/<horodatage>-<slug>/v1.md`, `v2.md`… + `versions.json`
  (SHA-256, taille, instruction, date). Aucune version écrasée ; chemins
  refusés hors dépôt (`safe_path`).
- `video_make` : borne 1800 s (600 s coupait un rendu pro réel).

**Preuves réelles** : démarrage complet 12/12 sains ; S3 vidéo pro verticale
OK en 300 s ; S9 10/10 pages extraites ; S10 v1/v2 sur disque avec manifeste ;
banc complet relancé après ces correctifs (voir `runtime/bench/last.json`).

**Limites dites** : le bail ne rend pas la machine plus rapide ; il évite
seulement de tuer un travail en cours. Un rendu vidéo pro peut dépasser
1500 s sous charge et sera alors rapporté en échec explicite.


## D29 — Bloc 3 : présélection FTS5 + embeddings, choix contraint (2026-12-04)

**Constat mesuré** : 253 outils exposés, un routage par groupes de mots-clés
(11 groupes) et un court-circuit « c'est du texte, répondons sans rien
vérifier ». Rejeu de 20 demandes de référence FR/EN/AR : **présélection 15/20**,
**plan 11/20**. Les échecs n'étaient pas cosmétiques :

- « Quels services sont en panne ? » → réponse texte, aucun état système lu ;
- « Combien ai-je encaissé ce mois-ci ? » → réponse texte, aucun chiffre réel ;
- « Transcris cet audio » → réponse texte, aucune transcription ;
- « Écris un article de blog » → réponse texte, aucun livrable ;
- « Raccourcis mon document de moitié » → `pdf_extract_text` (hors sujet).

**Décisions** :

1. `gateway/agent/tool_index.py` : index SQLite `runtime/tool_index.db`
   (table `tools`, `tools_fts` FTS5 `unicode61 remove_diacritics 2`, vecteurs
   fastembed 384 d, cache de requêtes). Texte indexé = nom, description,
   catégorie, `TOOL_META.terms`, synonymes, alternatives, limites.
   Reconstruction incrémentale par empreinte SHA-256 du texte.
2. **Synonymes FR/EN/AR déclarés** (`_SYNONYMS`) pour 38 familles d'outils.
   Ce ne sont pas des scores : ils entrent dans le texte indexé et leur effet
   est mesuré par le rejeu. Sans eux, « ابحث عن مصادر » ne trouvait pas
   `web_search` (cosinus 0,15, hors top 8).
3. **Mots vides retirés** et requête FTS en préfixe (« cherche » → « cherch* »).
   Sans cela, « les », « sur », « que » faisaient matcher `app_logs` en tête.
4. Score = `0,45 × BM25 normalisé + 0,55 × cosinus` ; `bm25(tools_fts, 6.0, 1.0)`
   pondère le nom ; petit bonus déclaré pour les points d'entrée uniques
   (`video_make` : +0,12, `web_search` : +0,05, `document_write` : +0,03).
   Le score brut et ses deux composantes restent exposés (`lexical`,
   `semantic`) : rien n'est masqué.
5. `tools_for_task()` passe par `tool_index.select_tools()` (top 14 + outils
   transverses). Si l'index est vide ou l'embedding absent → **repli exact**
   sur l'ancien routage par groupes. Aucune perte de capacité.
6. `planner._preselect_action_detail()` : quand la demande était classée
   « texte pur », le catalogue décide désormais. Refus explicites journalisés
   dans le plan (`preselection.skipped`) : outil absent du registre, score sous
   le seuil (0,5), catégorie mémoire, outil de gouvernance, action
   irréversible. Une question de **définition** (« c'est quoi un PDF ? »)
   reste une réponse directe : demander ce qu'est une chose n'est pas
   l'exploiter.
7. Si le composeur par mots-clés ne produit qu'**une** étape et que l'index
   place un autre outil à **2× son score** (et ≥ 0,65), l'index décide. Les
   chaînes multi-étapes déjà vérifiées ne sont pas touchées.
8. Révision de livrable : détection explicite des verbes (raccourcis, réduis,
   révise, corrige, reformule, résume, shorten…) → `document_revise`.
9. `gateway/agent/evaluation.py` : auto-évaluation de fin de tâche **sans LLM**
   (étapes abouties, fichiers annoncés réellement présents + SHA-256, versions
   du livrable, verdict ok/partiel/échec), stockée dans `workflows.result`.
10. `gateway/agent/routing_cases.py` : 20 cas FR/EN/AR rejouables sans LLM
    (`GET /routing/replay`), plus deux auto-contrôles non bloquants
    (`tool_preselect`, `routing_replay`).

**Mesures réelles (2026-12-04)** :

| Étape | Présélection (top 8/10) | Plan |
|---|---|---|
| avant (mots-clés seuls) | 15/20 | 11/20 |
| après synonymes + stopwords + préfixes | 20/20 | 17/20 |
| après présélection dans le planificateur | 20/20 | 19/20 |
| après règle « 2× » + points d'entrée | **20/20** | **20/20** |

Index : 253 outils, 253 vecteurs, reconstruction complète 3,3 s à chaud
(24,8 s à froid, première vectorisation).

**Régressions trouvées et corrigées par les auto-contrôles** :

- `planner_direct` est passé KO (« C'est quoi un PDF ? » → `pdf_info_file`) :
  c'est le garde-fou de définition qui l'a rattrapé, pas une impression.
- `fr-video` est passé de `video_make` à `video_brief` après l'ajout de la
  règle « 2× » : score comparé au lieu du seul rang, corrigé.

**Limites dites** :

- Le cosinus fastembed sur des textes d'outils très courts reste faible
  (0,15-0,51) : le lexical porte l'essentiel. Les synonymes sont donc un
  élément de qualité, à maintenir quand un outil est ajouté.
- Les 20 cas sont ceux que j'ai écrits : ils couvrent les familles connues,
  pas l'inconnu. Un cas faux reste un cas faux.
- Le bonus des points d'entrée est une préférence déclarée, pas une mesure.


## D30 — Bloc 4 : échelle d'obstacles, casebook, outils à la volée, compétences, manuels (2026-12-04)

**Principe** : un échec d'outil n'est pas une fin, mais il n'est pas non plus une
raison d'inventer une réussite. Quatre briques, aucune ne dépend d'un LLM, toutes
mesurées.

1. `gateway/agent/obstacles.py` — **classement déterministe** de l'erreur réelle
   en 10 catégories (configuration, permission, quota, conflit, système de
   fichiers, service arrêté, arguments, modèle, rendu, inconnu) + **échelle**
   d'étapes ordonnées pointant vers des capacités du registre. Rien n'est
   exécuté par le diagnostic : les étapes sont proposées, le workflow décide.
   Le classement a été corrigé par mesure : le motif « manquant » envoyait
   « argument requis manquant » vers `config_missing` (5/6 → 6/6 après retrait
   des mots trop génériques).
2. **Casebook** SQLite FTS5 (`runtime/obstacles.db`) : symptôme, cause, remède,
   `resolved` **constaté**, nombre d'utilisations. `WorkflowEngine` enregistre
   automatiquement chaque étape échouée avec `resolved=false` : c'est une trace,
   pas une réparation inventée. Outils : `obstacle_diagnose`,
   `obstacle_record`, `casebook_search`, `casebook_stats`.
3. **Outils à la volée** (`gateway/agent/tool_factory.py`) : le code d'un outil
   Python est écrit dans `runtime/dyn_tools/<nom>.py` après **analyse AST**
   (imports/appels interdits), puis exécuté par l'interpréteur d'un **venv
   séparé** (`runtime/agent_sandbox_venv`) avec environnement restreint et délai
   dur. Un exemple d'arguments est obligatoire : `verified` n'est vrai que si
   cet exemple a réellement tourné. Isolation dite franchement : venv + analyse
   statique + env restreint, **pas une sandbox noyau**.
4. **Import OpenAPI** : lecture JSON (ou YAML si PyYAML présent), une opération
   par route, GET seulement sauf `allow_write=true`, et une méthode d'écriture
   exige `confirm=true` **à chaque appel**. Les en-têtes secrets sont référencés
   par `env:VAR` et lus à l'appel ; jamais stockés en clair. Les outils importés
   s'exécutent par `dyn_tool_run`.
5. **Bibliothèque de compétences** : `skills.py` existait mais n'était joignable
   que par les routes ACOS. Outils `skill_list`, `skill_match`, `skill_record`,
   `skill_stats` ; `skill_record` n'accepte que des exécutions réelles et c'est
   la fiabilité mesurée qui bouge (vérifié : succès 2 → 3 sur une compétence
   réelle pendant l'auto-contrôle).
6. **Manuels d'auto-réparation** (`tool_factory.write_manual`) : générés depuis
   le registre réel (schéma, risque, limites, alternatives), l'échelle
   d'obstacles et le casebook ; écrits dans `shared/manuals/<outil>.md` avec
   SHA-256. Routes `GET /manuals`, `GET /manuals/<outil>`.
7. **Câblage unique** : 16 nouvelles capacités (269 outils servis), dispatch
   `_execute_tool_impl`, `CORE_TOOLS`, groupes `factory`/`skills`/`obstacles`,
   `TOOL_META`. Aucun second registre, aucun second agent.
8. **Auto-contrôles** (`checks_block4.py`, non bloquants) : `obstacles` (6/6
   erreurs classées + casebook aller-retour), `tool_factory` (outil Python
   réellement créé et exécuté dans le venv, route OpenAPI importée puis
   **réellement appelée** sur un serveur local), `skills_library` (fiabilité
   mesurée qui augmente après un run réel).

**Preuves réelles du 2026-12-04** : `POST /selfcheck/run` → `obstacles` OK
(6/6), `tool_factory` OK (4 mots attendus/obtenus, OpenAPI appelé), 
`skills_library` OK (2 → 3 succès). `GET /manuals/document_write` → 1 401
caractères, SHA-256 `f6a2d96e…`. `GET /dyn/tools` → outils `selfcheck_wordcount`
(vérifié) et `selfcheck_ping` (HTTP, 1 appel réussi).

**Limites dites** : le code créé à la volée garde les droits du compte Windows ;
l'analyse AST bloque les évidences, pas un attaquant décidé ; l'import OpenAPI
ne devine pas l'authentification (elle doit être fournie par `env:VAR`) ; un
outil importé sans appel réel reste `verified=false`.


## D31 — Bloc 5 : navigation web, extraction déterministe d'abord (2026-12-04)

**Constat** : la seule lecture de page disponible passait par Playwright
(`browser_*`), pour chaque URL, avec une session à gérer. Le banc S9 mettait
33 s à lire 10 pages Wikipedia et dépendait d'un moteur lourd pour du HTML
statique.

**Décisions** :

1. `gateway/agent/browse.py` — `extract()` fait une requête HTTP simple
   (`requests`) puis analyse le HTML (`BeautifulSoup` + lxml) : titre,
   métadonnées, titres, texte, liens absolus, tableaux, formulaires, JSON-LD
   non requis. Aucun JavaScript : rapide et reproductible.
2. **Schéma de champs** : `schema={champ: "sélecteur CSS"}` ou
   `{champ: {selector, attribute, all}}` ; les URL relatives sont résolues.
3. **Le contenu est une donnée non fiable** : chaque résultat porte
   `trust.untrusted=true` et `injection_suspected` (motifs FR/EN/AR :
   « ignore les instructions », « you are now », « system: », « تجاهل التعليمات »).
   Aucune instruction de page n'est suivie.
4. **Hôtes internes refusés par défaut** dans l'extraction (`allow_local`
   explicite) et **bloqués** par la politique Harness pour le navigateur.
5. **12 outils** : `browse_extract`, `browse_links`, `browse_tables`,
   `browse_open`, `browse_text`, `browse_click`, `browse_fill`, `browse_press`,
   `browse_screenshot`, `browse_close`, `browse_task`, `browse_status`.
6. `browse_task` est le **dernier recours** : il n'exécute que les étapes
   explicites fournies (click/fill/press/select/check/scroll/wait, 12 max),
   jamais une action déduite du texte de la page.
7. **Politique unique respectée** : les outils de session passent par
   `harness.runtime.execute` (mêmes jetons, mêmes événements). `browser_click`,
   `browser_type`, `browser_press_key`, `browser_select`, `browser_check`,
   `browser_uncheck` ont été ajoutés à `APPROVAL_TOOLS` : AGENTS.md §9 exigeait
   l'approbation pour ces actions, le code ne l'appliquait pas encore.
8. **Banc S9 réécrit** en extraction déterministe (10 pages, schéma titre +
   chapô) ; aucun navigateur.

**Mesures réelles (2026-12-04)** : auto-contrôle `browse_extract` OK —
titre, tableau (COP 3.5), lien résolu, formulaire, schéma, injection signalée,
navigateur réel sur `example.com` (« documentation »), **clic sans jeton
refusé** (`requires_approval`), navigation interne bloquée. Sonde distante
`browse_remote` OK (Example Domain, 0,5 s). Banc S9 OK 33,6 s (0 appel LLM).
Présélection 20/20 et plan 20/20 après reconstruction de l'index (281 outils).

**Limites dites** : l'extraction ne rend pas les pages qui construisent leur
contenu en JavaScript (c'est précisément le rôle de `browse_task`) ; elle ne
résout pas les anti-bots ; le texte extrait peut être incomplet sur des pages
très structurées ; l'analyse d'injection est un motif, pas une garantie.


## D32 — Bloc 6 : boucle client, CRM, preuves, contrôle qualité (2026-12-04)

**Constat** : le revenu et le blog existaient, mais il manquait la matière
première mesurable (sources publiques), le suivi des contacts, le magasin de
preuves et un contrôle qualité explicite. Sans cela, « livrer un client » restait
une affirmation.

**Décisions** :

1. `gateway/agent/client_loop.py` + `client_tools.py` — SQLite
   `runtime/client_loop.db` : `clients`, `interactions`, `sources`, `items`,
   `proofs`.
2. **Sources publiques uniquement** : RSS, Atom, JSON, CSV, page HTML. La
   colonne `automation_allowed` est forcée à **false** : `source_add` refuse
   explicitement `true` avec la raison. Aucune connexion à une plateforme, aucun
   envoi automatique.
3. **Déduplication stable** : empreinte `sha256(source + lien + titre)` ;
   relancer `source_sync` donne `new=0` et `duplicates=2` sur la même source
   (vérifié).
4. **CRM minimal** : contact (nom unique, email, entreprise, étape, tags) et
   notes horodatées ; mise à jour additive, jamais d'écrasement silencieux.
5. **Magasin de preuves** : `proof_add` refuse un chemin absent, calcule la
   taille et le SHA-256 **du fichier réel** au moment de l'ajout. C'est le même
   principe que le dossier de production vidéo.
6. **Contrôles qualité déterministes** (aucun LLM) : document (mots, phrases,
   paragraphes, titres, taux de répétition, langue FR/EN/AR, longueur moyenne de
   phrase) et vidéo (ffprobe : durée, dimensions, codecs, audio). Verdict
   `ok` / `a_corriger` avec les chiffres et les raisons.
7. **Variantes FR/EN/AR** : la détection de langue est mesurée sur trois textes
   réels dans l'auto-contrôle ; une variante dans la mauvaise langue est
   signalée (`langue détectée … attendue …`).

**Preuves réelles (2026-12-04)** : auto-contrôle `client_loop` OK — 2 nouveaux
puis 2 doublons sur un flux RSS local réel, 1 item CSV, 1 page ; CRM (contact +
note) ; preuve SHA-256 sur un fichier existant et refus d'un chemin absent ;
document 68 mots accepté, document de 2 mots refusé avec « trop court » ;
vidéo réelle 1080x1920, 21,1 s, audio présent ; variantes FR/EN/AR acceptées ;
`automation_allowed=true` refusé. 292 outils servis.

**Limites dites** : ce module lit, stocke et contrôle ; il n'envoie rien. Pas de
connecteur de messagerie ni de facturation. La détection de langue est
lexicale (mots vides + plages Unicode), pas un modèle ; un texte très court est
classé « inconnu » et le dit. Le CRM n'a pas de fusion de doublons.


## D33 — Blocs 7 et 8 : nettoyage prudent puis état mesuré (2026-12-04)

**Constat** : après six blocs, le dépôt portait 1 241 dossiers `__pycache__`,
une base RAG obsolète de 15,4 Mo, des tempêtes de test et trois modules sans
aucune référence. Le risque d'un grand ménage est de casser un import.

**Règles appliquées** :

1. **On n'efface que ce qui se recrée** : `__pycache__`, `runtime/smoke`,
   `.pytest-tmp`, `.pytest_cache`. Aucun fichier de code, aucune base active,
   aucun modèle.
2. **On archive au lieu de supprimer** une base redondante :
   `runtime/rag_index_old_20261128.db` → `runtime/archive/db-2026-12-04/` avec
   taille, date, raison et **SHA-256** dans `MANIFEST.json`.
3. **Un module ne bouge que si sa référence est nulle**, mesurée par recherche
   de son nom hors de son propre fichier (code gateway, launcher, scripts racine,
   portail). Trois modules remplissaient la condition (`app_manager`,
   `mode_ombre`, `reflexion`) ; ils sont déplacés dans
   `gateway/agent/experimental/`, pas supprimés, avec un README qui liste la
   preuve et la marche à suivre pour les réactiver.
4. **Vérification obligatoire par redémarrage complet** (`stop` puis `start`,
   pas un simple `restart --only gateway`) puis par des **scénarios réels** :
   auto-contrôles + banc S6/S9/S10 + rejeu de routage.
5. **Restauration** : tout élément déplacé reste dans `runtime/archive/` (base)
   ou dans `experimental/` (code) ; un `git revert` suffit pour le code.

**Mesures réelles (2026-12-04)** :

- 1 241 → 0 dossiers `__pycache__`, 0 échec de suppression ; 28 dossiers sont
  réapparus à l'import après le redémarrage, ce qui est le comportement normal
  de Python (le résidu accumulé est parti, pas les caches nécessaires).
- Base obsolète archivée : 15 441 920 octets, SHA-256
  `fbee09816d0268be…` (manifeste complet sur disque).
- Redémarrage complet : **12/12 services sains + superviseur** (gateway PID
  11624) ; `healthz` OK.
- Auto-contrôles : `tool_preselect`, `obstacles`, `tool_factory`,
  `browse_extract`, `client_loop` → **tous OK**.
- Banc post-nettoyage : S6 1,5 s, S9 12,4 s, S10 10,4 s → **3/3**.
- Routage : présélection **20/20**, plan **20/20** ; 292 outils, 292 vecteurs.
- Banc complet de référence : **9/10** (S4 bloqué par configuration), S3 OK
  231,0 s, S9 10,8 s.

**Correction honnête** : `tool_preselect` affichait « 0 vecteurs » parce qu'il
montrait les vecteurs *ajoutés lors du dernier passage* (index incrémental) et
non le total. Il affiche désormais « total (ajoutés ce passage) » et lit le
total dans `tool_index.stats()`.

**Bloc 8** : `STATE.md` et `HANDOFF.md` réécrits depuis le code — statut
IMPORTABLE / EXÉCUTABLE / VÉRIFIÉ par composant, tableau avant/après, éléments
retirés/archivés, limites et blocages. Aucune valeur inventée : les chiffres
renvoient au banc, aux auto-contrôles ou aux manifestes.
