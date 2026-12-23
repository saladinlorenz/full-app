# -*- coding: utf-8 -*-
"""Façade unique des outils Harness pour le registre de la gateway.

Expose `SCHEMAS`, `HANDLED` et `execute()` comme les autres familles
(`mission_tools`, `rigor_tools`…). Aucune boucle autonome : c'est le runtime
de la gateway qui appelle `execute()`.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from gateway.harness.computer.browser import tools as browser_tools
from gateway.harness.computer.desktop import tools as desktop_tools
from gateway.harness.computer.system import tools as system_tools
from gateway.harness import runtime as harness_runtime

SCHEMAS: List[dict] = (
    browser_tools.SCHEMAS
    + desktop_tools.SCHEMAS
    + system_tools.SCHEMAS
    + [
        {"type": "function", "function": {
            "name": "harness_status",
            "description": "État agrégé du Harness : moteurs navigateur/bureau, journal, sessions, artefacts.",
            "parameters": {"type": "object", "properties": {},
                           "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "harness_verify",
            "description": "Vérification réelle des moteurs : lance Chromium, teste UI Automation, journal, disque.",
            "parameters": {"type": "object", "properties": {},
                           "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "harness_recover",
            "description": "Récupération : sessions navigateur orphelines, temp, jetons expirés.",
            "parameters": {"type": "object", "properties": {},
                           "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "harness_events",
            "description": "Journal réel des événements Harness (filtrable par mission/type).",
            "parameters": {"type": "object", "properties": {
                "limit": {"type": "integer", "default": 50},
                "mission_id": {"type": "string"}, "type": {"type": "string"}},
                "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "harness_approve",
            "description": "Demande/émet un jeton d'approbation humaine pour une action sensible (usage unique, expiration courte). Pour system_run/system_kill, une décision ACOS approuvée (acos_request_id) est obligatoire.",
            "parameters": {"type": "object", "properties": {
                "tool": {"type": "string"}, "args": {"type": "object"},
                "mission_id": {"type": "string"},
                "ttl_seconds": {"type": "integer", "default": 600},
                "acos_request_id": {"type": "string"},
                "reason": {"type": "string"}},
                "required": ["tool"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "harness_remember",
            "description": "Écrit un fait durable dans la mémoire existante du système (source obligatoire). Approbation requise.",
            "parameters": {"type": "object", "properties": {
                "text": {"type": "string"}, "source": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "approval_token": {"type": "string"}},
                "required": ["text", "source"], "additionalProperties": False}}},
        {"type": "function", "function": {
            "name": "harness_recall",
            "description": "Recherche dans la mémoire existante du système (FTS).",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string"}, "limit": {"type": "integer", "default": 8}},
                "required": ["query"], "additionalProperties": False}}},
    ]
)

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def execute(name: str, args: Dict[str, Any], mission_id: str = "") -> str:
    payload = dict(args or {})
    token = str(payload.pop("approval_token", "") or "")
    mission = str(mission_id or payload.get("mission_id") or "")
    return harness_runtime.execute(name, payload, mission_id=mission,
                                   approval_token=token)


for _schema in SCHEMAS:
    _fn = _schema.get("function") or {}
    if _fn.get("name") not in HANDLED:  # pragma: no cover — garde-fou
        raise RuntimeError(f"schéma Harness non routé : {_fn.get('name')}")
