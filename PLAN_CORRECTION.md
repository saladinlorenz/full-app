# Audit et plan de correction — E:/my full app

**Audit initial vérifié en direct le 28/11/2026 entre 19:15 et 20:05.**  
**Plan de la partie B exécuté et vérifié par une deuxième passe le 28/11/2026
(§18).** Les scripts temporaires d'audit ont été supprimés.

## Sommaire

- **Partie A — Audit complet** : verdict, constats P0/P1/P2, preuves, ce qui fonctionne, limites.
- **Partie B — Plan de correction** : décisions, phases 0 à 6, tests, rollback, Definition of Done.

---

## Partie A — Audit complet

### A.1 Verdict rapide

Les **10 services canoniques** répondent (3000, 3001, 4321, 5100, 8000, 8002, 8080, 8082, 8787, 8900), le portail et le workflow `chef` fonctionnent, et un rendu vidéo complet de contrôle a réussi. Mais il reste **trois blocages structurants** :

1. **Les PDF uploadés ne sont pas lisibles par les outils PDF** (chemin `shared/uploads` mal résolu).
2. **pc_app ne voit pas le moteur llama géré par le lanceur**, et son `/api/load` tue ce moteur.
3. **Les 7 apps d'intégration sont déclarées activées mais aucune n'est lancée, exposée ou appelable.**

S'y ajoutent deux routes gateway cassées, un faux « down » du watchdog PDF, des pages proxy sans assets, et plusieurs capacités marquées « ready » alors que leur API externe est indisponible.

### A.2 Constats prioritaires

| # | Sévérité | Constat | Preuve | Effet |
|---|---|---|---|---|
| 1 | **P0** | PDF uploadés introuvables par `pdf_extract_text` / OCR | `wf_36bb0e89fd4d` : `PDF introuvable: shared/uploads/...` ; test unitaire `_local()` → `None` | Upload portail → extraction/OCR impossible sans copie manuelle |
| 2 | **P0** | pc_app ignore le moteur llama du lanceur | `GET :8080/api/status` → `running:false` ; `POST :8080/api/chat` → **409** ; llama `:8900` → 200 | Chat pc_app inutilisable ; `/api/load` coupe le LLM local de la gateway |
| 3 | **P0** | 7 apps d'intégration invisibles | Ports **3003–3009 fermés** ; absents de `launcher.ORDER` ; aucune route gateway ; `app_manager.py` jamais importé | 7 apps annoncées « activées » mais inexistantes à l'exécution |
| 4 | **P1** | Route budget/metrics malformée | `gateway/server.py:2861` : `return JSONResponse(...)@app.get(...)` | `POST /api/user/budget/reset` → **500** ; `GET /api/jobs/metrics` → **404** |
| 5 | **P1** | `/api/capabilities/search` cassé | `server.py:2933` appelle `_status` non importé → **500** sur toute requête | API de recherche par profil HS (le portail utilise `/capabilities`, qui marche) |
| 6 | **P1** | Watchdog edit_pdf faux « down » | `config.yaml:231` sonde `/health` → **404** ; vrai endpoint `/api/health` → **200** | Alerte toutes les 120 s, supervision inutile |
| 7 | **P1** | Assets des UI proxy en 404 | `/chat/` 200 mais `/assets/style.css` **404** ; `/chat/assets/style.css` **200** ; idem `/pdf/`, `/video/` | Pages proxy blanches/non stylées |
| 8 | **P1** | Pipeline vidéo réutilise un vieux PDF | `server.py:1356` injecte `_last_extracted.txt` même si `topic` fourni | Sujet « photographie argentique » → script « School Life in Algeria » |
| 9 | **P1** | Google Maps non activé | Géocodage direct : `REQUEST_DENIED` ; `wf_fff45734c9e1` échoue ; `/capabilities` dit `available:true` | Capacités Maps présentes mais inutilisables |
| 10 | **P1** | Quota Gemini studio épuisé | Rendu `a00bfa7d14fd` : `429 RESOURCE_EXHAUSTED`, limite **20 req/jour**, retry ~13 h | Génération de script/métadonnées studio dégradée |
| 11 | **P1** | Publication réelle absente | Postiz : seul canal `TEST-LOCAL sans connexion réelle` ; YouTube OAuth `configured:false` | Aucune publication automatique possible |
| 12 | **P1** | PID gateway périmé, stop impossible | `/services` → PID **13464** ; port 8000 → PID **1228** ; `stop_service` retourne `foreign` | `stop.bat` ne peut pas arrêter la gateway actuelle |
| 13 | **P1** | File STOP agents collante | 9 messages inbox, dont **5 stop** ; `heartbeat_cycle` ne réécrit jamais l'inbox | Autonomie bloquée en boucle, UI affiche « veille » |
| 14 | **P2** | Ports hardcodés côté gateway | `server.py:203-208` ignore `config.yaml` | Dérive silencieuse si un port change |
| 15 | **P2** | IDs/manifests d'intégration incohérents | Dossier `ai-employees-main`, manifest `id: ai-employees` ; clé `risk` dupliquée | Doublons/IDs faux si activation |
| 16 | **P2** | Documentation obsolète | `AGENTS.md` dit « aucun wrapper, apps désactivées » ; réalité : wrappers présents, `enabled:true` | Diagnostic opérateur faussé |
| 17 | **P2** | Bruit Vite / Electron | `Port 24678 is already in use` ; `getVersion` Electron | HMR cassé ; chat2api fonctionne malgré l'erreur |

### A.3 P0 — PDF uploadés : la connexion est coupée

**Constat live + preuve DB**

Le workflow `wf_36bb0e89fd4d`, étape `pdf_extract_text`, a échoué avec :

~~~text
RuntimeError: Erreur: PDF introuvable:
shared/uploads/1795880393_bcaf472b_School_Life_in_Algeria_Fatima_corrected.pdf
~~~

Or le fichier était bien présent dans `shared/uploads/`. Le doublon dans `shared/pdf/` n'a été créé qu'à **18:53:42**, après l'échec de 18:34 ; c'est un contournement manuel, pas une correction.

**Cause exacte**

`gateway/server.py:1973-1979` :

~~~python
if s.startswith("shared/pdf/"):
    return _P3(s)
if s.startswith("shared/"):
    return _P3("shared/pdf") / _P3(s).name
~~~

Donc `shared/uploads/x.pdf` devient `shared/pdf/x.pdf`. S'il n'y a pas de copie dans `shared/pdf`, le fichier est déclaré introuvable.

`gateway/tools_pdf.py:30-40` a le même défaut : `_local("shared/uploads/fichier_unique.pdf")` renvoie `None` (test unitaire exécuté). Il ne teste ni `Path(p)` direct, ni `shared/uploads/<nom>`.

**Impact**

Tout PDF uploadé via le portail et transmis au chef comme `shared/uploads/...` est inutilisable pour `pdf_extract_text`, `pdf_ocr`, `pdf_export`. Le workflow retombe sur des erreurs ou sur un autre fichier.

**Correctif recommandé**

Dans `_pf` : tester d'abord `Path(s).is_file()` ; sinon, si `s` commence par `shared/uploads/`, garder `shared/uploads/<nom>`.  
Dans `tools_pdf._local` : ajouter `Path(p)` et `Path("shared/uploads") / p.name` aux candidats. Correction de quelques lignes, sans migration.

### A.4 P0 — pc_app et le moteur llama : deux propriétaires pour le port 8900

**Preuves live**

~~~text
GET  http://127.0.0.1:8080/api/status
→ {"running":false,"loading":false,"ready":false,"engine_port":8900,...}

GET  http://127.0.0.1:8900/health
→ 200 {"status":"ok"}

POST http://127.0.0.1:8080/api/chat {"message":"bonjour"}
→ 409 {"detail":"Charge d'abord un modele."}
~~~

Le moteur local de la gateway tourne bien (`Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf`), mais pc_app ne l'adopte pas.

**Cause exacte**

- `pc_app/server.py:1957` : `/api/chat` vérifie `status()["running"]` et renvoie 409 avant toute tentative d'adoption.
- Une adoption existe pourtant dans `ensure_model_loaded()` (`pc_app/server.py:1445-1452`) : si le port est ouvert et `/health` répond, elle retourne `running:true`. Mais elle n'est **pas utilisée** par `/api/status` ni par `/api/chat`.
- `pc_app/server.py:1269` : `/api/load` appelle `stop_external_engine()`, qui termine tout processus `llama*` sur le port 8900 (`pc_app/server.py:479-497`).

**Impact**

- L'onglet Chat de pc_app et la page proxy `/chat/` sont inutilisables.
- Si l'utilisateur charge un modèle depuis pc_app, il tue le moteur que la gateway utilise ; le superviseur peut alors le relancer, et les deux se disputent le port 8900. C'est un conflit de propriété, pas seulement un bug d'affichage.
- Le portail principal (Discussion) n'est pas touché : il passe par la gateway et le cloud (`openai/gpt-oss-120b` répond 200).

**Correctif recommandé**

Faire de la gateway l'unique propriétaire du moteur 8900 : pc_app doit adopter l'existant (`ensure_model_loaded`) dans `/api/status` et `/api/chat`, et `/api/load` ne doit plus tuer un moteur externe sans décision explicite. Alternative plus propre : donner à pc_app un port moteur distinct.

### A.5 P0 — Les 7 apps d'intégration ne sont connectées à rien

**Preuves**

- Ports **3003 à 3009** : tous fermés (`False`).
- `config.yaml:278-311` : `integration_apps` avec `enabled: true` pour les 7.
- `launcher.py:48-52` : `ORDER` ne contient aucune de ces apps ; `WAVES` non plus.
- `gateway/server.py` : aucune route d'`app_manager` ; `gateway/agent/app_manager.py` n'est importé **nulle part** (grep sur tout le dépôt : zéro import).
- Les wrappers `server.py` / `server.js` existent, ainsi que les manifests, mais aucun processus ne les lance.
- `integrations/ai-employees-main` : `/chat` retourne `{"simulation": true}`, ce qui viole la règle AGENTS.md « jamais de valeur simulée » s'il est exposé.

**Impact**

Les 7 apps sont annoncées comme intégrées et activées, mais elles sont invisibles pour le lanceur, la gateway, le portail et Miniverse. C'est la catégorie « connexions absentes » la plus nette.

**Décision à prendre**

Soit on les branche réellement (ajout à `ORDER`/`WAVES`, capacités gateway, routes d'état, arrêt global), soit on remet `enabled:false` et on corrige `AGENTS.md`. L'état actuel — `enabled:true` sans exécution — est le plus trompeur.

### A.6 P1 — Deux routes gateway cassées par une ligne malformée

`gateway/server.py:2861` :

~~~python
return JSONResponse(content={"ok": True, "user_id": user_id, "reset": True})@app.get("/api/jobs/metrics")
~~~

Le décorateur est collé au `return`. Conséquences vérifiées :

- `POST /api/user/budget/reset` → **500** (`TypeError: unsupported operand type(s) for @: 'JSONResponse' and 'function'`)
- `GET /api/jobs/metrics` → **404**, la route n'est jamais enregistrée.

**Correctif** : séparer en deux instructions, puis redémarrer la gateway. C'est un correctif de deux lignes.

### A.7 P1 — `/api/capabilities/search` renvoie 500

`gateway/server.py:2933` :

~~~python
state, missing = _status(cap, health)
~~~

`_status` n'est défini ni importé dans `server.py` ; il existe dans `gateway/agent/capability_intel.py`. Toute requête testée (`maps`, `weather`, `video`, `pdf`) renvoie **500**. Le portail n'est pas touché car il appelle `/capabilities` (200, 124 Ko) et `/capabilities?summary=1` (200). Mais l'API « recherche avec préférences utilisateur » est morte.

**Correctif** : `capability_intel._status(cap, health)` ou import explicite. Noter aussi que `CHEF.probe()` est appelé dans la boucle pour chaque item : à déplacer hors de la boucle.

### A.8 P1 — Watchdog edit_pdf : faux « down » permanent

`config.yaml:231` :

~~~yaml
url: "http://127.0.0.1:5100/health"
~~~

Vérifié :

- `GET :5100/health` → **404**
- `GET :5100/api/health` → **200**, avec les capacités OCR/polices

Le watchdog signale donc edit_pdf en échec à chaque cycle (120 s), alors que l'app est saine. Le lanceur, lui, utilise `health: "tcp"` (`launcher.py:249`) : il dit « OK » même si l'app répond 500. On a donc à la fois un faux down (watchdog) et un faux up (lanceur).

**Correctif** : pointer le watchdog sur `/api/health` ; faire évoluer le probe lanceur vers HTTP quand l'endpoint existe.

### A.9 P1 — Pages proxy `/chat/`, `/pdf/`, `/video/` sans assets

Les pages répondent 200, mais le HTML référence des chemins absolus (`/assets/...`, `/static/...`, `/@vite/client`, `/src/main.tsx`). Résultat :

| URL | Code |
|---|---|
| `/assets/style.css` | **404** |
| `/chat/assets/style.css` | **200** |
| `/pdf/static/style.css` | **200** |
| `/video/@vite/client` | **200** |
| `/video/src/main.tsx` | **200** |

Les pages proxy s'affichent donc blanches ou non stylées. Le portail principal n'est pas concerné : il consomme les API gateway directement, sans iframe.

**Correctif** : réécrire les chemins absolus dans le HTML proxifié, ou monter les assets à la racine pour ces préfixes.

### A.10 P1 — Pipeline vidéo : le sujet est ignoré à cause d'un cache PDF

`gateway/server.py:1355-1362` :

~~~python
if not script:
    _cache = Path("shared/pdf/_last_extracted.txt")
    if _cache.is_file() and _cache.stat().st_mtime > (time.time() - 86400):
        script = _cache.read_text(...).strip()
~~~

Le cache est injecté **même quand `topic` est fourni**. Test réel :

- Requête : `POST /video/pipeline {"action":"plan","topic":"la photographie argentique","scenes":1}`
- Réponse : HTTP 200, job `fdd557662194`
- Plan obtenu : « SCHOOL LIFE IN ALGERIA — My Daily Routine… », c'est-à-dire le contenu de `_last_extracted.txt` (écrit à 19:15), pas le sujet demandé.

Un rendu complet de contrôle avec script explicite a réussi ensuite : job `a00bfa7d14fd`, **77,6 s**, MP4 **249 117 octets**, 6 s. Le pipeline de rendu fonctionne donc ; le problème est la priorité des entrées.

**Correctif** : n'utiliser le cache que si `not script and not topic`. Rendre `script` explicitement prioritaire sur toute détection automatique.

### A.11 P1 — Google Maps : capacité « ready », API désactivée

La clé `GOOGLE_MAPS_KEY` est présente, et `/capabilities?query=maps` renvoie :

~~~json
"available": true, "configured": true
~~~

Mais l'appel direct renvoie :

~~~json
{"status":"REQUEST_DENIED",
 "error_message":"This API is not activated on your API project..."}
~~~

Les workflows `wf_fff45734c9e1` (`maps_geocode`) et `wf_9eed3b3d225c` (`maps_route`, API Directions legacy) échouent. C'est un problème externe (Google Cloud Console + facturation), mais le statut interne devrait être `degraded`, pas `ready`.

**Correctif** : activer Geocoding API et Directions API dans le projet Google Cloud ; sinon marquer les capacités Maps indisponibles.

### A.12 P1 — Studio vidéo : quota Gemini épuisé

Le studio est configuré sur `gemini-2.5-flash` (`GET :3000/api/settings`), clé présente. Mais le rendu `a00bfa7d14fd` a produit cet avertissement :

~~~text
429 RESOURCE_EXHAUSTED — Generate content requests per day limit exceeded
limit: 20, model: gemini-2.5-flash, retry in ~13h
~~~

Le rendu a continué avec des métadonnées de repli, mais la génération de script/copywriting est dégradée pour aujourd'hui. La gateway, elle, est configurée en `cloud_first` sur `openai/gpt-oss-120b` (Groq) et répond 200 : le chat du portail n'est pas touché.

**Correctif** : attendre le reset, passer le studio sur Groq/local, ou augmenter le quota. Ce n'est pas un bug de câblage, mais c'est un blocage fonctionnel actuel.

### A.13 P1 — Publication réelle : Postiz et YouTube non connectés

**Postiz**

- `POST /auth/login` → 200, token présent.
- `/integrations/list` → un seul canal : `TEST-LOCAL sans connexion réelle` (Telegram).
- `/posts` → `[]`.

La publication reste donc manuelle ou fictive ; aucun compte social réel n'est branché.

**YouTube**

`GET :3000/api/settings` :

~~~json
"youtube": {"configured": false, "client_id_set": false, "client_secret_set": false}
~~~

`/api/publish/status` → `configured:false`. Un `publish:true` échouera ou sera `skipped`. Le rendu local, lui, fonctionne.

**Correctif** : configurer OAuth YouTube et un vrai compte Postiz, ou assumer explicitement « publication humaine uniquement » dans l'UI.

### A.14 P1 — PID gateway périmé : `stop.bat` ne peut pas arrêter la gateway

**Preuves**

~~~text
runtime/pids/gateway.json → pid 13464
port 8000 (LISTEN)       → pid 1228 (python)
GET /services            → gateway pid 13464
~~~

`launcher.py:467-474` : si le PID enregistré est mort, le lanceur ne tue pas le propriétaire du port ; il retourne :

~~~json
{"state":"foreign","detail":"port encore occupe par PID 1228 (python), non arrete"}
~~~

`stop_all` compte cela comme un échec. La gateway actuelle a démarré à **19:14:28**, après la dernière trace du superviseur (**18:55:17**) ; elle n'est donc pas le processus enregistré, même si le superviseur la tolère parce que `/healthz` répond.

**Impact** : `stop.bat` / `launcher.py stop` ne peuvent pas arrêter proprement la gateway dans cet état ; un redémarrage peut laisser l'ancien processus.

**Correctif** : réconcilier le pidfile avec le propriétaire réel du port au démarrage/à l'arrêt ; autoriser l'arrêt d'un uvicorn gateway identifié quand le pidfile est périmé.

### A.15 P1 — File STOP des agents : arrêt collant et UI trompeuse

**Preuves**

`GET /agent/background` :

~~~json
"state": "veille",
"inbox": {"total": 9,
          "en_attente": [{"type":"stop", ...}, ...]}
~~~

5 messages `stop` sont présents, le plus ancien à **08:52**. `stop` (coupe-circuit fichier) est pourtant `false`.

**Cause**

- `gateway/agent/heartbeat.py:103-112` retire les messages stop de la liste retournée.
- Mais `heartbeat_cycle` (`heartbeat.py:244-266`) ne réécrit **jamais** `inbox_restant` dans `inbox.json`.
- `/agent/resume` (`server.py:3619-3624`) vide le fichier STOP, mais pas les messages `stop` de l'inbox.

**Effet** : à chaque cycle, la décision est « Arrêt immédiat par consigne stop ». `_collect_background` transforme ensuite `action:"rien"` en `veille`, d'où l'affichage « En veille : heartbeat sans action » alors que l'autonomie est bloquée. Les missions autonomes ne repartiront pas tant que l'inbox n'est pas nettoyée à la main.

**Correctif** : persister `inbox_restant` à chaque cycle ; sur `/agent/resume`, purger les messages stop ; exposer « STOP en attente » dans l'UI.

### A.16 P2 — Autres connexions mal faites ou fragiles

- **Ports hardcodés** : `gateway/server.py:203-208` fixe pc_app 8080, coderr 8787, edit pdf 5100, youtube 3000, au lieu de lire `config.yaml`. Les valeurs coïncident aujourd'hui, donc pas de panne immédiate, mais toute modification de port casse les proxys gateway.
- **Probes trop faibles** : `launcher.py:249` (edit_pdf) et `:252` (youtube) utilisent `tcp`. Une app qui écoute mais répond 500 est déclarée saine ; le superviseur ne la redémarre pas.
- **Capacités « ready » trompeuses** : `/api/tools/health` annonce **151/158 ready**, mais `maps_geocode` est `available:true` et échoue. Le statut repose sur `requires_env` + probe TCP du fournisseur, pas sur un appel réel.
- **Coderr sans file** : `wf_307ff873cb9f` a échoué après **600 s** sur un `409 "Une tâche est déjà en cours."`, sans retry ni mise en file. Coderr est aujourd'hui `idle` ; c'est historique, mais la fragilité reste.
- **Vite 24678** : `runtime/logs/youtube.log` répète `WebSocket server error: Port 24678 is already in use`. Le HTTP fonctionne, le HMR est cassé. Probablement un ancien serveur Vite zombie.
- **chat2api Electron** : `TypeError: Cannot read properties of undefined (reading 'getVersion')` dans le log, mais `/chat2api/test` répond 200 avec le texte attendu. Bruit non bloquant.
- **Sécurité locale** : `GATEWAY_LOCAL_TOKEN` absent de `.env` ; la gateway est liée à 127.0.0.1, donc pas d'exposition réseau, mais aucune authentification des écritures locales. `CHAT2API_LOCAL_KEY` est absent du `.env` mais fourni par le vault : le test passe, ce n'est pas un blocage.
- **Documentation** : `AGENTS.md` affirme que les 7 intégrations n'ont pas de wrapper et sont désactivées. C'est faux depuis l'ajout des wrappers ; la config dit `enabled:true`. Cette divergence a probablement contribué à l'état actuel.

### A.17 Ce qui fonctionne réellement

- **Gateway** : `/healthz` 200 ; `/services` répond ; `/capabilities` 200 ; `/capabilities?summary=1` 200 ; portail servi.
- **LLM hub** : `/llm/probe` → local `Qwen3.5-2B` vivant + cloud `openai/gpt-oss-120b` et `gemini-3.5-flash-lite` ; `/v1/chat/completions` 200 via Groq.
- **Chef / workflows** : `wf_280ee13e7d58` météo Paris terminé (3,01 °C, ciel dégagé) ; `wf_641b3efc1365` état système terminé.
- **Vidéo** : rendu complet `a00bfa7d14fd` réussi (77,6 s, MP4 249 117 octets), malgré l'avertissement Gemini.
- **Studio** : `/api/health` 200, Piper disponible, Pexels/Pixabay prêts, projets présents.
- **RAG** : 27 documents, 93 chunks, 93 embeddings, heartbeat récent.
- **Postiz** : login 200, API vivante ; **chat2api** : test 200.
- **PDFSurgeon** : `/api/health` 200, OCR/fonts disponibles.
- **Superviseur** : vivant (PID 15604), journalise les flaps.

### A.18 Méthode et limites

- Vérifications **live** : ports, routes HTTP, codes, corps JSON, PID, logs, base `gateway/workflows.db`.
- Vérifications **code** : chemins exacts, lignes, conditions, imports.
- Vérifications **historiques** : erreurs DB/logs datées, distinguées des pannes actives.
- Les APIs externes ont été testées depuis cette machine ; Google Maps et Gemini dépendent de la console Google et du quota du compte.
- Un rendu vidéo de test a été conservé (`youtube/youtube_clipper/exports/un-plan-de-test-pour-verifier-le-rendu.mp4`, 249 Ko) comme preuve ; les scripts d'audit temporaires ont été supprimés.
- **Aucun fichier source n'a été modifié.**

La priorisation et le séquencement des corrections sont en **Partie B** ci-dessous.

---

## Partie B — Plan de correction

### 1. Objectif

Ramener le système à un état où chaque connexion annoncée est réellement testable, où aucun statut « ready » n'est faux, et où les blocages P0 sont supprimés sans casser le portail ni le moteur local.

### 2. Principes de travail

1. `config.yaml` reste la source unique des ports et des services.
2. Un seul propriétaire du moteur llama sur `:8900` : le lanceur/la gateway.
3. Aucune valeur simulée : une app non fonctionnelle est `degraded` ou `disabled`, jamais `ready`.
4. Chaque correction a un test de non-régression et un rollback.
5. Ne pas redémarrer le moteur llama pendant les tests, sauf fenêtre de maintenance annoncée.
6. Ne pas modifier les fichiers de données (`gateway/workflows.db`, `gateway/agent.db`, `postiz.db`, `shared/`) sans sauvegarde préalable.

### 3. Décisions structurantes à valider

| ID | Décision | Recommandation | Impact si l'inverse |
|---|---|---|---|
| D1 | Propriétaire du moteur 8900 | La gateway/le lanceur. pc_app devient un client qui adopte le moteur existant. | Deux processus se disputent le port ; pc_app tue le LLM de la gateway. |
| D2 | Les 7 apps d'intégration | Les tester une par une ; garder `enabled:false` tant qu'elles ne passent pas le contrat, puis activer. | 7 apps « activées » mais invisibles, ou 7 faux services exposés. |
| D3 | Publication sociale | Configurer un vrai canal Postiz et OAuth YouTube, sinon afficher « publication manuelle uniquement ». | L'UI promet une publication qui n'existe pas. |
| D4 | Authentification locale de la gateway | Ajouter `GATEWAY_LOCAL_TOKEN` seulement après mise à jour du portail et des scripts. | Risque de casser tous les appels locaux d'un coup. |

Le plan ci-dessous applique D1 = gateway, D2 = activation progressive, D3 = configuration réelle ou mention explicite, D4 = différée.

### 4. Vue d'ensemble

| Phase | Contenu | Durée cible | Dépend de |
|---|---|---:|---|
| 0 | Sauvegarde, baseline, gel des changements | 0,5 j | — |
| 1 | Correctifs P0/P1 rapides (PDF, routes, watchdog, vidéo) | 1 j | 0 |
| 2 | Moteur unique et pc_app | 1,5–2 j | 1 |
| 3 | Intégrations 3003–3009 | 3–5 j | 2 |
| 4 | Robustesse ops (PID, probes, inbox, UI proxy) | 2 j | 1–3 |
| 5 | Services externes (Maps, Gemini, Postiz, YouTube) | 1–3 j + délais externes | 1 |
| 6 | Documentation, sécurité, régression finale | 1 j | toutes |

Total réaliste : **8 à 12 jours ouvrés**, hors délais de validation Google/YouTube/Postiz.

### 5. Phase 0 — Sécuriser et mesurer (0,5 j)

#### T0.1 Sauvegarde
- Copier `gateway/workflows.db`, `gateway/agent.db`, `postiz/postiz.db`, `config.yaml` dans `runtime/backups/audit-20261128/`.
- Noter le hash git et l'état des processus (`launcher.py status --json`, `Get-NetTCPConnection`).
- Ne pas sauvegarder `.env` en clair dans le dépôt ; utiliser le coffre existant.

#### T0.2 Baseline de test
Créer `smoke/test_connections.py` (ou étendre `smoke/`) avec :
- ports canoniques 3000, 3001, 4321, 5100, 8000, 8002, 8080, 8082, 8787, 8900 ;
- `/healthz`, `/capabilities?summary=1`, `/api/tools/health` ;
- `/api/status` et `/api/chat` de pc_app ;
- `/health` et `/api/health` de PDFSurgeon ;
- un PDF unique dans `shared/uploads/` traité par `pdf_extract_text` ;
- un plan vidéo avec `topic` sans script.

Le script doit échouer explicitement si un statut est faux, pas seulement afficher un tableau.

#### T0.3 Gel
- Annoncer la fenêtre de maintenance.
- Interdire les modifications manuelles de `runtime/pids/` et les démarrages `uvicorn` hors lanceur.
- Consigner que le gateway actuel (PID 1228) a été démarré hors du pidfile (13464) : il sera régularisé en phase 4.

### 6. Phase 1 — Correctifs rapides (1 j)

#### C1 — PDF uploadés (P0)
**Fichiers** : `gateway/tools_pdf.py`, `gateway/server.py`.

**Action**
1. Dans `_local` (`tools_pdf.py:30-40`), tester dans l'ordre :
   - `Path(path)` si le fichier existe ;
   - `Path('shared/pdf') / nom` ;
   - `Path('shared/uploads') / nom` ;
   - conserver les candidats historiques pour compatibilité.
2. Dans `_pf` (`server.py:1973-1979`), tester `Path(s).is_file()` avant toute réécriture ;
   - si `s` commence par `shared/uploads/`, garder ce chemin ;
   - sinon, repli `shared/pdf/<nom>`.
3. Refuser les chemins absolus hors `shared/` si l'on veut durcir, mais ne pas changer le contrat sans test.

**Tests**
- Créer `shared/uploads/audit_unique.pdf`, appeler `_local` → chemin non nul.
- Lancer un workflow `pdf_extract_text` avec ce chemin → texte non vide.
- Tester `pdf_ocr` sur le même fichier.
- Supprimer le fichier de test après le test.

**Critère** : un PDF présent uniquement dans `shared/uploads/` est traité sans copie manuelle.

#### C2 — Routes gateway cassées (P1)
**Fichiers** : `gateway/server.py`.

**Action**
1. Couper la ligne 2861 en deux : `return JSONResponse(...)` puis `@app.get('/api/jobs/metrics')`.
2. Remplacer `_status(cap, health)` ligne 2933 par `capability_intel._status(cap, health)`.
3. Sortir `CHEF.probe()` de la boucle `for item in ranked` pour ne sonder qu'une fois.

**Tests**
- `POST /api/user/budget/reset` → 200.
- `GET /api/jobs/metrics` → 200 avec une liste.
- `GET /api/capabilities/search?query=maps` → 200.
- `GET /capabilities?summary=1` → 200 (non-régression portail).

**Critère** : plus aucun 500/404 sur ces quatre routes.

#### C3 — Watchdog et probes (P1)
**Fichiers** : `config.yaml`, `launcher.py`.

**Action**
1. `config.yaml:231` : `/health` → `/api/health`.
2. `launcher.py:249` : `edit_pdf` health `tcp` → `/api/health`.
3. `launcher.py:252` : `youtube` health `tcp` → `/api/health`.
4. Vérifier que le superviseur utilise bien ces probes et non un cache.

**Tests**
- `GET :5100/api/health` → 200 ; `GET :5100/health` reste 404 (documenté).
- `POST /scheduler/tick` deux fois : aucune nouvelle ligne `edit_pdf echec sante`.
- `python launcher.py status --json` : edit_pdf et youtube `healthy:true`.
- Arrêter volontairement edit_pdf : le superviseur doit le voir down puis le relancer (fenêtre de test).

**Critère** : deux cycles sans faux down ; un vrai arrêt est détecté.

#### C4 — Cache PDF du pipeline vidéo (P1)
**Fichiers** : `gateway/server.py`.

**Action recommandée** : supprimer l'injection implicite de `_last_extracted.txt` (`server.py:1355-1362`).
- Le pipeline utilise `script` s'il est fourni ; sinon `topic`.
- Un workflow PDF→vidéo doit passer explicitement le texte extrait dans `script`.
- Si l'on garde un cache, il doit être lié à la requête (TTL court, source affichée), jamais global sur 24 h.

**Tests**
- `POST /video/pipeline {'action':'plan','topic':'la photographie argentique','scenes':1}` → le plan contient le sujet, pas « School Life in Algeria ».
- `POST /video/pipeline {'action':'plan','script':'...','scenes':1}` → le script fourni est respecté.
- Un rendu complet court (déjà validé : job `a00bfa7d14fd`, 77,6 s) reste possible.

**Critère** : plus aucun contenu PDF ancien injecté dans un sujet neuf.

### 7. Phase 2 — Moteur unique et pc_app (1,5–2 j)

#### C5 — Un seul propriétaire du port 8900
**Fichiers** : `pc_app/server.py`, éventuellement `pc_app/config`, `launcher.py`.

**Action**
1. Créer dans pc_app un helper `probe_external_engine()` :
   - `GET http://127.0.0.1:8900/health` ;
   - `GET /props` pour le modèle, le contexte et les slots ;
   - retourne un état `running/ready/model/pid` sans lancer de processus.
2. `status()` fusionne cet état avec l'état local ; si le moteur externe est sain, `running:true`.
3. `api_chat()` appelle `ensure_model_loaded()` (ou le helper) avant de renvoyer 409.
4. `api_load()` :
   - si le moteur externe est sain, ne pas appeler `stop_external_engine()` ;
   - retourner 409 avec un message explicite (« moteur géré par la gateway ») ou adopter si le modèle demandé correspond ;
   - garder un `force:true` réservé à une maintenance explicite.
5. Désactiver l'auto-load de pc_app au démarrage quand un moteur externe est détecté.
6. Documenter que la gateway est le seul propriétaire ; le lanceur démarre `llm` avant `pc_app`.

**Tests**
- Avec le moteur du lanceur actif : `GET :8080/api/status` → `running:true`.
- `POST :8080/api/chat` → 200 (pas 409).
- `POST :8080/api/load` → 409 ou adoption, et `GET :8900/health` reste 200.
- `POST :8000/llm/probe` → local `alive:true` après l'essai de load.
- Redémarrer pc_app : aucun kill du moteur.

**Critère** : pc_app fonctionne avec le moteur de la gateway et ne peut plus le tuer par accident.

**Rollback** : feature flag `PC_APP_ENGINE_MODE=adopt` ; repasser à `managed` restaure l'ancien comportement, mais ne pas réintroduire le kill implicite.

### 8. Phase 3 — Intégrations 3003–3009 (3–5 j)

#### C6 — Décision et branchement progressif
**Principe** : vérité d'abord. Passer les 7 entrées à `enabled:false` tant qu'elles ne sont pas testées, puis activer une par une.

**Étape 1 — Go/no-go par app (0,5 j)**
Pour chaque dépôt `integrations/<app>` :
- lancer le wrapper à la main sur son port ;
- `GET /health`, `GET /status`, `GET /jobs` ;
- vérifier que `/chat` ou `/create` ne renvoie pas `simulation:true` ;
- vérifier `LLM_BASE_URL=http://127.0.0.1:8000` et `SHARED_DIR` ;
- consigner le résultat dans un tableau.

**Étape 2 — Normalisation (0,5 j)**
- Utiliser le même identifiant partout : dossier, manifest `id`, clé `config.yaml`, capacité gateway.
- Corriger le doublon `risk` du manifest ai-employees.
- Ajouter un manifest à `embeddings-main` si cette app doit être exposée.
- Supprimer les réponses simulées ou marquer l'app `unavailable`.

**Étape 3 — Lanceur (1 j)**
- Construire `service_specs` pour les `integration_apps` à partir de `config.yaml` (ne pas recoder les ports).
- Ajouter les apps validées à `ORDER` et à une dernière `WAVE`.
- Health HTTP `/health` (ou `/api/<id>/health`), timeout court, `optional:false` si activée.
- Commande : `python server.py` ou `node server.js` selon l'app, `cwd=integrations/<app>`.

**Étape 4 — Gateway (1 j)**
- Importer `app_manager` dans `gateway/server.py` et exposer `/apps`, `/apps/{id}/status|start|stop|restart`, `/apps/{id}/call`.
- Enregistrer une capacité par app : `app_<id>_status` et `app_<id>_create` (ou une capacité multi-action).
- Relier Miniverse à `app_manager` pour les états réels ; ne pas afficher un agent sans processus.

**Étape 5 — Tests (0,5–1 j)**
- Démarrer les 7 (ou seulement les validées) via le lanceur ; ports à l'écoute.
- `GET /apps` liste les apps avec `running:true` et un PID réel.
- Un `/create` de test sans effet externe (dry-run ou tâche locale) répond.
- `stop` puis `start` : pas de port orphelin.
- Redémarrage du lanceur : les apps reviennent.

**Critère** : aucune app `enabled:true` sans processus, sans route et sans test. Toute app non prête est explicitement `disabled`.

**Rollback** : remettre `enabled:false` et retirer de `ORDER` ; le reste du système n'en dépend pas.

### 9. Phase 4 — Robustesse ops (2 j)

#### C7 — PID et arrêt fiables
**Fichiers** : `launcher.py`, `supervisor.py`, `gateway/server.py`.

**Action**
1. Au démarrage, écrire le PID réel et vérifier la ligne de commande (`uvicorn gateway.server:app`, port 8000).
2. Dans `service_status`, si le pidfile est mort mais que le port est tenu par le processus attendu, marquer `adopted` et réécrire le pidfile.
3. Dans `stop_service`, autoriser l'arrêt du gateway uvicorn identifié quand le pidfile est périmé ; conserver `foreign` pour tout autre processus.
4. Ne jamais lancer `uvicorn` manuellement : passer par `launcher.py start --only gateway`.

**Tests**
- Sauvegarder `runtime/pids/gateway.json`, simuler un PID mort, lancer `status` : le PID affiché est le PID réel.
- `stop gateway` arrête réellement le port 8000.
- `start gateway` réécrit un pidfile cohérent.
- `stop.bat` retourne 0.

**Critère** : `status` et `stop` ne dépendent plus d'un pidfile périmé.

#### C8 — Inbox STOP et reprise
**Fichiers** : `gateway/agent/heartbeat.py`, `gateway/server.py`, `gateway/agent/agent_inbox.py` (ou équivalent).

**Action**
1. `décider_heureux()` doit retourner `inbox_restant` (ou l'écrire) au lieu de le jeter.
2. `heartbeat_cycle()` réécrit `inbox.json` de façon atomique après chaque cycle.
3. Préserver la raison « Arrêt immédiat par consigne stop » ; ne pas la remplacer par « système en veille ».
4. `/agent/resume` purge les messages `stop` de l'inbox en plus du fichier STOP.
5. `/agent/background` affiche `stop_pending` et le nombre de messages en attente.

**Tests**
- Injecter un `stop` + un `info`, exécuter un cycle : `stop` disparaît, `info` reste, la raison est correcte.
- `/agent/resume` puis cycle : l'autonomie repart.
- L'UI ne dit plus « veille » quand un STOP est en attente.

**Critère** : aucun message stop ne bloque indéfiniment ; reprise effective.

#### C9 — Assets des UI proxy
**Fichiers** : `gateway/server.py` (proxy HTML), `portal/index.html` si liens.

**Action**
- Option A (rapide) : réécrire les URL absolues du HTML proxifié vers le préfixe (`/chat/assets/...`, `/pdf/static/...`, `/video/src/...`).
- Option B (propre) : configurer les apps pour un `base`/`APPLICATION_ROOT` (`/chat`, `/pdf`, `/video`) et servir les assets au bon préfixe.
- Pour Vite, définir `base: '/video/'` dans la config du studio.

**Tests**
- `GET /chat/`, `/pdf/`, `/video/` → 200.
- Extraire les URLs d'assets du HTML, les GET une par une → 200.
- Ouvrir chaque page dans le navigateur : pas de page blanche, pas d'erreur console 404.

**Critère** : pages proxy utilisables ou routes retirées de la doc.

#### C10 — Ports depuis `config.yaml`
**Fichiers** : `gateway/server.py:203-208`.

**Action** : remplacer `APP_CONFIG` par une lecture de `_CFG['ports']` (clés `pc_app`, `coderr`, `edit pdf`, `youtube`).

**Test** : modifier un port dans une config de test injectée, vérifier que le proxy utilise le nouveau port.

**Critère** : une seule source de ports.

### 10. Phase 5 — Services externes (1–3 j + délais)

#### C11 — Google Maps
- Activer Geocoding API et Directions API (ou migrer `maps_route` vers Routes API).
- Activer la facturation du projet Google Cloud ; restreindre la clé aux APIs et aux IP locales.
- Tester `maps_geocode` (Paris) et `maps_route` (A→B) en direct, puis via workflow.
- Si indisponible : marquer les capacités `degraded` avec la raison exacte (`REQUEST_DENIED`).

#### C12 — Gemini / Groq du studio
- Constater le quota : `gemini-2.5-flash`, 20 requêtes/jour, 429 jusqu'au reset.
- Choisir : facturation Gemini, ou fallback Groq, ou fallback local `:8900`.
- Si Groq : fournir la clé au studio via son réglage/coffre, pas dans le dépôt ; vérifier `groq_configured:true`.
- Ajouter une chaîne de repli explicite et afficher le provider réellement utilisé.
- Tester `POST /api/pipeline/plan` sans script et un rendu court.

#### C13 — Postiz et YouTube
- Postiz : connecter un vrai compte (OAuth), remplacer le canal `TEST-LOCAL` ; tester un brouillon, puis une publication contrôlée.
- YouTube : créer le client OAuth, renseigner `client_id`/`client_secret`, tester un upload non listé.
- Si non configuré : l'UI doit afficher « publication manuelle uniquement », pas un bouton actif.

#### C14 — Statut des capacités
- Distinguer `configured`, `reachable`, `functional`, `degraded`.
- Pour les capacités HTTP, un probe réel (ou un dernier appel réussi) détermine `functional` ; `REQUEST_DENIED` et `429` donnent `degraded`.
- Mettre en cache les probes pour ne pas appeler Google à chaque `/capabilities`.
- Objectif : `/api/tools/health` ne dit plus 151/158 « ready » quand Maps est mort.

### 11. Phase 6 — Documentation, sécurité, régression (1 j)

#### C15 — Documentation
- Mettre `AGENTS.md` à jour : état réel des 7 intégrations, owner du moteur, routes de santé.
- Documenter `shared/uploads` vs `shared/pdf` et le contrat des outils PDF.
- Documenter les endpoints de santé réels (`/api/health` pour PDFSurgeon et studio).
- Ajouter un court `RUNBOOK.md` : start/stop/status, où sont les logs, que faire si le port 8000 est occupé.

#### C16 — Sécurité et bruit
- Décider de `GATEWAY_LOCAL_TOKEN` : token pour les écritures, avec mise à jour du portail et des scripts.
- Vérifier que la gateway reste liée à `127.0.0.1` ; ne pas exposer le port.
- Nettoyer le port Vite 24678 (processus zombie) ; sinon documenter le HMR cassé.
- Ignorer l'erreur Electron `getVersion` de chat2api : elle n'empêche pas le service.

#### C17 — Régression finale
- `python launcher.py status --json` : tous les services attendus `healthy:true`.
- `start.bat`, `stop.bat`, `start.bat` : cycle complet sans port orphelin.
- `smoke/test_connections.py` : vert.
- Workflows : PDF upload, vidéo plan, vidéo rendu court, météo, maps (si activé), état système.
- Portail : Discussion, Capacités, Intégrations ; pages proxy.
- Aucun 500 sur les routes auditées ; aucun `ready` faux.

### 12. Séquence recommandée

| Jour | Travaux |
|---|---|
| J1 matin | Phase 0 : sauvegardes, baseline, gel |
| J1 après-midi | C1, C2, C3, C4 ; tests |
| J2–J3 | C5 : moteur unique, pc_app ; tests de non-régression |
| J4 | C6 étape 1–2 : go/no-go et normalisation des 7 apps |
| J5–J7 | C6 étape 3–5 : lanceur, gateway, tests |
| J8 | C7 : PID/stop |
| J9 | C8, C9 : inbox, UI proxy |
| J10 | C10, C15 : ports, docs |
| En parallèle | C11–C13 : Maps, Gemini, Postiz/YouTube |
| J11 | C14, C17 : statuts réels, régression finale |

Si les 7 intégrations ne peuvent pas être rendues réelles en 5 jours : les désactiver proprement et réduire la phase 3 à 1 jour. Ne pas bloquer les P0 pour elles.

### 13. Tests de non-régression (à automatiser)

```powershell
python launcher.py status --json
Invoke-RestMethod http://127.0.0.1:8000/healthz
Invoke-RestMethod http://127.0.0.1:8000/api/tools/health
Invoke-RestMethod http://127.0.0.1:8000/capabilities?summary=1
Invoke-RestMethod http://127.0.0.1:8080/api/status
Invoke-RestMethod http://127.0.0.1:5100/api/health
Invoke-RestMethod http://127.0.0.1:3000/api/health
```

Workflows de référence :
- PDF : upload unique → `pdf_extract_text` → texte non vide.
- Vidéo : `topic` sans script → plan sur le bon sujet ; `script` explicite → respecté ; rendu court → MP4 existant.
- Météo : `weather_current` Paris → 200.
- Maps : `maps_geocode` Paris → 200 (si activé).
- Agent : un cycle heartbeat avec stop + info → stop consommé, info conservée.

### 14. Rollback

| Changement | Rollback |
|---|---|
| PDF paths | revert des deux helpers ; les fichiers restent dans `shared/uploads` |
| Routes gateway | revert du commit ; redémarrer via le lanceur |
| Moteur pc_app | feature flag `PC_APP_ENGINE_MODE=managed` ; ne pas réintroduire le kill implicite |
| Intégrations | `enabled:false`, retrait de `ORDER`, redémarrage |
| PID | restaurer `runtime/pids/*.json` depuis la sauvegarde |
| Inbox | restaurer `runtime/shadow/inbox.json` depuis la sauvegarde |
| Config | restaurer `config.yaml` |

Aucune migration destructive de base de données n'est prévue.

### 15. Risques

| Risque | Probabilité | Réduction |
|---|---|---|
| Redémarrer le moteur coupe l'utilisateur | moyenne | fenêtre de maintenance, tests sans redémarrage |
| Les wrappers d'intégration sont incomplets | forte | go/no-go, désactivation propre |
| Le fallback Gemini masque un quota épuisé | moyenne | afficher le provider et l'erreur 429 |
| Les chemins PDF acceptent des fichiers hors `shared` | faible | restreindre aux racines `shared/pdf` et `shared/uploads` |
| Le token gateway casse le portail | moyenne | mise à jour client d'abord, feature flag |
| Les tests de charge bloquent la boucle gateway | moyenne | probes courtes, cache, timeouts |

### 16. Definition of Done

- [ ] Un PDF uploadé uniquement dans `shared/uploads` est extrait sans copie manuelle.
- [ ] `/api/user/budget/reset` et `/api/jobs/metrics` répondent 200.
- [ ] `/api/capabilities/search` répond 200.
- [ ] Le watchdog edit_pdf ne signale plus de faux down.
- [ ] `topic` vidéo n'est plus écrasé par un ancien PDF.
- [ ] pc_app voit le moteur de la gateway et ne le tue plus.
- [ ] Chaque app `enabled:true` a un processus, un port, une route et un test.
- [ ] `launcher.py status` et `stop.bat` sont cohérents avec les PID réels.
- [ ] Un STOP d'inbox est consommé ; `/agent/resume` repart.
- [ ] Les pages `/chat/`, `/pdf/`, `/video/` ont leurs assets ou sont retirées.
- [ ] Maps, Gemini, Postiz, YouTube sont soit fonctionnels, soit explicitement `degraded`/manuels.
- [ ] `AGENTS.md` décrit l'état réel, pas l'état souhaité.

### 17. Prochaine action

Commencer par la phase 0 et C1–C4 (une journée). Ne pas toucher aux intégrations ni au moteur avant que les correctifs PDF/routes/watchdog/vidéo soient testés, car ils servent de base de comparaison.

### 18. Deuxième passe d'audit (2026-11-28, après corrections)

Cette passe reprend l'audit complet après les correctifs C1–C17. Elle a trouvé
cinq problèmes supplémentaires, tous corrigés et vérifiés en direct.

#### 18.1 pc_app gelait sa propre route /health pendant un appel LLM

- **Symptôme** : `code_agent` écrivait bien `hello_audit.py`, puis échouait
  avec « Serveur llama.cpp injoignable » ; le superviseur redémarrait pc_app
  deux fois pendant la tâche (`supervisor.log` 22:10 et 22:12).
- **Cause** : `pc_app/server.py:agent_proxy` est une fonction `async`, mais
  appelait `requests.post` (bloquant) directement. Un appel LLM de plusieurs
  minutes gelait la boucle asyncio, donc `GET /health` ne répondait plus et le
  superviseur concluait à une panne.
- **Correctif** : l'appel bloquant est maintenant exécuté dans
  `run_in_threadpool`, sans changer la route ni le moteur.
- **Preuve** : pendant une complétion de 240 tokens, 20 sondes `/health`
  consécutives ont répondu 200 en 5–77 ms. Aucun redémarrage superviseur.

#### 18.2 La santé des capacités cachait les 7 outils non mesurés

- **Symptôme** : `/api/tools/health` annonçait `unknown: 7` sans dire lesquels ;
  le résumé ne permettait donc pas d'agir.
- **Correctif** :
  - `capability_intel.summary()` renvoie désormais `attention.needs_key`,
    `attention.degraded` et `attention.unknown` avec l'id, le fournisseur,
    la catégorie et la raison.
  - `chef.probe()` vérifie les services locaux par **HTTP 200** (plus seulement
    par un port TCP ouvert), et reprend l'état réel des clés
    (`gateway/capacity.db`) pour les fournisseurs externes.
- **Preuve** : 155 `ready`, 0 `unknown`, 3 `degraded` — uniquement
  `maps_geocode`, `maps_route`, `maps_places` (clé Google Maps dormante :
  Geocoding API désactivée). Le fallback OpenStreetMap/Nominatim fonctionne.

#### 18.3 Météo : la ville emportait le mot « demain »

- **Symptôme** : « Donne la météo à Alger demain » produisait
  `q = "Alger demain"`, rejeté par OpenWeatherMap.
- **Correctif** : normalisation des mots de temps (`demain`, `aujourd'hui`,
  `ce soir`, `cette semaine`, `après-demain`, `dans N jours`) avant l'appel.
- **Preuve** : plan `q = "Alger"` ; workflow `wf_d4093aefa1b6` terminé avec de
  vraies prévisions.

#### 18.4 Maps : l'adresse gardait « l adresse »

- **Symptôme** : « Geocode l adresse Tour Eiffel Paris » envoyait
  `address = "l adresse Tour Eiffel Paris"`.
- **Correctif** : le planificateur naturel réutilise `_clean_address` ; les
  questions « Où se trouve … ? » sont nettoyées avant `maps_places`.
- **Preuve** : plan `address = "Tour Eiffel Paris"` ; workflow
  `wf_d79b292ba245` terminé via OSM (48.8582599, 2.2945006).

#### 18.5 Création de fichier simple : boucle de l'agent coderr

- **Symptôme** : « Crée hello_audit2.py avec une ligne print bonjour » était
  confié à `code_agent` ; le modèle local inventait ensuite
  `hello_audit3.py`, puis continuait. Le workflow `wf_4bf236c84402` a été
  annulé après avoir créé deux fichiers.
- **Correctif** :
  - une création **simple et bornée** (nom de fichier + contenu inline, sans
    fonction/classe/test/exécution) va directement à `code_write_file` ;
  - les vraies tâches de code restent confiées à `code_agent` ;
  - à l'expiration de son budget, `tool_code_agent` appelle désormais
    `POST :8787/api/cancel` au lieu de laisser la tâche continuer.
- **Preuve** : plan `code_write_file` avec `path=hello_audit2.py` et
  `content=print("bonjour")` ; exécution réelle, fichier de 16 octets relu.
  Une demande avec « fonction » reste planifiée vers `code_agent`.

#### 18.6 État final mesuré

| Contrôle | Résultat |
|---|---|
| `launcher.py status` | 12 services OK (llm, embeddings, freellmapi, chat2api, gateway, pc_app, coderr, edit_pdf, youtube, postiz, miniverse, rag) |
| Routes gateway | 130 chemins, 165 opérations, aucun doublon |
| `/healthz`, `/services`, `/status`, `/api/tools/health`, `/api/jobs/metrics`, `/chef/health` | tous 200 |
| Portail + assets | `/`, `/chat/`, `/pdf/`, `/video/`, CSS et `main.tsx` : 200 |
| Capacités | 155 ready, 3 degraded (Google Maps), 0 unknown, 0 needs_key |
| PDF | pages 1-2 → plan `[0,1]` puis PDF réel de 2 pages, texte extrait correct |
| Météo / Maps | workflows réels terminés (Alger, Tour Eiffel) |
| Intégrations 3003–3009 | toujours `enabled:false` (squelettes, aucun port servi) |
| Agent | veille, inbox vide, aucun stop collant |

#### 18.7 Ré-audit des clés (2026-11-29)

- Les 26 clés ont été re-sondées. **NASA est valide** (l'erreur 500 précédente
  était temporaire) ; Unsplash est valide.
- **Bug corrigé** : un timeout réseau (HTTP 0) était enregistré comme clé
  « morte ». `keylife.py` ne marque plus `morte` que sur un **401
  authentication_error** ; un incident réseau devient `dormante` avec sa note.
- Résultat : **21 valides, 2 dormantes, 0 morte**. Les seules actions humaines
  restantes sont Freesound (grant `client_credentials`) et Google Geocoding
  (API à activer). Aucun binaire, aucun `.gguf`, aucun modèle llama.cpp touché.