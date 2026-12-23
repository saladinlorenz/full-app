# AGENT_UI.md — Étape 1 : inventaire des sources réelles de l'onglet Agent

> Règle : rien n'est modifié ici. Chaque élément de l'interface demandée est
> mappé vers une source **qui existe réellement** (vérifiée dans le code) ou
> marqué **MANQUANT**. Aucun champ inventé.
>
> Sources vérifiées : `gateway/server.py` (routes réelles listées ci-dessous),
> `gateway/jobs.db` (tables : `jobs` [créée, non exposée], `request_logs`),
> `portal/index.html`, `shared/ui/theme.css`, routes des 4 apps.

## Routes réellement exposées par la gateway aujourd'hui
```
GET  /            GET /portal          GET /health           GET /status
GET  /v1/models   POST /v1/chat/completions (file prioritaire réelle, stream SSE,
                  boucle tool_calls — depuis commit 3ff9f36)
GET  /agent /agent/{path}  /chat /chat/{path} /chat/api/{path}
GET  /code /code/{path} /code/api/{path}  /video /video/{path} /video/api/{path}
GET  /pdf /pdf/{path} /pdf/api/{path}  /llm  /web/search  /research
```
`/status` renvoie : `{services: {pc_app (chat), coderr (agent/code), edit_pdf,
youtube_clipper, llm_engine} → {status, http_code|error}, timestamp}`.

---

## 1. Barre du haut

| Élément | Source réelle | Statut |
|---------|---------------|--------|
| État global (en cours/en pause/bloqué/terminé) | — aucune table, aucune route d'état agent | **MANQUANT** |
| Progression « tâche X/Y » | — pas de plan stocké | **MANQUANT** |
| Durée écoulée | — | **MANQUANT** (calculable côté client à partir du début de session) |
| RAM | gateway : aucune. pc_app `GET /api/system` fournit la RAM (psutil) | **PARTIEL** — soit appeler pc_app via `/chat/api/system`, soit ajouter une lecture psutil dans `/status` |
| Taille de la file | la file existe (`_queue` dans gateway/server.py) mais `/status` ne l'expose pas | **MANQUANT (exposition)** — 1 champ à ajouter dans `/status` |
| Pause / Reprendre / Stop | — | **MANQUANT** (aucun endpoint ; l'agent lui-même n'existe pas encore côté serveur) |

## 2. Colonne gauche — Plan

| Élément | Source réelle | Statut |
|---------|---------------|--------|
| Liste des tâches + statuts (à faire/en cours/faite/échouée/bloquée) | — pas de table `agent_plan`/`tasks` (seules tables : `jobs` vide et `request_logs`) | **MANQUANT** |
| Détail d'une tâche (outil, résultat, erreurs) | partiel : `request_logs` (app, priorité, wait, duration, tokens) et les `tool_messages` renvoyés par `/v1/chat/completions` (depuis 3ff9f36) | **MANQUANT** pour le stockage ; l'affichage en direct est possible via la réponse du chat |
| Réordonner / supprimer / ajouter une tâche en cours d'exécution | — | **MANQUANT** |
| Section « À valider » + compteur | — | **MANQUANT** (coderr a un confirm/reject pour SES actions : `/api/action/confirm|reject` proxy `/code/api/...`, mais rien côté gateway) |

## 3. Colonne centrale — Conversation

| Élément | Source réelle | Statut |
|---------|---------------|--------|
| Chat avec l'agent (réponses réelles du moteur) | `POST /v1/chat/completions` — file prioritaire, streaming SSE, `X-App-Name: agent` → priorité haute | **EXISTE** ✅ |
| Appels d'outils + résultats dans la conversation | branche `tool_calls` : exécute, renvoie `{response, final|intermediate, tool_calls, tool_messages}` | **EXISTE** ✅ (protocole client-en-boucle) |
| Liste des outils à envoyer au moteur | `TOOL_REGISTRY` existe (15 outils, format OpenAI) mais **aucune route ne l'expose** | **MANQUANT (exposition)** — route lecture seule `/tools` à ajouter |
| Valider / Modifier le plan avant d'agir | dépend du plan (MANQUANT) | **MANQUANT** |
| Raccourcis @pdf @code @video @web | faisable côté client : préfixe le message + filtre les outils ; les routes proxy existent (`/pdf/api/*`, `/code/api/*`, `/video/api/*`, `/web/search`) | **CLIENT** (pas de backend requis) |
| Commandes /pause /reprendre /reprendre-session | — | **MANQUANT** |
| Charger une liste de tâches (une par ligne) | stockage MANQUANT (pas de plan) ; le parsing est trivial côté client | **MANQUANT** |

## 4. Colonne droite — Activité en direct

| Élément | Source réelle | Statut |
|---------|---------------|--------|
| Cartes d'appels d'outils (nom, args, durée, statut, résultat repliable) | la réponse tool-loop fournit `tool_messages` (nom/args côté message assistant, résultat tronqué) ; **durée** non fournie | **PARTIEL** — durée + statut enrichis à ajouter côté gateway (une table `agent_events` ou un champ dans la réponse) |
| Erreurs en rouge + « ce que l'agent a tenté ensuite » | visibles dans `tool_messages` (contenu « Erreur: … ») | **PARTIEL** (client) |
| Fichiers produits (cliquables, aperçu) | le dossier `shared/` n'existe que partiellement (`shared/ui/theme.css` uniquement ; pas de `pdf/ video/ code/ docs/`) ; aucune route de listing ni d'aperçu | **MANQUANT** |
| Flux temps réel (SSE d'événements, pas de polling) | le SSE de `/v1/chat/completions` ne porte que les tokens du LLM ; aucun flux d'événements serveur | **MANQUANT** |

## 5. Barre du bas

| Élément | Source réelle | Statut |
|---------|---------------|--------|
| Mode Manuel / Semi-auto / Autonome | — | **MANQUANT** (une table/endpoint d'état + le respect du mode dans la boucle d'outils) |
| Journal complet | `request_logs` (SQLite) existe et est alimenté par `_log_request` (app, priorité, wait_time, duration, tokens, ts) — mais **aucune route** pour le lire | **MANQUANT (exposition)** |
| Historique des sessions / reprise après coupure | — | **MANQUANT** |

## 6. Style
- `shared/ui/theme.css` (source unique, turquoise #5eead4, surfaces #080c13→#26334d, ok #4ade80, warn #fbbf24, danger #f87171) : **EXISTE** ✅, à réutiliser tel quel.
- Le portail est en HTML/CSS/JS vanilla : **pas de framework** → l'onglet Agent restera en vanilla.

---

# Liste des manques (synthèse pour décision)

**À ajouter côté gateway (routes/tables minimales)** — sans eux l'interface
afficherait des données inventées :
1. `GET /tools` — expose `TOOL_REGISTRY` (lecture seule).
2. `GET /status` enrichi : taille de file + RAM (psutil) + moteur.
3. Tables SQLite `agent_state` (objectif, statut, mode, début), `agent_tasks`
   (ordre, libellé, statut, outil, résultat, erreurs), `agent_events` (horodatage,
   outil, args, durée, statut, résumé, session), `agent_files` (chemin, type).
4. Routes agent : `POST /agent/start|pause|resume|stop`, `POST /agent/decision`
   (à valider), `GET /agent/state`, `GET /agent/journal`, `GET /agent/sessions`.
5. `GET /shared` (listing) + `GET /shared/file/{path}` (aperçu/téléchargement),
   création de `shared/{pdf,video,code,docs}/`.
6. Flux SSE `GET /agent/events` (un par session) pour le temps réel.
7. La **boucle d'agent serveur** (exécuter les tâches une à une, auto-vérifier) —
   c'est l'étape 4 de la grande mission ; sans elle, Pause/Stop n'ont rien à
   piloter et le plan reste un document mort.

**Faisable sans backend (côté client portail)** : raccourcis @app, rendu des
cartes d'activité à partir de `tool_messages`, durée de session, recettes
(localStorage), parsing de la liste de tâches.

**Décision demandée** : je peux (a) construire d'abord le backend minimal
(1–6 + une boucle d'agent simple 7), puis l'interface complète — un commit par
brique, testée à chaque fois ; ou (b) commencer l'interface avec les seules
sources existantes (chat réel + activité via tool_messages + /status actuel)
et brancher le backend au fil des étapes. Recommandation : (a), sinon
l'écran afficherait des colonnes vides sans explication.
