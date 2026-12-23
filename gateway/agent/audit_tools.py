# -*- coding: utf-8 -*-
"""Outils d'audit de valeur : quels modules ont réellement servi ?

``module_audit`` lit les appels réels enregistrés par
``gateway.agent.module_usage`` et classe chaque module suivi en
``used`` / ``failing`` / ``unused``. Les modules expérimentaux sont listés
séparément ; ils restent désactivés sauf activation explicite.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

from gateway.agent import module_usage

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "module_audit",
        "description": ("Audit de valeur mesuré sur les appels RÉELS (pas les imports) : "
                        "modules utilisés, en échec, jamais appelés, et modules "
                        "expérimentaux désactivés. Aucune valeur simulée."),
        "parameters": {"type": "object", "properties": {
            "days": {"type": "number", "minimum": 0.1, "maximum": 365,
                     "description": "fenêtre d'observation en jours (défaut 30)"},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def _dispatch(name: str, args: Dict[str, Any]) -> str:
    if name != "module_audit":
        return f"Erreur: outil audit inconnu '{name}'."
    report = module_usage.audit_report(float(args.get("days") or 30))
    lines = [f"Audit modules sur {report['window_days']:g} j (appels réels) :"]
    for module, info in sorted(report["modules"].items()):
        actions = ", ".join(f"{a['action']}×{a['calls']}" for a in info["actions"][:4]) or "-"
        lines.append(f"- {module}: {info['status']} — {info['calls']} appel(s), "
                     f"{info['failures']} échec(s) [{actions}]")
    if report["unused"]:
        lines.append("Jamais appelés : " + ", ".join(sorted(report["unused"])))
    if report["failing"]:
        lines.append("En échec : " + ", ".join(sorted(report["failing"])))
    if report["experimental_disabled"]:
        lines.append("Expérimentaux désactivés : "
                     + ", ".join(sorted(report["experimental_disabled"])))
    return "\n".join(lines)


async def execute(name: str, args: Dict[str, Any]) -> str:
    try:
        return await asyncio.to_thread(_dispatch, name, dict(args or {}))
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: audit indisponible ({type(exc).__name__}: {exc})"
