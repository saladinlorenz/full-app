# Plan de nettoyage — inventaire et preuves

Date : 2026-11-28. Périmètre : `E:\my full app`.
Mesure exécutée : `Get-ChildItem -Recurse -File -Force | Measure-Object` → **99 792 fichiers, 15 783,5 Mo**.

## 1. Inventaire par zone

| Zone | Fichiers | Mo | Classement | Décision |
|---|---:|---:|---|---|
| `pc_app/` | 18 229 | 11 400,2 | RUNTIME + modèles | conserver ; les `.gguf`/binaires ne sont jamais touchés |
| `youtube/` | 54 522 | 3 624,7 | RUNTIME + node_modules | conserver |
| `app a integrer/` | 10 591 | 217,8 | OUTILS DEV (non suivi) | conserver hors git |
| `shared/` | 2 590 | 56,2 | DATA | conserver, jamais supprimer |
| `edit pdf/` | 81 | 25,8 | RUNTIME | conserver |
| `runtime/` | 21 | 14,8 | DONNÉES D'EXÉCUTION | conserver (logs/PID/heartbeat) |
| `gateway/` | 139 | 7,1 | RUNTIME + `agent.db` | conserver ; `agent.db` interdit à la suppression |
| `freellmapi/` | 117 | 5,6 | RUNTIME | conserver |
| `coderr/` | 586 | 1,4 | RUNTIME | conserver |
| `tests/` | 68 | 0,8 | TESTS HISTORIQUES | archiver hors worktree, tag `archive-tests` |
| `smoke/` | 3 | ~0 | TESTS COURANTS | conserver |
| `postiz/` | 99 | 1,0 | RUNTIME | conserver |
| racine | ~70 | ~0,4 | DOC + scripts ad hoc | voir §2 |

## 2. Classification de la racine (preuves)

- **RUNTIME** : `launcher.py`, `supervisor.py`, `start.bat`, `stop.bat`, `status.bat`, `config.yaml`, `portal/`, `gateway/`.
- **DATA protégée** : `gateway/agent.db`, `gateway/rag_index.db`, `shared/`, `.env`, coffre DPAPI hors dépôt (`%LOCALAPPDATA%\llm-pilot\vault`). Aucun de ces éléments n'est dans la corbeille.
- **DOC** : `AGENTS.md`, `README.md`, `CAPACITES.md`, `IDENTITY.md`, `docs/`, rapports `ETAPE*`/`COUVERTURE*` (conservés, à consolider plus tard).
- **DÉCHET prouvé** : uniquement les 13 fichiers du LOT1 ci-dessous.

Preuve de non-usage : `git grep -n -I -e '<nom>'` ne renvoie **aucune** ligne pour chacun des 13 fichiers ; aucun n'est importé par `launcher.py`, `gateway/server.py`, `start_all.py`, `supervise.py` ou un `.bat` (recherche par nom dans tout le dépôt suivi).

## 3. LOT1 — déplacé vers `_corbeille/LOT1_2026-11-28/`

Manifeste machine : `_corbeille/LOT1_2026-11-28/MANIFESTE.json` (chemin, taille, SHA256, raison, preuve).

| Fichier | Raison |
|---|---|
| `bench_err.log`, `bench_err2.log` | vides, journaux de banc obsolètes |
| `bench_out.log`, `bench_out2.log` | sorties de banc du 2026-11-22, non lues par le code |
| `gw_import.err` | trace d'import gateway obsolète |
| `launcher_test.log` | journal d'un ancien lanceur |
| `check_cols.py`, `check_cols2.py`, `list_columns.py` | scripts de diagnostic SQLite jetables |
| `fix_heartbeat.py` | correctif ponctuel déjà appliqué dans le code |
| `init_goals.py` | initialisation ponctuelle des buts |
| `install_fastembed.py` | installation ponctuelle déjà faite (fastembed importable) |
| `test_embed.py` | test ad hoc remplacé par `smoke/test_smoke.py` |

La corbeille n'est **pas** vidée : suppression définitive seulement sur demande explicite.

## 4. Mesures d'intégrité avant/après

- Sauvegarde hors dépôt : `E:\_sauvegardes\pre-nettoyage-2026-11-28` (26 entrées, SHA256 dans `MANIFESTE_SAUVEGARDE.json`).
- Tag git : `pre-nettoyage-2026-11-28` sur `84c16e3`.
- Après déplacement : `python launcher.py status`, `python -m pytest smoke -q`, démarrage `start.bat`.

## 5. Ce qui reste volontairement

- Anciens lanceurs (`start_all.bat`, `start_all.py`, `supervise.py`, `start_gateway*.bat`) : à retirer seulement après 3 démarrages à froid + test kill + stop sans orphelin (phase 2).
- `tests/` : archivé par tag, pas supprimé.
- Tous les `.db`, `shared/`, `.env`, `.gguf`, binaires.
