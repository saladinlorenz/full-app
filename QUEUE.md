# QUEUE — reprise exacte

Mis à jour : 2026-11-29. Une ligne = une action livrable. Ne pas sauter les
blocs ; chaque livraison exige code + registre + self-check réel + mode d'emploi.

## Fait et vérifié
- [x] A.1 `POST /v1/embeddings` + cache SQLite + verrou thread. Preuve :
      384 dims, 3 textes 2,353 s puis 0,004 s, `cache_entries=4`.
- [x] A.2 manifestes (19, 12 actifs, 0 erreur), `/apps`, lanceur et
      `app_manager` sur le même registre. Self-check `manifests` OK.
- [x] A.3 lanceur unique `start.bat`/`stop.bat`/`status.bat`, `--only`,
      logs rotatifs, refus des processus étrangers, reprise d'un port tenu par
      notre propre processus sans santé.
- [x] A.4 artefacts de test et 30 scripts jetables en quarantaine
      `_corbeille/LOT2_2026-11-29` (SHA-256), `.gitignore` mis à jour.
- [x] Auto-check intégré : `gateway/agent/selfcheck.py`, 4/4 OK, DB
      `gateway/selfcheck.db`.
- [x] Routage : définition -> réponse directe ; actualité fraîche -> web_search.

## Prochain point de reprise
1. [ ] B.1/B.2 — re-prouver le coffre et l'interception par un test réel
   (faux secret généré, référence `{{secret:...}}`, suppression ensuite).
2. [ ] B.3 — assistant de configuration guidée FreeLLMAPI/Postiz/email :
   `gateway/agent/setup_assistant.py`, routes `/setup/status|check`, capacité
   `setup_status`, mode d'emploi généré.
3. [ ] B.4 — descriptions honnêtes des capacités et `KEYS_TODO` sans secret.
4. [ ] C — self-model : registre vivant, santé, quotas, coûts, latence,
   « ce que je peux faire maintenant », manques + approbation, coût estimé.
5. [ ] D.1 — brief structuré + « ce que j'ai compris » + questions minimales.
6. [ ] D.2 — présélection FTS5 + embeddings + choix contraint par schéma.
7. [ ] D.3 — fiches spécialistes ; D.4 macro-outils ; D.5 styles vidéo
   dynamiques ; D.6 vérificateur mesurable ; D.7 versions de livrable ;
   D.8 un seul planificateur.
8. [ ] E — mémoire/RAG continu : working/episodic/semantic/procedural,
   indexation incrémentale, hybride FTS5+vecteurs+rerank, consolidation.
9. [ ] F — apprentissage : journal de trajectoires, évaluation hors ligne,
   routeur appris progressif, export anonymisé.
10. [ ] G — résilience : chaîne de repli, disjoncteurs, budgets, reprises,
    file dégradée, watchdog, sauvegardes, arrêt global.
11. [ ] H — autonomie briques 6–9, politiques de risque, approbations, audit,
    kill switch, connecteurs réels en dry-run puis approbation.
12. [ ] I — ordonnanceur CPU, caches, schémas compacts, métriques.
13. [ ] J — portail ; K — docs générées ; L — 8 recettes réelles.

## Commandes de reprise
```powershell
cd 'E:\my full app'
python launcher.py status
python launcher.py restart --only gateway
python -m py_compile gateway/server.py gateway/agent/selfcheck.py
Invoke-RestMethod http://127.0.0.1:8000/selfcheck/status | ConvertTo-Json -Depth 6
```

## Blocages humains connus
- Freesound : grant `client_credentials` à activer sur l'app.
- Google Geocoding : activer l'API sur le projet de la clé.
Aucun autre blocage : les 12 services sont sains, 155 capacités prêtes,
3 dégradées (maps).


## Bloc 1 — fait (2026-12-02)
- [x] Superviseur borné + journal d'incidents + respect de l'arrêt volontaire.
- [x] `/services` et `/apps` non bloquants (cache + sondes parallèles).
- [x] `safe_path` central appliqué aux writers qui utilisaient le CWD.
- [x] UTF-8 forcé (processus + sous-processus).
- [x] Outils `supervisor_status`, `services_status`, `paths_check` + 4 self-checks.

## Bloc 2 — fait (2026-12-03)
- [x] Banc de 10 scénarios (S1..S10) exécuté par code, mesures enregistrées
      (`runtime/bench/last.json`). S4 réellement bloqué (blog non configuré).
- [x] Baseline `module_usage` sur le chemin critique (appels réels seulement) :
      chef 37, harness 68, paths 1, le reste 0.
- [x] Ablation des modules SOVEREIGN/GENESIS/ACOS/… un par un (STATE.md §4).
- [x] `STATE.md` : autorité unique chef → planner → workflow → registre.

## Bloc 3 — fait (2026-12-04)
- [x] `gateway/agent/tool_index.py` : FTS5 (BM25, préfixes, mots vides) +
      embeddings fastembed 384 d, cache de requêtes, synonymes FR/EN/AR.
- [x] Présélection 20/20 et plan 20/20 au rejeu (`GET /routing/replay`),
      contre 15/20 et 11/20 avant.
- [x] `tools_for_task` et `planner` utilisent l'index (repli exact si absent).
- [x] Choix contraint : registre + schéma + `_validate_tool_args` inchangés.
- [x] Macro-outils : `video_make` (pro|rapide) point d'entrée unique.
- [x] Révision versionnée : `document_revise` + `deliverables.py` (v1/v2 + manifeste).
- [x] Auto-évaluation de fin de tâche sans LLM (`evaluation.py`).
- [x] 2 auto-contrôles non bloquants (`tool_preselect`, `routing_replay`).

## Bloc 4 — fait (2026-12-04)
- [x] Échelle d'obstacles (`obstacles.py`) : 10 catégories, 6/6 erreurs réelles
      classées par l'auto-contrôle ; les étapes pointent vers des capacités réelles.
- [x] Casebook FTS5 (`runtime/obstacles.db`) : enregistrement automatique des
      étapes échouées (`resolved=false`), outils `obstacle_*`/`casebook_*`.
- [x] Outils à la volée (`tool_factory.py`) : analyse AST + venv séparé
      `runtime/agent_sandbox_venv`, exemple réel obligatoire pour `verified`.
- [x] Import OpenAPI : GET par défaut, `allow_write` + `confirm` pour les
      écritures, en-têtes `env:VAR` jamais stockés.
- [x] Bibliothèque de compétences exposée : `skill_list/match/record/stats`
      (fiabilité mesurée, vérifiée 2 → 3 succès).
- [x] Manuels d'auto-réparation `shared/manuals/<outil>.md` (schéma + échelle +
      casebook + SHA-256) ; routes `/manuals`.
- [x] 3 auto-contrôles non bloquants (`obstacles`, `tool_factory`, `skills_library`).
- [x] 269 outils servis, un seul registre et un seul dispatch.

## Bloc 5 — fait (2026-12-04)
- [x] Extraction déterministe `browse_extract` (requests + BeautifulSoup/lxml),
      schéma de champs, tableaux, formulaires, liens ; 281 outils servis.
- [x] Contenu de page = donnée non fiable : `trust.untrusted` +
      `injection_suspected` (FR/EN/AR), aucune instruction suivie.
- [x] Hôtes internes refusés par défaut et bloqués par la politique Harness.
- [x] Noyau de 12 outils navigateur ; `browse_task` en dernier recours
      (étapes explicites uniquement, 12 max).
- [x] Clic/saisie/touche/select/check passés sous `APPROVAL_TOOLS`
      (alignement AGENTS.md §9) ; vérifié : clic sans jeton → `requires_approval`.
- [x] Banc S9 réécrit sans navigateur (OK 33,6 s, 0 appel LLM).
- [x] 2 auto-contrôles (`browse_extract`, `browse_remote`) non bloquants.

## Bloc 6 — fait (2026-12-04)
- [x] Boucle client `client_loop.py` : RSS, Atom, JSON, CSV, page HTML ; SQLite
      `runtime/client_loop.db` ; `automation_allowed` forcé à false (refus explicite).
- [x] Déduplication stable : 2 nouveaux puis 0 nouveau / 2 doublons vérifié.
- [x] CRM minimal : contacts, notes horodatées, mise à jour additive.
- [x] Magasin de preuves : fichier obligatoire, taille + SHA-256 réels ; chemin
      absent refusé.
- [x] Contrôles qualité déterministes document (mots, titres, répétition, langue
      FR/EN/AR) et vidéo (ffprobe) ; variantes FR/EN/AR mesurées.
- [x] 11 outils + 1 auto-contrôle non bloquant (`client_loop`) ; 292 outils servis.

## Bloc 7 — fait (2026-12-04)
- [x] Base RAG obsolète archivée avec empreinte :
      `runtime/archive/db-2026-12-04/` + `MANIFEST.json` (SHA-256 `fbee0981…`).
- [x] 1 241 dossiers `__pycache__` supprimés (0 restant) + tempêtes de test
      (`runtime/smoke`, `.pytest-tmp`, `.pytest_cache`).
- [x] 3 modules sans référence déplacés dans `gateway/agent/experimental/`
      (`app_manager`, `mode_ombre`, `reflexion`) avec README et preuve.
- [x] Vérification par arrêt complet + `launcher.py start` : 12/12 sains +
      superviseur ; auto-contrôles OK ; banc S6/S9/S10 3/3 ; routage 20/20.

## Bloc 8 — fait (2026-12-04)
- [x] `STATE.md` : statut IMPORTABLE/EXÉCUTABLE/VÉRIFIÉ par composant, banc
      final 9/10, nettoyage mesuré, limites mises à jour.
- [x] `HANDOFF.md` réécrit : état réel, tableau avant/après, éléments retirés,
      blocages, commandes de reprise.
- [x] Décision D33 consignée dans `DECISIONS.md` (règles de nettoyage + preuves).



## Reprise
```powershell
cd 'E:\my full app'
python launcher.py status
python -c "import urllib.request,json;print(json.load(urllib.request.urlopen('http://127.0.0.1:8000/selfcheck/status'))['latest'])"
```
