# -*- coding: utf-8 -*-
"""Connaissance opérationnelle des capacités (pas seulement une liste).

Le registre dit ce qui EXISTE. Ce module dit ce qui est réellement utilisable
maintenant, ce qui manque, quelles alternatives existent et pourquoi une
capacité a été choisie. Il ne fabrique aucun taux de succès : sans preuve, le
champ reste null.
"""
from __future__ import annotations

from typing import Any, Optional

from gateway.agent import planner
from gateway.agent.capabilities import CATEGORIES, REGISTRY


def _status(cap, health: Optional[dict] = None) -> tuple[str, list[str]]:
    missing = [env for env in (cap.requires_env or []) if not __import__("os").environ.get(env)]
    if missing:
        return "needs_key", missing
    if cap.kind == "http" and cap.provider:
        state = (health or {}).get(cap.provider)
        if state == "up":
            return "ready", []
        if state:
            return "degraded", [f"service {cap.provider} : {state}"]
        return "unknown", [f"etat du service {cap.provider} non mesure"]
    return "ready", []


def profile(cap_id: str, health: Optional[dict] = None) -> dict:
    cap = REGISTRY.get(str(cap_id))
    if cap is None:
        return {"ok": False, "error": "capacite inconnue", "id": cap_id}
    state, missing = _status(cap, health)
    schema = cap.schema or {}
    return {
        "ok": True,
        "id": cap.id,
        "description": cap.description,
        "category": cap.category,
        "kind": cap.kind,
        "group": cap.group,
        "risk": cap.risk,
        "status": state,
        "available": state == "ready",
        "missing": missing,
        "requires_env": cap.requires_env,
        "inputs": [
            {"name": key, "type": (val or {}).get("type", "any"),
             "required": key in (schema.get("required") or []),
             "description": str((val or {}).get("description") or "")[:240]}
            for key, val in (schema.get("properties") or {}).items()
        ],
        "output": cap.output or "texte ou JSON du service appele",
        "limits": cap.limits,
        "cost": cap.cost,
        "alternatives": cap.alternatives,
        "selection_terms": cap.terms,
        "provider": cap.provider,
    }


def all_profiles(category: str = "", health: Optional[dict] = None) -> list[dict]:
    items = REGISTRY.all()
    if category:
        items = [c for c in items if c.category == category]
    return [profile(c.id, health) for c in items]


def summary(health: Optional[dict] = None) -> dict:
    counts = {"ready": 0, "needs_key": 0, "degraded": 0, "unknown": 0}
    by_category: dict[str, dict[str, int]] = {}
    attention: dict[str, list[dict]] = {"needs_key": [], "degraded": [], "unknown": []}
    for cap in REGISTRY.all():
        state, missing = _status(cap, health)
        counts[state] = counts.get(state, 0) + 1
        bucket = by_category.setdefault(cap.category, {"ready": 0, "needs_key": 0,
                                                       "degraded": 0, "unknown": 0})
        bucket[state] = bucket.get(state, 0) + 1
        if state != "ready":
            attention.setdefault(state, []).append({
                "id": cap.id, "provider": cap.provider or "",
                "missing": missing, "category": cap.category,
            })
    return {"total": len(REGISTRY.all()), "by_status": counts,
            "by_category": by_category, "attention": attention,
            "categories": CATEGORIES,
            "registry": REGISTRY.stats(), "health": health or {}}


def route(query: str, limit: int = 10, health: Optional[dict] = None) -> list[dict]:
    ranked = planner.rank(str(query or ""), None, planner.detect_action(str(query or "")),
                          limit=max(1, min(30, int(limit))))
    out = []
    for item in ranked:
        cap = REGISTRY.get(item.get("capability"))
        if cap is None:
            continue
        state, missing = _status(cap, health)
        alternatives = []
        for alt in cap.alternatives:
            alt_cap = REGISTRY.get(alt)
            if alt_cap is None:
                continue
            alt_state, alt_missing = _status(alt_cap, health)
            alternatives.append({"id": alt, "status": alt_state, "missing": alt_missing})
        out.append({
            "id": cap.id,
            "score": item.get("score"),
            "reasons": item.get("reasons") or [],
            "status": state,
            "available": state == "ready",
            "missing": missing,
            "category": cap.category,
            "risk": cap.risk,
            "description": cap.description,
            "alternatives": alternatives,
        })
    return out
