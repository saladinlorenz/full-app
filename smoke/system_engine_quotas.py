# -*- coding: utf-8 -*-
"""Preuve des quotas du System Engine (RAM et CPU) avec seuils réduits.

Lancé dans un processus dédié : les variables d'environnement sont lues à
l'import du moteur. Aucun réglage global n'est modifié pour la gateway.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["HARNESS_MAX_RSS_MB"] = "120"
os.environ["HARNESS_MAX_CPU_SECONDS"] = "2"

from gateway.harness.computer.system.engine import engine  # noqa: E402

MISSION = "phase4-quota-proof"
RESULTS = []


def check(label, ok, detail):
    RESULTS.append({"label": label, "ok": bool(ok), "detail": detail})
    print(("OK   " if ok else "FAIL ") + label + " :: " +
          json.dumps(detail, ensure_ascii=False, default=str)[:400])


def main() -> int:
    st = engine.status()
    check("seuils réduits actifs", st["limits"]["max_rss_mb"] == 120
          and st["limits"]["max_cpu_seconds"] == 2.0, st["limits"])

    mem = engine.run(
        MISSION,
        f'"{sys.executable}" -c "x = bytearray(400*1024*1024); print(len(x))"',
        timeout=60, note="quota RAM")
    check("quota RAM arrête le processus",
          mem.get("quota_exceeded") is True and mem.get("quota_kind") == "rss"
          and mem.get("ok") is False and "mémoire" in str(mem.get("error")),
          {k: mem.get(k) for k in ("ok", "quota_exceeded", "quota_kind",
                                   "memory_peak_mb", "error", "duration_s")})
    check("pic RAM mesuré > seuil", (mem.get("memory_peak_mb") or 0) > 100,
          mem.get("memory_peak_mb"))

    t0 = time.time()
    cpu = engine.run(
        MISSION,
        f'"{sys.executable}" -c "while True: pass"',
        timeout=60, note="quota CPU")
    elapsed = time.time() - t0
    check("quota CPU arrête le processus",
          cpu.get("quota_exceeded") is True and cpu.get("quota_kind") == "cpu"
          and cpu.get("ok") is False and "CPU" in str(cpu.get("error")),
          {k: cpu.get(k) for k in ("ok", "quota_exceeded", "quota_kind",
                                   "cpu_seconds", "error", "duration_s")})
    check("pas de dérive : arrêt < 15 s", elapsed < 15, round(elapsed, 2))

    again = engine.run(MISSION, f'"{sys.executable}" -c "print(1)"', timeout=20)
    check("moteur réutilisable après quota",
          again.get("ok") is True and again.get("returncode") == 0,
          {k: again.get(k) for k in ("ok", "returncode", "stdout")})

    # Une seule exécution active par mission.
    import threading
    holder = {}

    def _slow():
        holder["run"] = engine.run(MISSION, f'"{sys.executable}" -c "import time;time.sleep(4)"',
                                   timeout=30, note="concurrence")

    thread = threading.Thread(target=_slow)
    thread.start()
    time.sleep(0.8)
    blocked = engine.run(MISSION, f'"{sys.executable}" -c "print(2)"', timeout=10)
    thread.join(timeout=40)
    check("une exécution active maximum par mission",
          blocked.get("ok") is False and "déjà active" in str(blocked.get("error")),
          blocked)
    check("l'exécution concurrente aboutit",
          (holder.get("run") or {}).get("ok") is True,
          {k: (holder.get("run") or {}).get(k) for k in ("ok", "returncode", "duration_s")})

    ok = all(item["ok"] for item in RESULTS)
    print("\n" + json.dumps({"ok": ok, "checks": len(RESULTS),
                             "failures": [r for r in RESULTS if not r["ok"]]},
                            ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
