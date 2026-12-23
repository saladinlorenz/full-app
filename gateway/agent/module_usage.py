# -*- coding: utf-8 -*-
"""Audit de valeur des modules : appels RÉELS, pas imports.

Chaque point d'entrée instrumenté écrit une ligne (module, action, ok, durée)
dans ``runtime/audit/module_usage.db``. Le rapport distingue :

  * ``used``        : au moins un appel réel réussi ;
  * ``failing``     : des appels, aucun succès ;
  * ``unused``      : aucun appel réel mesuré (candidat « expérimental »).

Les modules expérimentaux sont désactivés par défaut : ``enabled(name)`` ne
renvoie True que si ``EXPERIMENTAL_MODULES`` (variable d'environnement, liste
séparée par des virgules) contient le module. Aucun module n'est supprimé.
"""
from __future__ import annotations

import functools
import inspect
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_DB = _ROOT / "runtime" / "audit" / "module_usage.db"
DB_PATH = Path(os.getenv("MODULE_USAGE_DB", str(_DEFAULT_DB)))

# Modules suivis. ``genesis`` est listé même s'il n'a pas de module dédié :
# l'audit doit pouvoir dire « aucun appel réel », pas l'ignorer.
KNOWN_MODULES = ("brain", "chef", "acos", "sovereign", "genesis", "harness",
                 "revenue", "blog", "video_pro", "browser", "planner",
                 "workflow", "autonomous_loop", "autonomous_goal_system",
                 "metacognition", "world_model", "research_engine",
                 "anticipatory_intelligence", "environmental_intelligence",
                 "experience_learning", "initiative")

# Modules expérimentaux : désactivés par défaut, activables explicitement.
# Décision du 2026-12-03 (ablation, bloc 2) : aucun de ces modules n'a de
# référence depuis le chemin critique (chef → planner → workflow → outils) ;
# les garder actifs au démarrage ne changerait aucun résultat mesuré.
EXPERIMENTAL = {"genesis", "sovereign", "anticipatory", "metacognition",
                "initiative", "world_model", "team", "quality_engine",
                "autonomous_loop", "autonomous_goal_system", "research_engine",
                "anticipatory_intelligence", "environmental_intelligence",
                "experience_learning"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS module_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module TEXT NOT NULL,
    action TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 1,
    ms REAL NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_module_at ON module_calls(module, at DESC);
"""


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    return conn


def record(module: str, action: str, ok: bool = True, ms: float = 0.0,
           detail: str = "") -> None:
    """Écrit un appel réel. Ne lève jamais : l'audit ne bloque pas le travail."""
    try:
        conn = _conn()
        try:
            conn.execute(
                "INSERT INTO module_calls(module,action,ok,ms,detail,at) "
                "VALUES(?,?,?,?,?,?)",
                (str(module), str(action), 1 if ok else 0, float(ms or 0),
                 str(detail or "")[:400], time.time()))
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def instrument(module: str, action: str) -> Callable:
    """Décorateur sync/async qui enregistre l'appel réel et sa durée."""
    def decorate(fn: Callable) -> Callable:
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                started = time.perf_counter()
                ok = True
                try:
                    return await fn(*args, **kwargs)
                except Exception:
                    ok = False
                    raise
                finally:
                    record(module, action, ok, (time.perf_counter() - started) * 1000)
            return async_wrapper

        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            ok = True
            try:
                return fn(*args, **kwargs)
            except Exception:
                ok = False
                raise
            finally:
                record(module, action, ok, (time.perf_counter() - started) * 1000)
        return sync_wrapper
    return decorate


def _window(days: float = 30.0) -> float:
    return time.time() - max(0.1, float(days)) * 86400


def summary(days: float = 30.0) -> Dict[str, Any]:
    since = _window(days)
    conn = _conn()
    try:
        rows = conn.execute(
            "SELECT module, COUNT(*) AS calls, SUM(ok) AS ok, "
            "MAX(at) AS last_at, MIN(at) AS first_at FROM module_calls "
            "WHERE at>=? GROUP BY module", (since,)).fetchall()
        actions = conn.execute(
            "SELECT module, action, COUNT(*) AS n FROM module_calls "
            "WHERE at>=? GROUP BY module, action ORDER BY n DESC", (since,)).fetchall()
    finally:
        conn.close()
    by_module: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        by_module[str(row[0])] = {
            "calls": int(row[1] or 0),
            "ok": int(row[2] or 0),
            "failures": int(row[1] or 0) - int(row[2] or 0),
            "first_at": float(row[4] or 0),
            "last_at": float(row[3] or 0),
        }
    for name in KNOWN_MODULES:
        by_module.setdefault(name, {"calls": 0, "ok": 0, "failures": 0,
                                    "first_at": 0.0, "last_at": 0.0})
    actions_by_module: Dict[str, List[Dict[str, Any]]] = {}
    for row in actions:
        actions_by_module.setdefault(str(row[0]), []).append(
            {"action": str(row[1]), "calls": int(row[2] or 0)})
    for name, info in by_module.items():
        info["actions"] = actions_by_module.get(name, [])
        info["status"] = ("used" if info["calls"] and info["ok"]
                          else "failing" if info["calls"]
                          else "unused")
        info["experimental"] = name in EXPERIMENTAL
    return {"ok": True, "window_days": float(days), "modules": by_module,
            "unused": [n for n, i in by_module.items() if i["status"] == "unused"],
            "failing": [n for n, i in by_module.items() if i["status"] == "failing"]}


def enabled(module: str) -> bool:
    """Un module expérimental n'est actif que sur activation explicite."""
    name = str(module or "").strip().lower()
    if name not in EXPERIMENTAL:
        return True
    raw = os.getenv("EXPERIMENTAL_MODULES", "")
    allowed = {part.strip().lower() for part in raw.split(",") if part.strip()}
    return name in allowed


def require_enabled(module: str) -> Optional[str]:
    """Renvoie un message d'erreur si le module est expérimental et désactivé."""
    if enabled(module):
        return None
    return (f"module '{module}' expérimental et désactivé par défaut "
            f"(activer via EXPERIMENTAL_MODULES={module})")


def audit_report(days: float = 30.0) -> Dict[str, Any]:
    data = summary(days)
    experimental = [n for n, i in data["modules"].items()
                    if i["experimental"] or i["status"] == "unused"]
    data["experimental_disabled"] = [n for n in experimental if not enabled(n)]
    data["experimental_enabled"] = [n for n in experimental if enabled(n)]
    return data
