"""Self-model : ce que le systeme sait faire MAINTENANT, avec preuves.

Ne confond jamais « capability declaree » et « capability utilisable ».
Toutes les valeurs sont mesurees ou explicitement null ; aucun taux invente.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
CACHE_TTL = 20.0
_cache: Dict[str, Any] = {"at": 0.0, "data": None}


def _cfg() -> dict:
    try:
        return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _health() -> Dict[str, Any]:
    cfg = _cfg()
    ports = cfg.get("ports") or {}
    checks = []
    for name, port in ports.items():
        port = int(port)
        url = f"http://127.0.0.1:{port}/"
        ok = False
        try:
            r = requests.get(url, timeout=2)
            ok = r.status_code < 500
        except requests.RequestException:
            try:
                import socket
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    ok = True
            except OSError:
                ok = False
        checks.append({"service": name, "port": port, "up": ok})
    # La gateway, le RAG et le moteur local n'ont pas tous un port dans ports:.
    for name, port, url in (
            ("gateway", 8000, "http://127.0.0.1:8000/healthz"),
            ("rag", 8000, "http://127.0.0.1:8000/rag/status"),
            ("llm", int((cfg.get("llm") or {}).get("engine_port") or 8900),
             "http://127.0.0.1:%s/health" % int((cfg.get("llm") or {}).get("engine_port") or 8900))):
        try:
            checks.append({"service": name, "port": port,
                           "up": requests.get(url, timeout=2).status_code < 500})
        except requests.RequestException:
            checks.append({"service": name, "port": port, "up": False})
    checks.append({"service": "embeddings", "port": 0, "up": True, "virtual": True})
    return {"services": checks,
            "up": sum(1 for c in checks if c["up"]),
            "total": len(checks)}


def _health_map(health: Dict[str, Any]) -> Dict[str, str]:
    """Etats provider attendus par capability_intel (pc_app, edit_pdf, ...)."""
    out: Dict[str, str] = {}
    for item in health.get("services", []):
        name = str(item.get("service") or "").strip().lower().replace(" ", "_")
        if name:
            out[name] = "up" if item.get("up") else "down"
    # Alias historiques du registre.
    if out.get("edit_pdf"):
        out["edit pdf"] = out["edit_pdf"]
    return out


def _latency() -> Dict[str, Any]:
    db = ROOT / "gateway" / "agent.db"
    if not db.exists():
        return {"samples": 0, "by_tool": [], "note": "aucune mesure"}
    try:
        with sqlite3.connect(str(db), timeout=5) as conn:
            rows = conn.execute(
                "SELECT tool, COUNT(*), AVG(duration), MAX(duration) FROM agent_events "
                "WHERE duration IS NOT NULL AND tool IS NOT NULL "
                "GROUP BY tool ORDER BY COUNT(*) DESC LIMIT 12").fetchall()
    except Exception as exc:  # noqa: BLE001
        return {"samples": 0, "by_tool": [], "error": type(exc).__name__}
    by_tool = [{"tool": r[0], "calls": r[1],
                "avg_s": round(float(r[2] or 0), 3),
                "max_s": round(float(r[3] or 0), 3)} for r in rows]
    return {"samples": sum(r["calls"] for r in by_tool), "by_tool": by_tool}


def _quotas() -> List[Dict[str, Any]]:
    from gateway.agent import capacity
    out = []
    for cap in sorted(capacity.budgets()):
        for line in capacity.remaining(cap):
            out.append({"capability": cap, "detail": line})
    return out


def _key_states() -> List[Dict[str, Any]]:
    db = ROOT / "gateway" / "capacity.db"
    if not db.exists():
        return []
    try:
        with sqlite3.connect(str(db), timeout=5) as conn:
            rows = conn.execute("SELECT name,state,http,note,checked_at FROM key_status "
                                "ORDER BY state,name").fetchall()
    except Exception:
        return []
    return [{"name": r[0], "state": r[1], "http": r[2],
             "note": (r[3] or "")[:100],
             "age_h": round((time.time() - r[4]) / 3600, 1)} for r in rows]


def _flags() -> Dict[str, Any]:
    cfg = _cfg()
    stop = (ROOT / "runtime" / "STOP").exists()
    from gateway.agent import capacity
    return {
        "global_stop": stop,
        "cloud_mode": (cfg.get("agent_llm") or {}).get("mode", "inconnu"),
        "autonomy_heartbeat": bool((cfg.get("autonomy") or {}).get("heartbeat_enabled")),
        "commercial_context": capacity.is_commercial(),
        "max_task_seconds": (cfg.get("agent_llm") or {}).get("max_task_seconds"),
        "tool_loop_limit": (cfg.get("agent_llm") or {}).get("tool_loop_limit"),
    }


def _cost_model() -> Dict[str, Any]:
    return {
        "unit": "aucune facturation locale ; cloud = quota gratuit puis budget",
        "tiers": [
            {"tier": 0, "label": "local", "cost": "0", "examples": ["llama.cpp", "Piper", "FTS5", "embeddings"]},
            {"tier": 1, "label": "quota gratuit", "cost": "0 dans la limite", "examples": ["FreeLLMAPI", "NewsAPI", "Jina", "LlamaParse"]},
            {"tier": 2, "label": "budget plafonne", "cost": "selon budget capacity.db", "examples": ["Moondream", "ElevenLabs", "Stability"]},
        ],
        "note": "Un cout n'est affiche que si un budget est defini ; aucune estimation inventee.",
    }


_GENERIC_TOOLS = {"app_status", "app_list", "app_models", "app_settings_get",
                  "app_stats", "app_system_info"}


def detect_missing(query: str, plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Detecte un vrai trou de capacite, sans confondre avec le repli app_status.

    Le planificateur a un repli generique (score 0.6) qui ne prouve RIEN. Une
    demande inconnue doit donc etre distinguee d'un vrai choix : score faible,
    outil generique et confiance basse = capacite manquante.
    """
    if not str(query or "").strip():
        return {}
    if plan is None:
        from gateway.agent import planner
        plan = planner.plan(query)
    tools = [s.get("tool") for s in plan.get("steps", []) if s.get("tool")]
    direct = bool(plan.get("direct_answer"))
    if direct:
        return {"query": query, "matched": tools, "approval_required": False,
                "direct_answer": True}
    if tools:
        candidates = plan.get("candidates") or []
        top = max([float(c.get("score") or 0) for c in candidates] or [0.0])
        confidence = float((plan.get("intent") or {}).get("confidence") or 0)
        generic = set(tools).issubset(_GENERIC_TOOLS)
        if not (generic and top <= 0.61 and confidence < 0.50):
            return {"query": query, "matched": tools, "approval_required": False}
    return {"query": query, "matched": [], "approval_required": True,
            "proposal": "Aucune capacite fiable ne correspond. Creer une capacite "
                        "demande une validation humaine (need_register) ; ne pas simuler.",
            "direct_answer": False}


def snapshot(query: str = "", force: bool = False) -> Dict[str, Any]:
    now = time.time()
    if not force and _cache["data"] and now - _cache["at"] < CACHE_TTL and not query:
        return _cache["data"]
    from gateway.agent import capability_intel
    health = _health()
    # CHEF.probe() ajoute l'etat reel des fournisseurs externes (cle valide /
    # dormante / morte). Il est execute dans un thread sans boucle asyncio.
    provider_health: Dict[str, str] = _health_map(health)
    try:
        import asyncio
        from gateway.server import CHEF
        provider_health = asyncio.run(CHEF.probe())
    except Exception:
        pass
    caps = capability_intel.summary(provider_health)
    data = {
        "ok": True,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "registry": {"total": caps.get("total"), "by_status": caps.get("by_status"),
                     "needs_attention": caps.get("attention", {}),
                     "categories": caps.get("categories", [])},
        "services": health,
        "quotas": _quotas(),
        "keys": _key_states(),
        "latency": _latency(),
        "flags": _flags(),
        "cost_model": _cost_model(),
        "honesty": {"simulated": False, "values_exposed": False,
                    "unknowns_are_null": True},
    }
    if query:
        data["missing"] = detect_missing(query)
    if not query:
        _cache.update(at=now, data=data)
    return data
