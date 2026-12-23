# HARNESS — Transition Phase 3 → Phase 4 (System Engine)

> Date : 2026-12-01. Les critères d'entrée ci-dessous ont été **revérifiés et
> remplis** avant tout code. La Phase 4 est maintenant **démarrée** : l'état
> réel, les preuves et les limites sont dans `HARNESS_PHASE4_STATUS.md`.
> Ce document reste la référence des critères d'entrée et du périmètre.

## 1. Critères d'entrée (tous remplis)

| # | Critère | Preuve |
|---|---|---|
| 1 | Desktop Engine exécute des actions réelles | `smoke/harness_phase3_demo.py` → `ok:true` |
| 2 | Chaque action produit une observation + vérification | champ `verified` + `observation` dans chaque réponse |
| 3 | Actions sensibles sous approbation humaine | jetons `ap_…` usage unique + porte ACOS (`perm-…`) |
| 4 | Isolation par mission | `DesktopSession`, dossiers par mission, PIDs suivis |
| 5 | Reprise après blocage | `harness_recover` (sessions orphelines, temp, jetons) |
| 6 | Intégration au Runtime unique | `/tools`, `/tools/run`, `/harness/*`, journal `harness.db` |
| 7 | Aucune dépendance payante/cloud | Playwright, UIA, psutil, Pillow uniquement |

## 2. Périmètre Phase 4 (System Engine)

Objectif : exécuter des commandes et programmes locaux dans un **workspace isolé
par mission**, avec quotas et preuves, sans jamais contourner la porte de
permissions.

### 2.1 Composants prévus

- `gateway/harness/computer/system/engine.py`
  - exécution `subprocess` avec `shell=False`, argv explicite ;
  - `cwd` forcé dans `runtime/harness/workspaces/<mission_id>/` ;
  - env restreint (pas de secrets d'environnement transmis) ;
  - capture stdout/stderr bornée, code retour, durée, arbre de processus ;
  - timeout dur + kill de l'arbre (`psutil`).
- `gateway/harness/computer/system/tools.py`
  - `system_run`, `system_status`, `system_workspace`, `system_list_files`,
    `system_write_file`, `system_read_file`, `system_runs`, `system_kill`
    (l'historique persistant `system_runs` remplace `system_read_output` ;
    la liste des processus se lit dans `system_runs`/`system_status`, donc
    `system_list_processes` n'a pas été dupliqué).
- Politique (`policies.py` déjà en place) :
  - liste blanche d'exécutables, refus des motifs destructeurs,
    approbation obligatoire pour tout `system_run`.
- Quotas (12 Go RAM, MX130 2 Go) :
  - 1 exécution lourde par mission, 2 en parallèle global ;
  - plafonds CPU/RAM surveillés par `psutil`, arrêt au dépassement ;
  - espace disque minimal vérifié avant lancement.

### 2.2 Invariants à préserver

1. Un seul point d'entrée : `harness/runtime.execute` → `system_tools.execute`.
2. Aucune valeur simulée : une commande refusée ou échouée renvoie
   `ok:false` + `stderr` réel.
3. Les 56 outils Phase 2/3 restent inchangés et fonctionnels.
4. Les applications, adapters et modules SOVEREIGN existants ne sont pas touchés.
5. Les actions sensibles restent soumises à **deux** portes (ACOS + Harness).

## 3. Critères d'acceptation Phase 4 (à remplir avant Phase 5)

| # | Critère | Mesure attendue |
|---|---|---|
| 1 | Exécuter un script Python dans un workspace mission | fichier créé, code retour 0, sortie capturée |
| 2 | Refus d'une commande destructrice | `decision:"denied"`, aucun effet de bord |
| 3 | Approbation obligatoire | sans jeton → `requires_approval` ; avec jeton → exécution |
| 4 | Isolation | un script ne voit pas les fichiers d'une autre mission |
| 5 | Timeout réel | processus tué, `ok:false`, durée mesurée |
| 6 | Preuve journalisée | événements `SYSTEM_EXEC_STARTED/COMPLETED/FAILED` |
| 7 | Quotas | dépassement RAM/CPU → arrêt + raison explicite |
| 8 | Intégration HTTP | `/tools/run {"system_run"}` fonctionne avec la porte ACOS |

> **État au 2026-12-01** : les 8 critères sont mesurés et remplis — preuves
> exactes (run ids, sorties, quotas) dans `HARNESS_PHASE4_STATUS.md` §3.

## 4. Risques identifiés

| Risque | Mitigation prévue |
|---|---|
| Évasion de répertoire (`..`, chemins absolus) | résolution + `is_relative_to(workspace)` obligatoire |
| Fuite de secrets via environnement | env reconstruit en liste blanche |
| Processus orphelins | kill de l'arbre + `reap` au démarrage |
| Saturation disque/RAM | quotas + contrôle avant lancement |
| Confusion « sandbox » | documenter clairement : isolation de répertoire + quotas, **pas** une VM |

## 5. Ce qui n'entre PAS dans la Phase 4

- Aucune machine virtuelle, aucun conteneur (directive AGENTS.md).
- Aucun service cloud, aucune API payante.
- Aucune modification des binaires, `.gguf` ou de llama.cpp.
