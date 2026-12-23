# -*- coding: utf-8 -*-
"""Outils de l'échelle d'obstacles et du casebook (bloc 4).

Aucun de ces outils n'exécute une réparation : ils classent, proposent des
étapes qui pointent vers des capacités réelles, et enregistrent ce qui a
réellement fonctionné. Les actions sensibles restent derrière l'approbation.
"""
from __future__ import annotations

import json
from typing import Any, Dict

from gateway.agent import obstacles

HANDLED = {"obstacle_diagnose", "obstacle_record", "casebook_search", "casebook_stats"}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "obstacle_diagnose",
        "description": ("Classer une erreur réelle et proposer une échelle d'étapes ordonnées "
                        "(diagnostic → réparation → repli → question humaine). N'exécute "
                        "rien. Renvoie aussi les cas déjà connus qui ressemblent."),
        "parameters": {"type": "object", "properties": {
            "tool": {"type": "string", "description": "outil qui a échoué"},
            "error": {"type": "string", "description": "message d'erreur exact"},
            "context": {"type": "object", "description": "contexte utile (args, service)"},
        }, "required": ["error"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "obstacle_record",
        "description": ("Enregistrer un cas réel dans le casebook : symptôme, cause, remède, "
                        "et si ça a RÉELLEMENT résolu. `resolved` ne doit être vrai que si "
                        "c'est constaté."),
        "parameters": {"type": "object", "properties": {
            "tool": {"type": "string"},
            "symptom": {"type": "string"},
            "cause": {"type": "string"},
            "remedy": {"type": "string"},
            "resolved": {"type": "boolean"},
            "category": {"type": "string"},
        }, "required": ["symptom"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "casebook_search",
        "description": "Chercher dans le casebook (FTS5) un symptôme déjà rencontré.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "limit": {"type": "integer"},
        }, "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "casebook_stats",
        "description": "État du casebook : nombre de cas, résolus, répartition par catégorie.",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
]


async def execute(name: str, args: Dict[str, Any]) -> str:
    args = dict(args or {})
    if name == "obstacle_diagnose":
        result = obstacles.diagnose(str(args.get("tool") or ""),
                                    str(args.get("error") or ""),
                                    args.get("context") if isinstance(args.get("context"), dict) else {})
        lines = [f"Catégorie : {result['category']}"
                 + (f" (motif : {result['matched']})" if result.get("matched") else "")]
        for i, step in enumerate(result["steps"], 1):
            target = f" → {step['tool']}" if step.get("tool") else ""
            lines.append(f"{i}. {step['step']}{target} : {step['why']}")
        if result["known_cases"]:
            lines.append("Cas connus :")
            for case in result["known_cases"][:3]:
                lines.append(f"- #{case['id']} [{case['category']}] {case['symptom'][:120]}"
                             f" → {case['remedy'][:120]} (résolu: {case['resolved']})")
        return "\n".join(lines)
    if name == "obstacle_record":
        return json.dumps(obstacles.record(
            str(args.get("tool") or ""), str(args.get("symptom") or ""),
            str(args.get("cause") or ""), str(args.get("remedy") or ""),
            bool(args.get("resolved")), str(args.get("category") or "")),
            ensure_ascii=False)
    if name == "casebook_search":
        result = obstacles.search(str(args.get("query") or ""),
                                  int(args.get("limit") or 5))
        return json.dumps(result, ensure_ascii=False)
    if name == "casebook_stats":
        return json.dumps(obstacles.stats(), ensure_ascii=False)
    return "Erreur: outil obstacle inconnu: " + str(name)
