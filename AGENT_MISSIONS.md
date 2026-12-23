# AGENT_MISSIONS.md — mode d'emploi de l'agent de longue durée

> Source de vérité : `gateway/agent.db` (SQLite). Les fichiers de
> `shared/missions/<id>/` sont des **miroirs générés**. Si un miroir est modifié
> à la main, il n'est pas écrasé : une alerte est enregistrée et affichée.

## 1. Lancer

```bash
python start_all.py                 # gateway + apps + moteur
# ou
python -m uvicorn gateway.server:app --host 127.0.0.1 --port 8000
```

Le planificateur démarre avec la gateway (`scheduler.tick_seconds`, défaut 60 s).
Il rattrape une mission due après un redémarrage, une seule fois par jour.

## 2. Créer une mission

Depuis le portail (onglet **Missions**) ou l'API :

```bash
curl -X POST http://127.0.0.1:8000/missions \
  -H "Content-Type: application/json" \
  -d '{"objective":"Développer les revenus du site",
       "name":"Revenus","constraints":"Budget 0","forbidden":"Publier sans validation",
       "autonomy":"semi",
       "budgets":{"max_steps":40,"max_seconds":3600,"max_external_calls":60},
       "schedule":{"time_of_day":"09:00","weekdays":[1,2,3,4,5]}}'
```

Une mission est une **donnée**, jamais du code métier. Le dossier est créé avec :

```
OBJECTIF.md (immuable, versionné)  STRATEGIE.md  BACKLOG.md  EXPERIENCES.md
APPRIS.md  METRIQUES.csv  APPROBATIONS.md  BESOINS.md  JOURNAL/  RAPPORT.md
```

`OBJECTIF.md` ne change que via `POST /missions/{id}/objective` : l'ancienne
version est archivée dans `JOURNAL/OBJECTIF-vN-<date>.md`. Au début de chaque
cycle, le hash est vérifié ; s'il a été modifié manuellement, la mission est
**bloquée** et le rapport le dit.

## 3. Tâches, expériences, métriques

```bash
# tâche avec outil réel, dépendance et critère vérifiable
curl -X POST http://127.0.0.1:8000/missions/<id>/tasks \
  -H "Content-Type: application/json" \
  -d '{"title":"Écrire la page","tool":"code_write_file",
       "args":{"path":"shared/site/index.html","content":"<h1>…</h1>"},
       "success_criteria":"file_exists:site/index.html","priority":5}'
```

Critères acceptés : `result_ok`, `file_exists:<chemin>`,
`metric>=:nom:valeur`, `metric<=:nom:valeur`, `http_status:url:code`,
`manual`.

Expérience :

```bash
curl -X POST http://127.0.0.1:8000/missions/<id>/experiments \
  -H "Content-Type: application/json" \
  -d '{"hypothesis":"…","action":"…","metric":"clics","observation_days":3,
       "stop_criteria":"clics < 5"}'
```

- plafond d'expériences ouvertes : `missions.max_open_experiments` (défaut 2) ;
- une mesure d'expérience exige une **source** ;
- conclure avant la fin de `observation_days` est refusé, sauf
  `override=true` + `override_reason` non vide.

## 4. Cycle quotidien

Observer (métriques réelles) → relire (expériences, approbations, besoins) →
planifier (plan glissant) → exécuter tâche par tâche → vérifier par critère →
apprendre (leçon sourcée `cycle:<id>`) → `RAPPORT.md` (≤ 15 lignes).

- **plafonds** : pas, tokens, secondes, appels externes vérifiés avant chaque
  étape (`daily_usage`) ;
- **pause/stop** : statut de mission relu entre deux tâches ;
- **reprise** : un cycle `running` interrompu reprend ; les tâches `done` ne
  sont pas rejouées, une tâche `doing` repart de son checkpoint ;
- **dérive** : même action sans progrès 3 fois → arrêt `drift`, mission bloquée,
  note dans le rapport ;
- **watchdog** : `scheduler.watchdog.services` ; `restart_cmd` est exécutée par
  le code, avec `max_restarts`, et journalisée dans `audit`.

## 5. Mémoire

| Niveau | Usage |
|---|---|
| travail | `memory_working` : point de reprise après chaque outil |
| épisodique | `memory_episodic` : journal append-only |
| long terme | `memory_facts` : **source obligatoire**, dédoublonnage, conflits conservés |
| procédural | `playbooks` : recettes d'outils rejouables `{{param}}` |
| recherche | FTS5 `unicode61 remove_diacritics 2` + normalisation arabe |

Outils : `memory_write`, `memory_search`, `memory_recent`,
`memory_consolidate`, `playbook_save`, `playbook_run`, `memory_compact`.
Un fait sans source est refusé (`Erreur: source obligatoire`).

Sauvegarde : copie SQLite quotidienne hors dépôt
(`memory.backup_dir`, rotation `memory.backup_keep`, défaut 7).

## 6. Recherche et publication

- `research_record` exige une **URL** valide et conserve URL, date de source et
  statut vérifié/non vérifié ;
- deux URLs différentes sur le même sujet coexistent (conflits visibles via
  `research_conflicts`) ;
- publication : `draft_create` → `draft_submit` (approbation) →
  `draft_publish` (uniquement si approbation `approved`). Le passage direct
  `draft → published` est refusé par le code.

## 7. Connecteurs

Déclarés dans `config.yaml:connectors`. `dry_run: true` par défaut.
Aucun connecteur de paiement ; une action `money` va toujours en approbation et
n'est jamais exécutée. Secrets uniquement par variable d'environnement
(`env:NOM`), masqués dans les retours et l'audit ; clé SSH jamais journalisée.

```yaml
connectors:
  http_local:
    type: http
    base_url: "http://127.0.0.1:8080"
    dry_run: true
    allowed_domains: ["127.0.0.1"]
    allowed_methods: ["GET"]
    allowed_paths: ["/api/status"]
    backup_url: ""
  ssh_prod:
    type: ssh
    host: "example.invalid"
    user: "deploy"
    key_env: "AGENT_SSH_KEY_PATH"
    allowed_commands: ["^df -h$"]
    backup_cmd: ""
```

Restrictions serveur à appliquer par l'admin (non supposées acquises) :
utilisateur sans droits, clé dédiée, `authorized_keys` limité
(`command=`, `from=`, `permitopen=`), scopes HTTP minimaux.

## 8. Rôles de modèles

`config.yaml:agent_roles` : `planner`, `executor`, `summarizer`, chacun avec
`mode` (`engine` local ou `openai`), `base_url`, `model`, `api_key_env`.
Défaut = moteur local. Si `free_providers.yaml` existe, il sert de secours après
échec du rôle principal. `GET /roles` ne montre jamais la clé.

## 9. Routes utiles

| Route | Rôle |
|---|---|
| `GET /missions`, `POST /missions`, `GET /missions/{id}` | liste / création / statut |
| `POST /missions/{id}/pause\|resume\|stop` | contrôle |
| `GET/POST /missions/{id}/plan` | plan glissant |
| `GET/POST /missions/{id}/tasks` | tâches |
| `GET/POST /missions/{id}/experiments` | expériences |
| `GET /missions/{id}/metrics` | séries datées sourcées |
| `GET /missions/{id}/warnings` | miroirs modifiés à la main |
| `GET /missions/{id}/report`, `/cycles` | rapports |
| `POST /missions/{id}/objective` | nouvelle version d'OBJECTIF |
| `GET /memory/recent`, `/memory/search`, `/memory/compact` | mémoire |
| `POST /research/record`, `GET /research/conflicts` | recherche sourcée |
| `GET/POST /drafts`, `POST /drafts/{id}/submit\|publish` | publication |
| `GET /connectors`, `POST /connectors/{name}/run` | connecteurs |
| `GET /approvals`, `POST /approvals/{id}/decide` | approbations |
| `GET /audit` | audit |
| `GET /roles` | rôles configurés (sans secret) |
| `GET /scheduler/state`, `POST /scheduler/tick` | planificateur |

## 9bis. Vidéos cashcow faceless (studio)

12 outils youtube au registre, dont 6 nouveaux : `video_templates`,
`video_template`, `video_faceless`, `video_tts`, `video_media`, `video_stock`.

Flux complet réel : script → voix Piper (fr/en/ar, durée mesurée) → segments
automatiques ou scènes contrôlées `{title, text, media_id|media_path}` →
projet v2 (transitions fade, animations mask_reveal/slide_up-mot-à-mot/
scale+spring_pop, light_leak, color_grade, ken-burns sur images/vidéos de fond,
sous-titres `audio.markers` synchronisés sur la voix) → validation studio
(`prepare`, erreurs bloquantes) → rendu Remotion → copie `shared/video/` →
vérification ffprobe (dimensions, durée, audio).

- `video_media` : liste/upload/provenance de la mémathèque réelle du studio.
- `video_stock` : Pexels/Pixabay/Unsplash/Freesound via clés du studio ;
  sans clé, réponse honnête « aucun résultat réel » + lien d'inscription —
  jamais d'URL inventée.
- `render:false` = préparation/ validation sans rendu (deuxième appel
  `video_render project=<slug>` relit `project.v2.json` et rend).
- Modèle v1 hérité (`quote_vertical`) refusé par le code.

Preuves (2026-11-22) : `shared/video/cashcow-premium.mp4` 1080×1920 15,7 s
AAC 470 frames avec 3 images importées, 9 cues de sous-titres, transitions
fade, light_leak + color_grade ; frames extraites à 2/8/14 s montrant titre,
caption et sous-titre synchronisé. `tests/studio_check.py` : 37 OK / 0 KO.

## 10. Tests

```bash
python tests/memory_check.py       # 20 OK
python tests/missions_check.py     # 30 OK
python tests/scheduler_check.py    # 25 OK
python tests/connectors_check.py   # 20 OK
python tests/rigor_check.py        # 17 OK
python tests/roles_check.py        # 9 OK
python tests/agent_longrun.py      # 17 OK (3 jours accélérés, 8 scénarios)
python tests/studio_check.py       # 37 OK (studio vidéo complet)
python tests/tool_calling_bench.py # benchmark du modèle courant
```

## 11. Limites connues

- Llama-server n'expose **pas** d'embeddings (`HTTP 501`) : recherche FTS5
  uniquement, pas de sémantique vectorielle.
- Le moteur n'expose qu'**1 slot** : les cycles et les runs sont sérialisés.
- Le watchdog ne redémarre que si `restart_cmd` est renseignée ; vide = détection
  seule (choix de sécurité).
- Le rendu du portail a été vérifié statiquement (JS `node --check`, tous les
  identifiants présents) ; la prévisualisation navigateur du harnais a expiré
  deux fois, donc pas de capture d'écran automatisée à ce stade.
- Les rôles `openai` ne sont pas activés par défaut : sans `base_url`/clé, le
  rôle échoue explicitement (aucune réponse inventée).
