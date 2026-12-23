"""Repeatable offline checks. No services, models or render jobs are started.

    python scripts/check_system.py
    python scripts/check_system.py --full

The full audit adds coderr and both studio TypeScript projects. Each suite
runs in its own process; pytest directories are outside the repository so Git
checkpoint tests cannot discover the user's parent repository.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
CORE_TESTS = [
    "test_request_contract.py", "test_cloud_routing.py",
    "test_document_and_revenue.py", "test_gateway_engine_errors.py",
    "test_video_cashcow.py", "test_video_research_recovery.py",
    "test_workflow_reliability.py", "test_launcher_reliability.py",
]


def main() -> int:
    # Windows pipes may default to cp1252 while Node's test reporter uses
    # Unicode checkmarks. Preserve UTF-8 in both the console and saved logs.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="Include coderr and studio type checks")
    parser.add_argument("--timeout", type=float, default=300, help="Maximum seconds per suite")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    node = shutil.which("node") or str(ROOT / "youtube" / "_tools" / "node" / "node.exe")
    pytest_cmd = [sys.executable, "-m", "pytest", "-q", "--tb=short"]
    suites = [
        ("gateway", ROOT, [*pytest_cmd, *["smoke/" + name for name in CORE_TESTS]]),
        ("video-unit", ROOT, [*pytest_cmd, "smoke/test_video_quality.py", "-m", "unit"]),
        ("pc-app", ROOT, [*pytest_cmd, "pc_app/tests"]),
        ("portal", ROOT, [node, "--test", "smoke/test_portal_request.cjs"]),
    ]
    if args.full:
        studio = ROOT / "youtube" / "youtube_clipper"
        suites.extend([
            ("coderr", ROOT / "coderr" / "local-dev-agent", [*pytest_cmd, "tests"]),
            ("studio-web", studio, [node, "node_modules/typescript/bin/tsc", "--noEmit", "-p", "web/tsconfig.json"]),
            ("studio-server", studio, [node, "node_modules/typescript/bin/tsc", "--noEmit", "-p", "tsconfig.server.json"]),
        ])
    results = []
    report_dir = ROOT / "runtime" / "proofs" / "system_checks"
    report_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    # mkdtemp gives each invocation a fresh, external location. Keep evidence
    # on failure instead of recursively deleting test workspaces here.
    test_root = Path(tempfile.mkdtemp(prefix="full-app-checks-"))
    for name, cwd, original in suites:
        command = list(original)
        if command[:3] == pytest_cmd[:3]:
            command.extend(["--basetemp", str(test_root / name)])
        print(f"\n[{name}]", flush=True)
        started = time.monotonic()
        try:
            proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=args.timeout)
            output = (proc.stdout or "") + (proc.stderr or "")
            status = "passed" if proc.returncode == 0 else "failed"
            code = proc.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            output = f"{type(exc).__name__}: {exc}\n"
            status, code = "error", None
        print(output, end="" if output.endswith("\n") else "\n", flush=True)
        (report_dir / f"{name}.log").write_text(output, encoding="utf-8")
        results.append({"suite": name, "status": status, "exit_code": code,
                        "seconds": round(time.monotonic() - started, 3)})
    report = {"created_utc": datetime.now(timezone.utc).isoformat(), "full": args.full,
              "ok": all(r["status"] == "passed" for r in results), "suites": results,
              "test_workspace": str(test_root),
              "scope": "Offline checks only; no end-to-end generation or live provider validation"}
    report_path = report_dir / "latest.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nReport: {report_path}", flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
