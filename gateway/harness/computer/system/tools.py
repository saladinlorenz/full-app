# -*- coding: utf-8 -*-
"""Outils System Engine (Phase 4) exposés au registre unique."""
from __future__ import annotations

import json
from typing import Any, Dict

from gateway.harness.computer.system.engine import engine

SCHEMAS = [
    {"type": "function", "function": {
        "name": "system_status",
        "description": "État réel du moteur système : runs actifs, quotas, espace disque, isolation effective.",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_workspace",
        "description": "Crée/inspecte le workspace isolé d'une mission (fichiers réels, chemins).",
        "parameters": {"type": "object", "properties": {"mission_id": {"type": "string"}},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_write_file",
        "description": "Écrit un fichier DANS le workspace de la mission (chemins absolus et '..' refusés). Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"},
            "append": {"type": "boolean", "default": False},
            "mission_id": {"type": "string"}, "approval_token": {"type": "string"}},
            "required": ["path", "content"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_read_file",
        "description": "Lit un fichier du workspace de la mission (lecture confinée).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "limit": {"type": "integer", "default": 100000},
            "mission_id": {"type": "string"}},
            "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_list_files",
        "description": "Liste les fichiers du workspace de la mission.",
        "parameters": {"type": "object", "properties": {
            "subdir": {"type": "string"}, "mission_id": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_run",
        "description": "Exécute une commande locale (shell désactivé) dans le workspace de la mission : timeout dur, quotas, sortie capturée, code retour réel. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "cmd": {"type": "string"}, "timeout": {"type": "number", "default": 60},
            "cwd": {"type": "string"}, "note": {"type": "string"},
            "mission_id": {"type": "string"}, "approval_token": {"type": "string"}},
            "required": ["cmd"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_runs",
        "description": "Historique réel des exécutions de la mission (code retour, durée, timeout).",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "default": 20}, "mission_id": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "system_kill",
        "description": "Arrête un processus lancé par CETTE mission (pid ou run_id), jamais un processus arbitraire. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "pid": {"type": "integer"}, "run_id": {"type": "string"},
            "mission_id": {"type": "string"}, "approval_token": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def _ok(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def execute(name: str, args: Dict[str, Any], mission_id: str = "") -> str:
    mission = str(args.get("mission_id") or mission_id or "")
    if name == "system_status":
        return _ok(engine.status())
    if name == "system_workspace":
        return _ok(engine.info(mission))
    if name == "system_write_file":
        return _ok(engine.write_file(mission, str(args.get("path") or ""),
                                     str(args.get("content") or ""),
                                     bool(args.get("append", False))))
    if name == "system_read_file":
        return _ok(engine.read_file(mission, str(args.get("path") or ""),
                                    int(args.get("limit") or 100000)))
    if name == "system_list_files":
        return _ok(engine.list_files(mission, str(args.get("subdir") or "")))
    if name == "system_run":
        return _ok(engine.run(mission, str(args.get("cmd") or ""),
                              float(args.get("timeout") or 60),
                              str(args.get("cwd") or ""),
                              str(args.get("note") or "")))
    if name == "system_runs":
        return _ok(engine.runs(mission, int(args.get("limit") or 20)))
    if name == "system_kill":
        return _ok(engine.kill(mission, int(args.get("pid") or 0),
                               str(args.get("run_id") or "")))
    raise KeyError(f"outil système inconnu : {name}")
