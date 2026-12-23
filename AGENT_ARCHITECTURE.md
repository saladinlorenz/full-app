# AGENT_ARCHITECTURE.md — Architecture complète du système (v2, 2026-11-23)

> Ce fichier est LA référence : comment tout fonctionne ensemble, qui consomme
> quelle clé, quand et pourquoi. Les valeurs brutes des clés ne sont JAMAIS ici —
> elles vivent dans les emplacements listés en §7 (et récapitulées, elles, dans
> `cles-inventaire.txt`, hors git).
> Règle cardinale du système, appliquée par le code : **aucun échec ne doit
> bloquer définitivement le système**. Chaque opération a une limite de temps,
> une possibilité d'annulation et une stratégie de récupération ; si une route
> meurt, on change de moyen et on continue, avec un diagnostic honnête plutôt
> qu'un faux succès. (Le fallback LLM ne suffit pas : la mission elle-même doit
> pouvoir être annulée, reprise, et ne jamais se dupliquer — voir §12.)

---

## 1. Vue d'ensemble

```
                        ┌──────────────────────────────────────────────┐
  Portail web (:8000)   │  GATEWAY — l'orchestrateur unique            │
  onglets Agent /       │  · boucle LLM + function calling (64 outils) │
  Missions / Code       │  · missions durables (OBJECTIF.md + hash)    │
                        │  · planificateur persistant (cycles)         │
                        │  · mémoire (agent.db : FTS5 + faits + playbooks)
                        │  · rigueur (mesure, critères, audit)         │
                        │  · capacities (escaliers + budgets)          │
                        └──────┬──────────┬──────────┬─────────┬───────┘
                               │          │          │         │
            ┌──────────────────┘          │          │         └────────────┐
            ▼                             ▼          ▼                      ▼
   pc_app :8080                   coderr :8787   edit_pdf :5100   studio youtube :3000
   (moteur llama.cpp via :8900,   (agent de       (5 outils        (Remotion, Piper TTS,
   aider, taskflow,               code, liste     PDF)              mémathèque, stock
   deep_research, web_search)     blanche)                          Pexels/Unsplash/…)
            │
            ▼
   MOTEUR LOCAL :8900 ◄──────────┐
   (llama.cpp, « celui qui ne    │
   dort jamais », prio 1 de      │
   toute chaîne LLM)             │
                                 │
   FreeLLMAPI :3001 ─────────────┘  + 25 modèles cloud gratuits/budget
   (routage, quotas PAR CLÉ, cooldowns, fallback loop, STT, images)
   
   Postiz :8002 (19 réseaux sociaux — l'agent ne fait que des brouillons)
```

**Un seul cerveau** : la gateway. pc_app/aider/coderr/taskflow/deep_research/studio
ne sont plus des agents concurrents mais des **outils** de l'orchestrateur
(décision AGENTS.md, toujours vraie).

---

## 2. Les services et leurs ports

| Service | Port | Rôle | Démarré par |
|---|---|---|---|
| gateway | 8000 | orchestrateur + portail | `start_all.py` |
| pc_app | 8080 | gestion moteur llama, aider, taskflow, deep_research | `start_all.py` |
| **moteur llama.cpp** | **8900** | inférence locale (OpenAI-compatible) | pc_app |
| coderr | 8787 | agent de code (liste blanche de commandes) | `start_all.py` |
| edit_pdf / pdfsurgeon | 5100 | 5 outils PDF | `start_all.py` |
| studio (youtube_clipper) | 3000 | Remotion + Piper TTS + mémathèque + stock | `start_all.py` |
| **FreeLLMAPI** | **3001** | agrégateur/routeur LLM multi-fournisseurs | `start_all.py` |
| **Postiz** | **8002** | file de publication réseaux sociaux | `start_all.py` |

Conflits de ports évités : l'ancien Postiz d'allin1 était sur 8000 → chez nous 8002.
ffmpeg (`C:\ffmpeg\bin`) DOIT être dans le PATH du studio (start_all.py l'injecte).

---

## 3. L'orchestrateur (gateway)

- **Boucle** : `POST /v1/chat/completions` avec `tools` → le LLM demande des
  outils, la gateway les exécute, relance jusqu'à la réponse finale. Filet de
  réparation pour petits modèles (JSON d'arguments corrigé, noms tolérés).
- **Missions durables** (`gateway/agent/missions.py`, 12 outils `mission_*`) :
  plan glissant, tâches avec critères mesurables, statuts `done/blocked`
  (3 échecs → bloqué, sans bloquer les suivantes), miroirs lisibles dans
  `shared/missions/<id>/` ; `agent.db` = source de vérité ; `OBJECTIF.md`
  protégé par hash SHA-256 vérifié à chaque cycle.
- **Planificateur** (`scheduler.py`) : tick 60 s, cycles coopératifs
  pause/stop vérifiés entre itérations ; détection de dérive (même action
  sans progrès ×3).
- **Mémoire** : FTS5 (tokenizer unicode61, arabe normalisé index+requête),
  faits sourcés, playbooks (recettes winners/losers), compactage, sauvegarde
  quotidienne d'`agent.db` (rotation 7).
- **Rigueur** (`rigor.py`, 17 tests) : toute affirmation de succès doit
  reposer sur une mesure réelle ; refus du simulé.
- **json_guard** (`agent/json_guard.py`, 22 tests) : sortie JSON validée par
  schéma strict + retry correctif + coercition déterministe ; lève une erreur
  explicite au bout de N tentatives. Branché sur le planificateur de mission.

## 4. Les rôles LLM (config.yaml `agent_roles`)

| Rôle | Mode | Route réelle | Pourquoi |
|---|---|---|---|
| `executor` | engine | llama.cpp :8900 direct | boucle d'outils quotidienne : gratuit, illimité, privé |
| `planner` | openai → **FreeLLMAPI** `auto` | chaîne (local d'abord, cloud si besoin) | planification : renfort gratuit quand le local est occupé |
| `summarizer` | openai → **FreeLLMAPI** `auto` | idem | synthèses longues (>8K jetons) |

La clé unifiée FreeLLMAPI est lue dans `.env` (variable `FREELLM_API_KEY`) —
jamais en clair dans le code.

## 5. FreeLLMAPI :3001 — le routeur (greffe de allin1-agent)

Passerelle OpenAI-compatible (`/v1/chat/completions`, `/v1/models`,
`/v1/audio/transcriptions`, `/v1/images/generations`, `/v1/embeddings`…).

- **Chaîne de routage actuelle** (testée en réel, `freellm_status` la montre) :

| Prio | Route | Compte(s) | Quota appliqué par le code |
|---|---|---|---|
| 1 | **local** (`custom` → :8900) | — | illimité (verrou moteur mis à part) |
| 2 | google `gemini-3.5-flash-lite` | ×4 | 15 RPM / 250K TPM / **500 RPD** par compte |
| 3 | groq `openai/gpt-oss-120b` | ×3 | rotation par clé |
| 4 | openrouter `deepseek …:free` | ×1 | limites free |
| 4 | z.ai `glm-4.5-flash` | ×1 | 30 RPM / 2 000 RPD |
| 5-11 | openrouter/kilo keyless/ovh keyless/… | — | fallback loop (20 essais max) |

- **Quotas et cooldowns PAR CLÉ** : une clé saturée (429) est mise en
  refroidissement seule ; les autres comptes du même provider continuent ;
  si tout est mort → diagnostic honnête (« 42 routes checked, soonest reset ~2h »).
- **Modèles google 0/0** (pro, images, 2.5-* : facturation exigée ou retirés
  aux nouveaux comptes) = désactivés. Aucun basculement payant sans accord explicite.
- Coffre des clés LLM : `freellmapi/data/freeapi.db`, format texte `PLAIN:`
  (choix utilisateur), **hors git**.
- Escaliers audio/image écrits dans le port (`routes/media.py`) : rotation de
  toutes les clés de chaque plateforme, cooldown sur 429/503, timeout durs,
  résumé des causes si tout échoue.

## 6. Capacities : l'arbitre « local → quota → budget » (`agent/capacity.py`)

L'agent ne choisit jamais une clé : il demande une **capacité**. Chaque capacité
a un escalier ordonné et, pour les étages 1-2, un **compteur mensuel** persisté
dans `gateway/capacity.db` (débité APRÈS succès réel ; plafond dépassé =
l'étage est sauté avec message explicite).

| Capacité | Étage 0 (local) | Étage 1 (quota gratuit) | Étage 2 (budget) |
|---|---|---|---|
| chat/outils/missions | llama :8900 | gemini/groq/glm/openrouter via freellm | — |
| vision/OCR | pdf-extract texte | z.ai glm-4v (en attente réactivation), gemini flash | **Moondream 3** (budget 4,80 $/mois suivi au centime) |
| STT (entendre) | — | **Groq Whisper ×3 comptes** | — |
| TTS (parler) | **Piper** (studio) | Gemini TTS (10 RPD) | **ElevenLabs** (plafond d'appels) |
| lecture web | scrape pc_app | **Jina Reader** (markdown propre, JS inclus) | — |
| recherche web | searxng pc_app | **NewsAPI** | — |
| docs (PDF/DOCX/XLSX/scans) | pdf_extract | **LlamaParse** (9 500 crédits/mois sur 10 000 ; fast=1/page, agentic=10/page) | — |
| images de scène | **Pexels/Unsplash/Coverr/NASA** | — | Stability/Replicate (plafond d'appels) |
| classement résultats | FTS5 | **Jina rerank** | — |
| embeddings | FTS5 (souffit) | **Jina embeddings v3** (1024 dim) | — |
| météo | — | **OpenWeatherMap** (1 000/j → budget 950) | — |
| publication réseaux | **Postiz drafts** (draft forcé par le code) | — | publication = clic humain |
| cartes | — | Google Maps (géocodage ; API à activer sur le projet) | — |

Outil agent `capacity_status` (64ᵉ du registre) : le planificateur voit son
carburant RESTANT avant d'engager une longue série d'appels.

---

## 7. INVENTAIRE DES CLÉS : qui les utilise, quand, et état prouvé

Preuve = audit d'exécution `tests/keys_audit.py` (25 vérifications, appels
minimaux) du 2026-11-23. Valeurs brutes : voir `cles-inventaire.txt` (hors git).

### A. Coffre FreeLLMAPI — `freellmapi/data/freeapi.db` (hors git) — consommées par le routeur :3001

| Clé (label) | Utilisée par | Quand | Audit |
|---|---|---|---|
| `google-compte-1..4` | gemini-3.5-flash-lite (prio 2), 3.6-flash, 3-flash-preview | planner/summarizer si local absent/occupé ; vision étage 1 ; « boost » qualité | ✅ 4 comptes validés chez Google (le quota 500 RPD/compte est appliqué par le code) |
| `groq-compte-1..3` | gpt-oss-120b (prio 3) + **Whisper STT** | coups de collier texte ; toute transcription audio/vidéo | ✅ 3 comptes validés ; gpt-oss 1,8 s ; Whisper a transcrit la narration réelle d'une vidéo cashcow |
| `openrouter-compte-1` | modèles `:free` (secours chaîne) | quand les étages au-dessus sont en cooldown | ✅ clé valide (liste modèles reçue) |
| `zai-compte-1` | glm-4.5-flash (prio 4) | secours texte gratuit | ✅ texte OK ; ⚠️ `glm-4v-flash` et `cogview-3-flash` renvoient « Unknown Model » (code 1211) : non activés sur ce compte Z.ai — vision gratuite en attente, l'escalier passe à l'étage suivant |
| `moondream` | vision_analyze étage 2 | OCR/detection premium (vidéos phares), si les étages gratuits échouent | ✅ a lu le texte incrusté d'une frame réelle ; ⚠️ débit : ~0,15 ¢/appel suivis par capacity (plafond 4,80 $/mois) |
| `kilo-keyless`, `ovh-keyless` | routes sans clé de secours | jamais en premier | ✅ présentes |
| `llama-local` (route custom) | prio 1 de `auto` | TOUS les jours, tout le temps | ✅ « le local qui ne dort jamais » — mesuré : `auto` → served=local |

### B. `.env` racine — consommées par la gateway et les outils

| Variable | Utilisée par | Quand | Audit |
|---|---|---|---|
| `FREELLM_API_KEY` | gateway (rôles) + outils freellm/vision/transcribe/capacity | chaque appel cloud du système | ✅ (clé de service locale, non un secret internet) |
| `JINA_API_KEY` | outil `web_read` futur + rerank + embeddings | lecture de pages difficiles (JS, anti-bot), re-classement de résultats | ✅ 3/3 : embeddings dim=1024, rerank (bon document classé 1ᵉʳ), reader markdown |
| `LLAMAPARSE_API_KEY` | outil docs (API v2 REST `api.cloud.llamaindex.ai/api/v2/parse`) | PDF scannés/DOCX/XLSX/tableaux que pdf_extract local ne sait pas faire ; fast=1 crédit/page | ⚠️ partiel : job COMPLETED, credits décomptés — extraction inline du markdown en cours de finalisation (v2 renvoie d'abord le job, contenu via champ résultat). 10 000 crédits/mois, budget 9 500 appliqué |
| `NEWSAPI_KEY` | source d'actualité (futur outil `news`) | missions needing actualités fraîches | ✅ HTTP 200 status=ok |
| `GOOGLE_MAPS_KEY` | géocodage (missions voyage/cartes) | si une mission localise des lieux | ⚠️ REQUEST_DENIED : Geocoding API à activer sur le projet Google Cloud de la clé (le compte n'a pas de facturation liée — donc on ne touche pas, dormant) |
| `OPENWEATHERMAP_API_KEY` | capacité `weather` (950 appels/jour budgetés) | météo d'une mission (tournage, logistique) | ❌ 401 : la clé reste morte tant que le **plan gratuit « Current & Forecast » n'est pas Subscribe** sur home.openweathermap.org/subscriptions — 30 s à faire de ton côté |
| `ELEVENLABS_API_KEY` | TTS premium (`video_tts voice:"premium"` à brancher) | uniquement tâches étiquetées premium | ✅ **valide** (GET /v1/user 200, workspace actif) ; branchement video_tts = P1 |
| `MOONDREAM_API_KEY` | (copie pour usage direct éventuel) | idem coffre | ✅ |
| `RECAPTCHA_KEY_1/2` | — | **dormantes par design** : ces clés servent à protéger TON futur site (widget), pas à contourner des captchas (refus éthique du système) | ➖ non testées |
| `POSTIZ_EMAIL/PASSWORD` | client gateway → Postiz :8002 | login du compte-local de l'agent pour créer ses brouillons | ✅ E2E : login → draft → liste → suppression (9/9 tests) |

### C. `youtube/youtube_clipper/.env` — consommées par le studio :3000

| Variable | Utilisée par | Quand | Audit |
|---|---|---|---|
| `PEXELS_API_KEY` | `video_stock`/import de vidéos+photos | chaque vidéo cashcow avec backgrounds réels | ✅ (recherche + téléchargement réel déjà prouvé en rendu) |
| `UNSPLASH_ACCESS/SECRET/APPLICATION` | idem photos | bandes-annonces, illustrations | ✅ 10 042 résultats réels |
| `COVERR_API_KEY` | idem vidéos | backgrounds gratuits 4K | ✅ HTTP 200 |
| `NASA_API_KEY` | médias science/espace | vidéos thématiques | ✅ « NASA Science » (APOD) ; le endpoint mars-photos legacy est 404 chez NASA (pas notre clé) |
| `FREESOUND_CLIENT_ID/SECRET` | bruitages | SFX de montage | ❌ 400 unauthorized_client : l'app Freesound doit être réglée sur le grant *client_credentials* dans ton compte — à corriger là-bas |
| `STABILITY_API_KEY` | génération d'images étage 2 | seulement si aucun stock ne convient | ✅ GET account 200 (aucune génération lancée = aucun coût) |
| `REPLICATE_API_KEY` | modèles média à la demande | idem | ✅ GET account 200, utilisateur reconnu |

### D. `postiz/.env`

| Variable | Utilisée par | Quand | Audit |
|---|---|---|---|
| `JWT_SECRET` | Postiz lui-même | signature des sessions locales | ✅ service sain ; **aucune clé de réseau social n'est encore placée** — la connexion OAuth d'un canal reste un acte humain (:8002), l'agent ne peut que brouillonner |

---

## 8. Pipeline vidéo cashcow (l'exemple qui relie tout)

```
brief humain → OBJECTIF de mission
 → planner (rôle → freellm auto → local d'abord)  → script json_guard-é
 → video_tts : Piper (étage 0) — ou Gemini/ElevenLabs si étiquette premium
 → segments équilibrés + template Remotion (transitions, animations, effects)
 → visuels : Pexels/Unsplash/Coverr/NASA (étage 1 gratuit) — Stability/Replicate si besoin explicite
 → sous-titres : décalage depuis la SYNTHÈSE VOCALE (Piper aligne) — ou
   transcription Whisper (groq ×3) quand la source est une vidéo existante
 → QC visuel : vision_analyze sur 3 frames (escalier glm→gemini→moondream,
   budget débité au centime) — refus si le texte déborde/l'audio manque
 → render via studio :3000 (Chrome/Remotion) → ffprobe (résolution, durée, AAC)
 → Postiz : DRAFT programmé → publication par un humain
```

## 9. Règles de non-blocage (récapitulatif, toutes appliquées par le code)

1. **Local d'abord** : prio 1 de chaque chaîne ; gratuit et ne dort jamais.
2. **Rotation par clé** : un compte saturé n'enterre pas le provider (cooldown par key_id).
3. **Fallback loop** : jusqu'à épuisement, puis diagnostic honnête — jamais de hang.
4. **Timeouts durs** à chaque étage (HTTP, ffmpeg, Remotion, jobs).
5. **Budgets mensuels** (capacity.db) : l'étage payant est sauté automatiquement
   quand son plafond est atteint, message explicite.
6. **Payant = accord explicite** : aucun basculement facturé sans action humaine
   (règle connecteurs + modèles 0/0 désactivés).
7. **Task impossible ≠ mission bloquée** : statut blocked après 3 échecs, la
   file continue.
8. **Pause/Stop coopératifs** vérifiés entre itérations et entre tâches.
9. **Publication = humaine** : l'agent ne peut créer que des brouillons Postiz
   (`draft: True` forcé dans le code, pas dans le prompt).
10. **Secrets** : hors git (.gitignore vérifié par `git ls-files`), jamais dans
    les prompts, les logs ou les journaux d'événements.

## 10. État de la verification (2026-11-23)

- Suites : mémoire 20/20 · missions 30/30 · scheduler 25/25 · connecteurs 22/22 ·
  rigueur 17/17 · rôles 9/9 · longrun 17/17 · studio 37/37 · json_guard 22/22 ·
  postiz 9/9 · capacity 4/4 · **keys_audit 18/25 PASS** (les 7 autres = causes
  externes listées en §7 : activation OWM, souscriptions ElevenLabs/Maps/Freesound,
  modèles Z.ai non ouverts, inline LlamaParse).
- 65 outils dans le registre gateway (ajout `keys_status`).
- resilience_check 15/15 (idempotence, réservation atomique en concurrence réelle,
  confidentialité, commercial, escalade) ; clés : 21/26 sondes valides, 0 morte,
  2 dormantes = actions humaines documentées dans `KEYS_TODO.md`.
- Rendus réels existants : cashcow-vertical/horizontal-v2, cashcow-premium
  (frames vérifiées par vision), imports Pexels fonctionnels.
- En attente du feu vert GPU : tests d'inférence locale traversant la chaîne
  complète (planner→freellm→:8900) et relance du studio pour les rendus stock.

## 11. Ce qui reste à faire (file ordonnée)

1. **LlamaParse** : finaliser la récupération inline v2 du markdown (job OK,
   contenu via le bon paramètre) → outil `doc_parse` gateway + test.
2. **ElevenLabs/Gemini TTS** dans `video_tts voice:"premium"` (dormant tant que
   le compte ElevenLabs n'est pas abonné).
3. Activation user nécessaire : **OpenWeatherMap** (Subscribe free), **Maps**
   (activer Geocoding), **Freesound** (grant client_credentials), Z.ai (modèles
   4v/cogview si ouverts un jour).
4. Recharger le moteur llama quand tu le décides → tests complets chaîne+missions.
5. Postiz : connecter un canal (humain) pour voir un vrai cycle draft→publication.


---

## 12. Routage intelligent (règles appliquées par le code)

Le routage dépend de la tâche : difficulté, sensibilité, besoin commercial,
quota restant, qualité mesurée, latence. Ce qui est écrit ici est EXÉCUTÉ,
pas promis — chaque règle a son test (`tests/resilience_check.py`, 15/15).

| Règle | Implémentation | Preuve |
|---|---|---|
| **Données sensibles → jamais d'externe.** Payload marqué `_sensitive` : routage FORCÉ sur le moteur local ; si le local échoue, **aucun secours externe n'est essayé** — erreur explicite. Données de mission = sensibles **par défaut** (imposé par l'orchestrateur et le scheduler, pas par l'appelant). | `gateway/agent/roles.py` (garde en tête de `chat()`), `orchestrator._plan`, `scheduler._run_prompt` | test : serveur-espion externe — 0 requête reçue même quand le local renvoie 503 |
| **Tâche commerciale → exclusion des routes non conformes.** `_commercial` interdit le `auto` (peut tirer du keyless/scraping) ; goupille sur un modèle déclaré `commercial_ok` dans config.yaml ; fournisseurs de secours sans `commercial_ok` sautés. | `roles.py` + `config.yaml: agent_routing.commercial_ok` | test : le serveur externe reçoit `gemini-3.5-flash-lite`, jamais `auto` |
| **Escalade sur échec VÉRIFIÉ.** Palier économique d'abord, validation par code (json_guard/critère), montée si échec, max `max_escalations`, puis **mémorisation du palier gagnant par type de tâche** (redémarrage direct au bon palier). Échec total = résultat explicite, jamais un hang ni une exception non gérée. | `gateway/agent/ladder.py`, table `ladder_wins` dans capacity.db | tests : éco faux → standard vrai → mémorisé → 2ᵉ mission démarre à standard ; cloud mort → erreur structurée |
| **Reprise sans duplication (effets secondaires).** Clé = sha1(mission:tâche:outil:args). DONE → rejeu du résultat ; RUNNING frais → refus anti-doublon ; RUNNING orphelin >6 h (crash) → reprise propre. Protégés : video_render, video_faceless, aider_edit, code_agent, taskflow, deep_research, social_schedule, video_tts, montage, pdf_export. | `gateway/agent/idem.db`, `scheduler._tool_guarded` | tests : double rendu → compteur = 1 ; crash simulé → reprise unique |
| **Budget payant : réservation ATOMIQUE.** reserve() fait test+DéBIT dans la même transaction IMMEDIATE sqlite ; settle() régularise au coût réel ; release() rend si l'appel échoue. Deux missions parallèles ne peuvent plus toutes deux passer sous le même solde. | `capacity.reserve/settle/release`, utilisé par `vision_tool` (Moondream) | test de concurrence réel (2 threads, 0.20 $/0.15 $) : exactement UNE passe |
| **Marge plutôt que rotation aveugle.** FreeLLMAPI score ses routes avec headroom/quota restant/reset (`scoring.rate_limit_factor`, `headroom_factor`) ; `auto:smartest/fastest/reliable` = sélecteurs de stratégie ; les limites rpm/tpm/rpd PAR MODÈLE viennent des chiffres relevés sur tes consoles. | `freellmapi/freellm/services/{router,scoring,ratelimit}.py` | observé : quota google journalier épuisé → cooldown → served=local |

**Honnêteté sur les chiffres de quota** : les « 500 RPD » etc. ne sont PAS
publiés comme garanties fixes par les fournisseurs (paliers gratuits flottants) ;
ce sont des relevés de TES consoles (IA Studio, 2026-11-23) enregistrés comme
**plafonds de prudence** — modifiables dans le coffre (colonnes `models.*_limit`)
ou dans config, pas des vérités contractuelles.

**Multi-comptes et CGU** : la rotation compte-2..N est une DÉCISION EXPLICITE
(`config.yaml → agent_routing.allow_multi_account: true`, appliquée au démarrage
de la gateway : passer à false endort compte-2..N dans le coffre). Risque
assumé et documenté : certains fournisseurs interdisent les comptes multiples
pour contourner les limites ; une suspension peut toucher tous les comptes
d'un même provider d'un coup. Atténuation en place : le local reste prio 1,
le système reste fonctionnel avec un seul compte par provider (les sondes
keylife détectent les groupes fragiles).

## 13. Cycle de vie des clés (`keylife.py`)

- États : **valide / dormante / morte / locale / hors ligne**.
- Vérification **1×/jour** automatique (tick scheduler) par sondes GET gratuites
  (listes de modèles, endpoint compte) — jamais d'inférence pour auditer.
- Outil agent `keys_status` (65ᵉ) ; `force_audit` pour re-sonder sur demande.
- `KEYS_TODO.md` : **généré**, liste uniquement les actions qui n'appartiennent
  qu'à l'humain (activer un plan, cocher un grant OAuth…). Actuel : 21 valides,
  0 morte, 2 dormantes (Freesound grant, Google Geocoding).
- Historique d'état dans `gateway/capacity.db.key_status` (deltas visibles
  d'un jour à l'autre).

## 14. Sécurité — ce qui est vrai, ce qui ne l'est pas encore

Vrai aujourd'hui :
- secrets **hors git** (vérifié `git ls-files` = 0 fichier suivi avec secret) ;
- exécution shell confinée à la liste blanche coderr ; fichiers de l'agent
  confinés à `shared/` (vérifié par le code, tests passés) ;
- connecteurs : whitelist de routes AVANT dry-run ; paiement refusé par registre ;
- publication sociale : draft forcé côté outil, pas côté prompt ;
- `_sensitive` : sortie externe interdite par le code (§12).

Limites assumées (audit complet = P1 du planning) :
- **localhost ≠ sécurisé** : les services locaux (:8000-:8900) n'exigent
  d'authentification croisée AUCUNE entre eux — n'importe quel processus de la
  machine peut les piloter. Sur une machine mono-utilisateur c'est acceptable ;
  ne pas exposer ces ports au réseau (le vérifier au prochain audit firewall).
- **injection de prompts** : les pages web et PDF analysés contiennent du texte
  non fiable. Le bouclier actuel est comportemental (le LLM voit du contenu
  marqué source) ; il manque une règle par le code : les outils d'écriture ne
  peuvent pas être enchaînés derrière une lecture web dans la même fenêtre
  d'outils sans validation — à écrire (P1 audit).
- le hash SHA-256 d'OBJECTIF.md prouve son **intégrité**, pas sa légitimité :
  la légitimité reste la décision humaine qui l'a écrit via l'interface.
- SSRF : les connecteurs ne frappent que des base_url déclarées en config ;
  l'outil `web_read` futur (Jina) doit refuser les IP privées — à verrouiller.

## 15. Ambition et cap (validé avec l'humain, 2026-11-23)

**Ambition déclarée : un AI Business Operator.** L'infrastructure n'est plus
le sujet ; le sujet est ce qu'elle VEND. Ordre de route :

| Priorité | Travail | État |
|---|---|---|
| P0 | Idempotence & reprise sans duplication | ✅ fait (idem.py + tests) |
| P0 | Réservation atomique des budgets | ✅ fait (capacity.reserve + test concurrence) |
| P0 | Test de panne et redémarrage | ✅ partiel (reprise mission, anti-doublon, escalade) ; reste le test de crash machine réel avec inférence — quand GPU libre |
| P1 | Chargement dynamique des outils (core ~12 / specialistes par mission / advanced) pour les petits modèles | à faire |
| P1 | Audit sécurité (§14 : injection, ports, SSRF) | à faire |
| P1 | Finaliser LlamaParse (extraction inline v2 du markdown) | à faire |
| P1 | Recherche mémoire HYBRIDE : FTS5 ⊕ embeddings Jina ⊕ rerank — sur données NON sensibles uniquement (règle §12 prime) | à faire |
| P2 | **Premier produit commercial** : l'une des trois pistes — (a) production vidéo, (b) intelligence commerciale (prospection/qualification/dossiers), (c) traitement documentaire. B et C sont testables avant A (pas d'attente d'audience). | à valider avec l'humain |

Règle d'allocation décidée : **≤20 % du temps en développement technique,
≥80 % à faire tourner une activité réelle avec l'infrastructure existante.**
Prochaine évolution = servir ce cap, pas ajouter 15 outils.
