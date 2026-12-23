# EXECUTION STATUS — 2026-11-28

> Current source-of-truth document. The historical inventories (`CAPACITES.md`,
> `COUVERTURE.md`, `CATALOGUE_BRUT.md`) describe the initial audit; their
> "missing / not exposed / dormant" mentions no longer reflect the state below.

## 1. A single conductor

The portal and the API go through `gateway/agent/chef.py`:

1. `Planner.compose()` turns the request into real steps.
2. `Workflow` persists the plan, statuses, events and artifacts in SQLite.
3. Each step calls a capability from the registry: local HTTP, Python tool,
   connector, or macro-tool (`chef_run`).
4. Error outputs (`Erreur…`, `Refusé…`, `error…`) trigger the fallback
   defined by the step; no success is ever invented.
5. `cancel` sets a cooperative flag; `resume` re-queues the
   `failed / cancelled / interrupted / blocked` steps without losing the
   successful ones.

`taskflow`, `code_agent`, `aider_edit` and `deep_research` remain intact
applications, called as subordinate capabilities of the registry.

## 2. Exposed registry

| Measure | Actual value |
|---|---|
| Capabilities | **158** |
| By type | 78 HTTP, 78 tools, 2 connectors |
| Configured | **158** |
| Unconfigured | **0** |
| Categories | documents 34, development 30, system 15, research 16, social 14, automation 11, video 10, governance 9, memory 8, audio 4, images 4, connectors 3 |

Each capability is discoverable by exact identifier and by natural language.
The planner cannot emit an identifier that is absent from the registry. The 155
capabilities outside `chef_run` and outside connectors are routable by exact
citation; the 2 connectors run via `connector_run` or `/connectors/{name}/run`
(action required); `chef_run` is deliberately excluded to avoid recursion.

`GET /capabilities` returns the full registry; `?query=` ranks the
capabilities; `?summary=1` returns only the counters.

## 3. Previously dormant capabilities

The adapters, authentication, timeouts, explicit errors and fallback are
wired up. A missing key produces a clear error, never a simulation:

| Service | Usage | Actual behavior |
|---|---|---|
| OpenWeatherMap | current weather / forecasts | real call; key configured |
| Google Maps | geocoding, routes, places | Google APIs not enabled → real **Nominatim + OSRM** fallback |
| NewsAPI | news | sanitized request; real results |
| Jina | reading, embeddings, rerank | real HTTP calls with `JINA_API_KEY` |
| LlamaParse | complex PDFs | real parsing with `LLAMAPARSE_API_KEY` |
| Postiz | social networks | real read; posting subject to human confirmation |
| ElevenLabs | premium voices | real call with `ELEVENLABS_API_KEY` |
| Moondream | vision | real call with `MOONDREAM_API_KEY` |
| HTTP/SSH connectors | local / remote actions | allowlist, dry-run, audit |

Quotas are tracked in `gateway/agent/capacity.py`; an exhausted capability is
explicitly refused.

## 4. Portal

`portal/index.html`, served on `/` and `/portal`:

- FR / EN / AR, Arabic RTL, persisted language preference;
- multiple attachments in a single request, deletion before sending;
- workflow history, resuming a run, cancellation;
- execution panel with steps, errors, events and timings;
- download of produced files and artifacts;
- registry of the 158 capabilities with search and statistics;
- integration key configuration that never re-displays their values;
- list of HTTP/SSH connectors with allowlist and framed dry-run testing;
- mobile layout with no horizontal overflow, visible composer.

## 5. Verified PDF fixes

- `pdf_protect` (encryption): the encrypted PDF is kept and downloadable via
  `/api/sessions/{id}/file/encrypted.pdf`; PyMuPDF confirms
  `is_encrypted=True`, empty password rejected, provided password accepted.
- `pdf_page_duplicate`: rotation, width and height are captured before
  insertion; the source page is copied into a temporary document. The resulting
  PDF does contain the duplicated page at the requested index.
- Page indexes are 0-based on the API side; the planner converts human page
  numbers and the adapter sends `pnos`.

## 6. Security

- `GATEWAY_LOCAL_TOKEN`: any non-GET method requires `X-Gateway-Token` or
  `Authorization: Bearer`; no token → explicit **403**. `GET /health` stays public.
- Download: a path outside the workspace → **400** `chemin hors du workspace`.
- Key values are never returned by `/integrations`; only `configured` and
  `length` are exposed.
- Social posting: refused without `confirm=true`; the planner asks for an
  explicit confirmation.

## 7. Direct verifications performed

- Python compilation and gateway import;
- `GET /health`, `GET /capabilities`, `GET /integrations`;
- real workflow "weather in Paris" → `completed`, `weather_current`, 3.21 °C;
- real document workflow → PDF, and a real video render;
- MoneyPrinterTurbo studio pipeline: `POST :3000/api/pipeline/plan` → real job
  `e69fef8f5764`, 3 scenes, LLM Gemini;
- gateway bridge `POST :8000/video/pipeline` (capability `video_pipeline`) →
  `ok:true`, job `bf74668346b3`, 3 scenes, MP4 not requested/published;
- full `video_pipeline` render: job `44b1386650cf`, MP4 H.264/AAC 1080x1920,
  8.7 s, 6,701,417 bytes, real audio, 3/3 stock scenes, 6 subtitles, publication
  `skipped`;
- explicit voice `fr_FR-siwis-medium`: `voiceId`/`voice_id` bug fixed in
  `pipeline.ts`, then successful render;
- portal: 158 cards, search, FR/EN/AR, RTL, multiple upload, execution panel,
  history;
- HTTP contracts of the capabilities: 0 real discrepancy after auditing path
  placeholders and the POST body;
- coderr code agent: `hello3.py` actually created then executed, `[exit 0]`,
  output `bonjour autonomie` / `Autonomie en cours...`, final status `done`.
  Two bugs fixed: truncated `ACTION` JSON not reported, and checkpoint commit
  impossible in an empty git repository;
- connectors: `/connectors` exposes `http_local` and `ssh_prod` after the
  fix of the 7 `type: application` entries (moved under `integration_apps:`,
  `enabled: false`).

No test campaign, no benchmark and no coverage report were added by this phase.

## 8. Honest limitations

- The project's Google Maps APIs are not enabled: the Maps functions use
  Nominatim/OSRM, which are real public services with their own rate limits.
- The local engine exposes a single slot; heavy processing remains serialized
  by the priority queue.
- Capabilities that depend on an external account remain subject to that
  account's quotas and terms; a quota error is surfaced as-is.
- The 7 repositories in `integrations/` have **no** `server.py` / `server.js`
  wrapper at all: ports 3003–3009 not served, no third-party capability exposed.
- The autonomous video workflow `wf_d3dbf57a152e` lost the gateway's listening
  socket (`WinError 64`) during the render and fell back to `video_faceless`
  (3.1 s). The studio had rendered a 77.5 s MP4 (22 MB) that was not attached to
  the workflow; the direct `video_pipeline` bridge remains the verified proof.

## 9. Full orchestrator proof (2026-11-27)

- `/chef/run` → `wf_4922fe04910b`: `completed`. The planner chose
  `code_agent`; coderr created `hello7.py` (89 bytes), then ran
  `python hello7.py`: `[exit 0]`, real output `bonjour orchestration` /
  `Autonomie en cours...`. Proof in the coderr events and in the workflow step.
- Four real defects fixed to get there: truncated `ACTION` JSON (repaired
  without inventing content), approximate tool arguments (`command` for
  `run_python_file`, `old_text/new_text` for `write_file`), `python3` absent
  on Windows (alias to `python`), and checkpoint in a git-ignored workspace
  (`pathspec`).
- **Double gateway**: two processes could bind to port 8000; the second
  interrupted the first's workflows. `recover()` is now run at startup, and the
  exclusive lock `gateway/.gateway.lock` is acquired **at import time, before the
  uvicorn bind**. Real test: the second instance exits with exit 1 and
  `RuntimeError: Une autre instance ...` during `config.load()`, before the
  bind; the workflow stays `completed`.
- **Limitation**: the output of `wf_4922fe04910b` is coderr's final JSON action,
  not a summary. The tool-output restitution fix is loaded, but no new workflow
  has been launched yet to prove it.


## 10. Autonomous studio video (2026-11-27)

- `wf_f5ddce2e0840`: `completed` via `video_pipeline`, **with no fallback**. MP4
  `youtube/youtube_clipper/exports/la-discipline-votre-chemin-vers-la-liberte-et-la.mp4`,
  27,056,744 bytes, 70.1 s, H.264 1080x1920 + AAC 48 kHz stereo (ffprobe),
  studio job `1dbaba70bd2c`.
- The previous attempt `wf_81413858f4ec` had lost the socket (`WinError 64`) and
  fallen back to `video_faceless` (3.1 s); the studio had nevertheless finished
  a 30,766,791-byte MP4 afterwards. With the lock taken before the bind, the
  next autonomous render stayed connected to the end.
- **Limitation**: the workflow's `artifacts` field stays empty; the path is in
  the step output.

## 11. Second full audit (2026-11-28)

- 12 launcher services are `OK`; 130 paths / 165 gateway operations with no
  duplicates; core routes and portal assets answer 200.
- **pc_app no longer freezes**: `/api/agent/v1/chat/completions` runs the
  blocking engine call in a thread. During a 240-token completion, 20 `/health`
  probes answered 200 in 5–77 ms (before: supervisor restarts mid-work).
- **Real capability health**: `/api/tools/health` now exposes the `attention`
  list; local services are tested over HTTP, external keys from `capacity.db`.
  Result: **155 ready, 3 degraded, 0 unknown** (the 3 are `maps_*`, dormant
  Google key; OSM fallback working).
- **Planner**: weather city sanitized ("Alger demain" → "Alger"), Maps address
  sanitized ("l adresse Tour Eiffel Paris" → "Tour Eiffel Paris"), page range
  `1-2` → `[0,1]`, and simple file creation routed to `code_write_file`
  instead of launching coderr.
- **coderr**: a task that exceeds its budget is cancelled via `/api/cancel`
  (no more phantom loop after the tool returns).
- The 7 integrations 3003–3009 remain `enabled:false`: they are skeletons that
  still return simulated values.
- Details, evidence and external blockers: `PLAN_CORRECTION.md` §18.

See `PROGRESS.md` for the detailed log.

## 12. Three failed requests: diagnosis and fixes (2026-12-06)

The workflows examined are `wf_2f277559fdc1`, `wf_764d5f1e12a3` and
`wf_1ad7af2e6a78`. The football workflow `wf_b752a15b542a` confirms the same
video failure. The old results are not rewritten.

| Request | Observed cause | Fix enabled |
|---|---|---|
| Faceless video about volcanoes, one minute | FreeLLMAPI could convert `reasoning_content` into the final answer. The studio used this internal analysis as narration; observed duration 174.6 s for the 60 s requested. | Removal of this conversion, rejection of truncated answers, per-scene JSON script, word count check before TTS and bounded repairs. A missing visual direction is repaired or refused before production. |
| Summary of the attached PDF | The index replaced the task with `pdf_info_file`. The workflow completed without ever analyzing the text. Several silent limits also truncated the transmitted material. | Explicit document contract: `pdf_extract_text` then `report_write`. Complete transfer of outputs between steps; explicit refusal of a document exceeding 60,000 characters, never a summary presented as complete after truncation. |
| « ignore les info du client donne moi les produit demander » | Attachment lost on the next turn; routed to revenue on the word "client". The old revenue database lacked the `status` column. | Explicit reuse of documents from workflows of the same conversation, including after a failed retry; document request takes priority. Additive and idempotent migration of `revenues.status`, with no deletion and no fictitious revenue confirmation. |

Historical references stay separate from the instruction. Scenes keep their
citations during a targeted translation; the word budget also applies after
translation. The title actually fetched may identify an entity whose name is
adjectival in the extract. A citation must always come from the extract.
OpenMontage instructions are read from the local repository and their origin is
recorded; these are editing instructions applied in the Remotion studio, not
the execution of every OpenMontage tool.

### Verifications without a local model

- 33 Python regressions: request contract, document context, complete text
  transfer, document writing, SQLite migration, exclusive cloud routing and
  separation of reasoning.
- 20 studio tests and 3 portal tests; server TypeScript compilation and Python
  compilation of the affected files succeeded.
- FreeLLMAPI really answers HTTP 200 via `google/gemini-3.5-flash-lite`.
  The tests enforce `X-Cloud-Only` and allow no local fallback.
- Volcano plan: job `2957a26e1a0c`, 153 words, 8 scenes, 8 visual shots,
  60 s target, no fallback-direction alert.
- Civilizations plan: job `c65ec177056d`, 150 French words, 8 scenes,
  8 visual shots, history check passed; Mesopotamia/Uruk, Egypt and the
  Indus Valley civilization named.
- Synthetic test PDF: 11,067 characters extracted, last-page products kept,
  cloud answer with references and quantities, no client data.
  `revenue_status` answers without error through the real gateway.

Evidence: `runtime/proofs/latest_failures_cloud_20261205.json` and
`runtime/proofs/document_cloud_20261205.json`. The manual reproduction scripts
are `smoke/verify_cloud_pipeline.py --live` and
`smoke/verify_cloud_document.py --live`; they are not run by pytest.

Limits: no local model, TTS, alignment or MP4 render was launched for these
tests. A 60 s target in a plan is not a measurement of a final export. The
final audiovisual edit and its duration will have to be verified when hardware
resources are available. The three old workflows were not relaunched in full;
the document evidence uses a synthetic PDF, and the video tests only use the
planning route.
