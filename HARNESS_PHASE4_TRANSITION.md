# HARNESS — Phase 3 → Phase 4 transition (System Engine)

> Date: 2026-12-01. The entry criteria below were **re-verified and met**
> before any code. Phase 4 is now **started**: the actual
> state, evidence and limits are in `HARNESS_PHASE4_STATUS.md`.
> This document remains the reference for the entry criteria and scope.

## 1. Entry criteria (all met)

| # | Criterion | Evidence |
|---|---|---|
| 1 | Desktop Engine performs real actions | `smoke/harness_phase3_demo.py` → `ok:true` |
| 2 | Every action produces an observation + verification | `verified` + `observation` fields in every response |
| 3 | Sensitive actions under human approval | single-use `ap_…` tokens + ACOS gate (`perm-…`) |
| 4 | Per-mission isolation | `DesktopSession`, per-mission folders, tracked PIDs |
| 5 | Recovery after blocking | `harness_recover` (orphan sessions, temp, tokens) |
| 6 | Integration with the single Runtime | `/tools`, `/tools/run`, `/harness/*`, `harness.db` log |
| 7 | No paid/cloud dependency | Playwright, UIA, psutil, Pillow only |

## 2. Phase 4 scope (System Engine)

Goal: execute local commands and programs in a **workspace isolated per
mission**, with quotas and evidence, never bypassing the permission
gate.

### 2.1 Planned components

- `gateway/harness/computer/system/engine.py`
  - `subprocess` execution with `shell=False`, explicit argv;
  - `cwd` forced into `runtime/harness/workspaces/<mission_id>/`;
  - restricted env (no environment secrets passed through);
  - bounded stdout/stderr capture, return code, duration, process tree;
  - hard timeout + tree kill (`psutil`).
- `gateway/harness/computer/system/tools.py`
  - `system_run`, `system_status`, `system_workspace`, `system_list_files`,
    `system_write_file`, `system_read_file`, `system_runs`, `system_kill`
    (the persistent `system_runs` history replaces `system_read_output`;
    the process list is read in `system_runs`/`system_status`, therefore
    `system_list_processes` was not duplicated).
- Policy (`policies.py` already in place):
  - executable whitelist, refusal of destructive patterns,
    mandatory approval for any `system_run`.
- Quotas (12 Go RAM, MX130 2 Go):
  - 1 heavy run per mission, 2 in global parallel;
  - CPU/RAM ceilings monitored by `psutil`, stop on exceed;
  - minimal disk space checked before launch.

### 2.2 Invariants to preserve

1. A single entry point: `harness/runtime.execute` → `system_tools.execute`.
2. No simulated value: a refused or failed command returns
   `ok:false` + real `stderr`.
3. The 56 Phase 2/3 tools remain unchanged and functional.
4. The existing applications, adapters and SOVEREIGN modules are not touched.
5. Sensitive actions remain subject to **two** gates (ACOS + Harness).

## 3. Phase 4 acceptance criteria (to be met before Phase 5)

| # | Criterion | Expected measurement |
|---|---|---|
| 1 | Execute a Python script in a mission workspace | file created, return code 0, output captured |
| 2 | Refusal of a destructive command | `decision:"denied"`, no side effect |
| 3 | Mandatory approval | no token → `requires_approval`; with token → execution |
| 4 | Isolation | a script cannot see another mission's files |
| 5 | Real timeout | process killed, `ok:false`, measured duration |
| 6 | Logged evidence | `SYSTEM_EXEC_STARTED/COMPLETED/FAILED` events |
| 7 | Quotas | RAM/CPU exceed → stop + explicit reason |
| 8 | HTTP integration | `/tools/run {"system_run"}` works with the ACOS gate |

> **Status as of 2026-12-01**: the 8 criteria are measured and met — exact
> evidence (run ids, outputs, quotas) in `HARNESS_PHASE4_STATUS.md` §3.

## 4. Identified risks

| Risk | Planned mitigation |
|---|---|
| Directory escape (`..`, absolute paths) | resolution + mandatory `is_relative_to(workspace)` |
| Secret leak via environment | env rebuilt from a whitelist |
| Orphan processes | tree kill + `reap` at startup |
| Disk/RAM saturation | quotas + check before launch |
| "sandbox" confusion | document clearly: directory + quota isolation, **not** a VM |

## 5. What is NOT part of Phase 4

- No virtual machine, no container (AGENTS.md directive).
- No cloud service, no paid API.
- No modification of binaries, `.gguf` or llama.cpp.
