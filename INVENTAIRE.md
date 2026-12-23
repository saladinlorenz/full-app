# INVENTAIRE — Phase 1 (état réel, mesuré le 2026-12-10)

> **Périmètre** : ce qui existe *réellement exécutable* dans le dépôt pour produire une
> vidéo de qualité professionnelle, pilotée par des recettes.
> **Méthode** : chaque ligne « testé OK » correspond à un appel réel exécuté aujourd'hui
> (10 décembre 2026) ou à un artefact sur disque vérifié (ffprobe, SHA-256, taille).
> Lire du code n'est **pas** un test : les capacités repérées mais non exécutées sont
> marquées ⬜.
> Aucune clé API n'est affichée : les clés sont désignées par « configurée », « absente »
> ou « factice ».

Légende des états :

| Symbole | Signification |
|---|---|
| ✅ | testé OK aujourd'hui, preuve réelle jointe |
| ⚠️ | fonctionne partiellement / résultat inutilisable en l'état |
| ❌ | cassé : appelé, erreur ou résultat vide constaté |
| ⬜ | présent dans le code, **non exécuté** dans cette phase |

Services au moment du test (`GET :8000/status`) : `pc_app` up, `youtube_clipper` up,
`edit_pdf` up, `coderr` **down**, `llm_engine` up (404 sur la route interrogée).
Studio : `GET :3000/api/health` → `{"status":"ok","pipeline_editorial":true,"pipeline_reference_context":true,"groq_configured":false,"web_dist":true}`.

---

## 1. Moteur de rendu (Remotion)

| Capacité | Chemin | Comment l'appeler | État | Preuve (aujourd'hui) | Recettes |
|---|---|---|---|---|---|
| Rendu MP4 Remotion | `youtube/youtube_clipper/server-node/render.ts` | `POST :3000/api/exports {project,name}` → `GET /api/exports/:jobId` | ✅ | job `6b63052a4f41` : 1080×1920, 13,5 s, 405 frames, h264, 766 789 octets, 138 s de calcul | toutes |
| Composition 9:16 | `web/src/remotion/QuoteCinematic.tsx` (`quote-cinematic`) | via projet `model.id = quote_cinematic` | ✅ | même job que ci-dessus | tiktok_reel, promo_produit, citation |
| Composition 16:9 | `web/src/remotion/QuoteCinematic.tsx` (`quote-horizontal`) | `model.id = quote_horizontal` | ⬜ | aucun export 16:9 lancé aujourd'hui | mini_documentaire, faceless_long, explicatif |
| Composition verticale héritée | `web/src/remotion/QuoteVertical.tsx` (`quote-vertical`) | refusée par la gateway (`video_studio.py`) | ⬜ | refus documenté côté gateway, non rejoué | — |
| Image fixe (still) | `render.ts` (fonction still), route `GET /api/pipeline/:jobId/thumbnail` | route thumbnail d'un job pipeline | ⬜ | route non appelée ; à la place 3 images extraites par ffmpeg (preuves ci-dessous) | toutes (contrôle visuel) |
| Images de contrôle | pas de route dédiée | `ffmpeg -vf select=eq(n\,30)+... -fps_mode passthrough` | ✅ | `shared/video/inventaire/probe-01/02/03.png` (189 722 / 136 855 / 118 576 octets) | toutes |
| Effets (25) | `web/src/remotion/effects/` + `GET /api/studio/effects` | champ `effects` du projet | ✅ (API) | 25 entrées renvoyées, 7 catégories | tiktok_reel, promo_produit |
| Transitions CSS | `web/src/remotion/transitions.ts` | `scene.transition` | ✅ (API/projet) | catalogue lu, aucune dépendance ajoutée | toutes |
| Polices locales | `web/public/fonts/` (12 .ttf) | `theme.fontFamily` | ✅ | 12 fichiers présents (Anton, Archivo Black, Inter, Playfair, Space Grotesk, Noto arabe) | toutes |
| Catalogue de styles | `GET /api/styles/meta`, `video_styles` | `video_style_apply` | ⚠️ | 99 styles / 15 catégories ; `video_style_apply` avec id bidon → HTTP 404 « Style inconnu » (route réelle, **aucun** style appliqué avec succès) | toutes |
| Modèles de projet | `GET /api/library`, `video_templates` | `video_template {id}` | ✅ | 8 modèles : 4 citation/récit (3 en 9:16, 1 en 16:9) + 4 motion | citation, promo_produit |
| Composition écrite par le LLM | — | — | ❌ | `video_write_composition` n'écrit qu'un **texte** `shared/video/projects/<slug>/composition.txt`. Aucune composition Remotion par scène n'existe. | Phase 4 |

**Ce que ça veut dire** : le rendu est fiable et rapide (13,5 s → 138 s), mais le
*contenu visuel* est figé dans 3 compositions génériques. La « vidéo écrite par le LLM »
(Phase 4) n'a aucun support aujourd'hui.

---

## 2. Voix, sous-titres, alignement

| Capacité | Chemin | Comment l'appeler | État | Preuve | Recettes |
|---|---|---|---|---|---|
| TTS Piper local | `server-node/tts.ts` | `POST :3000/api/tts/generate {text,voice_id,speed}` | ✅ | job `edc2b7fba831` : 4,899 410 s, 22 050 Hz, `engine:"piper"`, 4 cues, `media://788dddbe…` | toutes |
| Voix installées | `models/piper/` + `GET /api/tts/status` | `video_tts {action:"voices"}` | ✅ | 14 voix prêtes (ar, de, en×2, es, fr×2, it, ja, ko, nl, pt, ru, zh) ; catalogue 180 | toutes |
| Voix françaises | — | `voice_id: fr_FR-siwis-medium` / `fr_FR-tom-medium` | ✅ | siwis utilisée dans le job ci-dessus | toutes |
| Kokoro | `server-node/kokoro_tts.py` | `engine: kokoro` | ❌ | `{"available":false,"reason":"Moteur Python Kokoro ou script local de synthese indisponible."}` | — |
| Alignement mot à mot | `server-node/alignment.ts` (+ `captions.ts`) | renvoyé dans `cues` du job TTS | ⚠️ | Le studio renvoie encore `local_backend.available:false` et retombe donc sur l'alignement par énergie ; la méthode n'est pas exposée dans la réponse TTS. | tiktok_reel (sous-titres mot à mot) |
| ASR local whisper.cpp | `server-node/asr.ts` | `asr_provider: local` | ⚠️ | Le binaire `models/whisper/whisper-cli.exe` existe (v1.9.6), ainsi que `models/ggml-base.bin` (147 951 465 octets). Exécution directe sur `shared/video/inventaire/scene-01.wav` : JSON horodaté, `exit=0`. Mais `GET :3000/api/settings` renvoie `local_backend.available:false` car `WHISPER_MODEL` n'est pas configuré ; la transcription directe est très déformée et ne passe pas encore un contrôle de fidélité. | mini_documentaire (vérif. propos) |
| ASR Groq | `asr.ts` | `asr_provider: groq` | ❌ | `key_configured:false`, `groq_configured:false` ; les 3 providers renvoient `available:false` | — |
| Transcription gateway | `gateway` outil `transcribe` | `POST /tools/run {name:"transcribe",args:{file}}` | ⚠️ | OK en 1,68 s mais sortie **fausse** : « Trois erreurs G. A-t-il-t-sans-che-votre-caf ? … » (syllabes hachées). Inutilisable pour vérifier un script. | mini_documentaire |
| SRT / sous-titres brûlés | `captions.ts`, `montage.ts` (burn-in) | `delivery.srtFromProject`, `montage` | ⬜ | non rejoué cette session ; tracé dans `pipeline.ts` v1 | tiktok_reel, faceless_long |

**Conséquence dure** : l'ASR local est exécutable mais pas encore fiable ni branché dans
la configuration du studio. On ne peut donc pas prouver que la voix prononce exactement
le script. Le seul contrôle actuellement exploitable est la **durée mesurée** (fait en v2)
et, plus tard, un modèle de vision sur les images.

---

## 3. Matière visuelle et musique (connecteurs)

| Capacité | Chemin | Comment l'appeler | État | Preuve | Recettes |
|---|---|---|---|---|---|
| Pexels vidéo | `server-node/stock.ts` | `POST /api/stock/search {query,kind:"video"}` | ✅ | « coffee pouring » → 4 vidéos Pexels, licence « Pexels License », URLs MP4 directes | tiktok_reel, promo_produit, explicatif |
| Pexels photo | idem | `kind:"photo"` | ✅ | « coffee beans » → 2 photos | toutes |
| Unsplash photo | idem | `source:"unsplash"` | ✅ | « coffee » → 2 photos, licence Unsplash | toutes |
| Pixabay | idem | `source:"pixabay"` | ❌ | 0 résultat ; la clé stockée est une valeur factice de test (`…activated-by-agent`) | — |
| Freesound (effets) | idem | `source:"freesound"` | ❌ | 0 résultat pour `whoosh` et `ambient` | tiktok_reel (whoosh) |
| NASA | idem | `source:"nasa"` | ❌ | 0 résultat pour « mars » et « nebula » (kind `photo` et `space`) | mini_documentaire (espace) |
| Archive.org | idem | `source:"archive"` | ⚠️ | audio : 2 résultats ; vidéo : 0. Les 2 audios renvoyés sont « The Death of Free Speech ZOG » et « Nick Fuentes’ Historic Speech » → **aucune curation**, danger éditorial | mini_documentaire (archives) |
| Wikimedia Commons (repli) | `stock.ts` | automatique si les autres échouent | ⚠️ | musique « ambient piano » → Commons uniquement ; « whoosh » → **prononciations** de dictionnaire, pas des effets | toutes (musique) |
| Import dans la mémathèque | `video_media {action:"import"}`, `provenance` | `POST /api/stock/import` | ⬜ | non exécuté ; la mémathèque contient déjà 341 médias licenciés | toutes |
| Mémathèque | `GET /api/media`, `video_media` | `video_media {action:"list"}` | ✅ | 341 médias (audio/vidéo/photo) avec licence + source | toutes |

**Résumé** : la matière *image/vidéo* tient sur **Pexels + Unsplash**. La **musique et les
effets sonores n'ont aucun fournisseur fiable** — Commons renvoie du bruit non pertinent.
La recette `mini_documentaire` ne peut pas compter sur Archive.org sans filtre.

---

## 4. FFmpeg / montage / mixage

| Capacité | Chemin | Comment l'appeler | État | Preuve | Recettes |
|---|---|---|---|---|---|
| ffmpeg | `C:\ffmpeg\bin` | CLI | ✅ | `ffmpeg version 9.1-full_build-www.gyan.dev` | toutes |
| ffprobe | idem | CLI | ✅ | `ffprobe version 9.1-full_build` ; durée/codec/audio lus sur 5 MP4 | toutes |
| Normalisation sonore | `render.ts` (`-14 LUFS` loudnorm) | option de rendu | ⬜ | code lu, **aucun rendu audio normalisé mesuré** aujourd'hui | toutes |
| Timeline EDL / concat | `server-node/montage.ts` | `video_montage {clips}` | ⬜ | validation d'arguments seulement (`clips` manquant → message explicite) | faceless_long, mini_documentaire |
| Découpe par silence | OpenMontage `silence_cutter` (dispo) | CLI Python | ⬜ | capacité `available` dans le registre, non exécutée | tiktok_reel |
| Concat chapitres | `gateway/agent/video_cashcow`, `video_stitch` (OM) | `video_cashcow` | ⚠️ | 4 MP4 cashcow sur disque (08:07→08:47), **plus aucun après 08:47** : la série s'arrête, non expliquée | faceless_long |
| Piège outillage | — | — | ❌ | `ffmpeg -vsync` n'existe **plus** en 9.1 : « Unrecognized option 'vsync' » → utiliser `-fps_mode passthrough` | scripts futurs |

Les 4 MP4 cashcow présents (preuve ffprobe du 1er) : `test-cashcow-top10-10min-01-b38aa6f8e3.mp4`
→ 1920×1080, h264, 144,733 s vidéo / 144,8 s conteneur, 4 342 frames, audio **aac**
6 786 frames, 93 432 Ko. Ce sont de vraies vidéos longues avec piste audio.

---

## 5. Outils « vidéo » de la gateway (`POST :8000/tools/run`)

| Outil | Route réelle | État | Preuve | Recettes |
|---|---|---|---|---|
| `video_models` | studio `/api/studio/models` | ✅ | « quote_cinematic, quote_horizontal. quote_vertical refusée. ffprobe oui ; ffmpeg oui. » | toutes |
| `video_templates` | `/api/library` | ✅ | 8 modèles listés | toutes |
| `video_template` | `/api/library/:id` | ✅ | détail renvoyé | citation, promo_produit |
| `video_styles` | studio styles | ✅ | 99 styles, 15 catégories ; « vintage » → `vintage-collage` | toutes |
| `video_style_apply` | studio styles | ⚠️ | id inconnu → 404 propre ; succès non testé | toutes |
| `video_tts` | `/api/tts/*` | ✅ | 14 voix prêtes | toutes |
| `video_stock` | `/api/sources` | ✅ | 6 fournisseurs, 5 avec clé, archive sans clé | toutes |
| `video_media` | `/api/media` | ✅ | 341 médias | toutes |
| `video_list_assets` | exports + `shared/video` | ✅ | 7+ vidéos listées avec tailles | toutes |
| `video_verify` | ffprobe + SHA-256 | ✅ | 1080×1920 · 13,5 s · h264 · audio absent · 748 Ko · SHA-256 `15d003c9…2dd` | toutes (porte de sortie) |
| `video_frame` | ffmpeg | ✅ | PNG extrait à 5,00 s (133 Ko) | toutes |
| `video_brief` | `/api/pipeline/plan` | ✅ | 6,44 s, job `5c8c4059751d` : titre, description, 5 hashtags, accroche, CTA, script 329 car., 3 scènes + mots-clés | toutes |
| `video_pipeline` (`action:plan`) | `/api/pipeline/plan` | ✅ | 8,58 s, job `4ebaf67f15f5`, 2 scènes | tiktok_reel |
| `video_pipeline` (`action:run`) | `/api/pipeline/run` | ⬜ | non relancé (rendu prouvé par `/api/exports`) | tiktok_reel |
| `video_render` | projet + Remotion | ⬜ | validation d'arguments seulement (`keyword` requis) — rendu prouvé autrement | citation |
| `video_montage` | `montage.ts` | ⬜ | validation d'arguments seulement | faceless_long |
| `video_produce` | pipeline + dossier + ffprobe + SHA | ⬜ | preuve antérieure : `runtime/proofs/video_pro_proof.json` (2026-12-02), non rejouée | tiktok_reel |
| `video_make` | `video_produce` puis repli `pipeline` | ⬜ | idem | tiktok_reel |
| `video_cashcow` | chapitres + concat | ⚠️ | 4 MP4 réels sur disque (voir §4), arrêt de série inexpliqué | faceless_long, mini_documentaire |
| `video_research` | pc_app + LLM cloud | ❌ | timeout après 90 s (aucune réponse) | mini_documentaire |
| `video_revise` | projet existant | ⬜ | non exécuté | toutes |
| `video_create_project` | projet depuis slogan | ⬜ | non exécuté | citation |
| `video_write_composition` | `shared/video/projects/<slug>/composition.txt` | ⚠️ | par conception : **note texte**, pas une composition Remotion | Phase 4 |

**Piège réel rencontré** : un `topic` contenant une durée > 180 s (« le café filtre en
4 minutes ») fait échouer `video_brief` en HTTP 422 — `requestedDuration()` dans
`server-node/pipeline_editorial.ts:43` refuse toute durée > 180 s. Ce n'est pas un bug,
c'est une **contrainte de format** à connaître avant de formuler un brief.

**Autre constat** : le plan renvoyé par `video_brief` affiche les durées de scène en
`[?]` — le plan ne contient aucune durée par scène. Impossible d'annoncer un minutage
avant la synthèse vocale.

---

## 6. Recherche, lecture web, vision

| Capacité | Chemin | Comment l'appeler | État | Preuve | Recettes |
|---|---|---|---|---|---|
| Recherche web | `gateway` `web_search` | `/tools/run {name:"web_search"}` | ⚠️ | 17,59 s, 7 sources… **toutes Wikipédia** (« Recherche via wikipedia »). Pas de moteur généraliste. | mini_documentaire, explicatif |
| Lecture de page | `jina_read` | `/tools/run` | ✅ | 3,38 s, markdown réel de `fr.wikipedia.org/wiki/Café_filtre`, quota 1/1500 | mini_documentaire |
| Deep research | `deep_research` (pc_app) | `/tools/run` | ❌ | « enquete inv-1796894633623 non terminee apres attente (statut 'running', 0 source(s), aucun rapport final) » après 62,13 s | mini_documentaire |
| Vision par API | `gateway/vision_tool.py` | `vision_analyze {file,question}` | ⚠️ | 4,99 s, réponse : « Ce que personne ne te dit est lisible. » — répond à la question mais ne décrit pas l'image ; aucune mesure de composition ni de zones sûres | Phase 4 (contrôle qualité) |
| Taskflow | `taskflow` | `/tools/run` | ⬜ | pc_app up, outil non lancé | — |
| Agent de code (coderr) | `code_agent` | `/tools/run` | ⬜ | service **down** dans `/status` | Phase 4 (écriture Remotion) |
| Aider | `aider_edit` | `/tools/run` | ⬜ | non lancé | Phase 4 |

Escalier de vision (lu dans `vision_tool.py`) : `glm-4v-flash` → Gemini flash. Une seule
réponse très courte a été obtenue ; la qualité « juge de composition » n'est **pas** démontrée.

---

## 7. OpenMontage (pipelines + outils + skills)

| Capacité | Chemin | Comment l'appeler | État | Preuve | Recettes |
|---|---|---|---|---|---|
| Pipelines | `youtube/_tools/openmontage/pipeline_defs/*.yaml` | lecture + orchestration manuelle | ⬜ | 13 YAML : animated-explainer, animation, avatar-spokesperson, character-animation, cinematic, clip-factory, documentary-montage, framework-smoke, hybrid, localization-dub, podcast-repurpose, screen-demo, talking-head | mini_documentaire, faceless_long, explicatif |
| Contrat de pipeline | `documentary-montage.yaml` | — | ✅ (lu) | 60 min max, budget 1,00 $, 3 révisions/étape, 2 renvois, checkpoint `guided`, `reference_input: false` | mini_documentaire |
| Registre d'outils | `tools/tool_registry.py` | `python -c "registry.discover(); registry.capability_catalog()"` | ✅ (inventaire) | **164 outils / 27 capacités : 41 disponibles, 4 dégradés, 119 indisponibles** | toutes |
| Outils disponibles utiles | registre | CLI Python | ⬜ | `piper_tts`, `tts_selector`, `subtitle_gen`, `remotion_caption_burn`, `audio_mixer`, `audio_enhance`, `audio_probe`, `scene_detect`, `frame_sampler`, `video_understand`, `visual_qa`, `composition_validator`, `clip_search`, `direct_clip_search`, `video_downloader`, `video_stitch`, `video_compose`, `video_trimmer`, `silence_cutter`, `color_grade`, `auto_reframe`, `pixabay_music`, `export_bundle` | toutes |
| Outils indisponibles (extraits) | registre | — | ❌ | `elevenlabs_tts`, `azure_tts`, `cartesia_tts`, `fish_audio_tts`, `dashscope_*`, `comfyui_*`, `atlas_*`, `flux_*`, `gemini_omni_*`, `freesound_music`, `bgm_montage_lite` | — |
| Skills | `youtube/_tools/openmontage/skills/` (158 .md) et copie `youtube/youtube_clipper/skills/` (358 fichiers, 277 .md) | lecture | ✅ (inventaire) | 12 dossiers de pipelines (+ 13 YAML), 5 dossiers motion-skills, 13 sous-skills remotion-best-practices | toutes |
| Runtime Remotion d'OpenMontage | `youtube/_tools/openmontage/remotion-composer/` | CLI node séparé | ⬜ | présent (`SCENE_TYPES.md`, `src`, `public`, `package.json`) ; **non branché** au studio | Phase 4 |
| Types de scènes OM | `remotion-composer/SCENE_TYPES.md` | — | ✅ (lu) | `text_card`, `stat_card`, `callout`, `comparison`, `hero_title`, `terminal_scene`, `anime_scene`, `bar_chart`, `line_chart`, `pie_chart`, `kpi_grid`, `progress_bar` | explicatif, mini_documentaire |
| Skills exposés au studio | `GET :3000/api/skills` | API | ✅ | **7 seulement** : remotion-best-practices, remotion-captions, remotion-arabic, motion-skills×4 | — |

**Point dur** : 119 des 164 outils OpenMontage sont indisponibles (dépendances ou clés
absentes). Les 41 disponibles sont suffisants pour TTS, sous-titres, analyse, découpe et
assemblage — mais **pas** pour générer des images/vidéos IA (tous les `*_image`,
`*_video` sont indisponibles).

---

## 8. Moteur v2 déjà construit (recettes)

| Capacité | Chemin | Comment l'appeler | État | Preuve | Recettes |
|---|---|---|---|---|---|
| Chargement de recette | `server-node/recettes.ts` | `loadRecette("tiktok")` | ✅ | `scripts/recette_check.ts` : 15–60 s, 3–6 scènes, 2 mots/s, accroche ≤ 6 mots / 3 s, dérive 0,1, 3 essais, écart ≤ 0,1 ; 30 s → 4 scènes / 60 mots | toutes |
| Parsing YAML sans dépendance | `recettes.ts` (sous-ensemble maison) | — | ✅ | `parseRecipeYaml` validé par le script ci-dessus | toutes |
| Pipeline v2 complet | `server-node/pipeline2.ts` | `scripts/pipeline2_test_cafe.ts` / `pipeline2_cli.ts` | ✅ | job `cafe-229e93` : 4 scènes, 61 mots, 8,695 873 + 8,626 213 + 6,780 227 + 4,562 721 = 28,665 s, dérive 4,5 %, 3 essais, `status:"done"`, 3 contrôles OK | tiktok_reel |
| Durées **mesurées** | `pipeline2.ts:400` (`ffprobeDuration`) | — | ✅ | WAV 383 532 / 380 460 / 299 052 / 201 260 octets, durées ci-dessus | toutes |
| Rejeu d'une étape | `pipeline2_cli.ts --job … --step storyboard` | CLI | ✅ | `projet.json` revalidé sans re-synthèse (cache) | toutes |
| Réparation d'élisions | `repairElisions` | interne | ✅ | `scripts/elisions_check.ts` = 10/10 | toutes |
| Non-déterminisme TTS | `scripts/tts_probe.ts` | CLI | ✅ | même texte : 9,613 s puis 10,124 s (±16 % entre textes) | toutes |
| API HTTP v2 | — | — | ❌ | `pipeline2.ts` n'est importé par **aucun** fichier de `server.ts` : CLI seulement | — |
| Ancien pipeline v1 | `server-node/pipeline.ts` | `video_pipeline`, `video_brief` | ⚠️ | fonctionne, mais **estime** les durées (`pipeline.ts:843` `estimated = target - 0,6` puis `Math.round(estimated)`) au lieu de mesurer | — |

---

## 9. Doublons

1. **Deux moteurs vidéo** : `pipeline.ts` (v1, ~1 700 lignes, durées estimées, exposé en
   HTTP) et `pipeline2.ts` (v2, durées mesurées, CLI seulement). Ils ne partagent ni le
   format de projet ni la notion de recette.
2. **Deux copies d'OpenMontage** : `youtube/_tools/openmontage/` (référence complète,
   158 skills, 164 outils) et `youtube/youtube_clipper/skills/montage/` (copie importée,
   13 `pipeline_defs` + skills). Toute correction doit être faite deux fois ou pointer
   vers une seule source.
3. **Trois entrées « faire une vidéo »** : `video_pipeline`, `video_produce`/`video_make`,
   `video_cashcow`. Descriptions qui se chevauchent, comportements différents.
4. **Deux chemins de sous-titres** : `alignment.ts` + `captions.ts` (studio) et
   `subtitle_gen` + `remotion_caption_burn` (OpenMontage).
5. **Deux TTS Piper** : `server-node/tts.ts` (studio, utilisé) et `piper_tts` (OpenMontage,
   disponible, jamais appelé).
6. **Trois catalogues visuels** : 99 « styles » (Lemo-Opuscar), 25 « effets », 8 « modèles
   de projet ». Un utilisateur ne peut pas savoir lequel choisir.

---

## 10. Manques (ce qui n'existe pas et bloque la Phase 2/3)

| Manque | Impact | Contournement actuel |
|---|---|---|
| Composition Remotion par scène écrite par le LLM | La Phase 4 est impossible en l'état ; `video_write_composition` n'écrit qu'un texte | 3 compositions figées |
| Bibliothèque de composants réutilisables (titres, chiffres, cartes, graphes, cartes géo, timelines) | `mini_documentaire` et `explicatif` rendraient tous la même chose | `quote-*` uniquement |
| ASR fiable | Impossible de vérifier que la voix dit le script ; sous-titres mot à mot non garantis | durée mesurée seulement |
| Vérification des faits avec sources conservées dans le projet | `mini_documentaire` ne peut pas prouver ses affirmations | `video_brief` garde les sources dans le plan, pas dans `projet.json` |
| Fournisseur de musique utilisable | Aucune bande-son correcte ; Commons renvoie du bruit | musique souvent coupée |
| Effets sonores (whoosh/impact) | `tiktok_reel` perd ses transitions sonores | Freesound cassé |
| Contrôle de luminance / cadrage / zones sûres | Aucune mesure automatique de lisibilité | rien |
| Mesure de loudness dans v2 | `render.ts` sait normaliser, `pipeline2` ne rend pas encore d'audio | non branché |
| Chapitres + concat dans v2 | `faceless_long` dépend de `video_cashcow` (gateway), pas de l'engine v2 | gateway |
| Recettes `mini_documentaire`, `faceless_long`, `explicatif`, `citation`, `promo_produit` | Seule `tiktok` existe | — |
| Route HTTP v2 | Le portail ne peut pas lancer une recette v2 | CLI |

---

## 11. Pannes constatées (avec message exact)

1. **Pixabay** : `source:"pixabay"` → `items: []`. La clé enregistrée est la valeur factice `…activated-by-agent` (placeholders de test).
2. **Freesound** : `source:"freesound"` → `items: []` pour `whoosh` et `ambient`.
3. **NASA** : 0 résultat pour `mars` (kind `photo` **et** `space`).
4. **Archive.org** : vidéo 0 résultat ; audio 2 résultats éditorialement inacceptables (contenu extrémiste) sans filtre.
5. **ASR** : le studio signale `local_backend.available:false` tant que `WHISPER_MODEL` n'est pas configuré ; le binaire et le modèle existent et produisent un JSON horodaté en exécution directe, mais le texte obtenu est haché. Le provider Groq reste sans clé.
6. **`deep_research`** : échec après 62,13 s, 0 source, statut `running` (enquête non terminée).
7. **`video_research`** : timeout à 90 s, aucune réponse.
8. **`video_cashcow`** : série de 4 rendus (08:07→08:47) puis plus rien — cause non déterminée.
9. **`ffmpeg -vsync`** : option supprimée en 9.1 → « Unrecognized option 'vsync' » (utiliser `-fps_mode`).
10. **`video_brief`** : 422 si le sujet contient une durée > 180 s (`pipeline_editorial.ts:43`).
11. **`video_style_apply`** : 404 sur id inconnu (comportement correct) ; aucun test de succès.
12. **`video_write_composition`** : n'écrit qu'un fichier texte — ne crée aucune composition.
13. **OpenMontage** : 119/164 outils indisponibles ; tous les générateurs d'images/vidéos IA sont hors service.
14. **`quote_vertical`** : refusée par la gateway (v1 héritée).

---

## 12. Non testé (et pourquoi)

| Capacité | Raison |
|---|---|
| `video_produce`, `video_make`, `video_cashcow` | rendus longs (2 min → 2 h) ; preuves antérieures existent (`runtime/proofs/video_pro_proof.json`, 4 MP4 cashcow), mais non rejouées aujourd'hui |
| `video_render`, `video_montage`, `video_create_project`, `video_revise` | validation d'arguments seulement ; le rendu sous-jacent est prouvé par `/api/exports` |
| `video_pipeline action=run` | idem (rendu prouvé) |
| Import stock → mémathèque | non nécessaire pour l'inventaire ; 341 médias déjà présents |
| `taskflow`, `code_agent`, `aider_edit` | coderr **down** ; pc_app non sollicité |
| Rendu 16:9 | aucun export horizontal lancé |
| Whisper local intégré au studio | binaire et modèle présents, mais `WHISPER_MODEL` non configuré ; exécution directe testée et transcription de qualité insuffisante |
| Kokoro | moteur absent |
| OpenMontage outils `available` | 41 outils déclarés disponibles mais **aucun exécuté** (dépendances Python non validées une par une) |

---

## 13. Conclusion et ce que je propose pour la Phase 2

**Ce qui est solide et réutilisable tel quel** : Remotion 4.0.539 + `render.ts`,
Piper (14 voix), Pexels + Unsplash, `ffmpeg/ffprobe` 9.1, `video_verify` (ffprobe +
SHA-256), `video_brief`/`pipeline plan` (script + scènes + métadonnées), le moteur v2
`pipeline2.ts` (durées mesurées, dérive, contrôles, cache, recettes).

**Ce qui doit être réparé ou remplacé avant d'écrire des recettes** :

1. **Musique/effets** : aucun fournisseur fiable → décider entre (a) réparer les clés
   Pixabay/Freesound, (b) constituer une bibliothèque locale licenciée, (c) supprimer
   l'étape musique des recettes. Ne pas laisser un `skipped` silencieux.
2. **ASR** : configurer `WHISPER_MODEL`/`WHISPER_CLI` vers les fichiers déjà présents,
   puis mesurer la fidélité sur une phrase de référence avant d'autoriser la vérification
   automatique du texte parlé.
3. **Vision** : la réponse actuelle ne juge ni lisibilité ni cadrage ; il faudra une
   consigne structurée (JSON) et probablement un meilleur modèle pour la Phase 4.
4. **OpenMontage** : choisir **une** copie de référence et n'exposer que les 41 outils
   réellement disponibles.
5. **Doublons** : décider quelle entrée vidéo reste (`video_make` ?) et déprécier les autres.

**Ce que je ne touche pas sans validation** : `pipeline.ts`, `server.ts`, le flux v1, les
recettes existantes. La Phase 1 n'a modifié aucun code applicatif ; seuls ont été créés
`INVENTAIRE.md`, le script de sonde `youtube/youtube_clipper/scripts/gw_probe.py` et les
artefacts de preuve dans `shared/video/inventaire/`.

---

## Annexe — commandes et sorties brutes utilisées

```
GET  :3000/api/health            → status ok
POST :3000/api/exports           → job 6b63052a4f41
GET  :3000/api/exports/6b63052a4f41
     → done, 1080x1920, 13.5s, 405 frames, h264, 766789 o, has_audio false
     → E:\my full app\youtube\youtube_clipper\exports\inventaire-probe-vertical.mp4

ffmpeg -vf "select=eq(n\,30)+eq(n\,150)+eq(n\,330)" -fps_mode passthrough
     → shared/video/inventaire/probe-01..03.png

POST :3000/api/tts/generate      → job edc2b7fba831
GET  :3000/api/jobs/edc2b7fba831 → done, 4.899410430839002 s, 22050 Hz, piper, 4 cues

POST :3000/api/stock/search      → pexels 4 items / unsplash 2 / pixabay 0 / freesound 0
                                   nasa 0 / archive 2 (audio, contenu non filtre)

POST :8000/tools/run {video_verify} → 1080x1920 · 13.5s · h264 · audio ABSENT · 748 Ko
                                      SHA-256 15d003c9…2dd
POST :8000/tools/run {vision_analyze} → « Ce que personne ne te dit est lisible. » (4.99 s)
POST :8000/tools/run {web_search}     → 7 sources, wikipedia (17.59 s)
POST :8000/tools/run {jina_read}      → markdown réel (3.38 s)
POST :8000/tools/run {deep_research}  → échec 62.13 s, 0 source
POST :8000/tools/run {transcribe}     → OK 1.68 s, texte haché (faux)
POST :8000/tools/run {video_brief}    → job 5c8c4059751d, script 329 car., durées « [?] »
POST :8000/tools/run {video_pipeline plan} → job 4ebaf67f15f5, 2 scènes (8.58 s)

cd youtube/_tools/openmontage
python -c "registry.discover(); registry.capability_catalog()"
     → 164 outils / 27 capacités : 41 available, 4 degraded, 119 unavailable

cd youtube/youtube_clipper
python scripts/gw_probe.py web|transcribe   (sonde utilisée pour les appels ci-dessus)
```

Artefacts sur disque : `exports/inventaire-probe-vertical.mp4`,
`shared/video/inventaire/probe-01/02/03.png`, `shared/video/inventaire/scene-01.wav`,
`shared/video/frames/inventaire-frame-gw.png`,
`youtube/youtube_clipper/projects/cafe-229e93/{projet.json,audio/scene-0*.wav}`.
