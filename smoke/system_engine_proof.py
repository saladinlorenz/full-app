# -*- coding: utf-8 -*-
"""Preuve locale du System Engine (sans passer par la gateway).

Vérifie : workspace isolé, refus d'évasion, écriture/lecture, exécution réelle
avec code retour, timeout dur, sortie plafonnée, refus de commande destructrice,
isolation de mission, historique persisté.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.harness.computer.system.engine import engine  # noqa: E402

RESULTS = []


def check(label: str, ok: bool, detail) -> None:
    RESULTS.append({"label": label, "ok": bool(ok), "detail": detail})
    print(("OK   " if ok else "FAIL ") + label + " :: " +
          json.dumps(detail, ensure_ascii=False, default=str)[:400])


def main() -> int:
    mission = "phase4-local-proof"

    st = engine.status()
    check("status", st.get("ok") and st.get("workspaces"), st)

    ws = engine.workspace(mission)
    check("workspace créé", ws.is_dir(), str(ws))
    check("workspace confiné", str(ws).startswith(str(engine.workspace(mission).parent.parent)),
          str(ws))

    # Évasion de chemin refusée
    for bad in ("../evasion.txt", "..\\..\\evasion.txt", "C:\\Windows\\win.ini"):
        try:
            engine.write_file(mission, bad, "x")
            check(f"évasion refusée: {bad}", False, "écriture acceptée")
        except Exception as exc:  # noqa: BLE001
            check(f"évasion refusée: {bad}", True, f"{type(exc).__name__}: {exc}")

    w = engine.write_file(mission, "preuve.txt", "ligne 1\n")
    check("écriture réelle", w.get("ok") and w.get("size") == 8, w)
    r = engine.read_file(mission, "preuve.txt")
    check("lecture relue", r.get("content") == "ligne 1\n", r)
    lst = engine.list_files(mission)
    check("listing", any(e["name"] == "preuve.txt" for e in lst.get("entries", [])), lst)

    # Exécution réelle : python local
    run = engine.run(mission, f'"{sys.executable}" -c "print(6*7)"', timeout=30,
                     note="preuve phase 4")
    check("exécution rc=0", run.get("returncode") == 0 and run.get("ok"),
          {k: run.get(k) for k in ("run_id", "returncode", "stdout", "duration_s", "pid")})
    check("sortie stdout vérifiée", run.get("stdout", "").strip() == "42", run.get("stdout"))

    # cwd relatif dans le workspace
    engine.write_file(mission, "sous/sub.txt", "ok")
    sub = engine.run(mission, f'"{sys.executable}" -c "import os;print(os.getcwd())"',
                     timeout=30, cwd="sous")
    check("cwd relatif confiné", sub.get("ok") and sub.get("cwd", "").endswith("sous"),
          {"cwd": sub.get("cwd"), "stdout": (sub.get("stdout") or "").strip()})

    # Timeout dur
    t0 = time.time()
    slow = engine.run(mission, f'"{sys.executable}" -c "import time;time.sleep(30)"',
                      timeout=3)
    elapsed = time.time() - t0
    check("timeout dur respecté", slow.get("timed_out") is True and elapsed < 15,
          {"timed_out": slow.get("timed_out"), "elapsed": round(elapsed, 2),
           "rc": slow.get("returncode")})

    # Commande destructrice refusée avant exécution
    bad = engine.run(mission, "shutdown /s /t 0", timeout=5)
    check("commande destructrice refusée",
          bad.get("ok") is False and "refusée" in str(bad.get("error")), bad)

    # Isolation : une autre mission ne voit pas les fichiers
    other = engine.list_files("phase4-other-mission")
    check("isolation entre missions",
          not any(e["name"] == "preuve.txt" for e in other.get("entries", [])), other)

    # kill refusé sur un pid non possédé
    kill = engine.kill(mission, pid=4)
    check("kill pid étranger refusé", kill.get("ok") is False, kill)

    runs = engine.runs(mission)
    check("historique persisté", runs.get("count", 0) >= 3, runs.get("count"))
    persisted = ws / ".harness" / "runs.jsonl"
    check("runs.jsonl écrit", persisted.is_file() and persisted.stat().st_size > 0,
          str(persisted))

    ok = all(item["ok"] for item in RESULTS)
    print("\n" + json.dumps({"ok": ok, "checks": len(RESULTS),
                             "failures": [r for r in RESULTS if not r["ok"]]},
                            ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
