# ETAT.md — studio vidéo v2 (youtube/youtube_clipper)

> Dernière mise à jour : 2026-12-10.
> Ce fichier est la mémoire de reprise : il dit ce qui est **fait**, ce qui est
> **en cours**, ce qui **reste**, et les **erreurs** rencontrées. Aucune ligne
> n'est écrite sans une commande réelle et sa sortie.

## Règle de statut

`fait` = commande exécutée + sortie vérifiée (fichier existe, ffprobe, test).
`en cours` = travail commencé, pas prouvé. `reste` = pas commencé.
Aucune valeur simulée n'est acceptée.

---

## Fait (prouvé)

### Phase 1 — inventaire
- `INVENTAIRE.md` remis et validé par l'utilisateur : capacités, chemins,
  états (✅/⚠️/❌/⬜), preuves, recettes, doublons, manques.
- Preuves mesurées : export `6b63052a4f41` (1080×1920, 13,5 s, **sans audio**),
  TTS `edc2b7fba831` (4,899 s), `deep_research` en échec (0 source),
  OpenMontage 164 outils dont 41 disponibles.

### Phase 2 — socle v2 (avant ce jour)
- `server-node/recettes.ts` : parseur YAML local, chargement des 6 recettes
  (`citation`, `explicatif`, `faceless_long`, `mini_documentaire`,
  `promo_produit`, `tiktok`), 7 documents par recette.
- `server-node/pipeline2.ts` : brief → script → voix → storyboard, durées
  mesurées ffprobe, dérive, contrôles, `projet.json` validé.
- Run réel `cafe-229e93` : 4 scènes, 28,665 s, dérive 4,5 %, 3 essais,
  `status:"done"`. Run `cafe-9e97a1` : 29,420 s, 1,9 %, 1 essai.

### Phase 2 — bug audio tué à la racine (aujourd'hui)
- **Cause trouvée** : `tts.ts` lançait Piper sans forcer l'encodage UTF-8.
  Sous Windows, Piper (Python) lisait stdin en cp1252 : « café » devenait
  « cafÃ© », qu'il **épelait lettre par lettre**. Résultat mesuré sur la scène 1 :
  8,696 s au lieu de ~4,8 s, transcription Whisper incohérente
  (« à-t-il de sandwich votre caf »).
- **Correctif** : `server-node/tts.ts` `runPiper()` passe
  `PYTHONUTF8=1` et `PYTHONIOENCODING=utf-8` au sous-processus.
- **Preuve** : `scripts/tts_utf8_check.ts` → `duration:4.841360544217687`,
  `sample_rate:22050`, WAV 213 548 octets ; Whisper small transcrit
  « Trois erreurs gâchent votre café. D'abord l'eau trop chaude brûle les
  arômes d'elle extraction. » (une seule élision fautive).

### Phase 2 — ASR local installé
- `tools/whisper/Release/whisper-cli.exe` (release whisper.cpp `b5907`,
  `whisper-bin-x64.zip`, 9 168 428 octets extraits).
- Modèles : `models/ggml-base.bin` (147 951 465 o) et
  `models/ggml-small.bin` (487 601 967 o, téléchargé depuis
  `huggingface.co/ggerganov/whisper.cpp`).
- Whisper small transcrit correctement l'anglais de référence (`jfk.wav`) et
  le français Piper **après** le correctif d'encodage.
- `server-node/asr.ts` accepte `WHISPER_CLI` + `WHISPER_MODEL` (chemins absolus,
  `.exe` obligatoire sous Windows).

### Phase 2 — recherche documentaire réelle
- `server-node/research.ts` : recherche **Wikipédia (API officielle) puis liens
  externes réellement ouverts** — Bing sans compte renvoie des encarts
  publicitaires (Microsoft Store/Copilot), DuckDuckGo une page sans lien :
  mesuré par `scripts/bing_debug.ts` et `scripts/bing_rss_probe.ts`. Décision :
  partir des articles Wikipédia et lire leurs liens externes (presse, musées,
  institutions). Un article hors sujet est écarté (`titleMatchesQuery`), une
  page illisible est écartée avec la raison, deux pages du même domaine ne
  comptent pas comme deux sources indépendantes. UA descriptif obligatoire
  (un UA navigateur générique est rejeté en HTTP 429).
- Preuve : `scripts/research_check.ts` → 5 sources, 4 domaines
  (`fr.wikipedia.org`, `en.wikipedia.org`, `machine-expresso.net`, `cnrtl.fr`),
  extraits de 1 482 à 2 400 caractères.
- `pipeline2.ts` porte `sources: SourceWeb[]` et `scenes[].source_ids`.

### Phase 2 — rendu MP4 avec audio réel (code écrit, preuve en cours)
- `server-node/render2.ts` : une scène = photo de stock réelle (ou dégradé
  ffmpeg déterministe si aucune photo), carton texte, **WAV mesuré** ; scènes
  encodées puis concaténées, musique locale seulement si licence écrite,
  `loudnorm -14 LUFS`, 3 arrêts sur image (15 %, 50 %, 85 %), SRT.
- Contrôles bloquants du rendu : piste audio présente, durée = somme des WAV
  ± 0,15 s, audio non silencieux (`volumedetect`), zéro passage noir ≥ 0,8 s,
  format H.264 à la bonne résolution.
- `pipeline2.ts` `stepRendu` ajoute le contrôle **ASR réel** (whisper.cpp,
  modèle small) : F1 mots appariés script/transcription, seuil 0,55 par scène.
- Musique : `assets/music` et `assets/sfx` sont vides → le rapport écrit
  « sans musique : assets/music vide ou aucune licence » ; aucune piste factice.

### Phase 2 — entrée unique HTTP (prouvé)
- Studio : `server-node/pipeline2_http.ts` + routes `/api/v2/recettes`,
  `/api/v2/run`, `/api/v2/step`, `/api/v2/:jobId`, `/api/v2/:jobId/cancel`,
  `/api/v2/:jobId/file`, `/api/v2/:jobId/still/:index`, `/api/v2/:jobId/srt`.
  L'identifiant public est celui du **projet** (`projet.json`), pas celui de la
  file de jobs : un seul identifiant désigne le dossier réel.
- Vérifié sur le studio :3000 après redémarrage :
  `GET /api/v2/recettes` → 200 JSON (6 recettes), `GET /api/v2/<projet>` → 200
  JSON avec `projet` complet.
- Gateway : route `POST /video/v2`, outil `video_recette` (296 entrées listées
  par `/tools`, `video_recette` présent), qui transmet le **message brut**,
  attend le job, revérifie que le MP4 existe sur disque et renvoie les contrôles
  mesurés. `video_pipeline` est marqué **OBSOLÈTE** dans sa description (jamais
  supprimé) ; `video/v2` est présent dans `/openapi.json`.
- Le studio ne servant pas encore les routes v2 renvoie désormais une erreur
  explicite (« redémarrer le studio ») au lieu d'être pris pour un succès.

### Phase 2 — robustesse LLM (prouvé par les logs)
- Gemini `gemini-2.5-flash` renvoie des 503 « high demand » fréquents : la
  reprise attend réellement 5 s, 15 s, 30 s puis 45 s, puis essaie **un autre
  modèle cloud** (`gemini-2.5-flash-lite`, `gemini-2.0-flash`), journalisé.
  Aucun repli local, jamais.
- La bande d'acceptation des mots a été élargie (±20 % minimum) : le modèle ne
  compte pas exactement et le juge final reste la **durée mesurée** par ffprobe.
  Refuser 76 mots quand 77 étaient demandés coûtait un appel LLM sans rien
  protéger.

---

## En cours

- Preuve de bout en bout via le point d'entrée unique : `POST /video/v2` →
  studio v2 → MP4 + audio (job lancé, résultat à consigner ici).
- `stepRendu` : le code est écrit et typé ; il reste à voir un MP4 accepté par
  les contrôles (audio, durée, ASR, cadres noirs) et les 3 arrêts sur image.

## Reste

1. Rendu dynamique Remotion : un `.tsx` par scène écrit par le LLM, typé,
   rendu, corrigé (3 essais), puis jugement Gemini vision sur 3 images.
2. Recettes Phase 3 validées une par une (commencer par `tiktok_reel`), puis
   `mini_documentaire`, `explicatif`, `citation`, `promo_produit`,
   `faceless_long` (test sur extrait de 90 s).
3. Recette `tiktok` : `mots_par_seconde: 2.0` est une valeur **déclarée**, la
   mesure réelle avec `fr_FR-siwis-medium` donne ~2,8 mots/s (60 mots =
   21,13 s). La boucle de dérive corrige (cycle 2 demande 85 mots) ; à terme,
   écrire la valeur mesurée dans la recette.
4. Musique/SFX : licences par fichier, Archive.org désactivé comme source audio.
5. `faceless_long` : rendu par chapitres + assemblage FFmpeg.
6. Portail : exposer `video_recette` dans la vue Capacités (l'outil est déjà
   dans le registre et dans le groupe `video` des tâches).

## Erreurs / limites connues

- Gemini 503 : imprévisible. La v2 attend puis change de modèle cloud, mais si
  les trois modèles sont saturés, l'essai échoue **explicitement** (aucun repli
  local). La relance d'une étape (`/api/v2/step` ou la route `step`) reprend le
  projet sans repartir de zéro.
- Le studio :3000 n'était pas géré par `launcher.py` (port « étranger ») ; après
  redémarrage il sert bien `/api/v2/*`. Si le port est occupé par un ancien
  processus, la gateway refuse maintenant explicitement au lieu de produire du
  faux.
- Piper **doit** recevoir du UTF-8 (corrigé) ; tout autre appel direct à Piper
  hors de `tts.ts` doit poser `PYTHONUTF8=1`.
- Whisper small fait encore 1 erreur d'élision sur 16 mots ; le contrôle ASR
  compare donc avec un seuil de similarité, il n'exige pas 100 %.
- `assets/music` et `assets/sfx` sont vides : aucune musique ne sera utilisée
  tant qu'un fichier sous licence n'est pas déposé.
- Le rendu Remotion v1 prend ~138 s pour 13,5 s de vidéo sur cette machine
  (MX130 2 Go). Les formats longs seront rendus par chapitres.
- `youtube/youtube_clipper` est gitignoré : `git status` ne montre rien.

