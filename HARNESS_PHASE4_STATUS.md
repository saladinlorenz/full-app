# HARNESS — Phase 4 (System Engine): verified status

> Date: 2026-12-01. Phase 4 **started after verifying the entry criteria**
> (see `HARNESS_PHASE4_TRANSITION.md` §1). This document only describes what has
> been **executed and measured** on the machine, never an intention.

## 1. What actually exists

| File | Role |
|---|---|
| `gateway/harness/computer/system/engine.py` | `SystemEngine`: per-mission workspaces, confined write/read, `subprocess` execution (`shell=False`), RAM/CPU/disk/output quotas, process-tree kill, `runs.jsonl` history |
| `gateway/harness/computer/system/tools.py` | 8 tools of the single registry: `system_status`, `system_workspace`, `system_write_file`, `system_read_file`, `system_list_files`, `system_run`, `system_runs`, `system_kill` |
| `gateway/harness/computer/system/__init__.py` | engine export |
| `gateway/harness/runtime.py` | `system_*` routing, real status, `harness_verify` includes the system engine, tokens bound to an ACOS decision for `system_run`/`system_kill` |
| `gateway/harness/policies.py` | `ACOS_APPROVAL_TOOLS`, `acos_decision_approved()` (reading of the persisted human decision), `system_write_file`/`system_kill` approvals |
| `gateway/harness/tools.py` | system schemas added to the single facade (222 tools in the registry) |
| `gateway/agent/capabilities.py` | risk metadata for the 8 system tools |
| `gateway/server.py` | `harness` tool group, timeouts, `/harness/sessions` exposes `system`, `/tools/run` accepts an approved ACOS decision (`approval_request_id`), `/harness/approve` goes through the runtime |
| `smoke/system_engine_proof.py` | local proof: 18 checks |
| `smoke/system_engine_http_proof.py` | HTTP proof via the gateway: 15 checks |
| `smoke/system_engine_quotas.py` | RAM/CPU quota and concurrency proof: 8 checks |

No new dependency: `psutil` was already installed (used by Phase
3), the rest is the standard library (`subprocess`, `shutil`,
`threading`, `sqlite3`, `shlex`).

## 2. Double approval gate (actually enforced)

For `system_run` and `system_kill`, both gates are **cumulative**:

1. **ACOS gate** (`gateway/agent/permissions.py`): the first call via
   `POST /tools/run` returns `403` + a persisted request `perm-…`. A human
   decides with `POST /permissions/{id}/decide {"approved": true}`.
2. **Harness token**: `POST /harness/approve` refuses to issue a token
   as long as no **approved** ACOS decision covers exactly the same tool and
   the same arguments (`policy.acos_decision_approved`). The token is then
   single-use and bound to the exact hash of the arguments.
3. `POST /tools/run` replays the action with `approval_request_id` (the human
   decision) **and** `approval_token` (the token). If either is missing,
   nothing is executed.

HTTP proof (actual output):

```
OK  porte ACOS: 403 + demande persistée :: {"request": "perm-98479a767b263b", "categories": ["unapproved_component"]}
OK  jeton Harness refusé sans décision humaine :: {"decision": "requires_human_decision", "reason": "identifiant de décision ACOS requis"}
OK  décision humaine enregistrée :: "perm-98479a767b263b"
OK  jeton Harness émis après décision
OK  exécution HTTP rc=0 + stdout vérifié :: {"run_id": "run_38ae23a2d773", "pid": 10592, "returncode": 0, "stdout": "42\r\n"}
```

## 3. Phase 4 acceptance criteria — all measured

| # | Criterion | Real evidence |
|---|---|---|
| 1 | Python script in a mission workspace | `preuve.txt` (8 bytes, SHA-256 `7d2dfbdc…`), `python -c "print(6*7)"` → rc=0, stdout `42`, `run_c04f8478775f` |
| 2 | Destructive command refused | `system_run "shutdown /s /t 0"` → `decision: "denied"`, pattern `\bshutdown\b`, even after both approvals |
| 3 | Approval mandatory | no token → `requires_approval`; no ACOS decision → `requires_human_decision`; with both → execution. HTTP `harness_approve` now goes through the runtime |
| 4 | Isolation | `phase4-other-mission`: 0 file; `..`, `..\..`, `C:\Windows\win.ini` refused (`ValueError`); relative `cwd` confined to `workspaces/<mission>/sous` |
| 5 | Real timeout | `time.sleep(30)` with `timeout=3` → `timed_out: true`, stopped in 3.31 s, `rc=15` |
| 6 | Logging | `SYSTEM_EXEC_STARTED/COMPLETED/FAILED/REFUSED`, `WORKSPACE_FILE_WRITTEN`, `SYSTEM_PROCESS_KILLED` in `runtime/harness/harness.db` (491 events) |
| 7 | Quotas | RAM: 182.2 MB measured against a 120 MB threshold → stop `quota_kind:"rss"`; CPU: 2.14 s against a 2 s threshold → stop `quota_kind:"cpu"`; output capped at 200 KB; disk checked (> 500 MB free); 1 active run per mission, 2 globally |
| 8 | HTTP integration | `POST /tools/run {"system_run"}` works with the ACOS gate + token (see §2) |

No simulated value: every refusal returns `ok:false` and the exact reason,
every success returns the real return code, duration, PID and output.

## 4. Local proofs (outside the gateway)

`python smoke/system_engine_proof.py` → **18/18**, including:

- 3 directory escape attempts refused;
- real write/read/listing in `runtime/harness/workspaces/phase4-local-proof/`;
- `python -c "print(6*7)"` execution → rc=0, stdout `42`, 0.27 s;
- relative `cwd` `sous` → `…\phase4-local-proof\sous`;
- hard timeout (3.31 s for 3 s);
- `shutdown` refused;
- isolation between missions;
- `system_kill` of a PID not owned refused;
- `runs.jsonl` history (994 bytes for the HTTP mission).

`python smoke/system_engine_quotas.py` → **8/8** (RAM, CPU, recovery after
quota, one active run maximum per mission, concurrent run that
succeeds).

## 5. Non-regression

| Check | Result |
|---|---|
| `python smoke/harness_phase3_demo.py` | `ok:true`, `failures: []` (Notepad, 26 UIA nodes, 1 `EditControl`, 6 menus, verified text, clean close) |
| `POST /harness/verify` | `ok:true` — python 3.12.10, Chromium 145.0.7632.6, `uiautomation` 2.0.29, `system` active, log OK, 414 Go free disk |
| `GET /tools` | 222 tools, of which 8 `system_*` (the 56 Phase 2/3 tools remain present) |
| `GET /harness/sessions` | exposes `browser`, `desktop`, `system` |

## 6. Accepted limits (none of them hidden)

1. **This is not a kernel sandbox**: the executed program keeps the Windows
   rights of the account running the gateway. Isolation is
   "directory + environment + quotas". This is stated in `system_status`.
2. **`shell=False`**: no interpretation of `|`, `>`, `&&`. One must go
   through a script (`python script.py`); this is deliberate (no injection).
3. **Quotas sampled every 150 ms**: a very brief spike can
   exceed the value before the stop (measured: 147–182 MB for a 120 MB
   threshold). The process is killed, but the real peak is above the threshold.
4. **`system_run` from the LLM loop**: without a prior ACOS decision, the
   Harness token is refused (`requires_human_decision`). This is the
   intended behavior — the human must decide — but it means the
   agent must request approval out of band, not self-approve.
5. **Unused tokens**: approvals issued but never used
   remain counted as `approvals_pending` until expiration; `harness_recover`
   purges the expired ones, not the valid ones.
6. **Workspaces kept**: no automatic purge (the evidence must
   remain re-readable). Disk is checked before each launch.
7. **Single machine**: the paths and tooling are Windows; the engine
   does not claim to be portable as-is (the code uses `taskkill` as a
   fallback and `CREATE_NEW_PROCESS_GROUP`).

## 7. Modified / created files

- Created: `gateway/harness/computer/system/{__init__,engine,tools}.py`,
  `smoke/system_engine_proof.py`, `smoke/system_engine_http_proof.py`,
  `smoke/system_engine_quotas.py`, this document.
- Modified: `gateway/harness/{runtime,policies,tools}.py`,
  `gateway/agent/capabilities.py`, `gateway/server.py`,
  `HARNESS_PHASE4_TRANSITION.md`, `AGENTS.md`.
- No binary, no `.gguf`, no llama.cpp model, no existing app
  modified.
