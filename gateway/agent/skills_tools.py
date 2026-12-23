# -*- coding: utf-8 -*-
"""Bibliothèque de compétences exposée au registre unique (bloc 4).

Le moteur existe déjà (`gateway/agent/skills.py`, base `gateway/jobs.db`) ; il
n'était joignable que par les routes ACOS. Ces outils le rendent utilisable par
l'agent unique : lister, faire correspondre un objectif, enregistrer un run
RÉEL (succès constaté, score, durée) et lire les statistiques.

Aucune compétence n'est inventée : `skill_record` enregistre une exécution qui
a eu lieu, et `learn` reste réservé au chemin ACOS validé.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, Optional

from gateway.agent.skills import SkillEngine

HANDLED = {"skill_list", "skill_match", "skill_record", "skill_stats"}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "skill_list",
        "description": ("Lister les compétences réellement apprises (maturité, fiabilité mesurée, "
                        "domaine). Filtres optionnels."),
        "parameters": {"type": "object", "properties": {
            "maturity": {"type": "string"}, "domain": {"type": "string"},
            "status": {"type": "string"}, "limit": {"type": "integer"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "skill_match",
        "description": ("Trouver les compétences qui correspondent à un objectif, avec le score "
                        "de correspondance et la raison (lexical + trigrammes)."),
        "parameters": {"type": "object", "properties": {
            "objective": {"type": "string"}, "limit": {"type": "integer"},
        }, "required": ["objective"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "skill_record",
        "description": ("Enregistrer une exécution RÉELLE d'une compétence (succès constaté ou "
                        "échec). C'est ce qui fait bouger la fiabilité mesurée."),
        "parameters": {"type": "object", "properties": {
            "skill_id": {"type": "string"}, "success": {"type": "boolean"},
            "score": {"type": "number"}, "error": {"type": "string"},
            "seconds": {"type": "number"}, "mission_id": {"type": "string"},
        }, "required": ["skill_id", "success"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "skill_stats",
        "description": "Statistiques de la bibliothèque : total, actives, utilisables, domaines.",
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
]

_ENGINE: Optional[SkillEngine] = None


def _engine() -> SkillEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = SkillEngine()
    return _ENGINE


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def execute(name: str, args: Dict[str, Any]) -> str:
    args = dict(args or {})
    if name == "skill_list":
        items = await asyncio.to_thread(
            _engine().list, str(args.get("maturity") or ""), str(args.get("domain") or ""),
            str(args.get("status") or ""), int(args.get("limit") or 50))
        return _json({"ok": True, "skills": items, "count": len(items)})
    if name == "skill_match":
        result = await asyncio.to_thread(_engine().match,
                                         str(args.get("objective") or ""),
                                         int(args.get("limit") or 5))
        return _json(result)
    if name == "skill_record":
        result = await asyncio.to_thread(
            _engine().record_run, str(args.get("skill_id") or ""),
            success=bool(args.get("success")), score=float(args.get("score") or 0.0),
            error=str(args.get("error") or ""), seconds=float(args.get("seconds") or 0.0),
            mission_id=str(args.get("mission_id") or ""))
        return _json(result)
    if name == "skill_stats":
        return _json(await asyncio.to_thread(_engine().stats))
    return "Erreur: outil compétence inconnu: " + str(name)
