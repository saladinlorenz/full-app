#!/usr/bin/env python3
"""Superviseur borne du lanceur : relance les services tombes, sans boucle folle.

Garanties (bloc 1, 2026-12-02) :

- **État désiré relu à chaque cycle** (`runtime/desired.json`). Un service arrêté
  volontairement (bouton Stop, `launcher.py stop --only`) en est retiré et n'est
  **jamais** relancé ; un service démarré manuellement y est ajouté.
- **Délai croissant** entre deux relances d'un même service (backoff
  exponentiel), plafonné par la configuration.
- **Coupe-circuit** : après `max_restarts_per_hour` relances sur une heure, le
  service est SUSPENDU jusqu'à une relance manuelle (`launcher.py start --only`).
- **Journal des incidents** dans `runtime/supervisor_incidents.db` (SQLite) :
  cause, action, résultat. Consultable sans lire les logs.
- **Arrêt propre** : fichier `runtime/STOP`, SIGTERM/SIGINT.
- Empêche la mise en veille pendant qu'il tourne.
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import launcher  # noqa: E402
from gateway.agent import busy  # noqa: E402

RUNTIME = launcher.RUNTIME
STATE = RUNTIME / "supervisor_state.json"
INCIDENTS = RUNTIME / "supervisor_incidents.db"
LOG = launcher.LOGS / "supervisor.log"


def log(message: str) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    line = "[%s] %s" % (stamp, message)
    print(line, flush=True)
    if sys.stdout.isatty():
        try:
            with open(LOG, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass


def _incidents() -> sqlite3.Connection:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(INCIDENTS), timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS incidents ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, service TEXT NOT NULL,"
        "kind TEXT NOT NULL, detail TEXT NOT NULL, action TEXT NOT NULL DEFAULT '',"
        "ok INTEGER NOT NULL DEFAULT 1)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inc_at ON incidents(at DESC)")
    conn.commit()
    return conn


def record_incident(service: str, kind: str, detail: str, action: str = "",
                    ok: bool = True) -> None:
    try:
        conn = _incidents()
        try:
            conn.execute(
                "INSERT INTO incidents(at,service,kind,detail,action,ok) VALUES(?,?,?,?,?,?)",
                (time.time(), str(service), str(kind), str(detail)[:1000],
                 str(action)[:500], 1 if ok else 0))
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — le journal ne bloque jamais le superviseur
        pass


def recent_incidents(limit: int = 30) -> list[dict]:
    try:
        conn = _incidents()
        try:
            rows = conn.execute(
                "SELECT at,service,kind,detail,action,ok FROM incidents "
                "ORDER BY at DESC LIMIT ?", (max(1, min(500, int(limit))),)).fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    out = []
    for row in rows:
        out.append({"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(row[0])),
                    "service": row[1], "kind": row[2], "detail": row[3],
                    "action": row[4], "ok": bool(row[5])})
    return out


def prevent_sleep(enable: bool = True) -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if enable else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except Exception:
        pass


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    try:
        launcher.write_json_atomic(STATE, state)
    except OSError as exc:
        log("état non sauvegardé : %s" % type(exc).__name__)


def load_desired(config: dict) -> list[str]:
    """État désiré, relu à chaque cycle.

    Fichier absent -> services non optionnels (compatibilité). Fichier présent
    avec une liste vide -> aucun service supervisé (arrêt volontaire respecté).
    """
    path = RUNTIME / "desired.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data]
        except (OSError, ValueError) as exc:
            log("état désiré illisible, relances suspendues : %s" % type(exc).__name__)
        # An existing but invalid file must not restart services deliberately
        # stopped by the user. Retry reading it on the next supervisor cycle.
        return []
    specs = launcher.service_specs(config)
    return [name for name in launcher.ORDER
            if name in specs and not specs[name].get("optional")]


def status() -> dict:
    """État du superviseur pour les outils/endpoints (lecture seule)."""
    pid = launcher.supervisor_alive()
    state = load_state()
    return {"ok": True, "alive": bool(pid), "pid": pid,
            "desired": [n for n in launcher.ORDER if n in set(state.get("_desired") or [])],
            "services": state, "incidents": recent_incidents(20),
            "db": str(INCIDENTS)}


def main() -> int:
    launcher.ensure_dirs()
    (RUNTIME / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")
    log("superviseur demarre PID %s" % os.getpid())
    prevent_sleep(True)
    running = True

    def stop(signum, frame):  # noqa: ARG001
        nonlocal running
        running = False
        log("signal %s : arret demande" % signum)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    state = load_state()
    config = launcher.load_config()
    launcher_cfg = config.get("launcher") or {}
    interval = float(launcher_cfg.get("supervisor_interval_seconds", 15))
    budget = int(launcher_cfg.get("max_restarts_per_hour", 5))
    base_delay = float(launcher_cfg.get("restart_backoff_seconds", 30))
    max_delay = float(launcher_cfg.get("restart_max_delay_seconds", 600))

    while running:
        if launcher.STOP_FLAG.exists():
            log("fichier STOP present : sortie")
            break
        try:
            config = launcher.load_config()
            specs = launcher.service_specs(config)
        except Exception as exc:  # noqa: BLE001
            log("config illisible: %s" % exc)
            time.sleep(interval)
            continue
        desired = load_desired(config)
        state["_desired"] = desired
        now = time.time()
        unhealthy = 0
        for name in desired:
            if name not in specs or specs[name].get("virtual"):
                continue
            entry = state.setdefault(name, {"attempts": [], "suspended": False,
                                             "fail_streak": 0, "next_retry_at": 0.0})
            if entry.get("suspended"):
                continue
            health = launcher.health_state(name, specs[name], config)
            if health["healthy"]:
                if entry.get("attempts") or entry.get("fail_streak"):
                    log("%s redevenu sain (%s)" % (name, health["detail"]))
                    record_incident(name, "recovered", health["detail"], "aucune", True)
                entry["attempts"] = []
                entry["fail_streak"] = 0
                entry["busy_defers"] = 0
                entry["next_retry_at"] = 0.0
                continue
            unhealthy += 1
            # Second avis obligatoire : sous charge réelle (banc, OCR, rendu
            # vidéo), une gateway occupée dépasse le délai court sans être
            # morte. Un échec n'est compté que si une sonde patiente échoue
            # aussi. Le 2026-12-03, sans ce second avis, le superviseur a tué
            # une gateway saine au milieu du banc.
            confirm = launcher.health_state(name, specs[name], config, timeout=25.0)
            if confirm["healthy"]:
                log("%s lent mais sain (sonde patiente: %s)" % (name, confirm["detail"]))
                entry["fail_streak"] = 0
                entry["next_retry_at"] = 0.0
                continue
            health = confirm
            if launcher.startup_pid(name, specs[name]):
                unhealthy -= 1
                entry["fail_streak"] = 0
                continue
            entry["fail_streak"] = int(entry.get("fail_streak") or 0) + 1
            if entry["fail_streak"] < 3:
                log("%s echec sante %d/3 (%s) — verification au prochain cycle"
                    % (name, entry["fail_streak"], health["detail"]))
                continue
            # Bail de travail long : un rendu vidéo ou un banc sature la machine
            # et /healthz peut dépasser la sonde sans que la boucle soit morte.
            # Le bail est rafraîchi par la boucle elle-même ; s'il est périmé, il
            # ne protège plus. Report borné (4 cycles) pour ne jamais figer.
            lease = busy.read(name)
            entry["busy_defers"] = int(entry.get("busy_defers") or 0)
            if lease["active"] and entry["busy_defers"] < 4:
                entry["busy_defers"] += 1
                log("%s occupe (%s, bail %ss) : relance reportee (%d/4)"
                    % (name, lease.get("label") or "travail long",
                       int(lease.get("age") or 0), entry["busy_defers"]))
                continue
            entry["busy_defers"] = 0
            # Backoff exponentiel entre deux relances.
            if now < float(entry.get("next_retry_at") or 0):
                continue
            entry["attempts"] = [t for t in entry.get("attempts", []) if now - t < 3600]
            if len(entry["attempts"]) >= budget:
                entry["suspended"] = True
                log("%s SUSPENDU : %d relances en 1h. Intervention manuelle requise "
                    "(launcher.py start --only %s)." % (name, len(entry["attempts"]), name))
                record_incident(name, "suspended",
                                "%d relances en 1h ; sante: %s"
                                % (len(entry["attempts"]), health["detail"]),
                                "relance manuelle requise", False)
                continue
            entry["attempts"].append(now)
            delay = min(max_delay, base_delay * (2 ** max(0, entry["fail_streak"] - 2)))
            entry["next_retry_at"] = now + delay
            log("%s sain=%s (%s) -> relance %d/%d (prochain essai dans %ds)"
                % (name, health["healthy"], health["detail"], len(entry["attempts"]),
                   budget, int(delay)))
            record_incident(name, "restart", health["detail"],
                            "relance %d/%d" % (len(entry["attempts"]), budget), True)
            # Arrêt préalable systématique : un processus figé peut tenir le
            # VERROU sans tenir le port (gateway « vivante mais muette »,
            # constatée le 2026-12-03). Ne regarder que le port laissait alors
            # la relance échouer sur `.gateway.lock`. stop_service refuse tout
            # processus qui n'est pas le nôtre.
            spec = specs[name]
            port = int(spec.get("port") or 0)
            stop_res = launcher.stop_service(name, config)
            if stop_res.get("state") not in ("stopped", "virtual"):
                log("%s arret prealable: %s %s"
                    % (name, stop_res.get("state"), str(stop_res.get("detail", ""))[:200]))
            if port:
                deadline = time.time() + 15
                while time.time() < deadline and launcher.port_alive(port):
                    time.sleep(1)
                if launcher.port_alive(port):
                    deadline = time.time() + 10
                    while time.time() < deadline and launcher.port_alive(port):
                        time.sleep(1)
                if launcher.port_alive(port):
                    log("%s port %s toujours tenu : relance reportee" % (name, port))
                    record_incident(name, "restart_blocked",
                                    "port %s encore tenu apres arret" % port,
                                    "report", False)
                    save_state(state)
                    continue
            result = launcher.start_service(name, config, quiet=True)
            if result.get("state") in ("started", "already"):
                entry["fail_streak"] = 0
                entry["next_retry_at"] = 0.0
            else:
                record_incident(name, "restart_failed", str(result.get("detail") or ""),
                                str(result.get("state") or ""), False)
            log("%s -> %s %s" % (name, result.get("state"), str(result.get("detail", ""))[:400]))
            save_state(state)
            if not running:
                break
        if unhealthy >= max(3, len(desired) // 2 + 1):
            record_incident("_global", "degraded",
                            "%d service(s) non sain(s) sur %d" % (unhealthy, len(desired)),
                            "surveillance continue", True)
        save_state(state)
        for _ in range(int(interval)):
            if not running or launcher.STOP_FLAG.exists():
                break
            time.sleep(1)
    prevent_sleep(False)
    try:
        (RUNTIME / "supervisor.pid").unlink(missing_ok=True)
    except OSError:
        pass
    log("superviseur arrete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
