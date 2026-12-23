# -*- coding: utf-8 -*-
"""Outils de la boucle client (bloc 6) : CRM, sources publiques, preuves, qualité."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from gateway.agent import client_loop

HANDLED = {"client_loop_status", "client_add", "client_list", "client_note",
           "source_add", "source_sync", "source_list", "source_items",
           "proof_add", "proof_list", "quality_check"}

SCHEMAS = [
    {"type": "function", "function": {
        "name": "client_loop_status",
        "description": ("État de la boucle client : contacts, sources, éléments ingérés, preuves. "
                        "Rappelle que l'automatisation des plateformes connectées est désactivée."),
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "client_add",
        "description": "Créer ou mettre à jour un contact CRM (nom unique, étape du pipeline).",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "email": {"type": "string"},
            "company": {"type": "string"}, "stage": {"type": "string"},
            "tags": {"type": "string"},
        }, "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "client_list",
        "description": "Lister les contacts CRM avec le nombre de notes.",
        "parameters": {"type": "object", "properties": {
            "stage": {"type": "string"}, "limit": {"type": "integer", "default": 100},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "client_note",
        "description": "Ajouter une note réelle à un contact (échange, appel, devis).",
        "parameters": {"type": "object", "properties": {
            "client_id": {"type": "integer"}, "note": {"type": "string"},
            "kind": {"type": "string", "default": "note"},
        }, "required": ["client_id", "note"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "source_add",
        "description": ("Déclarer une source publique à lire : rss, atom, json, csv ou page. "
                        "`automation_allowed` reste false : aucune automatisation de plateforme."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "kind": {"type": "string", "enum": ["rss", "atom", "json", "csv", "page"]},
            "url": {"type": "string", "description": "URL publique ou chemin local (csv)"},
            "options": {"type": "object", "description": "list_path/title/url/summary…"},
            "automation_allowed": {"type": "boolean", "default": False},
            "allow_local": {"type": "boolean", "default": False},
        }, "required": ["name", "kind", "url"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "source_sync",
        "description": ("Lire une source maintenant et ingérer les éléments nouveaux (dédupliqués "
                        "par empreinte). Ne publie rien, ne se connecte nulle part."),
        "parameters": {"type": "object", "properties": {"source_id": {"type": "integer"}},
                       "required": ["source_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "source_list",
        "description": "Lister les sources déclarées avec leur dernier état de synchronisation.",
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "source_items",
        "description": "Lire les éléments ingérés (titre, lien, résumé, date).",
        "parameters": {"type": "object", "properties": {
            "source_id": {"type": "integer", "default": 0},
            "limit": {"type": "integer", "default": 50},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "proof_add",
        "description": ("Enregistrer une preuve réelle : le fichier doit exister ; taille et "
                        "SHA-256 sont calculés maintenant (aucune preuve inventée)."),
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "path": {"type": "string"},
            "kind": {"type": "string", "enum": ["document", "video", "image", "page", "json",
                                                "log", "archive"]},
            "client_id": {"type": "integer", "default": 0}, "meta": {"type": "object"},
        }, "required": ["title", "path"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "proof_list",
        "description": "Lister les preuves enregistrées avec leur empreinte SHA-256.",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "default": 50}, "kind": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "quality_check",
        "description": ("Contrôle qualité déterministe : document (longueur, structure, "
                        "répétition, langue FR/EN/AR) ou vidéo (ffprobe : durée, dimensions, "
                        "audio). Rend un verdict et les problèmes chiffrés."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "kind": {"type": "string", "enum": ["document", "video"], "default": "document"},
            "expected_language": {"type": "string", "enum": ["fr", "en", "ar", ""]},
            "min_words": {"type": "integer", "default": 120},
        }, "required": ["path"], "additionalProperties": False}}},
]


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


async def execute(name: str, args: Dict[str, Any]) -> str:
    args = dict(args or {})
    if name == "client_loop_status":
        return _json(await asyncio.to_thread(client_loop.status))
    if name == "client_add":
        return _json(await asyncio.to_thread(
            client_loop.client_add, str(args.get("name") or ""), str(args.get("email") or ""),
            str(args.get("company") or ""), str(args.get("stage") or "prospect"),
            str(args.get("tags") or "")))
    if name == "client_list":
        return _json(await asyncio.to_thread(client_loop.clients, str(args.get("stage") or ""),
                                             int(args.get("limit") or 100)))
    if name == "client_note":
        return _json(await asyncio.to_thread(client_loop.client_note,
                                             int(args.get("client_id") or 0),
                                             str(args.get("note") or ""),
                                             str(args.get("kind") or "note")))
    if name == "source_add":
        return _json(await asyncio.to_thread(
            client_loop.source_add, str(args.get("name") or ""), str(args.get("kind") or ""),
            str(args.get("url") or ""),
            args.get("options") if isinstance(args.get("options"), dict) else None,
            bool(args.get("automation_allowed")), bool(args.get("allow_local"))))
    if name == "source_sync":
        return _json(await asyncio.to_thread(client_loop.sync, int(args.get("source_id") or 0)))
    if name == "source_list":
        return _json(await asyncio.to_thread(client_loop.sources))
    if name == "source_items":
        return _json(await asyncio.to_thread(client_loop.items, int(args.get("source_id") or 0),
                                             int(args.get("limit") or 50)))
    if name == "proof_add":
        return _json(await asyncio.to_thread(
            client_loop.proof_add, str(args.get("title") or ""), str(args.get("path") or ""),
            str(args.get("kind") or "document"), int(args.get("client_id") or 0),
            args.get("meta") if isinstance(args.get("meta"), dict) else None))
    if name == "proof_list":
        return _json(await asyncio.to_thread(client_loop.proofs,
                                             int(args.get("limit") or 50),
                                             str(args.get("kind") or "")))
    if name == "quality_check":
        return _json(await asyncio.to_thread(
            client_loop.quality, str(args.get("path") or ""),
            str(args.get("kind") or "document"), str(args.get("expected_language") or ""),
            int(args.get("min_words") or 120)))
    return "Erreur: outil boucle client inconnu: " + str(name)
