# CONNEXIONS.md — Diagnostic réel des connexions (ÉTAPE 0)

> Établi le 2026-11-22. **Méthode** : chaque ligne « appel de test » a été exécutée
> réellement (curl / urllib) contre les services en cours, et la sortie réelle a été
> vérifiée. Aucune entrée n'est déduite d'un README.
> Services actifs pendant le diagnostic : gateway 8000, pc_app 8080, coderr 8787,
> pdfsurgeon 5100, studio youtube 3000, moteur llama 8900.
> Modèle chargé : `Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf` (ctx 8192, 4 threads).

## 0. Outils système

| Élément | État réel | Preuve |
|---|---|---|
| ffmpeg / ffprobe / ffplay | OK — `C:\ffmpeg\bin` (gyan.dev 9.1-full), présent dans le PATH **utilisateur** | `C:\ffmpeg\bin\ffprobe.exe -version` → `ffprobe version 9.1-full_build` |
| **Piège** | Un processus Node déjà lancé **avant** l'installation ne voit pas ffmpeg. Le studio doit être redémarré après tout changement de PATH. | 1er rendu : `spawn ffprobe ENOENT` ; après redémarrage du studio : rendu OK |
| Python | 3.12.10 — `reportlab 5.0.1`, `cv2 4.10.0`, `PIL 13.0.0`, `pymupdf`, `fpdf` | imports vérifiés |
| Node portable (studio) | `youtube/_tools/node/node.exe` v22.23.4 | ligne de commande du process 3000 |

---

## 1. Tableau maître des capacités

| # | Capacité | App | Route / fonction RÉELLE (fichier:ligne) | Appel de test réel effectué | Résultat |
|---|---|---|---|---|---|
| 1 | Modèle chargé ? | pc_app | `GET /api/status` — `pc_app/server.py:1209` | `curl :8080/api/status` | **OK** — `running:true, ready:true, model:Qwen3.5-2B-...,ctx:8192` |
| 2 | Charger un modèle | pc_app | `POST /api/load` — `pc_app/server.py:1231` | `POST {"model":"Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf"}` | **OK** — `running:true, ready:true` (rechargement 3 s) |
| 3 | Lister les modèles | pc_app | `GET /api/models` — `server.py:1130` | `curl :8080/api/models` | **OK** — 6 .gguf listés |
| 4 | Décharger | pc_app | `POST /api/unload` — `server.py:1382` | non testé (destructif, volontairement) | — |
| 5 | Recherche web | pc_app | `GET /api/web/search?q=…` — `server.py:1795` | `?q=ain el turk plage` | **OK** — 3 fournisseurs (`bing+duckduckgo+wikipedia`), sources réelles avec URL + extraits |
| 6 | Recherche approfondie (lancement) | pc_app | `POST /api/research` — `server.py:1813` | `{"query":"Ain El Turk histoire"}` | **OK** — `id:inv-…, status:running` |
| 7 | Recherche approfondie (suivi) | pc_app | `GET /api/research/status` — `server.py:1860` | polling | **OK** — état complet (rounds, sources, rapport) |
| 8 | Recherche approfondie (annulation) | pc_app | `POST /api/research/cancel` — `server.py:1870` | appel direct | **OK** — `{"ok":true}` |
| 9 | Grandes tâches (taskflow) | pc_app | `POST /api/tasks` — `server.py:1894` + `GET /api/tasks/status` :1943 + `POST /api/tasks/cancel` :1953 | `{"task":"prepare un plan en 3 etapes…"}` | **OK** — `id:task-…, running:true`, état suivi, annulation OK |
| 10 | Extraction texte PDF | pc_app | `POST /api/pdf/extract` — `server.py:2262` | PDF de test 1 page, corps = octets PDF | **OK** — `chars:49, pages_text:1`, texte exact renvoyé |
| 11 | PDF en job asynchrone | pc_app | `POST /api/pdf/jobs` :2290, `GET /api/pdf/jobs/{id}` :2317, `DELETE` :2325 | POST puis polling | **OK** — `status:done`, 1/1 page, texte complet |
| 12 | Upload PDF + session | pdfsurgeon | `POST /api/upload` — `app.py:414` | `-F file=@_test.pdf` | **OK** — `session`, `csrf`, `pages:1`, `security{}`, `stats{}` |
| 13 | Texte/lignes d'une page | pdfsurgeon | `GET /api/sessions/<sid>/pages/<n>/text` — `app.py:507` | session réelle | **OK** — lignes + bbox + mots avec confiances |
| 14 | OCR d'une page | pdfsurgeon | `POST /api/sessions/<sid>/pages/<n>/ocr` — `app.py:681` | `{"lang":"latin","dpi":200}` | **KO** — `{"error":"name 'abort' is not defined"}` |
| 15 | Télécharger le PDF travaillé | pdfsurgeon | `GET /api/sessions/<sid>/download` — `app.py:1206` | session réelle | **KO** — 500, `name 'abort' is not defined` |
| 16 | Fusionner des PDF | pdfsurgeon | `POST /api/sessions/<sid>/merge` — `app.py:1175` | `-F files=@_test.pdf` | **KO** — `name 'abort' is not defined` |
| 17 | Rechercher dans le PDF | pdfsurgeon | `POST /api/sessions/<sid>/find` — `app.py:730` | `{"query":"Test"}` | **KO** — `name 'abort' is not defined` |
| 18 | État / rôle de l'agent code | coderr | `GET /api/status` — `agent/interfaces/http_app.py:135` | `curl :8787/api/status` | **OK** — `status:idle, role:build` + événements |
| 19 | Arborescence workspace | coderr | `GET /api/files` — `http_app.py:140` | appel direct | **OK** — `DECISIONS.md PROJECT.md TASKS.md` |
| 20 | Écrire un fichier | coderr | `POST /api/tool/run` → `write_file` — `http_app.py:262` → `agent/tools/files.py:84` | `{"tool":"write_file","args":{"path":"_diag_test.txt","content":"hello diag"}}` | **OK** — `Fichier écrit : _diag_test.txt (10 caractères)` |
| 21 | Lire un fichier | coderr | même route → `read_file` (`files.py:74`) | `read_file` | **OK** — `hello diag` |
| 22 | Lancer une commande | coderr | même route → `run_cmd` (`agent/tools/shell.py:86`) | `{"command":"python --version"}` | **OK après validation** — `awaiting_confirmation:"cmd : python --version"` puis `POST /api/action/confirm` → `[exit 0] Python 3.12.10` |
| 23 | Planifier (agent LLM) | coderr | `POST /api/run` — `http_app.py:125` | `{"request":"affiche la liste des fichiers"}` | **OK** — `status:done, result:"Aucun bloc de code détecté."` |
| 24 | Studio : santé | youtube | `GET /api/health` — `server.ts:169` | appel direct | **OK** — `{"status":"ok","web_dist":true}` |
| 25 | Studio : lister les projets | youtube | `GET /api/projects` — `server.ts:179` | appel direct | **OK** — 2 projets v2 |
| 26 | Studio : lire un projet | youtube | `GET /api/projects/:name` — `server.ts:202` | `votez-le-numero-1-a-ain-el-turk` | **OK** — projet v2 complet |
| 27 | Studio : sauver un projet | youtube | `POST /api/projects` — `server.ts:217` | projet construit | **OK** |
| 28 | Studio : valider un projet | youtube | `POST /api/projects/validate` — `server.ts:235` | projet v2 construit | **OK** — `{"errors":[],"warnings":[]}` |
| 29 | Studio : modèles dispo | youtube | `GET /api/studio/models` — `server.ts:243` | appel direct | **OK** — `quote_cinematic` (9:16), `quote_horizontal` (16:9), `quote_vertical` (héritage v1) |
| 30 | Studio : bibliothèque | youtube | `GET /api/library` — `server.ts:391` | appel direct | **OK** — `citation-cinematique` v2 |
| 31 | Studio : dossiers surveillés | youtube | `GET /api/folders` — `server.ts:433` | appel direct | **OK** — vide, limites connues |
| 32 | Studio : uploader un média | youtube | `POST /api/media/upload` — `server.ts:651` | mp4 `type=video/mp4` | **OK** — `id`, `render_url`, `size` |
| 33 | **Studio : rendu vidéo (export)** | youtube | `POST /api/exports` :670 + `GET /api/exports/{id}` :695 | projet canonique `quote_cinematic` | **OK** — `done`, `1080x1920`, **405 frames**, `13.5 s`, `h264`, `766198 o`, chemin réel vérifié (ffprobe a validé) |
| 34 | Studio : rendu d'un projet `quote_vertical` | youtube | idem | projet v2 avec `model.id=quote_vertical` | **KO** — `TypeError: p.export is undefined` (`QuoteVertical.tsx:218`) |
| 35 | **Studio : montage (openmontage)** | youtube | `POST /api/montage` :738 + `GET /api/montage/{id}` :770 | EDL 2 coupes sur un média **avec audio** | **OK** — `done`, `1080x1920`, 120 frames, `4.1 s`, `h264+aac`, `loudnorm_applied:true` |
| 36 | Studio : montage sans audio source | youtube | idem | EDL sur média **sans audio** | **KO** — ffmpeg : `Input contains (near) NaN/+-Inf` (l'encodeur audio reçoit une piste absente) |
| 37 | Studio : valider un EDL | youtube | `POST /api/montage/validate` — `server.ts:717` | EDL correct | **OK** — `valid:true, duration_seconds:2` |
| 38 | Workspace pc_app | pc_app | `GET /api/files` — `server.py:2177` + `GET /api/files/content?name=` :2186 + `POST /api/files/save` :2204 | save puis content | **OK** — écrit `bonjour diag` (12 o) puis relu à l'identique |
| 39 | Gateway : table `jobs` / routes `/jobs` | gateway | **inexistant** | `GET /jobs`, `GET /jobs/x` | **ABSENTE** — 404 (la table `jobs` existe en SQLite, aucune route ne l'expose) |
| 40 | Gateway : outil `web_search` | gateway | `_execute_tool_func` — `gateway/server.py:390` | lecture du code | **SIMULÉ** — renvoie une chaîne `[web_tool] … — results via pc_app API` si le proxy échoue ; le proxy `POST /web/search` :873 renvoie `422 Method Not Allowed` |
| 41 | Gateway : outils PDF/code/vidéo | gateway | `gateway/server.py:473-532` | lecture + tests réels ci-dessus via les apps | **RÉEL** (code/vidéo/PDF écrivent vraiment) sauf `pdf_ocr`, `pdf_replace_text`, `pdf_merge` : non implémentés côté gateway |

---

## 2. Pièges réels à gérer (constatés, pas supposés)

### pc_app (port 8080)
- `/api/pdf/extract` et `/api/pdf/jobs` : le paramètre `lang` n'accepte **que** `ar` ou `latin`.
  Passer `fr` → `400 "Langue OCR invalide : ar ou latin."` (vérifié). Utiliser `latin` pour le français.
- Le corps de la requête PDF est **binaire brut** (`--data-binary`), pas du multipart.
- `/api/files/save` attend `name` (pas `path`) et refuse d'écraser sans `overwrite:true` (409).
- `/api/files/content` attend `name` en query, plafond 2 Mo.
- `/api/chat` prend un verrou global et répond **409** si une génération est en cours → l'agent ne doit pas l'utiliser ; il parle au moteur via la gateway.
- `/api/research` refuse (409) si une enquête tourne déjà ; `/api/tasks` idem pour taskflow.
- **Bug corrigé pendant le diagnostic** : le modèle par défaut était `Qwen_Qwen3-0.6B` ; un moteur déjà actif sur le port 8900 était tué puis remplacé par le modèle mémorisé (Gemma se rechargeait tout seul). Corrigé dans `pc_app/server.py` (`ensure_model_loaded`) et `pc_app/static/app.js` (`ensureReady`).

### pdfsurgeon (port 5100)
- **Bug bloquant** : `abort` n'est **pas importé** (`app.py:31` n'importe que `Flask, jsonify, request, send_file, send_from_directory`) alors qu'il est utilisé **36 fois**. Toute route qui valide plante avec `name 'abort' is not defined` : OCR, download, merge, find, annot, security, optimize, actions de pages, batch… Seules les routes sans validation passent (health, upload, text, info).
- L'en-tête CSRF réel est **`X-PS-CSRF`** (ou champ `csrf`), pas `X-CSRF-Token`.
- Une seule session = un seul document de travail ; `session` + `csrf` obligatoires pour toute mutation.
- Fichiers stockés dans `%TEMP%\pdfsurgeon_sessions` (jamais à la racine du projet).

### coderr (port 8787)
- Les routes ne prennent pas ce qu'on attend : `/api/files/create` attend `text` (bloc de code), pas `path`+`content` ; `/api/run` attend `request` (langage naturel), pas `command`.
- L'outil générique est `POST /api/tool/run {"tool": …, "args": {…}}` — c'est **lui** que l'orchestrateur doit utiliser.
- Les noms d'arguments sont ceux des fonctions Python : `run_cmd(command=…)` (pas `cmd`), `write_file(path=, content=)`.
- `run_cmd` / `run_powershell` exigent une **confirmation** : `awaiting_confirmation:"cmd : …"`, puis `POST /api/action/confirm {"decision":"approve"}`.
- Les appels sont **asynchrones** : la réponse immédiate est `status:"running"` ; le résultat se lit via `GET /api/status` (`result`, `error`, `events`).

### youtube / studio (port 3000)
- Port réel **3000** (`server.ts:1252`, `DEFAULT_APP_PORT`), pas 5173.
- **Modèles v2 utilisables** : `quote_cinematic` (9:16) et `quote_horizontal` (16:9). `quote_vertical` est étiqueté « héritage v1 » dans `registry.tsx:72` et **casse** avec un projet v2 (`p.export is undefined`). Un projet v2 destiné au vertical doit utiliser `quote_cinematic`.
- Un projet v2 valide exige `version: 2` en **nombre** (pas la chaîne `"2"`), `model:{id,version}`, `content.scenes[]`, `theme`, `audio`, `variation`, `export`.
- `GET /api/studio/default?model=quote_vertical` **ignore** le paramètre et renvoie `quote_cinematic` (vérifié).
- `POST /api/exports` est un job : `job_id` puis polling `GET /api/exports/{id}` (`status`: running/done/error, `progress` 0→1, `message` « Rendu n/405 »).
- `POST /api/montage` exige un EDL : `cuts[].media` sous la forme **`media://<id>`**, et `cuts[].out > cuts[].in` (sinon `valid:false`).
- Le montage **exige une piste audio en entrée** ; un média muet fait échouer ffmpeg (`NaN/+-Inf`). Un export `quote_cinematic` est muet (`has_audio:false`) → le monter tel quel échoue.
- `/api/media/upload` refuse selon le type MIME : envoyer `type=video/mp4` explicitement (un `application/octet-stream` est rejeté).
- ffmpeg/ffprobe doivent être dans le PATH **du processus studio** ; le studio déjà lancé ne les voit pas après installation.

### gateway (port 8000)
- Routes `/jobs` **absentes** (404) alors que la table `jobs` existe → à implémenter (étape 3).
- Le proxy `/web/search` renvoie **422 Method Not Allowed** quand on l'appelle en POST → l'outil `web_search` doit appeler pc_app directement (`GET /api/web/search?q=`).
- `POST /v1/chat/completions` avec `messages: []` renvoyait 500 ; corrigé en 400.
- La boucle d'outils est bien **côté serveur** (aucun ré-appel de sa propre URL) ; un filet convertit un nom d'outil écrit en texte en appel réel, et les arguments JSON invalides sont réparés.

---

## 3. Ce qui manque pour que l'agent soit vraiment opérationnel

1. **pdfsurgeon** : importer `abort` (1 ligne) → débloque OCR, download, merge, find, annot, security, optimize, batch. Sans ça, 9 capacités document sont mortes.
2. **gateway** : exposer `GET/POST/DELETE /jobs` sur la table existante (suivi des opérations longues : OCR, rendu, recherche approfondie).
3. **gateway** : outil `web_search` réel → appeler `GET :8080/api/web/search?q=…` (le proxy POST est cassé).
4. **gateway** : outils PDF manquants (`pdf_ocr`, `pdf_replace_text`, `pdf_merge`) → passer par pdfsurgeon une fois `abort` corrigé.
5. **gateway** : outil vidéo → utiliser `quote_cinematic` (jamais `quote_vertical`) et gérer le job `exports` avec polling réel.
6. **Montage** : garantir une piste audio (ajouter une piste muette via ffmpeg) avant `POST /api/montage`.

## 4. Ce qui marche déjà, réellement

Recherche web et approfondie (pc_app), taskflow, extraction PDF (pc_app), fichiers pc_app, coderr complet (lecture/écriture/commande/plan), studio youtube (projets, validation, **rendu Remotion vérifié par ffprobe**, **montage vérifié avec audio**, upload média, dossiers, bibliothèque), gateway (file prioritaire, RAM, journal d'outils, `/tools`, `/shared`).

## 5. Note honnête

- Le rendu vidéo a d'abord échoué deux fois : (1) `Chrome timed out` au tout premier lancement (résolu après préchauffage du bundle Remotion), (2) `spawn ffprobe ENOENT` (résolu par l'installation de ffmpeg et le redémarrage du studio).
- Les routes `/jobs` de la gateway n'ont jamais existé ; DOCUMENTATION.md les annonce pourtant. À corriger à l'étape 3.
- `quote_vertical` étant une composition v1, tout ce que j'avais construit pour l'agent autour d'elle était faux ; le modèle v2 correct pour du vertical est `quote_cinematic`.

---

# Contrats d'outils (à respecter par les adaptateurs)

> Source de vérité = le registre réel de la gateway : `GET :8000/tools` (17 outils).
> Chaque contrat ci-dessous a été vérifié par un appel réel (voir §1 et les commits
> `etape0bis.*`). Les adaptateurs ne doivent JAMAIS renvoyer une valeur simulée :
> en cas d'échec, ils renvoient un texte d'erreur explicite que le LLM peut lire.

## Règles générales pour tous les outils

1. **Arguments** : uniquement ceux du schéma (`additionalProperties: false`). Les
   alias tolérés sont normalisés avant l'appel (`file|path|filename`, `html|text|content`,
   `query|topic`).
2. **Réponse** : toujours une **chaîne lisible par le LLM** (pas de JSON brut
   illisible, pas de chemin temporaire interne). Un succès commence par un verbe
   d'action (`Recherche …`, `Vidéo rendue …`, `Fichier écrit …`) ; un échec commence
   par `Erreur: …` et explique la cause + l'action possible.
3. **Chemins** : les outils qui produisent des fichiers écrivent dans `shared/`
   (`shared/pdf`, `shared/video`, `shared/code`, `shared/docs`) et renvoient des
   chemins **relatifs à `shared/`**. Aucun chemin hors `shared/` n'est accepté en
   écriture (lecture/écriture confinée, vérification `Path.resolve()`).
4. **Service indisponible** : le texte d'erreur doit nommer le service et le port
   (ex. « Studio vidéo indisponible sur http://127.0.0.1:3000 »), jamais une trace.
5. **Opérations longues** : elles passent par la table `jobs` et non par un appel
   bloquant (voir §Jobs ci-dessous).

## Web

### `web_search`
- **Args** : `query` (requis).
- **Réel** : `GET http://127.0.0.1:8080/api/web/search?q=<query>` — piège : le
  paramètre s'appelle **`q`**, pas `query` ; une requête POST sur `/api/web/search`
  renvoie 422. L'adaptateur fait donc un GET direct (il ne passe plus par le proxy).
- **Réponse** : `Recherche '<q>' via <provider> - N source(s).` puis une ligne par
  source : `i. <titre> | <url> | <extrait>`.
- **Erreur** : `Erreur: 'query' est requis pour web_search.` / `Erreur: service web
  indisponible (<Exception>).`

### `deep_research`
- **Args** : `topic` (requis — alias `query` accepté).
- **Réel** : `POST /api/research {query, mission}` puis polling de
  `GET /api/research/status` (3 s) jusqu'à `done|error|cancelled` ou 180 s max.
  Piège : **409** si une enquête tourne déjà.
- **Réponse** : `Enquete <id> (<status>) - rapport:\n<4000 premiers caractères>` ou,
  si non terminée, `Enquete <id> lancee, statut '<status>' apres attente : N source(s)…`.

## Documents (PDF)

### `pdf_export` — création réelle d'un PDF
- **Args** : `file` (requis), `title`, `content`.
- **Réel** : écrit directement `shared/pdf/<file>.pdf` (reportlab, A4). Hors gateway
  il n'existe pas de route d'export côté apps : c'est le seul créateur.
- **Réponse** : `PDF créé: shared/pdf/<file>.pdf (<N> Ko) — titre: <titre>.`

### `pdf_extract_text`
- **Args** : `file` (requis, relatif à `shared/`), `lang` optionnel (`latin` par défaut, `ar`).
- **Réel** : la gateway lit le fichier puis envoie **ses octets** à
  `POST :8080/api/pdf/extract?name=…&mode=auto&lang=latin` avec
  `Content-Type: application/pdf`. **Le corps de la requête est le PDF binaire,
  jamais un chemin** : `pc_app` répond `400 "Ce fichier n'est pas un PDF valide"`
  si on lui envoie du JSON contenant un chemin.
- **Piège** : `lang` n'accepte que **`ar` ou `latin`** — `fr` renvoie
  `400 "Langue OCR invalide : ar ou latin."` Utiliser `latin` pour le français.
- **Réponse** : les premiers 4000 caractères du texte extrait, ou
  `(aucun texte extractible)`. Si `pc_app` est injoignable, repli local `pypdf`
  explicitement préfixé `[repli local: pc_app injoignable]` (jamais silencieux).
- **Preuve réelle** (2026-11-22) : `shared/pdf/bench.pdf` envoyé en octets →
  `{"ok":true,"text":"Bench\ntest","chars":10,"pages_text":1}`.

### `pdf_ocr`, `pdf_replace_text`, `pdf_merge`
- **État** : **implémentés** par `gateway/tools_pdf.py` sur le vrai PDFSurgeon
  (`:5100`) : session + en-tête CSRF `X-PS-CSRF`, upload multipart, résultat
  recopié dans `shared/pdf/`. Preuves : OCR confiance 93.4, remplacement
  « Test »→« Essai », fusion 2 pages.

### PDFSurgeon (adaptateur à écrire à l'étape 3)
- Enchaînement : `POST /api/upload` (multipart `file`) → `{session, csrf}` ;
  puis en-tête **`X-PS-CSRF: <csrf>`** sur toute mutation (le nom `X-CSRF-Token`
  est ignoré) ; `GET /api/sessions/<sid>/download` pour récupérer le PDF final.
- Une session = un document de travail. Fichiers dans `%TEMP%\pdfsurgeon_sessions`.

## Fichiers / code

### `code_list_files`, `code_read_file`, `code_write_file`
- **Args** : `path` (+ `content` pour l'écriture), relatif à `shared/`.
- **Réel** : accès disque direct, confiné à `shared/` (`Path.resolve()` + contrôle
  de parenté). `code_write_file` crée les dossiers intermédiaires.
- **Réponse** : `Fichier écrit: <chemin absolu> (<N> caractères).` /
  le contenu (4000 car. max) / une liste `📁`/`📄`.

### `code_run`
- **État** : **désactivé** volontairement (retourne une erreur). Pour exécuter du
  code il faut passer par **coderr**.

### coderr (agent de code, routes réelles)
- **Outil générique** : `POST :8787/api/tool/run {"tool": "<nom>", "args": {…}}`.
- **Noms d'arguments = noms Python** : `run_cmd(command=…)`, `write_file(path=, content=)`,
  `read_file(path=)`. Passer `cmd=` renvoie
  `ERREUR : arguments invalides pour 'run_cmd'`.
- **Réponses asynchrones** : l'appel renvoie `status:"running"` ; le résultat se lit
  par `GET :8787/api/status` (`result`, `error`, `events`).
- **Validation humaine** : `run_cmd`/`run_powershell` renvoient
  `awaiting_confirmation:"cmd : …"` → il faut `POST /api/action/confirm
  {"decision":"approve"}` avant exécution.
- **Pièges** : `/api/files/create` attend `text` (bloc de code), pas `path`+`content` ;
  `/api/run` attend `request` en langage naturel.

## Vidéo (studio Remotion + openmontage)

### `video_models`
- **Args** : aucun. **Réponse** : modèles v2 + état du studio + présence ffmpeg/ffprobe.

### `video_create_project`
- **Args** : `keyword` (requis), `slogan`, `model`, `lines[]`.
- **Modèles** : **v2 uniquement** — `quote_cinematic` (9:16, 1080×1920, défaut) et
  `quote_horizontal` (16:9, 1920×1080).
- **REFUS explicite** : `quote_vertical` est une composition **v1 héritée**
  (QuoteVertical attend `p.export`/`p.timing`) → erreur
  `Le modèle 'quote_vertical' est une composition v1 héritée … Utilisez : quote_cinematic, quote_horizontal.`
- **Réponse** : `Projet vidéo '<slug>' créé (modèle v2 <model>). Appelle maintenant
  video_render …`

### `video_render`
- **Args** : `keyword` (requis), `project`, `slogan`, `model`, `lines[]`, `duration`.
- **Réel** : `POST :3000/api/projects` (sauvegarde) → `POST /api/exports`
  (`{project, name, overwrite:true}`) → polling `GET /api/exports/{job_id}` →
  copie du MP4 dans `shared/video/`.
- **Pièges** : `version` du projet doit être le **nombre `2`** (pas `"2"`) ;
  `POST /api/exports` renvoie **409** si le nom existe déjà sans `overwrite:true` ;
  le studio doit voir **ffprobe** dans son PATH (sinon `spawn ffprobe ENOENT` en
  fin de rendu) — `start_all.py` l'injecte.
- **Réponse** : `Vidéo rendue par le studio Remotion : shared/video/<slug>.mp4
  (1080x1920, N frames, Ns, N Ko, modèle quote_cinematic). Slogan affiché : …`

### `video_montage` (openmontage)
- **Args** : `clips[]` (requis, chemins vidéo), `transition_seconds`, `out`.
- **Réel** : pour chaque clip → `ffprobe` (audio ?) → si absent, ajout d'une piste
  **silencieuse** avec ffmpeg → `POST /api/media/upload` (MIME **`video/mp4`**
  explicite, sinon « Type de media non autorise ») → EDL `cuts[].media =
  "media://<id>"` avec `out > in` → `POST /api/montage/validate` → `POST /api/montage`
  (`{edl, name, overwrite:true}`) → polling `GET /api/montage/{job_id}`.
- **Pièges** : sans piste audio, ffmpeg échoue (`Input contains (near) NaN/+-Inf`) —
  l'adaptateur l'évite ; les exports `quote_cinematic` sont **muets** ; un nom déjà
  utilisé renvoie **409** sans `overwrite`.
- **Réponse** : `Montage rendu : shared/video/<out>.mp4 (WxH, N coupe(s), Ns, N Ko).
  Audio : <fichier>: piste silencieuse ajoutée (Ns) ; <fichier>: audio présent (vérifié ffprobe).`

### `video_list_assets`
- **Args** : aucun. **Réponse** : liste des MP4 de `studio/exports` + `shared/video`
  avec leur taille (max 20), triés par date.

## Jobs (opérations longues) — gateway

| Route | Usage |
|---|---|
| `POST /jobs` | `{"kind":"<runner>","params":{…},"app":"agent"}` → `201` + job `queued` |
| `GET /jobs` | liste (`?status=`, `?app=`, `?limit=`) + `kinds` disponibles |
| `GET /jobs/{id}` | état complet : `status`, `progress` 0→1, `message`, `result`, `error`, `live` |
| `DELETE /jobs/{id}` ou `POST /jobs/{id}/cancel` | annulation réelle (tâche asyncio annulée) |

- Runners enregistrés aujourd'hui : `sleep` (contrôle), `http_probe` (requête HTTP réelle).
- Un `kind` inconnu produit `status:"error"` avec la liste des runners disponibles
  (jamais un plantage). Les runners lents (OCR, rendu, recherche) seront ajoutés à
  l'étape 3.


## Connecteurs sûrs (étape 5) — `gateway/agent/connectors.py`

Déclarés dans `config.yaml` sous `connectors:`. Aucun connecteur de paiement :
`type: payment` est refusé à la déclaration ; une action classée `money` part
toujours en approbation et n'est **jamais** exécutée.

- **SSH** : `allowed_commands` est une liste de regex `re.fullmatch` ; les
  opérateurs shell (`; & | < >` backtick `$(`) sont refusés sauf
  `allow_shell_operators: true`. La clé est lue dans `os.environ[key_env]` au
  moment de l'appel ; elle n'est jamais renvoyée au modèle, jamais journalisée,
  jamais écrite dans la mémoire. `backup_cmd` est exécutée avant toute écriture.
- **HTTP** : `allowed_domains`, `allowed_methods`, `allowed_paths` ; les secrets
  sont déclarés `Header: "env:NOM_VARIABLE"` et masqués (`***`) dans les retours
  et l'audit. `backup_url` (GET) est appelée avant toute écriture.
- **Risques × modes** : `read` autorisé ; `write_reversible` = manuel → à valider,
  semi/auto → exécuté après sauvegarde ; `irreversible` → à valider sauf
  `allow_auto_irreversible: true` + mode auto ; `money` → toujours à valider.
- **Approbations** : table `approvals`, routes `GET /approvals`,
  `POST /approvals/{id}/decide` (`approve`, `reason`, `execute`). Un refus est
  renvoyé à l'agent.
- **Audit** : table `audit`, route `GET /audit` ; aucune valeur de secret n'y
  figure (testé).
- **Restriction côté serveur (à faire par l'admin, non supposée acquise)** :
  utiliser une clé SSH dédiée, un utilisateur sans droits, un `authorized_keys`
  limité par `command=`/`from=`/`permitopen`, et un compte HTTP avec le minimum
  de scopes. Le cadre applicatif ne remplace pas ces restrictions serveur.
### Studio vidéo — routes exposées pour l'orchestrateur (2026-11-22)
Ajouts ADDITIFS dans `youtube/youtube_clipper/server.ts` (le repo imbriqué a son
propre git ; les modules `stock.ts`/`media.ts` existaient, leurs routes non) :

- `GET /api/media` — mémathèque réelle : `{id, kind, size, licence, source, ref}`.
- `POST /api/stock/search {query, kind, source, limit}` — Pexels/Pixabay/Unsplash
  via les clés du studio (`/api/sources`). Sans clé : `items: []` (jamais simulé).
- `POST /api/stock/import {url, source, title, licence}` — télécharge le résultat
  dans la mémathèque et renvoie `media://<id>`.

Preuves réelles : `GET /api/media` → 65 médias ; `stock/search` sans clé →
`{"items":[]}` avec la liste des providers et leurs URLs d'inscription.

### Réparations du dépôt imbriqué `youtube/` (dépôt de travail d'un autre agent)
Le studio ne démarrait plus (erreurs de compilation tsx/esbuild) :
- `server-node/agent/autopilot.ts` : `const configuredKeys` déclaré deux fois dans
  la même portée + `import { LearningSystem }` d'un export inexistant → bloc dupliqué
  supprimé, liaison différée par namespace (le `try/catch` de `recordOutcome`
  journalise l'absence sans bloquer).
- `server-node/media-strategy.ts` : `const lowerScript` redéclaré à l'identique →
  seconde déclaration retirée.
- `server-node/tts.ts` : `isVoiceInstalled` appelée mais perdue par le refactoring →
  fonction restaurée (version exacte du HEAD).
- `server-node/agent/autopilot.ts` : accès `mediaStrategy.learningInfo.*` protégés
  avec `?.` (la propriété n'existe pas encore dans `FullStrategy`).
Aucune suppression de leur travail : uniquement les corrections de compilation.



---

## FreeLLMAPI — agrégateur LLM greffé d'allin1-agent (2026-11-23)

- Service local `http://127.0.0.1:3001` (OpenAI-compatible), lancé par `start_all.py`.
- **Règle d'équilibre : local = celui qui ne dort jamais.** Le moteur llama.cpp
  (:8900) est épinglé priorité 1 de la chaîne ; les providers gratuits (kilo keyless,
  ovh keyless, puis clés user) ne servent que de secours ou de renfort.
- Coffre : `freellmapi/data/freeapi.db` — **hors git** (.gitignore). **Choix utilisateur :
  clés en clair dans la DB locale** (préfixe `PLAIN:` géré par `crypto.decrypt`), plus de
  chiffrement ; la protection reste « fichier jamais publié ». Une ligne par clé ; cooldowns
  et quotas suivis PAR clé (plusieurs comptes d'un même provider = quotas cumulés).
- Clés ingérées le 2026-11-23 : google ×4 (comptes), groq ×3 (comptes), openrouter ×1 —
  toutes validées chez le fournisseur. `gemini-2.5-*` retiré (obsolète pour nouveaux
  comptes, 404 officiel) → `gemini-3-flash-preview` / `gemini-3.1-pro-preview` /
  `gemini-3.1-flash-lite-preview`. Quand les quotas journaliers google retombent, le
  routeur met la clé en cooldown et retombe sur le LOCAL (testé en réel).
- Clé unifiée du service : `.env` racine (`FREELLM_API_KEY`), jamais en clair dans le code.
- Rôles : `planner` et `summarizer` → `mode: openai` vers `:3001/v1`, modèle `auto`;
  `executor` reste `mode: engine` (local direct).
- Outil agent : `freellm_status` (sections chain/keys/cooldowns/usage) — lecture seule,
  ne déclenche aucune inférence, ne montre jamais un contenu de clé.

## Postiz — publication réseaux sociaux (greffe allin1, 2026-11-23)

- Service local `http://127.0.0.1:8002` (FastAPI + SQLite `postiz/postiz.db`, hors git).
- 19 plateformes ; la connexion OAuth d'un canal est **réservée à un humain**
  (interface :8002).
- Règle appliquée par le code (`gateway/postiz_tools.py`) : l'agent ne crée que des
  BROUILLONS (`draft: True` forcé à la création de post) ; `social_delete_draft`
  refuse tout post non-draft ; aucune route de publication automatique n'expose
  l'API à l'agent.
- Outils : `social_providers`, `social_status`, `social_schedule`, `social_delete_draft`
  (registre gateway : **61 outils** au total).
- Compte de service local : variables `POSTIZ_EMAIL/POSTIZ_PASSWORD` dans `.env`.


### Quotas Gemini enregistrés (niveau gratuit, 2026-11-23 — saisis depuis AI Studio)

Appliqués PAR LE CODE dans `freellmapi/data/freeapi.db` (colonnes rpm/tpm/rpd des modèles) :

| Modèle | RPM | TPM | RPD | Dans la chaîne |
|---|---|---|---|---|
| gemini-3.5-flash-lite | 15 | 250 000 | **500** | **priorité 2** (cloud le plus généreux) |
| gemini-3.6-flash | 5 | 250 000 | 20 | priorité 7 |
| gemini-3-flash-preview | 5 | 250 000 | 20 | priorité 8 |
| gemini-2.5-flash-lite | 10 | 250 000 | 20 | — |
| gemini-2.5-flash | 5 | 250 000 | 20 | désactivé : 404 « plus disponible pour nouveaux comptes » (test réel) |
| gemini-2.5-pro, gemini-3.1-pro-preview, image (Nano Banana) | 0 | 0 | 0 | désactivés : exigent la facturation (règle : pas de payant sans accord explicite) |

Autres info utiles relevées (non routées pour l'instant) : TTS `gemini-*-flash-tts` (3 RPM/10 RPD —
pourrait alimenter `video_tts` en voix premium), embeddings `gemini-embedding-1/2` (100 RPM/1K RPD),
recherche ancrée 1 500 RPD sur Gemini 2/2.5.

Ordre final : **1 local (ne dort jamais) → 2 gemini-3.5-flash-lite → 3 groq gpt-oss-120b (×3 comptes)
→ 4-6 openrouter free → 7-8 autres google → reste keyless**. Testé en réel le 2026-11-23 : les trois
premiers rangs répondent (2,1 s / 1,8 s / 3,3 s).
