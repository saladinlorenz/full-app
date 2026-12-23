# HARNESS — Phase 4 (System Engine) : état vérifié

> Date : 2026-12-01. Phase 4 **démarrée après vérification des critères d'entrée**
> (voir `HARNESS_PHASE4_TRANSITION.md` §1). Ce document ne décrit que ce qui a
> été **exécuté et mesuré** sur la machine, jamais une intention.

## 1. Ce qui existe réellement

| Fichier | Rôle |
|---|---|
| `gateway/harness/computer/system/engine.py` | `SystemEngine` : workspaces par mission, écriture/lecture confinées, exécution `subprocess` (`shell=False`), quotas RAM/CPU/disque/sortie, arrêt de l'arbre de processus, historique `runs.jsonl` |
| `gateway/harness/computer/system/tools.py` | 8 outils du registre unique : `system_status`, `system_workspace`, `system_write_file`, `system_read_file`, `system_list_files`, `system_run`, `system_runs`, `system_kill` |
| `gateway/harness/computer/system/__init__.py` | export du moteur |
| `gateway/harness/runtime.py` | routage `system_*`, statut réel, `harness_verify` inclut le moteur système, jetons liés à une décision ACOS pour `system_run`/`system_kill` |
| `gateway/harness/policies.py` | `ACOS_APPROVAL_TOOLS`, `acos_decision_approved()` (lecture de la décision humaine persistée), approbations `system_write_file`/`system_kill` |
| `gateway/harness/tools.py` | schémas système ajoutés à la façade unique (222 outils au registre) |
| `gateway/agent/capabilities.py` | métadonnées de risque des 8 outils système |
| `gateway/server.py` | groupe d'outils `harness`, timeouts, `/harness/sessions` expose `system`, `/tools/run` accepte une décision ACOS approuvée (`approval_request_id`), `/harness/approve` passe par le runtime |
| `smoke/system_engine_proof.py` | preuve locale : 18 contrôles |
| `smoke/system_engine_http_proof.py` | preuve HTTP via la gateway : 15 contrôles |
| `smoke/system_engine_quotas.py` | preuve des quotas RAM/CPU et de la concurrence : 8 contrôles |

Aucune dépendance nouvelle : `psutil` était déjà installé (utilisé par la
Phase 3), le reste est la bibliothèque standard (`subprocess`, `shutil`,
`threading`, `sqlite3`, `shlex`).

## 2. Double porte d'approbation (réellement appliquée)

Pour `system_run` et `system_kill`, les deux portes sont **cumulatives** :

1. **Porte ACOS** (`gateway/agent/permissions.py`) : le premier appel via
   `POST /tools/run` renvoie `403` + une demande persistée `perm-…`. Un humain
   tranche avec `POST /permissions/{id}/decide {"approved": true}`.
2. **Jeton Harness** : `POST /harness/approve` refuse d'émettre un jeton tant
   qu'aucune décision ACOS **approuvée** ne couvre exactement le même outil et
   les mêmes arguments (`policy.acos_decision_approved`). Le jeton est ensuite
   à usage unique et lié au hachage exact des arguments.
3. `POST /tools/run` rejoue l'action avec `approval_request_id` (la décision
   humaine) **et** `approval_token` (le jeton). Si l'un des deux manque, rien
   n'est exécuté.

Preuve HTTP (sortie réelle) :

```
OK  porte ACOS: 403 + demande persistée :: {"request": "perm-98479a767b263b", "categories": ["unapproved_component"]}
OK  jeton Harness refusé sans décision humaine :: {"decision": "requires_human_decision", "reason": "identifiant de décision ACOS requis"}
OK  décision humaine enregistrée :: "perm-98479a767b263b"
OK  jeton Harness émis après décision
OK  exécution HTTP rc=0 + stdout vérifié :: {"run_id": "run_38ae23a2d773", "pid": 10592, "returncode": 0, "stdout": "42\r\n"}
```

## 3. Critères d'acceptation Phase 4 — tous mesurés

| # | Critère | Preuve réelle |
|---|---|---|
| 1 | Script Python dans un workspace mission | `preuve.txt` (8 o, SHA-256 `7d2dfbdc…`), `python -c "print(6*7)"` → rc=0, stdout `42`, `run_c04f8478775f` |
| 2 | Commande destructrice refusée | `system_run "shutdown /s /t 0"` → `decision: "denied"`, motif `\bshutdown\b`, même après les deux approbations |
| 3 | Approbation obligatoire | sans jeton → `requires_approval` ; sans décision ACOS → `requires_human_decision` ; avec les deux → exécution. `harness_approve` HTTP passe désormais par le runtime |
| 4 | Isolation | `phase4-other-mission` : 0 fichier ; `..`, `..\..`, `C:\Windows\win.ini` refusés (`ValueError`) ; `cwd` relatif confiné dans `workspaces/<mission>/sous` |
| 5 | Timeout réel | `time.sleep(30)` avec `timeout=3` → `timed_out: true`, arrêt en 3,31 s, `rc=15` |
| 6 | Journalisation | `SYSTEM_EXEC_STARTED/COMPLETED/FAILED/REFUSED`, `WORKSPACE_FILE_WRITTEN`, `SYSTEM_PROCESS_KILLED` dans `runtime/harness/harness.db` (491 événements) |
| 7 | Quotas | RAM : 182,2 Mo mesurés pour un seuil de 120 Mo → arrêt `quota_kind:"rss"` ; CPU : 2,14 s pour un seuil de 2 s → arrêt `quota_kind:"cpu"` ; sortie plafonnée à 200 Ko ; disque vérifié (> 500 Mo libres) ; 1 exécution active par mission, 2 globales |
| 8 | Intégration HTTP | `POST /tools/run {"system_run"}` fonctionne avec la porte ACOS + jeton (voir §2) |

Aucune valeur simulée : chaque refus renvoie `ok:false` et la raison exacte,
chaque succès renvoie le code retour, la durée, le PID et la sortie réels.

## 4. Preuves locales (hors gateway)

`python smoke/system_engine_proof.py` → **18/18**, dont :

- 3 tentatives d'évasion de répertoire refusées ;
- écriture/lecture/listing réels dans `runtime/harness/workspaces/phase4-local-proof/` ;
- exécution `python -c "print(6*7)"` → rc=0, stdout `42`, 0,27 s ;
- `cwd` relatif `sous` → `…\phase4-local-proof\sous` ;
- timeout dur (3,31 s pour 3 s) ;
- `shutdown` refusé ;
- isolation entre missions ;
- `system_kill` d'un PID non possédé refusé ;
- historique `runs.jsonl` (994 o pour la mission HTTP).

`python smoke/system_engine_quotas.py` → **8/8** (RAM, CPU, reprise après
quota, une exécution active maximum par mission, exécution concurrente qui
aboutit).

## 5. Non-régression

| Contrôle | Résultat |
|---|---|
| `python smoke/harness_phase3_demo.py` | `ok:true`, `failures: []` (Notepad, 26 nœuds UIA, 1 `EditControl`, 6 menus, texte vérifié, fermeture propre) |
| `POST /harness/verify` | `ok:true` — python 3.12.10, Chromium 145.0.7632.6, `uiautomation` 2.0.29, `system` actif, journal OK, disque 414 Go libres |
| `GET /tools` | 222 outils, dont 8 `system_*` (les 56 outils Phase 2/3 restent présents) |
| `GET /harness/sessions` | expose `browser`, `desktop`, `system` |

## 6. Limites assumées (aucune n'est masquée)

1. **Ce n'est pas une sandbox noyau** : le programme exécuté garde les droits
   du compte Windows qui fait tourner la gateway. L'isolation est
   « répertoire + environnement + quotas ». C'est écrit dans `system_status`.
2. **`shell=False`** : pas d'interprétation de `|`, `>`, `&&`. Il faut passer
   par un script (`python script.py`) ; c'est volontaire (pas d'injection).
3. **Quotas échantillonnés toutes les 150 ms** : un pic très bref peut
   dépasser la valeur avant l'arrêt (mesuré : 147–182 Mo pour un seuil de
   120 Mo). Le processus est tué, mais le pic réel est supérieur au seuil.
4. **`system_run` depuis la boucle LLM** : sans décision ACOS préalable, le
   jeton Harness est refusé (`requires_human_decision`). C'est le
   comportement voulu — l'humain doit trancher — mais cela signifie que
   l'agent doit demander l'approbation hors bande, pas s'auto-approuver.
5. **Jetons non consommés** : les approbations émises puis non utilisées
   restent comptées `approvals_pending` jusqu'à expiration ; `harness_recover`
   purge les expirées, pas les valides.
6. **Workspaces conservés** : aucune purge automatique (les preuves doivent
   rester relisibles). Le disque est contrôlé avant chaque lancement.
7. **Une seule machine** : les chemins et l'outillage sont Windows ; le moteur
   ne prétend pas être portable tel quel (le code utilise `taskkill` en
   secours et `CREATE_NEW_PROCESS_GROUP`).

## 7. Fichiers modifiés / créés

- Créés : `gateway/harness/computer/system/{__init__,engine,tools}.py`,
  `smoke/system_engine_proof.py`, `smoke/system_engine_http_proof.py`,
  `smoke/system_engine_quotas.py`, ce document.
- Modifiés : `gateway/harness/{runtime,policies,tools}.py`,
  `gateway/agent/capabilities.py`, `gateway/server.py`,
  `HARNESS_PHASE4_TRANSITION.md`, `AGENTS.md`.
- Aucun binaire, aucun `.gguf`, aucun modèle llama.cpp, aucune app existante
  modifiée.
