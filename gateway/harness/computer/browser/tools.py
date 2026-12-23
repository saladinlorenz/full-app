# -*- coding: utf-8 -*-
"""Outils navigateur exposés au registre unique de la gateway."""
from __future__ import annotations

import json
from typing import Any, Dict

from gateway.harness.computer.browser.engine import engine


def _ok(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


SCHEMAS = [
    {"type": "function", "function": {
        "name": "browser_start",
        "description": "Démarre le navigateur Chromium réel (Playwright) pour les missions computer-use.",
        "parameters": {"type": "object", "properties": {
            "headless": {"type": "boolean", "default": True}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_stop",
        "description": "Arrête le navigateur et ferme toutes les sessions.",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_create_session",
        "description": "Crée une session navigateur isolée pour une mission (contexte + page + dossier téléchargements).",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"},
            "viewport": {"type": "object", "properties": {
                "width": {"type": "integer"}, "height": {"type": "integer"}}}},
            "required": ["mission_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_close_session",
        "description": "Ferme une session navigateur et sauvegarde son état (cookies, stockage).",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_list_sessions",
        "description": "Liste les sessions navigateur et leur état réel.",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_navigate",
        "description": "Navigue vers une URL http(s). Les hôtes internes/privés sont refusés.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"},
            "url": {"type": "string"},
            "wait_until": {"type": "string", "enum": [
                "load", "domcontentloaded", "networkidle", "commit"]}},
            "required": ["session_id", "url"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_back",
        "description": "Revient à la page précédente.",
        "parameters": {"type": "object", "properties": {"session_id": {"type": "string"}},
                       "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_forward",
        "description": "Avance à la page suivante de l'historique.",
        "parameters": {"type": "object", "properties": {"session_id": {"type": "string"}},
                       "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_reload",
        "description": "Recharge la page courante.",
        "parameters": {"type": "object", "properties": {"session_id": {"type": "string"}},
                       "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_get_url",
        "description": "Retourne l'URL et le titre réels de la page courante.",
        "parameters": {"type": "object", "properties": {"session_id": {"type": "string"}},
                       "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_get_text",
        "description": "Extrait le texte visible de la page (ou d'un sélecteur CSS).",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"},
            "selector": {"type": "string", "default": "body"},
            "limit": {"type": "integer", "default": 20000}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_get_html",
        "description": "Retourne le HTML réel de la page courante.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "limit": {"type": "integer", "default": 60000}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_get_links",
        "description": "Liste les liens réels (texte + URL absolue) de la page.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "limit": {"type": "integer", "default": 300}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_get_forms",
        "description": "Liste les formulaires et leurs champs (nom, type, options).",
        "parameters": {"type": "object", "properties": {"session_id": {"type": "string"}},
                       "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_get_interactive",
        "description": "Liste les éléments interactifs visibles (liens, boutons, champs) avec leur position.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "limit": {"type": "integer", "default": 200}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_screenshot",
        "description": "Capture la page en PNG et enregistre un artefact avec son SHA-256.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"},
            "full_page": {"type": "boolean", "default": False},
            "name": {"type": "string"}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_click",
        "description": "Clique un élément (sélecteur CSS ou texte visible).",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"},
            "selector": {"type": "string"},
            "text": {"type": "string"},
            "index": {"type": "integer", "default": 0}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_type",
        "description": "Remplit un champ (efface puis saisit) ou complète sans effacer si clear=false.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"},
            "selector": {"type": "string"},
            "value": {"type": "string"},
            "clear": {"type": "boolean", "default": True}},
            "required": ["session_id", "selector", "value"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_select",
        "description": "Sélectionne une option dans une liste déroulante.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "selector": {"type": "string"},
            "value": {"type": "string"}},
            "required": ["session_id", "selector", "value"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_check",
        "description": "Coche une case à cocher.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "selector": {"type": "string"}},
            "required": ["session_id", "selector"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_uncheck",
        "description": "Décoche une case à cocher.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "selector": {"type": "string"}},
            "required": ["session_id", "selector"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_press_key",
        "description": "Envoie une touche clavier (ex. Enter, Tab, Escape).",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "key": {"type": "string"}},
            "required": ["session_id", "key"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_scroll",
        "description": "Fait défiler la page (pixels) ou amène un sélecteur en vue.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "x": {"type": "integer", "default": 0},
            "y": {"type": "integer", "default": 600}, "selector": {"type": "string"}},
            "required": ["session_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_focus",
        "description": "Donne le focus à un élément.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "selector": {"type": "string"}},
            "required": ["session_id", "selector"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_download",
        "description": "Télécharge une URL dans le dossier de la mission. Actions sensibles : approbation obligatoire ; extensions exécutables refusées.",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "url": {"type": "string"},
            "filename": {"type": "string"},
            "approval_token": {"type": "string"}},
            "required": ["session_id", "url"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_list_downloads",
        "description": "Liste les téléchargements réels (chemin, taille, SHA-256).",
        "parameters": {"type": "object", "properties": {
            "session_id": {"type": "string"}, "mission_id": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "browser_status",
        "description": "État réel du moteur navigateur et des sessions.",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def execute(name: str, args: Dict[str, Any], mission_id: str = "") -> str:
    if name == "browser_start":
        return _ok(engine.start(headless=bool(args.get("headless", True))))
    if name == "browser_stop":
        return _ok(engine.stop())
    if name == "browser_create_session":
        return _ok(engine.create_session(
            str(args.get("mission_id") or mission_id), args.get("viewport")))
    if name == "browser_close_session":
        return _ok(engine.close_session(str(args.get("session_id") or "")))
    if name == "browser_list_sessions":
        return _ok(engine.list_sessions(str(args.get("mission_id") or mission_id)))
    if name == "browser_navigate":
        return _ok(engine.navigate(str(args.get("session_id") or ""),
                                   str(args.get("url") or ""),
                                   str(args.get("wait_until") or "domcontentloaded")))
    if name in ("browser_back", "browser_forward", "browser_reload"):
        return _ok(engine.history(str(args.get("session_id") or ""), name.split("_", 1)[1]))
    if name in ("browser_get_url",):
        return _ok(engine.info(str(args.get("session_id") or "")))
    if name == "browser_get_text":
        return _ok(engine.text(str(args.get("session_id") or ""),
                               str(args.get("selector") or "body"),
                               int(args.get("limit") or 20000)))
    if name == "browser_get_html":
        return _ok(engine.html(str(args.get("session_id") or ""),
                               int(args.get("limit") or 60000)))
    if name == "browser_get_links":
        return _ok(engine.links(str(args.get("session_id") or ""),
                                int(args.get("limit") or 300)))
    if name == "browser_get_forms":
        return _ok(engine.forms(str(args.get("session_id") or "")))
    if name == "browser_get_interactive":
        return _ok(engine.interactive(str(args.get("session_id") or ""),
                                      int(args.get("limit") or 200)))
    if name == "browser_screenshot":
        return _ok(engine.screenshot(str(args.get("session_id") or ""),
                                     bool(args.get("full_page")),
                                     str(args.get("name") or "")))
    if name == "browser_click":
        return _ok(engine.click(str(args.get("session_id") or ""),
                                str(args.get("selector") or ""),
                                str(args.get("text") or ""),
                                int(args.get("index") or 0)))
    if name == "browser_type":
        return _ok(engine.fill(str(args.get("session_id") or ""),
                               str(args.get("selector") or ""),
                               str(args.get("value") or ""),
                               bool(args.get("clear", True))))
    if name == "browser_select":
        return _ok(engine.select(str(args.get("session_id") or ""),
                                 str(args.get("selector") or ""),
                                 str(args.get("value") or "")))
    if name == "browser_check":
        return _ok(engine.check(str(args.get("session_id") or ""),
                               str(args.get("selector") or ""), True))
    if name == "browser_uncheck":
        return _ok(engine.check(str(args.get("session_id") or ""),
                               str(args.get("selector") or ""), False))
    if name == "browser_press_key":
        return _ok(engine.press(str(args.get("session_id") or ""),
                                str(args.get("key") or "")))
    if name == "browser_scroll":
        return _ok(engine.scroll(str(args.get("session_id") or ""),
                                 int(args.get("x") or 0), int(args.get("y") or 600),
                                 str(args.get("selector") or "")))
    if name == "browser_focus":
        return _ok(engine.focus(str(args.get("session_id") or ""),
                                str(args.get("selector") or "")))
    if name == "browser_download":
        return _ok(engine.download(str(args.get("session_id") or ""),
                                   str(args.get("url") or ""),
                                   str(args.get("filename") or "")))
    if name == "browser_list_downloads":
        return _ok(engine.list_downloads(str(args.get("session_id") or ""),
                                         str(args.get("mission_id") or mission_id)))
    if name == "browser_status":
        return _ok(engine.status())
    raise KeyError(f"outil navigateur inconnu : {name}")
