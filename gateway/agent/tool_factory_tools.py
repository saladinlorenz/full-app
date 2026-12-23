# -*- coding: utf-8 -*-
"""Outils du registre pour la fabrique (bloc 4) : dyn_tool_*, openapi_import, manual_*."""
from __future__ import annotations

import json
from typing import Any, Dict

from gateway.agent import tool_factory

HANDLED = {"dyn_tool_create", "dyn_tool_run", "dyn_tool_list", "dyn_tool_delete",
           "openapi_import", "manual_get", "manual_write", "tool_factory_status"}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "dyn_tool_create",
        "description": ("Créer un outil Python à la volée et le tester réellement. Le code doit "
                        "définir run(args) et renvoyer un dict. Il s'exécute dans un venv "
                        "séparé après analyse statique (ce n'est pas une sandbox noyau). "
                        "`example_args` sert de preuve : sans exécution réussie, l'outil reste "
                        "`verified: false`."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "identifiant a-z0-9_ (3-41)"},
            "description": {"type": "string"},
            "code": {"type": "string", "description": "code Python définissant run(args)"},
            "example_args": {"type": "object", "description": "arguments réels du test"},
            "args_schema": {"type": "object"},
            "timeout": {"type": "number"},
        }, "required": ["name", "code", "example_args"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "dyn_tool_run",
        "description": "Exécuter un outil créé à la volée (python ou HTTP importé d'OpenAPI).",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "args": {"type": "object"},
            "timeout": {"type": "number"},
        }, "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "dyn_tool_list",
        "description": ("Lister les outils créés à la volée avec leur état RÉEL : vérifié ou non, "
                        "exécutions, échecs, SHA-256."),
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "dyn_tool_delete",
        "description": "Supprimer un outil créé à la volée (fichier + entrée base).",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                       "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "openapi_import",
        "description": ("Importer les opérations d'une doc OpenAPI (JSON, ou YAML si PyYAML est "
                        "présent) comme outils HTTP appelables par dyn_tool_run. GET uniquement "
                        "sauf allow_write=true ; une écriture exige confirm=true à chaque appel."),
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string", "description": "chemin local ou URL https publique"},
            "base_url": {"type": "string"}, "prefix": {"type": "string"},
            "allow_write": {"type": "boolean"}, "limit": {"type": "integer"},
            "headers": {"type": "object", "description": "valeurs 'env:VAR' lues à l'appel"},
        }, "required": ["source"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "manual_get",
        "description": ("Manuel d'un outil : schéma réel, limites, alternatives, échelle "
                        "d'obstacles, cas du casebook. Le génère s'il n'existe pas."),
        "parameters": {"type": "object", "properties": {"tool": {"type": "string"}},
                       "required": ["tool"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "manual_write",
        "description": "Écrire (ou réécrire) le manuel d'un outil dans shared/manuals/.",
        "parameters": {"type": "object", "properties": {"tool": {"type": "string"}},
                       "required": ["tool"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "tool_factory_status",
        "description": "État de la fabrique : outils à la volée, vérifiés, exécutions, venv isolé.",
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def execute(name: str, args: Dict[str, Any]) -> str:
    import asyncio
    args = dict(args or {})
    if name == "dyn_tool_create":
        result = await asyncio.to_thread(
            tool_factory.create_python_tool,
            str(args.get("name") or ""), str(args.get("description") or ""),
            str(args.get("code") or ""),
            args.get("example_args") if isinstance(args.get("example_args"), dict) else {},
            args.get("args_schema") if isinstance(args.get("args_schema"), dict) else None,
            float(args.get("timeout") or 60.0))
        return _json(result)
    if name == "dyn_tool_run":
        result = await asyncio.to_thread(
            tool_factory.run_tool, str(args.get("name") or ""),
            args.get("args") if isinstance(args.get("args"), dict) else {},
            args.get("timeout"))
        return _json(result)
    if name == "dyn_tool_list":
        return _json({"ok": True, "tools": tool_factory._list()})
    if name == "dyn_tool_delete":
        return _json(await asyncio.to_thread(tool_factory.delete,
                                             str(args.get("name") or "")))
    if name == "openapi_import":
        result = await asyncio.to_thread(
            tool_factory.import_openapi, str(args.get("source") or ""),
            str(args.get("base_url") or ""), str(args.get("prefix") or "api"),
            bool(args.get("allow_write")), int(args.get("limit") or 12),
            args.get("headers") if isinstance(args.get("headers"), dict) else None)
        return _json(result)
    if name == "manual_write":
        return _json(await asyncio.to_thread(tool_factory.write_manual,
                                             str(args.get("tool") or "")))
    if name == "manual_get":
        tool = str(args.get("tool") or "")
        written = await asyncio.to_thread(tool_factory.write_manual, tool)
        if not written.get("ok"):
            return "Erreur: " + str(written.get("error"))
        try:
            from pathlib import Path
            text = Path(written["path"]).read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            return "Erreur: lecture du manuel impossible: " + str(exc)
        return text + "\n\n(fichier : %s · sha256 : %s)" % (written["path"], written["sha256"])
    if name == "tool_factory_status":
        return _json(tool_factory.stats())
    return "Erreur: outil fabrique inconnu: " + str(name)
