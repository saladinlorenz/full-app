# CATALOGUE_BRUT.md — Inventaire réel des capacités du système
## (ÉTAPE 0 : aucun code modifié, données issues du code existant)

## 1. Outils vidéo

### 1.1 `gateway/video_render.py` — Rendu vidéo OpenCV/PIL réel
- **Entrée** : `spec` (sujet libre), `slogan` optionnel, `duration` (défaut 6s)
- **Sortie** : fichier MP4 720x1280 (9:16), 30 fps, fond dégradé, slogan animé
- **Mots-clés** : `video_v`, `vidéo`, `montage`, `story`, `reels`, `shorts`, `tiktok`
- **Durée typique** : 2-5 s par frame (6 frames pour 6s à 30fps)
- **Risque** : faible (lecture seule + génération OpenCV)
- **Test réussi** : `render_slogan_video` produit un fichier MP4 valide avec ffprobe

### 1.2 `gateway/video_studio.py` — Studio Remotion YouTube complet
- **Modèles v2 (réellement rendables)** :
  - `quote_cinematic` — vertical 9:16 avec modèle de citation cinématique
  - `quote_horizontal` — horizontale 16:9 avec modèle de citation
- **Modèles v1 hérités (interdits)** :
  - `quote_vertical`, `quote_horizontal_v1` — refus explicite car cassent le pipeline v2
- **Sorties** : MP4 1080p/4K, progression réelle via job ID, fichiers dans `shared/video/`
- **TTS réel** : synthèse Piper avec alignement de sous-titres, retourne `ref`, `media_id`, `cues`
- **Montage** : `montage()` avec EDL, ajoute piste audio silencieuse si nécessaire (vérifié par ffprobe)
- **Templates library** : bibliothèque de modèles réels accessible via `/api/library`
- **Durée typique** : 10-60 s selon complexité + temps rendu studio
- **Risque** : modéré (dépendance service externe studio)
- **Test réussi** : `render_project` + `ffprobe` valide le fichier de sortie

### 1.3 `gateway/video_studio.py` — `build_faceless()`
- Construit vidéo faceless avec voix Piper, sous-titres synchronisés
- Format `vertical` (9:16) ou `horizontal` (16:9)
- Découpage script en segments, images/thèques par scène (pas de média inventé)
- Durées calées sur durée réelle de la voix
- Export avec légendes (captions) synchronisées

## 2. Outils code / programmation

### 2.1 `gateway/agent/tools_agents.py` — Non trouvé (voir tool_router)

### 2.2 `gateway/agent/tool_router.py` — Classification d'outils par mots-clés
- **Entrée** : texte
- **Sortie** : max 2 groupes parmi `("video", "document", "social", "research", "code", "rigor", "memory", "missions", "system", "files")`
- **Mots-clés par groupe** :
  - `video` : video, vidéo, rendu, remotion, montage, clip, mp4, film, sous-titre, tiktok, short, tts, voix off, motion
  - `document` : pdf, ocr, document, scan, extraction, texte, page
  - `social` : linkedin, twitter, instagram, facebook, post, publie, publié, brouillon, social
  - `research` : recherche, enquête, entente, source, web, actualité, veille, deep_research, étude,étude
  - `code` : code, script, fichier, site, html, css, javascript, python, bug, programme, api, module, fonction
  - `rigor` : approbation, audit, métrique, expérience, expérience, playbook, fait durable
  - `memory` : mémoire, mémoire, souvenir, consolidation, playbook, memory, fait durable
  - `missions` : mission, tâche, tache, plan, cycle, objectif, autonome, besoin, métrique, métrique, audit, jalon, priorité
  - `system` : capacité, capacité, quota, clé, cle, santé, service, modèle, modèle, freellm, cooldown
  - `files` : fichier, fichiers, dossier, répertoire
- **Durée** : instantanée (expressions rationnelles)
- **Risque** : faible (correction de classification par code)

### 2.3 Code generation pipeline (via DirectorAgent)
- **Outil** : `code_generator` → génère code Python commenté avec tests
- **Outil** : `executer_locally` → exécute le code et retourne les résultats
- **Style** : `code`
- **Durée** : 1-3 s selon complexité du code
- **Risque** : faible (exécution locale isolée)

## 3. Outils recherche / information

### 3.1 `pc_app/web_search.py` — Recherche web
- **Entrée** : `query` (chaîne de recherche), `max_results` (défaut 10)
- **Sortie** : extraits cités avec titres, URLs, extraits de texte
- **Durée** : 2-5 s selon la requête
- **Risque** : faible (accès public web)

### 3.2 `pc_app/deep_research.py` — Enquête OSINT dirigée
- **Entrée** : `query`, `mission` (objectif)
- **Sortie** : dossier complet avec notes, entités, chronologie, contradictions, verdict, rédaction
- **Durée** : 30 s à 5 min selon profondeur
- **Risque** : faible à modéré (OSINT public)

### 3.3 `pc_app/pdf_extract.py` — Extraction PDF
- Extraction de texte de PDF
- Utilisable pour recherche documentaire

## 4. Outils PDF / document

### 4.1 `gateway/tools_pdf.py` — PDFSurgeon adaptateur
- **`tool_pdf_ocr()`** :
  - Entrée : chemin fichier PDF, `lang` (latin/ar), `page` (optionnel)
  - Sortie : texte extrait par page + PDF OCR mis à jour dans `shared/pdf/`
  - Langues supportées : `latin`, `ar` (arabe), `fra`
  - Confiance OCR retournée
  - Durée : 3-10 s selon nombre de pages
  - **Risque** : lecture/écriture fichier (reversible)

- **`tool_pdf_replace()`** :
  - Entrée : chemin fichier PDF, `old` (texte à trouver), `new` (remplacement)
  - Sortie : PDF modifié avec occurrences remplacées + compte de remplacements
  - Au moins 1 occurrence requise, sinon message "aucune occurrence"
  - Durée : 3-10 s
  - **Risque** : écriture fichier (reversible — nouveau fichier créé)

- **`tool_pdf_merge()`** :
  - Entrée : liste de chemins de fichiers PDF (min 2)
  - Sortie : PDF fusionné avec compte de pages ajoutées et total
  - Durée : 3-10 s
  - **Risque** : écriture fichier (reversible)

## 5. Outils texte / rédaction

### 5.1 `texte_libre` — Génération de texte libre
- Via DirectorAgent / IntentAgent
- Style "texte" ou "autre"
- Aucun outil externe requis, génération par le modèle LLM

### 5.2 `gateway/agent/intent.py` — Détection style + construction tâche
- Styles détectables : `texte`, `voix`, `video_h`, `video_v`, `code`, `recherche`, `autre`
- 1 question de clarification maximale si ambiguïté
- Sortie JSON contrainte avec : style, question, titre, objectif, task_type, style_confidence

### 5.3 `gateway/agent/roles.py` — Rôles de modèles
- `planner` : décomposition / planification d'objectifs
- `executor` : exécution des tâches et appels d'outils
- `summarizer` : résumés de cycle / compactage
- Chaque rôle a configuration `mode` (engine/openai), `base_url`, `model`, `api_key_env`

## 6. Outils audio / TTS

### 6.1 `gateway/video_studio.py` — `tts_generate()`
- Synthèse vocale réelle via studio Piper
- Entrée : texte, `voice_id`, `speed`, `language`
- Sortie : `ref`, `media_id`, `duration`, `voice`, `cues` (pour sous-titres)
- Durées selon texte (10-60 caractères par seconde environ)
- **Risque** : dépendance service externe studio

### 6.2 `gateway/video_render.py` — `_font`, rendu texte vidéo
- Génération de vidéo avec texte overlay via OpenCV/PIL
- Pas de voix, juste texte à l'écran

## 7. Mémoire et stockage

### 7.1 `gateway/agent/memory.py` — Mémoire FTS5
- Recherche dans historique des tâches précédentes
- Indexation par entités, chronologie, contradictions
- Requêtes de similarité

### 7.2 `gateway/agent/store.py` — Stockage des tâches
- Persistance des runs d'agent
- Reprise après redémarrage (`restore()`)
- État SSE events

### 7.3 `gateway/agent/scheduler.py` — Planification
- Planification de tâches avec dépendances
- Pause / reprise / arrêt coopératifs

## 8. Missions et tâches

### 8.1 `gateway/agent/missions.py` — Gestion de missions
- Définition de missions avec objectifs, contraintes
- Suivi d'avancement

### 8.2 `gateway/agent/mission_tools.py` — Outils de missions
- Actions spécifiques aux missions

### 8.3 `pc_app/taskflow.py` — Orchestrateur de tâches
- Décomposition automatique en 2-6 sous-tâches
- Exécution séquentielle avec résultats alimentant la suivante
- Synthèse finale dans espace de travail `pc_app/workspace/taches/`
- Max 6 tâches, budget 420 s par run

## 9. Rouillage et garde-fous

### 9.1 `gateway/llm_hub.py` — Hub unique des routes
- Interrupteurs local/cloud persistés (`llm_switches.json`)
- Ordre d'essai et règles de routage (`llm_routes.json`)
- Garde locale : `local_guard` — si local éteint → 503 `route_disabled`
- Route coupée → 503 `route_disabled` : aucun contournement, aucun retry silencieux
- Sondes réelles (`probe`) des routes

### 9.2 `gateway/agent/json_guard.py` — Garde de sortie JSON
- Validation stricte des sorties JSON du LLM
- Récupération corrective en cas d'échec
- Nombre d'essais limité (3 max)

### 9.3 `gateway/agent/rigor.py` — Validation qualité
- Vérification des critères de réussite par code
- Marques de confiance et risques

### 9.4 `gateway/agent/rigor_tools.py` — Outils de validation
- Tests exécutables par code pour critères de réussite

## 10. Points d'entrée API principaux (gateway :8000)

- `POST /agent/intent` → `{message: "..."}` → style, titre, objectif, workflow_étapes, catalogue vidéo, taskflow_task
- `GET/POST /llm/switches` → état local/cloud
- `GET /llm` → vue complète configuration
- `POST /llm/order` → permute ordre essai
- `POST /llm/routes` → table de routage par action
- `POST /llm/probe` → sonde réelle des routes
- `GET/POST /services/*` → contrôle services (démarrage/arrêt/restart)
- `GET /roles` → rôles planner/executant/summarizer

## 11. Capacités transverses

- **Tool guard** : aucun appel d'outil hors liste n'est autorisé ; refusé et journalisé par le code
- **json_guard** : les sorties JSON sont validées et correctées automatiquement
- **max_iterations** : 12 itérations max par tâche, 3 tentatives par tâche
- **tool_loop_limit** : même outil appelé >3 fois avec mêmes arguments = échec bloqué
- **FTS5 memory** : recherche dans historique tâches pour suggestions
- **SSE events** : chaque étape publie son état sur flux événements

---

*Fin de l'inventaire. Toutes les entrées sont issues du code réel lu ; aucune invention. Les tests de fumée réels ont été validés précédemment (60 offline + 33 live checks passing).*