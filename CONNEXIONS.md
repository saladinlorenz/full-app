# CONNEXIONS.md — Real diagnosis of connections (STEP 0)

> Established on 2026-11-22. **Method**: each "test call" line was actually executed
> (curl / urllib) against the running services, and the real output was
> checked. No entry is deduced from a README.
> Active services during the diagnostic: gateway 8000, pc_app 8080, coderr 8787,
> pdfsurgeon 5100, youtube studio 3000, llama engine 8900.
> Loaded model: `Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf` (ctx 8192, 4 threads).

## 0. System tools

| Item | Real state | Proof |
|---|---|---|
| ffmpeg / ffprobe / ffplay | OK — `C:\ffmpeg\bin` (gyan.dev 9.1-full), present in the **user** PATH | `C:\ffmpeg\bin\ffprobe.exe -version` → `ffprobe version 9.1-full_build` |
| **Trap** | A Node process launched **before** the installation does not see ffmpeg. The studio must be restarted after any PATH change. | First render: `spawn ffprobe ENOENT`; after restarting the studio: render OK |
| Python | 3.12.10 — `reportlab 5.0.1`, `cv2 4.10.0`, `PIL 13.0.0`, `pymupdf`, `fpdf` | imports verified |
| Portable Node (studio) | `youtube/_tools/node/node.exe` v22.23.4 | command line of process 3000 |

---

## 1. Master table of capabilities

| # | Capability | App | REAL route / function (file:line) | Real test call performed | Result |
|---|---|---|---|---|---|
| 1 | Model loaded? | pc_app | `GET /api/status` — `pc_app/server.py:1209` | `curl :8080/api/status` | **OK** — `running:true, ready:true, model:Qwen3.5-2B-...,ctx:8192` |
| 2 | Load a model | pc_app | `POST /api/load` — `pc_app/server.py:1231` | `POST {"model":"Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf"}` | **OK** — `running:true, ready:true` (reload 3 s) |
| 3 | List models | pc_app | `GET /api/models` — `server.py:1130` | `curl :8080/api/models` | **OK** — 6 .gguf listed |
| 4 | Unload | pc_app | `POST /api/unload` — `server.py:1382` | not tested (destructive, deliberately) | — |
| 5 | Web search | pc_app | `GET /api/web/search?q=…` — `server.py:1795` | `?q=ain el turk plage` | **OK** — 3 providers (`bing+duckduckgo+wikipedia`), real sources with URL + snippets |
| 6 | Deep research (start) | pc_app | `POST /api/research` — `server.py:1813` | `{"query":"Ain El Turk histoire"}` | **OK** — `id:inv-…, status:running` |
| 7 | Deep research (tracking) | pc_app | `GET /api/research/status` — `server.py:1860` | polling | **OK** — complete state (rounds, sources, report) |
| 8 | Deep research (cancellation) | pc_app | `POST /api/research/cancel` — `server.py:1870` | direct call | **OK** — `{"ok":true}` |
| 9 | Large tasks (taskflow) | pc_app | `POST /api/tasks` — `server.py:1894` + `GET /api/tasks/status` :1943 + `POST /api/tasks/cancel` :1953 | `{"task":"prepare un plan en 3 etapes…"}` | **OK** — `id:task-…, running:true`, state tracked, cancellation OK |
| 10 | PDF text extraction | pc_app | `POST /api/pdf/extract` — `server.py:2262` | 1-page test PDF, body = PDF bytes | **OK** — `chars:49, pages_text:1`, exact text returned |
| 11 | PDF as async job | pc_app | `POST /api/pdf/jobs` :2290, `GET /api/pdf/jobs/{id}` :2317, `DELETE` :2325 | POST then polling | **OK** — `status:done`, 1/1 page, full text |
| 12 | PDF upload + session | pdfsurgeon | `POST /api/upload` — `app.py:414` | `-F file=@_test.pdf` | **OK** — `session`, `csrf`, `pages:1`, `security{}`, `stats{}` |
| 13 | Text/lines of a page | pdfsurgeon | `GET /api/sessions/<sid>/pages/<n>/text` — `app.py:507` | real session | **OK** — lines + bbox + words with confidences |
| 14 | OCR of a page | pdfsurgeon | `POST /api/sessions/<sid>/pages/<n>/ocr` — `app.py:681` | `{"lang":"latin","dpi":200}` | **KO** — `{"error":"name 'abort' is not defined"}` |
| 15 | Download the worked PDF | pdfsurgeon | `GET /api/sessions/<sid>/download` — `app.py:1206` | real session | **KO** — 500, `name 'abort' is not defined` |
| 16 | Merge PDFs | pdfsurgeon | `POST /api/sessions/<sid>/merge` — `app.py:1175` | `-F files=@_test.pdf` | **KO** — `name 'abort' is not defined` |
| 17 | Search in the PDF | pdfsurgeon | `POST /api/sessions/<sid>/find` — `app.py:730` | `{"query":"Test"}` | **KO** — `name 'abort' is not defined` |
| 18 | State / role of the code agent | coderr | `GET /api/status` — `agent/interfaces/http_app.py:135` | `curl :8787/api/status` | **OK** — `status:idle, role:build` + events |
| 19 | Workspace tree | coderr | `GET /api/files` — `http_app.py:140` | direct call | **OK** — `DECISIONS.md PROJECT.md TASKS.md` |
| 20 | Write a file | coderr | `POST /api/tool/run` → `write_file` — `http_app.py:262` → `agent/tools/files.py:84` | `{"tool":"write_file","args":{"path":"_diag_test.txt","content":"hello diag"}}` | **OK** — `Fichier écrit : _diag_test.txt (10 caractères)` |
| 21 | Read a file | coderr | same route → `read_file` (`files.py:74`) | `read_file` | **OK** — `hello diag` |
| 22 | Run a command | coderr | same route → `run_cmd` (`agent/tools/shell.py:86`) | `{"command":"python --version"}` | **OK after confirmation** — `awaiting_confirmation:"cmd : python --version"` then `POST /api/action/confirm` → `[exit 0] Python 3.12.10` |
| 23 | Plan (LLM agent) | coderr | `POST /api/run` — `http_app.py:125` | `{"request":"affiche la liste des fichiers"}` | **OK** — `status:done, result:"Aucun bloc de code détecté."` |
| 24 | Studio: health | youtube | `GET /api/health` — `server.ts:169` | direct call | **OK** — `{"status":"ok","web_dist":true}` |
| 25 | Studio: list projects | youtube | `GET /api/projects` — `server.ts:179` | direct call | **OK** — 2 v2 projects |
| 26 | Studio: read a project | youtube | `GET /api/projects/:name` — `server.ts:202` | `votez-le-numero-1-a-ain-el-turk` | **OK** — complete v2 project |
| 27 | Studio: save a project | youtube | `POST /api/projects` — `server.ts:217` | built project | **OK** |
| 28 | Studio: validate a project | youtube | `POST /api/projects/validate` — `server.ts:235` | built v2 project | **OK** — `{"errors":[],"warnings":[]}` |
| 29 | Studio: available models | youtube | `GET /api/studio/models` — `server.ts:243` | direct call | **OK** — `quote_cinematic` (9:16), `quote_horizontal` (16:9), `quote_vertical` (v1 legacy) |
| 30 | Studio: library | youtube | `GET /api/library` — `server.ts:391` | direct call | **OK** — `citation-cinematique` v2 |
| 31 | Studio: watched folders | youtube | `GET /api/folders` — `server.ts:433` | direct call | **OK** — empty, known limits |
| 32 | Studio: upload a media | youtube | `POST /api/media/upload` — `server.ts:651` | mp4 `type=video/mp4` | **OK** — `id`, `render_url`, `size` |
| 33 | **Studio: video render (export)** | youtube | `POST /api/exports` :670 + `GET /api/exports/{id}` :695 | canonical `quote_cinematic` project | **OK** — `done`, `1080x1920`, **405 frames**, `13.5 s`, `h264`, `766198 o`, real path verified (ffprobe validated) |
| 34 | Studio: render of a `quote_vertical` project | youtube | same | v2 project with `model.id=quote_vertical` | **KO** — `TypeError: p.export is undefined` (`QuoteVertical.tsx:218`) |
| 35 | **Studio: montage (openmontage)** | youtube | `POST /api/montage` :738 + `GET /api/montage/{id}` :770 | EDL with 2 cuts on a media **with audio** | **OK** — `done`, `1080x1920`, 120 frames, `4.1 s`, `h264+aac`, `loudnorm_applied:true` |
| 36 | Studio: montage without source audio | youtube | same | EDL on media **without audio** | **KO** — ffmpeg: `Input contains (near) NaN/+-Inf` (the audio encoder receives a missing track) |
| 37 | Studio: validate an EDL | youtube | `POST /api/montage/validate` — `server.ts:717` | valid EDL | **OK** — `valid:true, duration_seconds:2` |
| 38 | pc_app workspace | pc_app | `GET /api/files` — `server.py:2177` + `GET /api/files/content?name=` :2186 + `POST /api/files/save` :2204 | save then content | **OK** — wrote `bonjour diag` (12 o) then read back identically |
| 39 | Gateway: `jobs` table / `/jobs` routes | gateway | **nonexistent** | `GET /jobs`, `GET /jobs/x` | **MISSING** — 404 (the `jobs` table exists in SQLite, no route exposes it) |
| 40 | Gateway: `web_search` tool | gateway | `_execute_tool_func` — `gateway/server.py:390` | code reading | **SIMULATED** — returns a string `[web_tool] … — results via pc_app API` if the proxy fails; the proxy `POST /web/search` :873 returns `422 Method Not Allowed` |
| 41 | Gateway: PDF/code/video tools | gateway | `gateway/server.py:473-532` | reading + real tests above via the apps | **REAL** (code/video/PDF actually write) except `pdf_ocr`, `pdf_replace_text`, `pdf_merge`: not implemented on the gateway side |

---

## 2. Real traps to handle (observed, not assumed)

### pc_app (port 8080)
- `/api/pdf/extract` and `/api/pdf/jobs`: the `lang` parameter accepts **only** `ar` or `latin`.
  Passing `fr` → `400 "Langue OCR invalide : ar ou latin."` (verified). Use `latin` for French.
- The PDF request body is **raw binary** (`--data-binary`), not multipart.
- `/api/files/save` expects `name` (not `path`) and refuses to overwrite without `overwrite:true` (409).
- `/api/files/content` expects `name` as a query parameter, 2 MB cap.
- `/api/chat` takes a global lock and answers **409** if a generation is running → the agent must not use it; it talks to the engine through the gateway.
- `/api/research` refuses (409) if an investigation is already running; `/api/tasks` likewise for taskflow.
- **Bug fixed during the diagnostic**: the default model was `Qwen_Qwen3-0.6B`; an already running engine on port 8900 was killed then replaced by the remembered model (Gemma reloaded by itself). Fixed in `pc_app/server.py` (`ensure_model_loaded`) and `pc_app/static/app.js` (`ensureReady`).

### pdfsurgeon (port 5100)
- **Blocking bug**: `abort` is **not imported** (`app.py:31` imports only `Flask, jsonify, request, send_file, send_from_directory`) although it is used **36 times**. Every route that validates crashes with `name 'abort' is not defined`: OCR, download, merge, find, annot, security, optimize, page actions, batch… Only routes without validation pass (health, upload, text, info).
- The real CSRF header is **`X-PS-CSRF`** (or the `csrf` field), not `X-CSRF-Token`.
- One session = one working document; `session` + `csrf` required for any mutation.
- Files stored in `%TEMP%\pdfsurgeon_sessions` (never at the project root).

### coderr (port 8787)
- The routes don't take what you'd expect: `/api/files/create` expects `text` (code block), not `path`+`content`; `/api/run` expects `request` (natural language), not `command`.
- The generic tool is `POST /api/tool/run {"tool": …, "args": {…}}` — that's **the one** the orchestrator must use.
- Argument names are those of the Python functions: `run_cmd(command=…)` (not `cmd`), `write_file(path=, content=)`.
- `run_cmd` / `run_powershell` require a **confirmation**: `awaiting_confirmation:"cmd : …"`, then `POST /api/action/confirm {"decision":"approve"}`.
- Calls are **asynchronous**: the immediate response is `status:"running"`; the result is read via `GET /api/status` (`result`, `error`, `events`).

### youtube / studio (port 3000)
- Actual port **3000** (`server.ts:1252`, `DEFAULT_APP_PORT`), not 5173.
- **Usable v2 models**: `quote_cinematic` (9:16) and `quote_horizontal` (16:9). `quote_vertical` is labelled "v1 legacy" in `registry.tsx:72` and **breaks** with a v2 project (`p.export is undefined`). A v2 project intended for vertical must use `quote_cinematic`.
- A valid v2 project requires `version: 2` as a **number** (not the string `"2"`), `model:{id,version}`, `content.scenes[]`, `theme`, `audio`, `variation`, `export`.
- `GET /api/studio/default?model=quote_vertical` **ignores** the parameter and returns `quote_cinematic` (verified).
- `POST /api/exports` is a job: `job_id` then polling `GET /api/exports/{id}` (`status`: running/done/error, `progress` 0→1, `message` « Rendu n/405 »).
- `POST /api/montage` requires an EDL: `cuts[].media` in the form **`media://<id>`**, and `cuts[].out > cuts[].in` (otherwise `valid:false`).
- Montage **requires an input audio track**; a silent media makes ffmpeg fail (`NaN/+-Inf`). A `quote_cinematic` export is silent (`has_audio:false`) → mounting it as-is fails.
- `/api/media/upload` refuses based on MIME type: send `type=video/mp4` explicitly (an `application/octet-stream` is rejected).
- ffmpeg/ffprobe must be in the **studio process** PATH; an already running studio does not see them after installation.

### gateway (port 8000)
- `/jobs` routes **missing** (404) although the `jobs` table exists → to implement (step 3).
- The `/web/search` proxy returns **422 Method Not Allowed** when called with POST → the `web_search` tool must call pc_app directly (`GET /api/web/search?q=`).
- `POST /v1/chat/completions` with `messages: []` used to return 500; fixed to 400.
- The tool loop is indeed **server-side** (no re-call of its own URL); a safety net converts a tool name written in text into a real call, and invalid JSON arguments are repaired.

---

## 3. What's missing for the agent to be really operational

1. **pdfsurgeon**: import `abort` (1 line) → unblocks OCR, download, merge, find, annot, security, optimize, batch. Without it, 9 document capabilities are dead.
2. **gateway**: expose `GET/POST/DELETE /jobs` on the existing table (tracking of long operations: OCR, render, deep research).
3. **gateway**: real `web_search` tool → call `GET :8080/api/web/search?q=…` (the POST proxy is broken).
4. **gateway**: missing PDF tools (`pdf_ocr`, `pdf_replace_text`, `pdf_merge`) → go through pdfsurgeon once `abort` is fixed.
5. **gateway**: video tool → use `quote_cinematic` (never `quote_vertical`) and handle the `exports` job with real polling.
6. **Montage**: guarantee an audio track (add a silent track via ffmpeg) before `POST /api/montage`.

## 4. What already works, really

Web search and deep research (pc_app), taskflow, PDF extraction (pc_app), pc_app files, full coderr (read/write/command/plan), youtube studio (projects, validation, **Remotion render verified by ffprobe**, **montage verified with audio**, media upload, folders, library), gateway (priority queue, RAM, tool journal, `/tools`, `/shared`).

## 5. Honest note

- The video render failed twice at first: (1) `Chrome timed out` on the very first launch (resolved after warming up the Remotion bundle), (2) `spawn ffprobe ENOENT` (resolved by installing ffmpeg and restarting the studio).
- The gateway `/jobs` routes never existed; yet DOCUMENTATION.md advertises them. To fix at step 3.
- Since `quote_vertical` is a v1 composition, everything I had built for the agent around it was wrong; the correct v2 model for vertical is `quote_cinematic`.

---

# Tool contracts (to be respected by the adapters)

> Source of truth = the real gateway registry: `GET :8000/tools` (17 tools).
> Each contract below has been verified by a real call (see §1 and the commits
> `etape0bis.*`). Adapters must NEVER return a simulated value:
> on failure, they return an explicit error text that the LLM can read.

## General rules for all tools

1. **Arguments**: only those of the schema (`additionalProperties: false`). Tolerated
   aliases are normalized before the call (`file|path|filename`, `html|text|content`,
   `query|topic`).
2. **Response**: always an **LLM-readable string** (no unreadable raw JSON,
   no internal temporary path). A success starts with an action verb
   (`Recherche …`, `Vidéo rendue …`, `Fichier écrit …`); a failure starts
   with `Erreur: …` and explains the cause + the possible action.
3. **Paths**: tools that produce files write into `shared/`
   (`shared/pdf`, `shared/video`, `shared/code`, `shared/docs`) and return paths
   **relative to `shared/`**. No path outside `shared/` is accepted for
   writing (confined read/write, `Path.resolve()` check).
4. **Service unavailable**: the error text must name the service and the port
   (e.g. « Studio vidéo indisponible sur http://127.0.0.1:3000 »), never a stack trace.
5. **Long operations**: they go through the `jobs` table rather than a blocking
   call (see §Jobs below).

## Web

### `web_search`
- **Args**: `query` (required).
- **Real**: `GET http://127.0.0.1:8080/api/web/search?q=<query>` — trap: the
  parameter is called **`q`**, not `query`; a POST request to `/api/web/search`
  returns 422. The adapter therefore does a direct GET (it no longer goes through the proxy).
- **Response**: `Recherche '<q>' via <provider> - N source(s).` then one line per
  source: `i. <titre> | <url> | <extrait>`.
- **Error**: `Erreur: 'query' est requis pour web_search.` / `Erreur: service web
  indisponible (<Exception>).`

### `deep_research`
- **Args**: `topic` (required — alias `query` accepted).
- **Real**: `POST /api/research {query, mission}` then polling of
  `GET /api/research/status` (3 s) until `done|error|cancelled` or 180 s max.
  Trap: **409** if an investigation is already running.
- **Response**: `Enquete <id> (<status>) - rapport:\n<first 4000 characters>` or,
  if not finished, `Enquete <id> lancee, statut '<status>' apres attente : N source(s)…`.

## Documents (PDF)

### `pdf_export` — actual PDF creation
- **Args**: `file` (required), `title`, `content`.
- **Real**: writes directly `shared/pdf/<file>.pdf` (reportlab, A4). Outside the gateway
  there is no export route on the apps' side: this is the only creator.
- **Response**: `PDF créé: shared/pdf/<file>.pdf (<N> Ko) — titre: <titre>.`

### `pdf_extract_text`
- **Args**: `file` (required, relative to `shared/`), optional `lang` (`latin` by default, `ar`).
- **Real**: the gateway reads the file then sends **its bytes** to
  `POST :8080/api/pdf/extract?name=…&mode=auto&lang=latin` with
  `Content-Type: application/pdf`. **The request body is the binary PDF,
  never a path**: `pc_app` answers `400 "Ce fichier n'est pas un PDF valide"`
  if you send it JSON containing a path.
- **Trap**: `lang` accepts only **`ar` or `latin`** — `fr` returns
  `400 "Langue OCR invalide : ar ou latin."` Use `latin` for French.
- **Response**: the first 4000 characters of the extracted text, or
  `(aucun texte extractible)`. If `pc_app` is unreachable, a local `pypdf`
  fallback explicitly prefixed `[repli local: pc_app injoignable]` (never silent).
- **Real proof** (2026-11-22): `shared/pdf/bench.pdf` sent as bytes →
  `{"ok":true,"text":"Bench\ntest","chars":10,"pages_text":1}`.

### `pdf_ocr`, `pdf_replace_text`, `pdf_merge`
- **State**: **implemented** by `gateway/tools_pdf.py` against the real PDFSurgeon
  (`:5100`): session + CSRF header `X-PS-CSRF`, multipart upload, result
  copied into `shared/pdf/`. Proofs: OCR confidence 93.4, replacement
  « Test »→« Essai », 2-page merge.

### PDFSurgeon (adapter to write at step 3)
- Chain: `POST /api/upload` (multipart `file`) → `{session, csrf}`;
  then header **`X-PS-CSRF: <csrf>`** on every mutation (the name `X-CSRF-Token`
  is ignored); `GET /api/sessions/<sid>/download` to fetch the final PDF.
- One session = one working document. Files in `%TEMP%\pdfsurgeon_sessions`.

## Files / code

### `code_list_files`, `code_read_file`, `code_write_file`
- **Args**: `path` (+ `content` for writing), relative to `shared/`.
- **Real**: direct disk access, confined to `shared/` (`Path.resolve()` + parent
  check). `code_write_file` creates intermediate directories.
- **Response**: `Fichier écrit: <absolute path> (<N> characters).` /
  the content (4000 chars max) / a `📁`/`📄` list.

### `code_run`
- **State**: **disabled** on purpose (returns an error). To execute code
  you must go through **coderr**.

### coderr (code agent, real routes)
- **Generic tool**: `POST :8787/api/tool/run {"tool": "<name>", "args": {…}}`.
- **Argument names = Python names**: `run_cmd(command=…)`, `write_file(path=, content=)`,
  `read_file(path=)`. Passing `cmd=` returns
  `ERREUR : arguments invalides pour 'run_cmd'`.
- **Asynchronous responses**: the call returns `status:"running"`; the result is read
  via `GET :8787/api/status` (`result`, `error`, `events`).
- **Human confirmation**: `run_cmd`/`run_powershell` return
  `awaiting_confirmation:"cmd : …"` → you must `POST /api/action/confirm
  {"decision":"approve"}` before execution.
- **Traps**: `/api/files/create` expects `text` (code block), not `path`+`content`;
  `/api/run` expects `request` in natural language.

## Video (Remotion studio + openmontage)

### `video_models`
- **Args**: none. **Response**: v2 models + studio state + presence of ffmpeg/ffprobe.

### `video_create_project`
- **Args**: `keyword` (required), `slogan`, `model`, `lines[]`.
- **Models**: **v2 only** — `quote_cinematic` (9:16, 1080×1920, default) and
  `quote_horizontal` (16:9, 1920×1080).
- **Explicit refusal**: `quote_vertical` is a **legacy v1** composition
  (QuoteVertical expects `p.export`/`p.timing`) → error
  `Le modèle 'quote_vertical' est une composition v1 héritée … Utilisez : quote_cinematic, quote_horizontal.`
- **Response**: `Projet vidéo '<slug>' créé (modèle v2 <model>). Appelle maintenant
  video_render …`

### `video_render`
- **Args**: `keyword` (required), `project`, `slogan`, `model`, `lines[]`, `duration`.
- **Real**: `POST :3000/api/projects` (save) → `POST /api/exports`
  (`{project, name, overwrite:true}`) → polling `GET /api/exports/{job_id}` →
  copy of the MP4 into `shared/video/`.
- **Traps**: the project `version` must be the **number `2`** (not `"2"`);
  `POST /api/exports` returns **409** if the name already exists without `overwrite:true`;
  the studio must see **ffprobe** in its PATH (otherwise `spawn ffprobe ENOENT` at the
  end of the render) — `start_all.py` injects it.
- **Response**: `Vidéo rendue par le studio Remotion : shared/video/<slug>.mp4
  (1080x1920, N frames, Ns, N Ko, modèle quote_cinematic). Slogan affiché : …`

### `video_montage` (openmontage)
- **Args**: `clips[]` (required, video paths), `transition_seconds`, `out`.
- **Real**: for each clip → `ffprobe` (audio?) → if missing, add a **silent**
  track with ffmpeg → `POST /api/media/upload` (explicit MIME **`video/mp4`**,
  otherwise « Type de media non autorise ») → EDL `cuts[].media =
  "media://<id>"` with `out > in` → `POST /api/montage/validate` → `POST /api/montage`
  (`{edl, name, overwrite:true}`) → polling `GET /api/montage/{job_id}`.
- **Traps**: without an audio track, ffmpeg fails (`Input contains (near) NaN/+-Inf`) —
  the adapter avoids this; `quote_cinematic` exports are **silent**; an already
  used name returns **409** without `overwrite`.
- **Response**: `Montage rendu : shared/video/<out>.mp4 (WxH, N coupe(s), Ns, N Ko).
  Audio : <fichier>: piste silencieuse ajoutée (Ns) ; <fichier>: audio présent (vérifié ffprobe).`

### `video_list_assets`
- **Args**: none. **Response**: list of MP4s from `studio/exports` + `shared/video`
  with their size (max 20), sorted by date.

## Jobs (long operations) — gateway

| Route | Usage |
|---|---|
| `POST /jobs` | `{"kind":"<runner>","params":{…},"app":"agent"}` → `201` + job `queued` |
| `GET /jobs` | list (`?status=`, `?app=`, `?limit=`) + available `kinds` |
| `GET /jobs/{id}` | full state: `status`, `progress` 0→1, `message`, `result`, `error`, `live` |
| `DELETE /jobs/{id}` or `POST /jobs/{id}/cancel` | real cancellation (asyncio task cancelled) |

- Runners registered today: `sleep` (control), `http_probe` (real HTTP request).
- An unknown `kind` produces `status:"error"` with the list of available runners
  (never a crash). Slow runners (OCR, render, research) will be added at
  step 3.


## Safe connectors (step 5) — `gateway/agent/connectors.py`

Declared in `config.yaml` under `connectors:`. No payment connector:
`type: payment` is refused at declaration; an action classified `money` always
goes to approval and is **never** executed.

- **SSH**: `allowed_commands` is a list of `re.fullmatch` regexes; shell
  operators (`; & | < >` backtick `$(`) are refused unless
  `allow_shell_operators: true`. The key is read from `os.environ[key_env]` at
  call time; it is never returned to the model, never logged,
  never written to memory. `backup_cmd` is executed before any write.
- **HTTP**: `allowed_domains`, `allowed_methods`, `allowed_paths`; secrets
  are declared `Header: "env:NOM_VARIABLE"` and masked (`***`) in responses
  and audit. `backup_url` (GET) is called before any write.
- **Risks × modes**: `read` allowed; `write_reversible` = manual → to be approved,
  semi/auto → executed after backup; `irreversible` → to be approved unless
  `allow_auto_irreversible: true` + auto mode; `money` → always to be approved.
- **Approvals**: table `approvals`, routes `GET /approvals`,
  `POST /approvals/{id}/decide` (`approve`, `reason`, `execute`). A refusal is
  returned to the agent.
- **Audit**: table `audit`, route `GET /audit`; no secret value appears there
  (tested).
- **Server-side restriction (to be done by the admin, not assumed to be in place)**:
  use a dedicated SSH key, a user without rights, an `authorized_keys`
  restricted by `command=`/`from=`/`permitopen`, and an HTTP account with the minimum
  scopes. The application framework does not replace these server restrictions.
### Video studio — routes exposed for the orchestrator (2026-11-22)
ADDITIVE additions in `youtube/youtube_clipper/server.ts` (the nested repo has its
own git; the modules `stock.ts`/`media.ts` existed, their routes did not):

- `GET /api/media` — real media library: `{id, kind, size, licence, source, ref}`.
- `POST /api/stock/search {query, kind, source, limit}` — Pexels/Pixabay/Unsplash
  via the studio's keys (`/api/sources`). Without a key: `items: []` (never simulated).
- `POST /api/stock/import {url, source, title, licence}` — downloads the result
  into the media library and returns `media://<id>`.

Real proofs: `GET /api/media` → 65 media; `stock/search` without key →
`{"items":[]}` with the list of providers and their signup URLs.

### Fixes to the nested `youtube/` repository (working copy of another agent)
The studio no longer started (tsx/esbuild compilation errors):
- `server-node/agent/autopilot.ts`: `const configuredKeys` declared twice in the
  same scope + `import { LearningSystem }` from a nonexistent export → duplicated block
  removed, deferred binding by namespace (the `try/catch` of `recordOutcome`
  logs the absence without blocking).
- `server-node/media-strategy.ts`: `const lowerScript` redeclared identically →
  second declaration removed.
- `server-node/tts.ts`: `isVoiceInstalled` called but lost during refactoring →
  function restored (exact version from HEAD).
- `server-node/agent/autopilot.ts`: accesses `mediaStrategy.learningInfo.*` protected
  with `?.` (the property does not yet exist in `FullStrategy`).
No deletion of their work: only compilation fixes.



---

## FreeLLMAPI — LLM aggregator grafted from allin1-agent (2026-11-23)

- Local service `http://127.0.0.1:3001` (OpenAI-compatible), launched by `start_all.py`.
- **Balancing rule: local = the one that never sleeps.** The llama.cpp engine
  (:8900) is pinned priority 1 in the chain; free providers (kilo keyless,
  ovh keyless, then user keys) serve only as backup or reinforcement.
- Vault: `freellmapi/data/freeapi.db` — **outside git** (.gitignore). **User choice:
  plaintext keys in the local DB** (`PLAIN:` prefix handled by `crypto.decrypt`), no more
  encryption; the protection remains "file never published". One row per key; cooldowns
  and quotas tracked PER key (multiple accounts of the same provider = cumulative quotas).
- Keys ingested on 2026-11-23: google ×4 (accounts), groq ×3 (accounts), openrouter ×1 —
  all validated at the provider. `gemini-2.5-*` removed (obsolete for new
  accounts, official 404) → `gemini-3-flash-preview` / `gemini-3.1-pro-preview` /
  `gemini-3.1-flash-lite-preview`. When google daily quotas drop back, the
  router puts the key in cooldown and falls back to LOCAL (tested in real life).
- Service-wide key: root `.env` (`FREELLM_API_KEY`), never plaintext in the code.
- Roles: `planner` and `summarizer` → `mode: openai` to `:3001/v1`, model `auto`;
  `executor` stays `mode: engine` (direct local).
- Agent tool: `freellm_status` (sections chain/keys/cooldowns/usage) — read-only,
  triggers no inference, never shows key content.

## Postiz — social media publishing (allin1 graft, 2026-11-23)

- Local service `http://127.0.0.1:8002` (FastAPI + SQLite `postiz/postiz.db`, outside git).
- 19 platforms; OAuth connection of a channel is **reserved for a human**
  (interface :8002).
- Rule enforced by the code (`gateway/postiz_tools.py`): the agent only creates
  DRAFTS (`draft: True` forced at post creation); `social_delete_draft`
  refuses any non-draft post; no automatic publishing route exposes
  the API to the agent.
- Tools: `social_providers`, `social_status`, `social_schedule`, `social_delete_draft`
  (gateway registry: **61 tools** total).
- Local service account: variables `POSTIZ_EMAIL/POSTIZ_PASSWORD` in `.env`.


### Recorded Gemini quotas (free tier, 2026-11-23 — taken from AI Studio)

Enforced BY THE CODE in `freellmapi/data/freeapi.db` (rpm/tpm/rpd columns of the models):

| Model | RPM | TPM | RPD | In the chain |
|---|---|---|---|---|
| gemini-3.5-flash-lite | 15 | 250 000 | **500** | **priority 2** (most generous cloud) |
| gemini-3.6-flash | 5 | 250 000 | 20 | priority 7 |
| gemini-3-flash-preview | 5 | 250 000 | 20 | priority 8 |
| gemini-2.5-flash-lite | 10 | 250 000 | 20 | — |
| gemini-2.5-flash | 5 | 250 000 | 20 | disabled: 404 « plus disponible pour nouveaux comptes » (real test) |
| gemini-2.5-pro, gemini-3.1-pro-preview, image (Nano Banana) | 0 | 0 | 0 | disabled: require billing (rule: no paid service without explicit agreement) |

Other useful info gathered (not routed for now): TTS `gemini-*-flash-tts` (3 RPM/10 RPD —
could feed `video_tts` with premium voices), embeddings `gemini-embedding-1/2` (100 RPM/1K RPD),
grounded search 1,500 RPD on Gemini 2/2.5.

Final order: **1 local (never sleeps) → 2 gemini-3.5-flash-lite → 3 groq gpt-oss-120b (×3 accounts)
→ 4-6 openrouter free → 7-8 other google → rest keyless**. Tested in real life on 2026-11-23: the first
three ranks respond (2.1 s / 1.8 s / 3.3 s).
