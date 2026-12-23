"""Auto-vérifications réelles, non bloquantes, conservées en base.

Chaque brique livrée enregistre ici un test minimal qui appelle VRAIMENT le
code (embedding, planificateur, registre) et écrit son résultat. Le démarrage
ne dépend jamais de ces tests : ils tournent dans un thread séparé.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "gateway" / "selfcheck.db"

_CHECKS: Dict[str, dict] = {}
_REGISTER_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_THREAD: Optional[threading.Thread] = None


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS self_checks (
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, check_id TEXT NOT NULL,
        ok INTEGER NOT NULL, detail TEXT, duration_ms INTEGER,
        evidence TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_self_checks_id_ts "
                 "ON self_checks(check_id, ts DESC)")
    conn.commit()
    return conn


def register(check_id: str, title: str, fn: Callable[[], dict],
             usage: str = "", timeout_s: float = 60.0) -> None:
    with _REGISTER_LOCK:
        _CHECKS[check_id] = {"id": check_id, "title": title, "fn": fn,
                             "usage": usage, "timeout_s": timeout_s}


def _record(check_id: str, ok: bool, detail: str, started: float,
            evidence: Optional[dict] = None) -> dict:
    duration = int((time.time() - started) * 1000)
    with _conn() as conn:
        conn.execute("INSERT INTO self_checks(ts,check_id,ok,detail,duration_ms,evidence)"
                     " VALUES(?,?,?,?,?,?)",
                     (time.time(), check_id, 1 if ok else 0, detail[:1200],
                      duration, json.dumps(evidence or {}, ensure_ascii=False)[:4000]))
    return {"id": check_id, "ok": ok, "detail": detail, "duration_ms": duration,
            "evidence": evidence or {}}


def run(ids: Optional[List[str]] = None) -> List[dict]:
    """Exécute les vérifications demandées ; n'échoue jamais globalement."""
    with _RUN_LOCK:
        selected = [c for c in _CHECKS.values()
                    if not ids or c["id"] in ids]
        results = []
        for check in selected:
            started = time.time()
            try:
                out = check["fn"]() or {}
                ok = bool(out.get("ok"))
                detail = str(out.get("detail") or ("ok" if ok else "échec"))
                results.append(_record(check["id"], ok, detail, started,
                                       out.get("evidence")))
            except Exception as exc:  # noqa: BLE001
                results.append(_record(check["id"], False,
                                       type(exc).__name__ + ": " + str(exc)[:500],
                                       started))
        return results


def start_background(delay_s: float = 12.0) -> bool:
    """Lance une passe unique en arrière-plan, sans jamais bloquer le serveur."""
    global _THREAD
    with _REGISTER_LOCK:
        if _THREAD and _THREAD.is_alive():
            return False
        def _worker() -> None:
            time.sleep(max(0.0, delay_s))
            try:
                run()
            except Exception as exc:  # noqa: BLE001
                print("[selfcheck] passe impossible: " + type(exc).__name__ + ": "
                      + str(exc)[:200], flush=True)
        _THREAD = threading.Thread(target=_worker, name="selfcheck", daemon=True)
        _THREAD.start()
        return True


def status(limit: int = 40) -> dict:
    checks = [{"id": c["id"], "title": c["title"], "usage": c["usage"]}
              for c in _CHECKS.values()]
    try:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT check_id, ts, ok, detail, duration_ms, evidence FROM self_checks"
                " ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
    except Exception as exc:  # noqa: BLE001
        return {"checks": checks, "runs": [], "error": str(exc)[:200]}
    runs = []
    for row in rows:
        try:
            evidence = json.loads(row["evidence"] or "{}")
        except Exception:
            evidence = {}
        runs.append({"check": row["check_id"],
                     "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(row["ts"])),
                     "ok": bool(row["ok"]), "detail": row["detail"],
                     "duration_ms": row["duration_ms"], "evidence": evidence})
    latest = {}
    for run_row in runs:
        latest.setdefault(run_row["check"], run_row)
    return {"ok": True, "checks": checks, "latest": latest, "runs": runs,
            "db": str(DB_PATH)}


# ---------------------------------------------------------------------------
# Vérifications livrées avec le socle
# ---------------------------------------------------------------------------

def _check_manifests() -> dict:
    from gateway import app_manifest
    summary = app_manifest.summary()
    ok = summary["count"] >= 15 and not summary["errors"]
    return {"ok": ok,
            "detail": "%d manifestes, %d activés, %d erreurs" % (
                summary["count"], summary["enabled"], len(summary["errors"])),
            "evidence": {"count": summary["count"], "enabled": summary["enabled"],
                         "errors": summary["errors"][:5]}}


def _check_embeddings() -> dict:
    import gateway.server as server
    index = server._rag_index()
    texts = ["auto-verification embeddings " + time.strftime("%Y-%m-%d")]
    blobs = index.embed_texts(texts)
    if not blobs or blobs[0] is None:
        return {"ok": False, "detail": "aucun vecteur: " + (index.embedding_error or "inconnu")}
    import array
    vec = array.array("f")
    vec.frombytes(blobs[0])
    ok = len(vec) == int(index.embedding_dim or 384)
    return {"ok": ok, "detail": "%d dimensions, modèle %s" % (len(vec), index.model_name),
            "evidence": {"dim": len(vec), "model": index.model_name,
                         "cache_entries": index.embedding_stats().get("cache_entries")}}


def _check_planner_direct() -> dict:
    from gateway.agent import planner
    plan = planner.plan("C'est quoi un PDF ?")
    ok = bool(plan.get("direct_answer")) and not plan.get("steps")
    return {"ok": ok, "detail": "route directe" if ok else "route non directe: " + str(
        [s.get("tool") for s in plan.get("steps", [])]),
            "evidence": {"summary": plan.get("summary"), "category": (plan.get("intent") or {}).get("category")}}


def _check_self_model() -> dict:
    from gateway.agent import self_model
    data = self_model.snapshot(force=True)
    services = data.get("services") or {}
    registry = data.get("registry") or {}
    ok = (int(registry.get("total") or 0) >= 100
          and int(services.get("total") or 0) >= 5
          and data.get("honesty", {}).get("simulated") is False)
    return {"ok": ok, "detail": "%s capacites, %s/%s services, latence %s echantillons" % (
        registry.get("total"), services.get("up"), services.get("total"),
        (data.get("latency") or {}).get("samples")),
            "evidence": {"registry": registry.get("by_status"),
                         "services_up": services.get("up"),
                         "latency_samples": (data.get("latency") or {}).get("samples")}}


def _check_setup_assistant() -> dict:
    from gateway.agent import setup_assistant
    data = setup_assistant.status()
    ids = [c.get("id") for c in data.get("components", [])]
    ok = (data.get("ok") is not None and "freellmapi" in ids and "postiz" in ids
          and data.get("values_exposed") is False)
    return {"ok": ok, "detail": "composants: " + ", ".join(ids),
            "evidence": {"components": ids, "vault_refs": data.get("vault_refs"),
                         "values_exposed": data.get("values_exposed")}}


def _check_news_route() -> dict:
    from gateway.agent import planner
    plan = planner.plan("Quelles sont les dernières nouvelles sur l'IA ?")
    tools = [s.get("tool") for s in plan.get("steps", [])]
    ok = "web_search" in tools or "news_search" in tools
    return {"ok": ok, "detail": "outils: " + ", ".join(tools),
            "evidence": {"tools": tools}}


register("manifests", "Découverte des manifestes d'apps", _check_manifests,
         usage="Déposer manifests/<id>.yaml puis GET /apps.")
register("embeddings", "Serveur d'embeddings local + cache", _check_embeddings,
         usage="POST /v1/embeddings {input:[...]} ; GET /embeddings/status.")
register("planner_direct", "Question de culture -> réponse directe", _check_planner_direct,
         usage="POST /chef/run {message:'C est quoi un PDF ?'}.")
register("setup_assistant", "Diagnostic de configuration sans secret", _check_setup_assistant,
         usage="GET /setup/status ; POST /setup/check.")
register("self_model", "Modele de soi mesure (services, quotas, latence)", _check_self_model,
         usage="GET /self-model?query=... ; outil self_model.")
register("planner_news", "Actualité fraîche -> recherche web", _check_news_route,
         usage="POST /chef/plan {message:'dernières nouvelles sur ...'}.")


# ---------------------------------------------------------------------------
# Bloc 1 (2026-12-02) : fiabilité de base
# ---------------------------------------------------------------------------

def _check_supervisor() -> dict:
    """Le superviseur est vivant et son journal d'incidents est lisible."""
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import launcher  # type: ignore
    pid = launcher.supervisor_alive()
    db = ROOT / "runtime" / "supervisor_incidents.db"
    rows = 0
    table_ok = False
    if db.exists():
        try:
            with sqlite3.connect(str(db), timeout=8) as conn:
                rows = int(conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0])
            table_ok = True
        except Exception:  # noqa: BLE001
            table_ok = False
    ok = bool(pid) and table_ok
    return {"ok": ok,
            "detail": ("superviseur PID %s, %d incident(s) journalisé(s)"
                       % (pid, rows)) if ok else
                      ("superviseur inactif (pid=%s, journal=%s)" % (pid, table_ok)),
            "evidence": {"pid": pid, "incidents": rows, "db": str(db)}}


def _check_services_non_blocking() -> dict:
    """`/services` répond depuis un cache : mesure immédiate, pas de sonde."""
    from gateway.agent import service_probes
    snap = service_probes.snapshot()
    deadline = time.time() + 25
    while time.time() < deadline and not (snap.get("services") or []):
        time.sleep(1)
        snap = service_probes.snapshot()
    items = snap.get("services") or []
    if not items:
        return {"ok": False,
                "detail": "aucune mesure après 25 s: " + str(snap.get("last_error") or "?"),
                "evidence": {"last_error": snap.get("last_error")}}
    started = time.perf_counter()
    again = service_probes.snapshot()
    elapsed = time.perf_counter() - started
    ok = (again.get("non_blocking") is True and elapsed < 1.0 and len(items) >= 10)
    return {"ok": ok,
            "detail": "%d services mesurés, réponse en %.0f ms"
                      % (len(items), elapsed * 1000),
            "evidence": {"services": len(items), "ms": round(elapsed * 1000, 1),
                         "supervisor": again.get("supervisor"),
                         "warming": again.get("warming")}}


def _check_paths_safe() -> dict:
    """`safe_path` accepte l'intérieur et refuse deux formes d'évasion."""
    from gateway.agent import paths
    root = paths.root()
    try:
        inner = paths.safe_path("runtime/path_selfcheck.txt")
        inner_ok = inner == (root / "runtime" / "path_selfcheck.txt").resolve()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "chemin interne refusé: %s: %s"
                                      % (type(exc).__name__, exc)}
    refused = []
    for probe in ("../evasion.txt", str(root.parent / "evasion_absolue.txt")):
        try:
            paths.safe_path(probe)
        except paths.PathEscape:
            refused.append(probe)
        except Exception:  # noqa: BLE001
            pass
    ok = inner_ok and len(refused) == 2
    return {"ok": ok,
            "detail": ("intérieur accepté, %d évasion(s) refusée(s)" % len(refused))
                      if ok else "protection incomplète (interne=%s, refus=%d)"
                                 % (inner_ok, len(refused)),
            "evidence": {"root": str(root), "inner": inner_ok,
                         "refused": refused}}


def _check_utf8() -> dict:
    """Les flux du processus sont réellement en UTF-8."""
    import sys
    enc = str(getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "")
    ok = enc in ("utf8", "utf8mb3") and os.environ.get("PYTHONUTF8") == "1"
    return {"ok": ok, "detail": "stdout=%s, PYTHONUTF8=%s"
                                % (enc, os.environ.get("PYTHONUTF8")),
            "evidence": {"stdout": enc,
                         "io": os.environ.get("PYTHONIOENCODING")}}


register("supervisor", "Superviseur borné + journal d'incidents", _check_supervisor,
         usage="GET /supervisor/status ; outil supervisor_status ; runtime/supervisor_incidents.db.")
register("services_non_blocking", "Services lus sans bloquer la requête",
         _check_services_non_blocking,
         usage="GET /services (immédiat, champ non_blocking) ; outil services_status.")
register("paths_safe", "Chemins sûrs ancrés sur la racine du dépôt", _check_paths_safe,
         usage="outil paths_check ; gateway/agent/paths.py:safe_path.")
register("utf8", "UTF-8 forcé (flux + sous-processus)", _check_utf8,
         usage="gateway/utf8.py:force_utf8() ; PYTHONUTF8=1 pour les sous-processus.")
