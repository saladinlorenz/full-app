# -*- coding: utf-8 -*-
"""Outils d'exploitation (bloc 1) : superviseur, services, chemins sûrs.

Trois outils réels, branchés au registre unique :

* ``supervisor_status`` — superviseur vivant ?, services suivis, derniers
  incidents (SQLite ``runtime/supervisor_incidents.db``).
* ``services_status`` — dernier état **non bloquant** des services (cache des
  sondes, avec l'âge de chaque mesure).
* ``paths_check`` — auto-test de ``gateway.agent.paths.safe_path`` : accepte
  l'intérieur de la racine, refuse toute évasion (``..``, chemin absolu
  externe). Preuve exécutée, pas déclarative.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "supervisor_status",
        "description": ("État du superviseur borné : vivant ou non, services "
                        "surveillés, suspensions et derniers incidents (cause, "
                        "action, résultat). Lecture seule."),
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "number", "minimum": 1, "maximum": 200,
                      "description": "nombre d'incidents à afficher (défaut 20)"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "services_status",
        "description": ("Dernier état connu des services, réponse immédiate : "
                        "sains/total, détails et âge de la mesure. Aucune sonde "
                        "n'est lancée dans l'appel."),
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "paths_check",
        "description": ("Auto-test des chemins sûrs : vérifie qu'un chemin "
                        "relatif est accepté sous la racine et qu'une évasion "
                        "(.. ou chemin absolu externe) est refusée. Exécute "
                        "réellement les deux cas."),
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "bench_run",
        "description": ("Exécute le banc de 10 scénarios réels (S1..S10) via la "
                        "gateway et renvoie un tableau : succès vérifié, durée, "
                        "appels LLM, échec précis. wait=false lance en arrière-plan "
                        "et écrit runtime/bench/last.json."),
        "parameters": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "string"},
                    "description": "sous-ensemble, ex. ['S1','S6']"},
            "wait": {"type": "boolean", "default": True},
            "label": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def _supervisor_state() -> Dict[str, Any]:
    try:
        import launcher  # type: ignore
    except Exception:  # noqa: BLE001 — module chargé depuis la racine
        import importlib.util
        from pathlib import Path
        path = Path(__file__).resolve().parents[2] / "launcher.py"
        spec = importlib.util.spec_from_file_location("launcher_canonique_ops", str(path))
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)  # type: ignore[union-attr]
    return launcher


def _supervisor_status(args: Dict[str, Any]) -> str:
    limit = max(1, min(200, int(args.get("limit") or 20)))
    root = __import__("pathlib").Path(__file__).resolve().parents[2]
    incidents_db = root / "runtime" / "supervisor_incidents.db"
    try:
        launcher = _supervisor_state()
        pid = launcher.supervisor_alive()
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: superviseur illisible ({type(exc).__name__}: {exc})"
    desired = []
    try:
        import json as _json
        desired = _json.loads((root / "runtime" / "desired.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        desired = []
    lines = [f"Superviseur : {'VIVANT PID %s' % pid if pid else 'INACTIF'}",
             "Services surveillés : " + (", ".join(desired) or "(aucun)")]
    state = {}
    try:
        import json as _json
        state = _json.loads((root / "runtime" / "supervisor_state.json")
                            .read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        state = {}
    suspended = [name for name, entry in state.items()
                 if isinstance(entry, dict) and entry.get("suspended")]
    if suspended:
        lines.append("Suspendus (intervention manuelle) : " + ", ".join(sorted(suspended)))
    rows: list = []
    if incidents_db.exists():
        import sqlite3
        try:
            conn = sqlite3.connect(str(incidents_db), timeout=8)
            try:
                rows = conn.execute(
                    "SELECT at,service,kind,detail,action,ok FROM incidents "
                    "ORDER BY at DESC LIMIT ?", (limit,)).fetchall()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            lines.append(f"Incidents illisibles : {type(exc).__name__}: {exc}")
    if rows:
        lines.append(f"Derniers incidents ({len(rows)}) :")
        for at, service, kind, detail, action, ok in rows:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(at)))
            lines.append(f"- {stamp} {service} {kind} {'ok' if ok else 'ÉCHEC'} — "
                         f"{str(detail)[:120]} (action: {str(action)[:80]})")
    else:
        lines.append("Aucun incident enregistré.")
    return "\n".join(lines)


def _services_status(args: Dict[str, Any]) -> str:
    del args
    from gateway.agent import service_probes
    snap = service_probes.snapshot()
    items = snap.get("services") or []
    if not items:
        return ("Services : première mesure en cours (warming). "
                "Réessayer dans quelques secondes ; aucune sonde bloquante.")
    healthy = [x for x in items if x.get("healthy")]
    bad = [x for x in items if not x.get("healthy")]
    lines = [f"Services : {len(healthy)}/{len(items)} sains "
             f"(superviseur {'actif' if snap.get('supervisor') else 'inactif'})"]
    for x in items:
        lines.append(f"- {x.get('name'):<10} {'OK ' if x.get('healthy') else 'KO '} "
                     f"port={x.get('port') or '-'} age={x.get('age')}s "
                     f"{str(x.get('detail') or '')[:80]}")
    if bad:
        lines.append("En échec : " + ", ".join(str(x.get("name")) for x in bad))
    return "\n".join(lines)


def _paths_check(args: Dict[str, Any]) -> str:
    del args
    from gateway.agent import module_usage, paths
    root = paths.root()
    probe = root / "runtime" / "path_probe.txt"
    checks = {}
    try:
        got = paths.safe_path("runtime/path_probe.txt")
        checks["interieur_relatif"] = got == probe.resolve()
    except Exception as exc:  # noqa: BLE001
        checks["interieur_relatif"] = f"erreur inattendue: {exc}"
    try:
        paths.safe_path("../evasion.txt")
        checks["evasion_relative_refusee"] = False
    except paths.PathEscape:
        checks["evasion_relative_refusee"] = True
    outside = (root.parent / "evasion_absolue.txt")
    try:
        paths.safe_path(outside)
        checks["evasion_absolue_refusee"] = False
    except paths.PathEscape:
        checks["evasion_absolue_refusee"] = True
    try:
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("sonde chemins " + time.strftime("%Y-%m-%dT%H:%M:%S"),
                         encoding="utf-8")
        checks["ecriture_interieure"] = probe.is_file()
        probe.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        checks["ecriture_interieure"] = f"erreur: {exc}"
    ok = all(v is True for v in checks.values())
    try:
        module_usage.record("paths", "check", ok=ok, detail=str(checks))
    except Exception:  # noqa: BLE001 — l'audit ne bloque jamais l'outil
        pass
    lines = [f"Chemins sûrs : {'PASS' if ok else 'ÉCHEC'} (racine {root})"]
    for name, value in checks.items():
        lines.append(f"- {name}: {value}")
    return "\n".join(lines)


_DISPATCH = {
    "supervisor_status": _supervisor_status,
    "services_status": _services_status,
    "paths_check": _paths_check,
}


def _bench_run(args: Dict[str, Any]) -> str:
    from gateway.agent import bench
    ids = [str(x) for x in (args.get("ids") or []) if str(x).strip()] or None
    label = str(args.get("label") or "outil")
    if not bool(args.get("wait", True)):
        import threading

        def _worker() -> None:
            try:
                bench.run(ids, label=label)
            except Exception as exc:  # noqa: BLE001
                print("[bench] échec: " + type(exc).__name__ + ": " + str(exc)[:300],
                      flush=True)

        threading.Thread(target=_worker, name="bench", daemon=True).start()
        return "Banc lancé en arrière-plan ; résultat dans runtime/bench/last.json."
    report = bench.run(ids, label=label)
    return bench.summary(report)


_DISPATCH["bench_run"] = _bench_run


def _run(name: str, args: Dict[str, Any]) -> str:
    fn = _DISPATCH.get(name)
    if fn is None:
        return f"Erreur: outil ops inconnu '{name}'."
    return fn(args)


async def execute(name: str, args: Dict[str, Any]) -> str:
    try:
        return await asyncio.to_thread(_run, name, dict(args or {}))
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: ops indisponible ({type(exc).__name__}: {exc})"
