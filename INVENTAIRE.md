# INVENTORY — Phase 1 (actual state, measured on 2026-12-10)

> **Scope**: what *actually exists as executable* in the repository to produce a
> professional-quality video, recipe-driven.
> **Method**: each "tested OK" line corresponds to a real call executed today
> (December 10, 2026) or to an artifact on disk verified (ffprobe, SHA-256, size).
> Reading code is **not** a test: capabilities spotted but not executed are
> marked ⬜.
> No API key is displayed: keys are designated as "configured", "absent" or
> "dummy".

State legend:

| Symbol | Meaning |
|---|---|
| ✅ | tested OK today, real proof attached |
| ⚠️ | partially working / result unusable as-is |
| ❌ | broken: called, error or empty result observed |
| ⬜ | present in the code, **not executed** in this phase |

Services at the time of the test (`GET :8000/status`): `pc_app` up, `youtube_clipper` up,
`edit_pdf` up, `coderr` **down**, `llm_engine` up (404 on the queried route).
Studio: `GET :3000/api/health` → `{"status":"ok","pipeline_editorial":true,"pipeline_reference_context":true,"groq_configured":false,"web_dist":true}`.

---

## 1. Render engine (Remotion)

| Capability | Path | How to call it | State | Proof (today) | Recipes |
|---|---|---|---|---|---|
| Remotion MP4 render | `youtube/youtube_clipper/server-node/render.ts` | `POST :3000/api/exports {project,name}` → `GET /api/exports/:jobId` | ✅ | job `6b63052a4f41`: 1080×1920, 13.5 s, 405 frames, h264, 766,789 bytes, 138 s compute | all |
| 9:16 composition | `web/src/remotion/QuoteCinematic.tsx` (`quote-cinematic`) | via project `model.id = quote_cinematic` | ✅ | same job as above | tiktok_reel, promo_produit, citation |
| 16:9 composition | `web/src/remotion/QuoteCinematic.tsx` (`quote-horizontal`) | `model.id = quote_horizontal` | ⬜ | no 16:9 export launched today | mini_documentaire, faceless_long, explicatif |
| Legacy vertical composition | `web/src/remotion/QuoteVertical.tsx` (`quote-vertical`) | refused by the gateway (`video_studio.py`) | ⬜ | refusal documented gateway-side, not replayed | — |
| Still image | `render.ts` (still function), route `GET /api/pipeline/:jobId/thumbnail` | pipeline job thumbnail route | ⬜ | route not called; instead 3 images extracted with ffmpeg (proofs below) | all (visual check) |
| Control images | no dedicated route | `ffmpeg -vf select=eq(n\,30)+... -fps_mode passthrough` | ✅ | `shared/video/inventaire/probe-01/02/03.png` (189,722 / 136,855 / 118,576 bytes) | all |
| Effects (25) | `web/src/remotion/effects/` + `GET /api/studio/effects` | project `effects` field | ✅ (API) | 25 entries returned, 7 categories | tiktok_reel, promo_produit |
| CSS transitions | `web/src/remotion/transitions.ts` | `scene.transition` | ✅ (API/project) | catalog read, no dependency added | all |
| Local fonts | `web/public/fonts/` (12 .ttf) | `theme.fontFamily` | ✅ | 12 files present (Anton, Archivo Black, Inter, Playfair, Space Grotesk, Arabic Noto) | all |
| Style catalog | `GET /api/styles/meta`, `video_styles` | `video_style_apply` | ⚠️ | 99 styles / 15 categories; `video_style_apply` with a fake id → HTTP 404 « Style inconnu » (real route, **no** style ever applied successfully) | all |
| Project templates | `GET /api/library`, `video_templates` | `video_template {id}` | ✅ | 8 templates: 4 quote/narration (3 in 9:16, 1 in 16:9) + 4 motion | citation, promo_produit |
| LLM-written composition | — | — | ❌ | `video_write_composition` only writes a **text** file `shared/video/projects/<slug>/composition.txt`. No per-scene Remotion composition exists. | Phase 4 |

**What this means**: rendering is reliable and fast (13.5 s → 138 s), but the
*visual content* is frozen in 3 generic compositions. The "LLM-written video"
(Phase 4) has no support today.

---

## 2. Voice, subtitles, alignment

| Capability | Path | How to call it | State | Proof | Recipes |
|---|---|---|---|---|---|
| Local Piper TTS | `server-node/tts.ts` | `POST :3000/api/tts/generate {text,voice_id,speed}` | ✅ | job `edc2b7fba831`: 4.899410 s, 22,050 Hz, `engine:"piper"`, 4 cues, `media://788dddbe…` | all |
| Installed voices | `models/piper/` + `GET /api/tts/status` | `video_tts {action:"voices"}` | ✅ | 14 voices ready (ar, de, en×2, es, fr×2, it, ja, ko, nl, pt, ru, zh); catalog of 180 | all |
| French voices | — | `voice_id: fr_FR-siwis-medium` / `fr_FR-tom-medium` | ✅ | siwis used in the job above | all |
| Kokoro | `server-node/kokoro_tts.py` | `engine: kokoro` | ❌ | `{"available":false,"reason":"Moteur Python Kokoro ou script local de synthese indisponible."}` | — |
| Word-level alignment | `server-node/alignment.ts` (+ `captions.ts`) | returned in the TTS job's `cues` | ⚠️ | The studio still returns `local_backend.available:false` and therefore falls back to energy-based alignment; the method is not exposed in the TTS response. | tiktok_reel (word-by-word subtitles) |
| Local ASR whisper.cpp | `server-node/asr.ts` | `asr_provider: local` | ⚠️ | The binary `models/whisper/whisper-cli.exe` exists (v1.9.6), as does `models/ggml-base.bin` (147,951,465 bytes). Direct run on `shared/video/inventaire/scene-01.wav`: timestamped JSON, `exit=0`. But `GET :3000/api/settings` returns `local_backend.available:false` because `WHISPER_MODEL` is not configured; the direct transcription is heavily distorted and does not yet pass a fidelity check. | mini_documentaire (speech check) |
| Groq ASR | `asr.ts` | `asr_provider: groq` | ❌ | `key_configured:false`, `groq_configured:false`; all 3 providers return `available:false` | — |
| Gateway transcription | gateway `transcribe` tool | `POST /tools/run {name:"transcribe",args:{file}}` | ⚠️ | OK in 1.68 s but **wrong** output: « Trois erreurs G. A-t-il-t-sans-che-votre-caf ? … » (chopped syllables). Unusable for checking a script. | mini_documentaire |
| SRT / burned-in subtitles | `captions.ts`, `montage.ts` (burn-in) | `delivery.srtFromProject`, `montage` | ⬜ | not replayed this session; traced in `pipeline.ts` v1 | tiktok_reel, faceless_long |

**Hard consequence**: local ASR is executable but not yet reliable nor wired
into the studio configuration. We therefore cannot prove that the voice speaks
the script exactly. The only currently usable check is the **measured
duration** (done in v2) and, later, a vision model over the images.

---

## 3. Visual material and music (connectors)

| Capability | Path | How to call it | State | Proof | Recipes |
|---|---|---|---|---|---|
| Pexels video | `server-node/stock.ts` | `POST /api/stock/search {query,kind:"video"}` | ✅ | "coffee pouring" → 4 Pexels videos, license "Pexels License", direct MP4 URLs | tiktok_reel, promo_produit, explicatif |
| Pexels photo | same | `kind:"photo"` | ✅ | "coffee beans" → 2 photos | all |
| Unsplash photo | same | `source:"unsplash"` | ✅ | "coffee" → 2 photos, Unsplash license | all |
| Pixabay | same | `source:"pixabay"` | ❌ | 0 results; the stored key is a dummy test value (`…activated-by-agent`) | — |
| Freesound (effects) | same | `source:"freesound"` | ❌ | 0 results for `whoosh` and `ambient` | tiktok_reel (whoosh) |
| NASA | same | `source:"nasa"` | ❌ | 0 results for "mars" and "nebula" (kind `photo` and `space`) | mini_documentaire (space) |
| Archive.org | same | `source:"archive"` | ⚠️ | audio: 2 results; video: 0. The 2 returned audios are "The Death of Free Speech ZOG" and "Nick Fuentes' Historic Speech" → **no curation**, editorial danger | mini_documentaire (archives) |
| Wikimedia Commons (fallback) | `stock.ts` | automatic if the others fail | ⚠️ | music "ambient piano" → Commons only; "whoosh" → dictionary **pronunciations**, not effects | all (music) |
| Import into the media library | `video_media {action:"import"}`, `provenance` | `POST /api/stock/import` | ⬜ | not executed; the media library already contains 341 licensed media | all |
| Media library | `GET /api/media`, `video_media` | `video_media {action:"list"}` | ✅ | 341 media (audio/video/photo) with license + source | all |

**Summary**: *image/video* material rests on **Pexels + Unsplash**. **Music and
sound effects have no reliable provider** — Commons returns irrelevant noise.
The `mini_documentaire` recipe cannot rely on Archive.org without a filter.

---

## 4. FFmpeg / editing / mixing

| Capability | Path | How to call it | State | Proof | Recipes |
|---|---|---|---|---|---|
| ffmpeg | `C:\ffmpeg\bin` | CLI | ✅ | `ffmpeg version 9.1-full_build-www.gyan.dev` | all |
| ffprobe | same | CLI | ✅ | `ffprobe version 9.1-full_build`; duration/codec/audio read on 5 MP4s | all |
| Audio normalization | `render.ts` (`-14 LUFS` loudnorm) | render option | ⬜ | code read, **no normalized audio render measured** today | all |
| EDL / concat timeline | `server-node/montage.ts` | `video_montage {clips}` | ⬜ | argument validation only (`clips` missing → explicit message) | faceless_long, mini_documentaire |
| Silence cutting | OpenMontage `silence_cutter` (available) | Python CLI | ⬜ | capability `available` in the registry, not executed | tiktok_reel |
| Chapter concat | `gateway/agent/video_cashcow`, `video_stitch` (OM) | `video_cashcow` | ⚠️ | 4 cashcow MP4s on disk (08:07→08:47), **none after 08:47**: the series stops, unexplained | faceless_long |
| Tooling trap | — | — | ❌ | `ffmpeg -vsync` **no longer** exists in 9.1: « Unrecognized option 'vsync' » → use `-fps_mode passthrough` | future scripts |

The 4 cashcow MP4s present (ffprobe proof of the 1st): `test-cashcow-top10-10min-01-b38aa6f8e3.mp4`
→ 1920×1080, h264, 144.733 s video / 144.8 s container, 4,342 frames, audio **aac**
6,786 frames, 93,432 KB. These are real long videos with an audio track.

---

## 5. Gateway "video" tools (`POST :8000/tools/run`)

| Tool | Real route | State | Proof | Recipes |
|---|---|---|---|---|
| `video_models` | studio `/api/studio/models` | ✅ | « quote_cinematic, quote_horizontal. quote_vertical refusée. ffprobe oui ; ffmpeg oui. » | all |
| `video_templates` | `/api/library` | ✅ | 8 templates listed | all |
| `video_template` | `/api/library/:id` | ✅ | detail returned | citation, promo_produit |
| `video_styles` | studio styles | ✅ | 99 styles, 15 categories; "vintage" → `vintage-collage` | all |
| `video_style_apply` | studio styles | ⚠️ | unknown id → clean 404; success not tested | all |
| `video_tts` | `/api/tts/*` | ✅ | 14 voices ready | all |
| `video_stock` | `/api/sources` | ✅ | 6 providers, 5 with key, archive without key | all |
| `video_media` | `/api/media` | ✅ | 341 media | all |
| `video_list_assets` | exports + `shared/video` | ✅ | 7+ videos listed with sizes | all |
| `video_verify` | ffprobe + SHA-256 | ✅ | 1080×1920 · 13.5 s · h264 · no audio · 748 KB · SHA-256 `15d003c9…2dd` | all (exit gate) |
| `video_frame` | ffmpeg | ✅ | PNG extracted at 5.00 s (133 KB) | all |
| `video_brief` | `/api/pipeline/plan` | ✅ | 6.44 s, job `5c8c4059751d`: title, description, 5 hashtags, hook, CTA, 329-char script, 3 scenes + keywords | all |
| `video_pipeline` (`action:plan`) | `/api/pipeline/plan` | ✅ | 8.58 s, job `4ebaf67f15f5`, 2 scenes | tiktok_reel |
| `video_pipeline` (`action:run`) | `/api/pipeline/run` | ⬜ | not relaunched (render proven by `/api/exports`) | tiktok_reel |
| `video_render` | project + Remotion | ⬜ | argument validation only (`keyword` required) — render proven elsewhere | citation |
| `video_montage` | `montage.ts` | ⬜ | argument validation only | faceless_long |
| `video_produce` | pipeline + folder + ffprobe + SHA | ⬜ | earlier proof: `runtime/proofs/video_pro_proof.json` (2026-12-02), not replayed | tiktok_reel |
| `video_make` | `video_produce` then `pipeline` fallback | ⬜ | same | tiktok_reel |
| `video_cashcow` | chapters + concat | ⚠️ | 4 real MP4s on disk (see §4), unexplained series stop | faceless_long, mini_documentaire |
| `video_research` | pc_app + cloud LLM | ❌ | timeout after 90 s (no answer) | mini_documentaire |
| `video_revise` | existing project | ⬜ | not executed | all |
| `video_create_project` | project from slogan | ⬜ | not executed | citation |
| `video_write_composition` | `shared/video/projects/<slug>/composition.txt` | ⚠️ | by design: a **text note**, not a Remotion composition | Phase 4 |

**Real trap encountered**: a `topic` containing a duration > 180 s ("le café filtre en
4 minutes") makes `video_brief` fail with HTTP 422 — `requestedDuration()` in
`server-node/pipeline_editorial.ts:43` refuses any duration > 180 s. This is not a bug,
it is a **format constraint** to know before writing a brief.

**Other observation**: the plan returned by `video_brief` shows scene durations as
`[?]` — the plan contains no per-scene duration. Impossible to announce a timing
before voice synthesis.

---

## 6. Search, web reading, vision

| Capability | Path | How to call it | State | Proof | Recipes |
|---|---|---|---|---|---|
| Web search | gateway `web_search` | `/tools/run {name:"web_search"}` | ⚠️ | 17.59 s, 7 sources… **all Wikipedia** (« Recherche via wikipedia »). No general-purpose engine. | mini_documentaire, explicatif |
| Page reading | `jina_read` | `/tools/run` | ✅ | 3.38 s, real markdown from `fr.wikipedia.org/wiki/Café_filtre`, quota 1/1500 | mini_documentaire |
| Deep research | `deep_research` (pc_app) | `/tools/run` | ❌ | « enquete inv-1796894633623 non terminee apres attente (statut 'running', 0 source(s), aucun rapport final) » after 62.13 s | mini_documentaire |
| Vision via API | `gateway/vision_tool.py` | `vision_analyze {file,question}` | ⚠️ | 4.99 s, answer: « Ce que personne ne te dit est lisible. » — answers the question but does not describe the image; no composition or safe-zone measurement | Phase 4 (quality control) |
| Taskflow | `taskflow` | `/tools/run` | ⬜ | pc_app up, tool not run | — |
| Code agent (coderr) | `code_agent` | `/tools/run` | ⬜ | service **down** in `/status` | Phase 4 (Remotion writing) |
| Aider | `aider_edit` | `/tools/run` | ⬜ | not run | Phase 4 |

Vision ladder (read in `vision_tool.py`): `glm-4v-flash` → Gemini flash. Only
one very short answer was obtained; "composition judge" quality is **not**
demonstrated.

---

## 7. OpenMontage (pipelines + tools + skills)

| Capability | Path | How to call it | State | Proof | Recipes |
|---|---|---|---|---|---|
| Pipelines | `youtube/_tools/openmontage/pipeline_defs/*.yaml` | read + manual orchestration | ⬜ | 13 YAML: animated-explainer, animation, avatar-spokesperson, character-animation, cinematic, clip-factory, documentary-montage, framework-smoke, hybrid, localization-dub, podcast-repurpose, screen-demo, talking-head | mini_documentaire, faceless_long, explicatif |
| Pipeline contract | `documentary-montage.yaml` | — | ✅ (read) | 60 min max, $1.00 budget, 3 revisions/step, 2 resends, `guided` checkpoint, `reference_input: false` | mini_documentaire |
| Tool registry | `tools/tool_registry.py` | `python -c "registry.discover(); registry.capability_catalog()"` | ✅ (inventory) | **164 tools / 27 capabilities: 41 available, 4 degraded, 119 unavailable** | all |
| Useful available tools | registry | Python CLI | ⬜ | `piper_tts`, `tts_selector`, `subtitle_gen`, `remotion_caption_burn`, `audio_mixer`, `audio_enhance`, `audio_probe`, `scene_detect`, `frame_sampler`, `video_understand`, `visual_qa`, `composition_validator`, `clip_search`, `direct_clip_search`, `video_downloader`, `video_stitch`, `video_compose`, `video_trimmer`, `silence_cutter`, `color_grade`, `auto_reframe`, `pixabay_music`, `export_bundle` | all |
| Unavailable tools (extract) | registry | — | ❌ | `elevenlabs_tts`, `azure_tts`, `cartesia_tts`, `fish_audio_tts`, `dashscope_*`, `comfyui_*`, `atlas_*`, `flux_*`, `gemini_omni_*`, `freesound_music`, `bgm_montage_lite` | — |
| Skills | `youtube/_tools/openmontage/skills/` (158 .md) and copy `youtube/youtube_clipper/skills/` (358 files, 277 .md) | read | ✅ (inventory) | 12 pipeline folders (+ 13 YAML), 5 motion-skills folders, 13 remotion-best-practices sub-skills | all |
| OpenMontage Remotion runtime | `youtube/_tools/openmontage/remotion-composer/` | separate node CLI | ⬜ | present (`SCENE_TYPES.md`, `src`, `public`, `package.json`); **not wired** to the studio | Phase 4 |
| OM scene types | `remotion-composer/SCENE_TYPES.md` | — | ✅ (read) | `text_card`, `stat_card`, `callout`, `comparison`, `hero_title`, `terminal_scene`, `anime_scene`, `bar_chart`, `line_chart`, `pie_chart`, `kpi_grid`, `progress_bar` | explicatif, mini_documentaire |
| Skills exposed to the studio | `GET :3000/api/skills` | API | ✅ | **only 7**: remotion-best-practices, remotion-captions, remotion-arabic, motion-skills×4 | — |

**Hard point**: 119 of the 164 OpenMontage tools are unavailable (missing
dependencies or keys). The 41 available ones are enough for TTS, subtitles,
analysis, cutting and assembly — but **not** for generating AI images/videos
(all `*_image`, `*_video` are unavailable).

---

## 8. v2 engine already built (recipes)

| Capability | Path | How to call it | State | Proof | Recipes |
|---|---|---|---|---|---|
| Recipe loading | `server-node/recettes.ts` | `loadRecette("tiktok")` | ✅ | `scripts/recette_check.ts`: 15–60 s, 3–6 scenes, 2 words/s, hook ≤ 6 words / 3 s, drift 0.1, 3 attempts, gap ≤ 0.1; 30 s → 4 scenes / 60 words | all |
| Dependency-free YAML parsing | `recettes.ts` (homemade subset) | — | ✅ | `parseRecipeYaml` validated by the script above | all |
| Full v2 pipeline | `server-node/pipeline2.ts` | `scripts/pipeline2_test_cafe.ts` / `pipeline2_cli.ts` | ✅ | job `cafe-229e93`: 4 scenes, 61 words, 8.695873 + 8.626213 + 6.780227 + 4.562721 = 28.665 s, drift 4.5%, 3 attempts, `status:"done"`, 3 checks OK | tiktok_reel |
| **Measured** durations | `pipeline2.ts:400` (`ffprobeDuration`) | — | ✅ | WAV 383,532 / 380,460 / 299,052 / 201,260 bytes, durations above | all |
| Step replay | `pipeline2_cli.ts --job … --step storyboard` | CLI | ✅ | `projet.json` revalidated without re-synthesis (cache) | all |
| Elision repair | `repairElisions` | internal | ✅ | `scripts/elisions_check.ts` = 10/10 | all |
| TTS non-determinism | `scripts/tts_probe.ts` | CLI | ✅ | same text: 9.613 s then 10.124 s (±16% between texts) | all |
| v2 HTTP API | — | — | ❌ | `pipeline2.ts` is **not** imported by any file of `server.ts`: CLI only | — |
| Old v1 pipeline | `server-node/pipeline.ts` | `video_pipeline`, `video_brief` | ⚠️ | works, but **estimates** durations (`pipeline.ts:843` `estimated = target - 0.6` then `Math.round(estimated)`) instead of measuring | — |

---

## 9. Duplicates

1. **Two video engines**: `pipeline.ts` (v1, ~1,700 lines, estimated durations,
   exposed over HTTP) and `pipeline2.ts` (v2, measured durations, CLI only).
   They share neither the project format nor the recipe concept.
2. **Two copies of OpenMontage**: `youtube/_tools/openmontage/` (full
   reference, 158 skills, 164 tools) and `youtube/youtube_clipper/skills/montage/`
   (imported copy, 13 `pipeline_defs` + skills). Any fix must be made twice or
   pointed to a single source.
3. **Three "make a video" entries**: `video_pipeline`, `video_produce`/`video_make`,
   `video_cashcow`. Overlapping descriptions, different behaviors.
4. **Two subtitle paths**: `alignment.ts` + `captions.ts` (studio) and
   `subtitle_gen` + `remotion_caption_burn` (OpenMontage).
5. **Two Piper TTS**: `server-node/tts.ts` (studio, used) and `piper_tts`
   (OpenMontage, available, never called).
6. **Three visual catalogs**: 99 "styles" (Lemo-Opuscar), 25 "effects", 8
   "project templates". A user cannot know which one to choose.

---

## 10. Gaps (what does not exist and blocks Phase 2/3)

| Gap | Impact | Current workaround |
|---|---|---|
| LLM-written per-scene Remotion composition | Phase 4 is impossible as-is; `video_write_composition` only writes text | 3 frozen compositions |
| Reusable component library (titles, numbers, cards, charts, geo cards, timelines) | `mini_documentaire` and `explicatif` would all render the same thing | `quote-*` only |
| Reliable ASR | Cannot verify that the voice says the script; word-by-word subtitles not guaranteed | measured duration only |
| Fact-checking with sources kept in the project | `mini_documentaire` cannot prove its claims | `video_brief` keeps sources in the plan, not in `projet.json` |
| Usable music provider | No decent soundtrack; Commons returns noise | music often cut |
| Sound effects (whoosh/impact) | `tiktok_reel` loses its audio transitions | Freesound broken |
| Luminance / framing / safe-zone control | No automatic readability measurement | nothing |
| Loudness measurement in v2 | `render.ts` can normalize, `pipeline2` does not render audio yet | not wired |
| Chapters + concat in v2 | `faceless_long` depends on `video_cashcow` (gateway), not the v2 engine | gateway |
| `mini_documentaire`, `faceless_long`, `explicatif`, `citation`, `promo_produit` recipes | Only `tiktok` exists | — |
| v2 HTTP route | The portal cannot launch a v2 recipe | CLI |

---

## 11. Observed failures (with exact message)

1. **Pixabay**: `source:"pixabay"` → `items: []`. The stored key is the dummy
   value `…activated-by-agent` (test placeholders).
2. **Freesound**: `source:"freesound"` → `items: []` for `whoosh` and `ambient`.
3. **NASA**: 0 results for `mars` (kind `photo` **and** `space`).
4. **Archive.org**: video 0 results; audio 2 editorially unacceptable results
   (extremist content) with no filter.
5. **ASR**: the studio reports `local_backend.available:false` as long as
   `WHISPER_MODEL` is not configured; the binary and model exist and produce
   timestamped JSON on a direct run, but the obtained text is chopped. The
   Groq provider has no key.
6. **`deep_research`**: failure after 62.13 s, 0 sources, status `running`
   (investigation not finished).
7. **`video_research`**: timeout at 90 s, no answer.
8. **`video_cashcow`**: series of 4 renders (08:07→08:47) then nothing — cause
   undetermined.
9. **`ffmpeg -vsync`**: option removed in 9.1 → « Unrecognized option 'vsync' »
   (use `-fps_mode`).
10. **`video_brief`**: 422 if the topic contains a duration > 180 s
    (`pipeline_editorial.ts:43`).
11. **`video_style_apply`**: 404 on unknown id (correct behavior); no success
    test.
12. **`video_write_composition`**: only writes a text file — creates no
    composition.
13. **OpenMontage**: 119/164 tools unavailable; all AI image/video generators
    are out of service.
14. **`quote_vertical`**: refused by the gateway (legacy v1).

---

## 12. Not tested (and why)

| Capability | Reason |
|---|---|
| `video_produce`, `video_make`, `video_cashcow` | long renders (2 min → 2 h); earlier proofs exist (`runtime/proofs/video_pro_proof.json`, 4 cashcow MP4s), but not replayed today |
| `video_render`, `video_montage`, `video_create_project`, `video_revise` | argument validation only; the underlying render is proven by `/api/exports` |
| `video_pipeline action=run` | same (render proven) |
| Stock import → media library | not needed for the inventory; 341 media already present |
| `taskflow`, `code_agent`, `aider_edit` | coderr **down**; pc_app not called |
| 16:9 render | no horizontal export launched |
| Whisper integrated into the studio | binary and model present, but `WHISPER_MODEL` not configured; direct execution tested and transcription of insufficient quality |
| Kokoro | engine absent |
| OpenMontage `available` tools | 41 tools declared available but **none executed** (Python dependencies not validated one by one) |

---

## 13. Conclusion and what I propose for Phase 2

**Solid and reusable as-is**: Remotion 4.0.539 + `render.ts`, Piper (14 voices),
Pexels + Unsplash, `ffmpeg/ffprobe` 9.1, `video_verify` (ffprobe + SHA-256),
`video_brief`/`pipeline plan` (script + scenes + metadata), the v2 engine
`pipeline2.ts` (measured durations, drift, checks, cache, recipes).

**What must be repaired or replaced before writing recipes**:

1. **Music/effects**: no reliable provider → choose between (a) fixing the
   Pixabay/Freesound keys, (b) building a licensed local library, (c) removing
   the music step from the recipes. Do not leave a silent `skipped`.
2. **ASR**: configure `WHISPER_MODEL`/`WHISPER_CLI` toward the already present
   files, then measure fidelity on a reference sentence before allowing
   automatic verification of the spoken text.
3. **Vision**: the current answer judges neither readability nor framing; a
   structured (JSON) instruction and probably a better model will be needed for
   Phase 4.
4. **OpenMontage**: pick **one** reference copy and expose only the 41 actually
   available tools.
5. **Duplicates**: decide which video entry remains (`video_make`?) and
   deprecate the others.

**What I will not touch without validation**: `pipeline.ts`, `server.ts`, the
v1 flow, the existing recipes. Phase 1 modified no application code; only
`INVENTAIRE.md`, the probe script `youtube/youtube_clipper/scripts/gw_probe.py`
and the proof artifacts in `shared/video/inventaire/` were created.

---

## Appendix — commands and raw outputs used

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
POST :8000/tools/run {jina_read}      → real markdown (3.38 s)
POST :8000/tools/run {deep_research}  → failure 62.13 s, 0 source
POST :8000/tools/run {transcribe}     → OK 1.68 s, chopped text (wrong)
POST :8000/tools/run {video_brief}    → job 5c8c4059751d, 329-char script, durations « [?] »
POST :8000/tools/run {video_pipeline plan} → job 4ebaf67f15f5, 2 scenes (8.58 s)

cd youtube/_tools/openmontage
python -c "registry.discover(); registry.capability_catalog()"
     → 164 outils / 27 capacités : 41 available, 4 degraded, 119 unavailable

cd youtube/youtube_clipper
python scripts/gw_probe.py web|transcribe   (probe used for the calls above)
```

Artifacts on disk: `exports/inventaire-probe-vertical.mp4`,
`shared/video/inventaire/probe-01/02/03.png`, `shared/video/inventaire/scene-01.wav`,
`shared/video/frames/inventaire-frame-gw.png`,
`youtube/youtube_clipper/projects/cafe-229e93/{projet.json,audio/scene-0*.wav}`.
