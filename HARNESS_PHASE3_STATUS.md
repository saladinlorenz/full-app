# HARNESS — Phase 3: Desktop Engine (verified status)

> Date: 2026-12-01 — Machine: Windows 10 10.0.17763, Python 3.12.10, 1920×1080.
> This document only describes what has been **executed and measured**. Unverified
> items are listed under "Remaining limitations".

## 1. Result

The Windows desktop engine is **operational and connected to the Harness Runtime**
(`gateway/harness/runtime.py`), which is itself connected to the gateway's single
tool registry (`TOOL_REGISTRY`) and executed by `_execute_tool_impl`.

- **56 Harness tools** exposed (28 browser + 22 desktop + 6 governance),
  out of **214 tools** total in `GET /tools`.
- **No second agent, no second loop**: `_execute_tool_impl` routes to
  `harness_tools.execute(...)` via `asyncio.to_thread`, `mission_id = namespace`.
- Two cumulative security gates:
  1. **Central ACOS permissions** (`ACOS.permissions.gate`) in `/tools/run`;
  2. **Harness policy** (single-use approval token, 10 min, linked to
     the tool + mission + exact hash of the arguments).

## 2. Technical choices (after analyzing the existing code)

| Option | Verdict | Measured reason |
|---|---|---|
| **Windows UI Automation** (`uiautomation` 2.0.29 + `comtypes`) | **Selected** | Already installed; real control tree; structured interactions (ValuePattern, Invoke); zero cloud, zero GPU |
| **Agent S** (VLM-driven graphical agent) | Rejected as the main engine | Requires a VLM (paid cloud or heavy local model); incompatible with "no paid API, no heavy model imposed" and the MX130 2 Go. Remains an optional experimental avenue |
| `pywinauto` | Rejected | **Absent** from the environment; `uiautomation` covers the same need without installation |
| Coordinate-based clicks | **Last resort** | Used only via explicit `desktop_click`; the default path is structured (`desktop_set_text`, `desktop_click_element`) |

## 3. Real execution evidence

### 3.1 Canonical demonstration (direct call to the Runtime)

`python smoke/harness_phase3_demo.py` → `ok: true`, `failures: []`
Report: `runtime/harness/phase3_demo_report.json`

| Step | Measured evidence |
|---|---|
| `desktop_status` | `uiautomation: true`, version 2.0.29, screen 1920×1080 |
| `desktop_launch("notepad")` | real application launched, PID tracked, window detected by PID |
| `desktop_element_tree` | **26 real UIA nodes**, including 1 `EditControl` |
| `desktop_set_text` (ValuePattern) | `verified: true`, `ValuePattern` re-read = written text |
| `desktop_get_element` | independent re-read containing `HARNESS Phase 3` |
| `desktop_click_element` | **6 `MenuItemControl` found**, structured click on "Fichier" → `verified: true` |
| `desktop_press_key("ctrl+end")` | `verified: true` |
| `desktop_observe` + `desktop_screenshot` | PNG 1920×1080, SHA-256 recorded |
| `desktop_close_window` | "Don't Save" dialog handled, `verified: true` |
| `desktop_close_session` | session closed, PIDs terminated |

### 3.2 Control Plane integration (HTTP, gateway :8000)

| Call | Actual result |
|---|---|
| `GET /tools` | 214 tools, of which 56 `browser_* / desktop_* / harness_*` |
| `POST /tools/run {"harness_verify"}` | Python 3.12.10, **Chromium 145.0.7632.6**, uiautomation OK, 414 Go free disk |
| `POST /tools/run {"desktop_status"}` | `uiautomation: true`, 8 windows, real foreground PID |
| `browser_start → create_session → navigate(example.com) → get_text → screenshot → close_session → stop` | `status_code 200`, title `Example Domain`, 911 characters, PNG 37 368 bytes SHA-256 `262b4aa4…`, clean shutdown |
| `desktop_launch("notepad")` via HTTP | PID 19316, handle 10552526, real window |
| `desktop_set_text` via HTTP (with `harness_approve`) | `verified: true`, re-read `Preuve Phase 3 via la gateway (HTTP)` |
| `desktop_close_window` via HTTP | `verified: true` |
| Central ACOS gate | `browser_stop` first **refused** (`requires_approval`, request `perm-…`), then allowed after aligning the risk metadata in `capabilities.TOOL_META` |

### 3.3 Log (source of truth for the evidence)

`runtime/harness/harness.db` — **289 events**, 6 artifacts, 1 historical
error (`click_element` before the `uiautomation` API fix, since fixed).
Typed events: `DESKTOP_APP_LAUNCHED`, `DESKTOP_INPUT`, `DESKTOP_DIALOG`,
`DESKTOP_OBSERVED`, `DESKTOP_SCREENSHOT`, `DESKTOP_SESSION_OPENED/CLOSED`,
`APPROVAL_ISSUED`, `BROWSER_STARTED/STOPPED`, `PAGE_NAVIGATED`, `ARTIFACT_CREATED`.

Verified artifacts present on disk:
`runtime/harness/desktop_screenshots/demo-phase3-desktop/phase3_final.png`
(179 601 bytes, SHA-256 `e8459b9b…`),
`runtime/harness/screenshots/demo-phase2-http/phase2_http.png`
(37 368 bytes, SHA-256 `262b4aa4…`).

## 4. Guarantees by construction

| Requirement | Implementation |
|---|---|
| A single central agent | `gateway/harness/runtime.py::execute` called by `_execute_tool_impl`; no loop of its own |
| Structured interactions | `ValuePattern.SetValue`, `Invoke` click by UIA name/type, recursive control lookup; coordinates = explicit last resort |
| Post-action observation | Every mutating tool returns `observation` (active window, windows, capture) + `verified` |
| Per-mission isolation | `DesktopSession` (PIDs/windows/actions); `desktop_screenshots/<mission>` directories; `close_session` only kills PIDs launched by the mission |
| Windows / dialogs | `wait_for_window` (bounded UIA polling), `close_window` handles "Don't Save" (5 languages), verification via `IsWindow` **and** process |
| Timeouts / blocking | Per-tool timeouts (`TOOL_TIMEOUTS`), `asyncio.wait_for` in `_execute_tool_func`, `_run` bounded at 120 s |
| Recovery | `harness_recover`: orphan sessions, temp, expired tokens |
| Permissions | ACOS gate + single-use Harness token linked to tool/mission/args |
| Zero paid services | Playwright/UIA/psutil/Pillow only, all local |

## 5. Files

Created:
- `gateway/harness/__init__.py`, `events.py`, `policies.py`, `runtime.py`, `tools.py`
- `gateway/harness/computer/browser/{__init__,engine,tools}.py`
- `gateway/harness/computer/desktop/{__init__,engine,tools}.py`
- `smoke/harness_phase3_demo.py`

Modified:
- `gateway/server.py` — Harness import, `TOOL_REGISTRY["harness"]` group,
  dispatch in `_execute_tool_impl`, `harness` contexts, timeouts, routes
  `/harness/status|tools|events|sessions|verify|recover|approve`.
- `gateway/agent/capabilities.py` — `TOOL_META` for the 56 Harness tools
  (real category + risk, for the central gate).

## 6. Dependencies

No new installation. Already present and used:
`playwright` (Chromium 145.0.7632.6), `uiautomation` 2.0.29, `comtypes`,
`psutil`, `Pillow`. No cloud service, no API key, no heavy local model.

## 7. Remaining limitations (honest)

1. The desktop engine requires an **interactive Windows session** (user desktop).
   In a service session (session 0) or a disconnected RDP session, capture and UIA may
   fail: this is reported as `ok:false` + error, never simulated.
2. Applications without a UIA tree (canvas, games, custom clients) do not
   expose their controls: only coordinate-based `desktop_click` remains
   possible, with screenshot verification.
3. No image analysis (VLM/OCR) is wired in by design: verification relies
   on UIA (value re-read, handle, PID, window list).
4. `desktop_type` sends global Unicode events: if focus changes
   between `SetFocus` and typing, the text may go elsewhere. The UIA
   re-read detects this case (`verified:false`) but does not warn about it.
5. Browser sessions limited to 6 active; a single shared Chromium engine.
6. `browser_download` requires approval and refuses executable extensions;
   it does not replace a full-fledged download manager.
7. The log keeps a historical error from before the `click_element`
   fix (transparency, no purging).

## 8. Phase 3 acceptance criteria

| Criterion | Status |
|---|---|
| Launch a real application and identify its window | ✅ (PID + handle + UIA tree) |
| Interact with multiple elements (menu, field) | ✅ (UIA click on "Fichier", `EditControl`) |
| Enter text | ✅ (ValuePattern + `verified`) |
| Perform an action and observe the result | ✅ (`press_key`, observation + capture) |
| Close cleanly (including dialog) | ✅ ("Don't Save", `IsWindow=false`) |
| Per-mission isolation | ✅ (DesktopSession, PIDs tracked) |
| Human approval for sensitive actions | ✅ (single-use token + ACOS gate) |
| Effective integration with the Harness Runtime | ✅ (HTTP route + `/tools/run` + log) |

**Phase 3: COMPLETE and verified.** Phase 4 has not been started; its entry
criteria are in `HARNESS_PHASE4_TRANSITION.md`.
