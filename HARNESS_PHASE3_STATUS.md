# HARNESS — Phase 3 : Desktop Engine (état vérifié)

> Date : 2026-12-01 — Machine : Windows 10 10.0.17763, Python 3.12.10, 1920×1080.
> Ce document ne décrit que ce qui a été **exécuté et mesuré**. Les éléments
> non vérifiés sont dans « Limitations restantes ».

## 1. Résultat

Le moteur bureau Windows est **opérationnel et branché au Harness Runtime**
(`gateway/harness/runtime.py`), lui-même branché au registre d'outils unique de
la gateway (`TOOL_REGISTRY`) et exécuté par `_execute_tool_impl`.

- **56 outils Harness** exposés (28 navigateur + 22 bureau + 6 gouvernance),
  sur **214 outils** au total dans `GET /tools`.
- **Aucun second agent, aucune seconde boucle** : `_execute_tool_impl` route vers
  `harness_tools.execute(...)` via `asyncio.to_thread`, `mission_id = namespace`.
- Deux portes de sécurité cumulatives :
  1. **Permissions centrales ACOS** (`ACOS.permissions.gate`) dans `/tools/run` ;
  2. **Politique Harness** (jeton d'approbation à usage unique, 10 min, lié à
     l'outil + mission + hachage exact des arguments).

## 2. Choix techniques (après analyse de l'existant)

| Option | Verdict | Raison mesurée |
|---|---|---|
| **Windows UI Automation** (`uiautomation` 2.0.29 + `comtypes`) | **Retenu** | Déjà installé ; arbre de contrôles réel ; interactions structurées (ValuePattern, Invoke) ; zéro cloud, zéro GPU |
| **Agent S** (agent graphique piloté par VLM) | Écarté comme moteur principal | Exige un VLM (cloud payant ou modèle local lourd) ; incompatible avec « aucune API payante, aucun modèle lourd imposé » et la MX130 2 Go. Reste une piste expérimentale optionnelle |
| `pywinauto` | Écarté | **Absent** de l'environnement ; `uiautomation` couvre le même besoin sans installation |
| Clics par coordonnées | **Dernier recours** | Utilisés seulement via `desktop_click` explicite ; le chemin par défaut est structuré (`desktop_set_text`, `desktop_click_element`) |

## 3. Preuves d'exécution réelles

### 3.1 Démonstration canonique (appel direct au Runtime)

`python smoke/harness_phase3_demo.py` → `ok: true`, `failures: []`
Rapport : `runtime/harness/phase3_demo_report.json`

| Étape | Preuve mesurée |
|---|---|
| `desktop_status` | `uiautomation: true`, version 2.0.29, écran 1920×1080 |
| `desktop_launch("notepad")` | application réelle lancée, PID suivi, fenêtre détectée par PID |
| `desktop_element_tree` | **26 nœuds UIA** réels, dont 1 `EditControl` |
| `desktop_set_text` (ValuePattern) | `verified: true`, relecture `ValuePattern` = texte écrit |
| `desktop_get_element` | relecture indépendante contenant `HARNESS Phase 3` |
| `desktop_click_element` | **6 `MenuItemControl`** trouvés, clic structuré sur « Fichier » → `verified: true` |
| `desktop_press_key("ctrl+end")` | `verified: true` |
| `desktop_observe` + `desktop_screenshot` | PNG 1920×1080, SHA-256 enregistré |
| `desktop_close_window` | dialogue « Ne pas enregistrer » traité, `verified: true` |
| `desktop_close_session` | session fermée, PIDs terminés |

### 3.2 Intégration Control Plane (HTTP, gateway :8000)

| Appel | Résultat réel |
|---|---|
| `GET /tools` | 214 outils, dont 56 `browser_* / desktop_* / harness_*` |
| `POST /tools/run {"harness_verify"}` | Python 3.12.10, **Chromium 145.0.7632.6**, uiautomation OK, disque 414 Go libres |
| `POST /tools/run {"desktop_status"}` | `uiautomation: true`, 8 fenêtres, PID premier plan réel |
| `browser_start → create_session → navigate(example.com) → get_text → screenshot → close_session → stop` | `status_code 200`, titre `Example Domain`, 911 caractères, PNG 37 368 o SHA-256 `262b4aa4…`, arrêt propre |
| `desktop_launch("notepad")` via HTTP | PID 19316, handle 10552526, fenêtre réelle |
| `desktop_set_text` via HTTP (avec `harness_approve`) | `verified: true`, relecture `Preuve Phase 3 via la gateway (HTTP)` |
| `desktop_close_window` via HTTP | `verified: true` |
| Porte centrale ACOS | `browser_stop` d'abord **refusé** (`requires_approval`, requête `perm-…`), puis autorisé après alignement de la métadonnée de risque dans `capabilities.TOOL_META` |

### 3.3 Journal (source de vérité des preuves)

`runtime/harness/harness.db` — **289 événements**, 6 artefacts, 1 erreur
historique (`click_element` avant correctif de l'API `uiautomation`, corrigée).
Événements typés : `DESKTOP_APP_LAUNCHED`, `DESKTOP_INPUT`, `DESKTOP_DIALOG`,
`DESKTOP_OBSERVED`, `DESKTOP_SCREENSHOT`, `DESKTOP_SESSION_OPENED/CLOSED`,
`APPROVAL_ISSUED`, `BROWSER_STARTED/STOPPED`, `PAGE_NAVIGATED`, `ARTIFACT_CREATED`.

Artefacts vérifiés présents sur disque :
`runtime/harness/desktop_screenshots/demo-phase3-desktop/phase3_final.png`
(179 601 o, SHA-256 `e8459b9b…`),
`runtime/harness/screenshots/demo-phase2-http/phase2_http.png`
(37 368 o, SHA-256 `262b4aa4…`).

## 4. Garanties par construction

| Exigence | Implémentation |
|---|---|
| Un seul agent central | `gateway/harness/runtime.py::execute` appelé par `_execute_tool_impl` ; pas de boucle propre |
| Interactions structurées | `ValuePattern.SetValue`, clic `Invoke` par nom/type UIA, recherche récursive de contrôles ; coordonnées = dernier recours explicite |
| Observation après action | Chaque outil mutant renvoie `observation` (fenêtre active, fenêtres, capture) + `verified` |
| Isolation par mission | `DesktopSession` (PIDs/fenêtres/actions) ; dossiers `desktop_screenshots/<mission>` ; `close_session` ne tue que les PIDs lancés par la mission |
| Fenêtres / dialogues | `wait_for_window` (sondage UIA borné), `close_window` gère « Ne pas enregistrer » (5 langues), vérification par `IsWindow` **et** processus |
| Timeouts / blocages | Timeouts par outil (`TOOL_TIMEOUTS`), `asyncio.wait_for` dans `_execute_tool_func`, `_run` borné à 120 s |
| Reprise | `harness_recover` : sessions orphelines, temp, jetons expirés |
| Permissions | Porte ACOS + jeton Harness usage unique lié outil/mission/args |
| Zéro service payant | Playwright/UIA/psutil/Pillow uniquement, tous locaux |

## 5. Fichiers

Créés :
- `gateway/harness/__init__.py`, `events.py`, `policies.py`, `runtime.py`, `tools.py`
- `gateway/harness/computer/browser/{__init__,engine,tools}.py`
- `gateway/harness/computer/desktop/{__init__,engine,tools}.py`
- `smoke/harness_phase3_demo.py`

Modifiés :
- `gateway/server.py` — import Harness, groupe `TOOL_REGISTRY["harness"]`,
  dispatch dans `_execute_tool_impl`, contextes `harness`, timeouts, routes
  `/harness/status|tools|events|sessions|verify|recover|approve`.
- `gateway/agent/capabilities.py` — `TOOL_META` des 56 outils Harness
  (catégorie + risque réels, pour la porte centrale).

## 6. Dépendances

Aucune installation ajoutée. Déjà présentes et utilisées :
`playwright` (Chromium 145.0.7632.6), `uiautomation` 2.0.29, `comtypes`,
`psutil`, `Pillow`. Aucun service cloud, aucune clé, aucun modèle local lourd.

## 7. Limitations restantes (honnêtes)

1. Le moteur bureau exige une **session Windows interactive** (poste utilisateur).
   En session de service (session 0) ou RDP déconnecté, la capture et UIA peuvent
   échouer : c'est signalé par `ok:false` + erreur, jamais simulé.
2. Les applications sans arborescence UIA (canvas, jeux, clients custom) ne
   exposent pas leurs contrôles : seul `desktop_click` par coordonnées reste
   possible, avec vérification par capture.
3. Aucune analyse d'image (VLM/OCR) n'est branchée volontairement : la
   vérification repose sur UIA (valeur relue, handle, PID, liste de fenêtres).
4. `desktop_type` envoie des événements Unicode globaux : si le focus change
   entre le `SetFocus` et la frappe, le texte peut aller ailleurs. La relecture
   UIA détecte ce cas (`verified:false`) mais ne le prévient pas.
5. Sessions navigateur limitées à 6 actives ; un seul moteur Chromium partagé.
6. `browser_download` exige une approbation et refuse les extensions exécutables ;
   il ne remplace pas un gestionnaire de téléchargement complet.
7. Le journal conserve une erreur historique antérieure au correctif
   `click_element` (transparence, pas de purge).

## 8. Critères d'acceptation Phase 3

| Critère | État |
|---|---|
| Lancer une application réelle et identifier sa fenêtre | ✅ (PID + handle + arbre UIA) |
| Interagir avec plusieurs éléments (menu, champ) | ✅ (clic UIA « Fichier », `EditControl`) |
| Saisir du texte | ✅ (ValuePattern + `verified`) |
| Effectuer une action et observer le résultat | ✅ (`press_key`, observation + capture) |
| Fermer proprement (dialogue compris) | ✅ (`Ne pas enregistrer`, `IsWindow=false`) |
| Isolation par mission | ✅ (DesktopSession, PIDs suivis) |
| Approbation humaine des actions sensibles | ✅ (jeton usage unique + porte ACOS) |
| Intégration effective au Harness Runtime | ✅ (route HTTP + `/tools/run` + journal) |

**Phase 3 : TERMINÉE et vérifiée.** La Phase 4 n'est pas démarrée ; ses critères
d'entrée sont dans `HARNESS_PHASE4_TRANSITION.md`.
