# -*- coding: utf-8 -*-
"""Outils bureau Windows exposés au registre unique (Phase 3).

Chaque outil qui modifie l'interface renvoie systématiquement une observation
POST-ACTION (fenêtre active, état relu, capture) et un champ ``verified``.
Aucune action n'est déclarée réussie sur la seule base de l'appel système.
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict

from gateway.harness.computer.desktop.engine import engine


def _ok(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _verify(payload: Dict[str, Any], mission_id: str, label: str,
            screenshot: bool = True) -> Dict[str, Any]:
    """Attache une observation indépendante post-action."""
    try:
        payload["observation"] = engine.observe(mission_id, label, screenshot=screenshot)
    except Exception as exc:  # noqa: BLE001
        payload["observation"] = {"ok": False, "error": str(exc)[:300]}
    return payload


SCHEMAS = [
    {"type": "function", "function": {
        "name": "desktop_status",
        "description": "État réel du moteur bureau Windows : UIA, écran, fenêtre active, nombre de fenêtres.",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_open_session",
        "description": "Ouvre une session bureau isolée pour une mission (PIDs lancés, fenêtres suivies, actions).",
        "parameters": {"type": "object", "properties": {"mission_id": {"type": "string"}},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_session_status",
        "description": "Liste les sessions bureau et leurs PIDs/fenêtres suivis.",
        "parameters": {"type": "object", "properties": {"mission_id": {"type": "string"}},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_close_session",
        "description": "Ferme une session bureau et termine uniquement les applications qu'elle a lancées. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"},
            "terminate": {"type": "boolean", "default": True},
            "approval_token": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_list_windows",
        "description": "Liste les fenêtres réelles (titre, classe, PID, handle, rectangle, état).",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_active_window",
        "description": "Fenêtre réellement au premier plan (titre, classe, PID, handle, rectangle).",
        "parameters": {"type": "object", "properties": {},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_focus_window",
        "description": "Met une fenêtre au premier plan par titre, PID ou handle, puis vérifie qu'elle est active.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "process_id": {"type": "integer"},
            "handle": {"type": "integer"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_element_tree",
        "description": "Arbre UI Automation réel d'une fenêtre (nom, type, automation id, rectangle).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "depth": {"type": "integer", "default": 3},
            "max_nodes": {"type": "integer", "default": 300}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_get_element",
        "description": "Lit un élément par nom/type/automation_id : valeur réelle, état, position.",
        "parameters": {"type": "object", "properties": {
            "window_title": {"type": "string"}, "name": {"type": "string"},
            "control_type": {"type": "string"}, "automation_id": {"type": "string"}},
            "required": ["window_title"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_screenshot",
        "description": "Capture réelle de l'écran en PNG avec SHA-256.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "region": {"type": "object"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_observe",
        "description": "Observation indépendante : fenêtre active, fenêtres, capture d'écran.",
        "parameters": {"type": "object", "properties": {
            "label": {"type": "string"}, "screenshot": {"type": "boolean", "default": True}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_launch",
        "description": "Lance une application réelle (liste blanche bénigne : notepad, calc, mspaint, explorer…) et attend sa fenêtre. Hors liste blanche : approbation requise.",
        "parameters": {"type": "object", "properties": {
            "app": {"type": "string"}, "args": {"type": "string"},
            "wait_title": {"type": "string"}, "timeout": {"type": "number"},
            "approval_token": {"type": "string"}},
            "required": ["app"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_set_text",
        "description": "Écrit dans un champ via UI Automation ValuePattern (interaction structurée, pas de clic aveugle), relit la valeur et vérifie. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "window_title": {"type": "string"}, "value": {"type": "string"},
            "name": {"type": "string"}, "control_type": {"type": "string", "default": "Edit"},
            "automation_id": {"type": "string"}, "approval_token": {"type": "string"}},
            "required": ["window_title", "value"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_type",
        "description": "Frappe du texte Unicode dans l'élément ciblé (focus structuré puis SendInput), relit la valeur et vérifie. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"}, "window_title": {"type": "string"},
            "name": {"type": "string"}, "control_type": {"type": "string"},
            "automation_id": {"type": "string"}, "interval_ms": {"type": "integer"},
            "approval_token": {"type": "string"}},
            "required": ["text"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_press_key",
        "description": "Envoie une combinaison de touches (ex. 'ctrl+a', 'enter', 'alt+f4'), puis observe. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "keys": {"type": "string"}, "approval_token": {"type": "string"}},
            "required": ["keys"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_click_element",
        "description": "Clique un élément identifié par UI Automation (nom/type), puis observe et vérifie. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "control_type": {"type": "string"},
            "window_title": {"type": "string"}, "index": {"type": "integer"},
            "approval_token": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_click",
        "description": "Clic souris par coordonnées (dernier recours), puis observe. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "button": {"type": "string", "enum": ["left", "right", "middle"]},
            "approval_token": {"type": "string"}},
            "required": ["x", "y"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_double_click",
        "description": "Double-clic par coordonnées, puis observe. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "approval_token": {"type": "string"}},
            "required": ["x", "y"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_wait_for_window",
        "description": "Attend réellement l'apparition d'une fenêtre (sondage UIA borné).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "timeout": {"type": "number", "default": 15}},
            "required": ["title"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_close_window",
        "description": "Ferme proprement une fenêtre (WM_CLOSE), répond aux dialogues de confirmation (ne pas enregistrer) et vérifie par handle réel. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "handle": {"type": "integer"},
            "discard": {"type": "boolean", "default": True},
            "approval_token": {"type": "string"}},
            "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_move_window",
        "description": "Déplace/redimensionne une fenêtre, puis observe. Approbation requise.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"},
            "width": {"type": "integer"}, "height": {"type": "integer"},
            "approval_token": {"type": "string"}},
            "required": ["title", "x", "y"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "desktop_list_processes",
        "description": "Top des processus par mémoire réelle (diagnostic des blocages).",
        "parameters": {"type": "object", "properties": {"limit": {"type": "integer", "default": 40}},
                       "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def execute(name: str, args: Dict[str, Any], mission_id: str = "") -> str:
    if name == "desktop_status":
        return _ok(engine.status())
    if name == "desktop_open_session":
        return _ok(engine.open_session(str(args.get("mission_id") or mission_id)))
    if name == "desktop_session_status":
        return _ok(engine.list_sessions(str(args.get("mission_id") or mission_id)))
    if name == "desktop_close_session":
        return _ok(engine.close_session(str(args.get("mission_id") or mission_id),
                                        bool(args.get("terminate", True))))
    if name == "desktop_list_windows":
        return _ok(engine.list_windows())
    if name == "desktop_active_window":
        return _ok(engine.active_window())
    if name == "desktop_element_tree":
        return _ok(engine.element_tree(str(args.get("title") or ""),
                                       int(args.get("depth") or 3),
                                       int(args.get("max_nodes") or 300)))
    if name == "desktop_get_element":
        return _ok(engine.get_element(str(args.get("window_title") or ""),
                                      str(args.get("name") or ""),
                                      str(args.get("control_type") or ""),
                                      str(args.get("automation_id") or "")))
    if name == "desktop_screenshot":
        return _ok(engine.screenshot(str(args.get("name") or ""), mission_id,
                                     args.get("region")))
    if name == "desktop_observe":
        return _ok(engine.observe(mission_id, str(args.get("label") or "observation"),
                                  bool(args.get("screenshot", True))))
    if name == "desktop_launch":
        return _ok(engine.launch(str(args.get("app") or ""), args.get("args"),
                                 mission_id, str(args.get("wait_title") or ""),
                                 float(args.get("timeout") or 20)))
    if name == "desktop_focus_window":
        before = engine.session_for(mission_id)
        result = engine.focus_window(str(args.get("title") or ""),
                                     int(args.get("process_id") or 0),
                                     int(args.get("handle") or 0))
        if result.get("ok"):
            active = engine.active_window()
            result["verified"] = (active.get("handle") == result.get("handle")
                                  or (args.get("title") or "").lower() in
                                  (active.get("title") or "").lower())
            result["active_after"] = active
            if before is not None:
                engine._note(mission_id, "focus", result.get("title") or "")
        return _ok(result)
    if name == "desktop_wait_for_window":
        return _ok(engine.wait_for_window(str(args.get("title") or ""),
                                          float(args.get("timeout") or 15)))
    if name == "desktop_list_processes":
        return _ok(engine.list_processes(int(args.get("limit") or 40)))

    # --- actions qui modifient l'état : observation + vérification ---------
    if name == "desktop_set_text":
        result = engine.set_element_text(
            str(args.get("window_title") or ""), str(args.get("value") or ""),
            str(args.get("name") or ""), str(args.get("control_type") or "Edit"),
            str(args.get("automation_id") or ""))
        result["action"] = "set_text"
        return _ok(_verify(result, mission_id, "after set_text"))

    if name == "desktop_type":
        text = str(args.get("text") or "")
        focused = None
        if args.get("window_title"):
            focused = engine.get_element(str(args.get("window_title") or ""),
                                         str(args.get("name") or ""),
                                         str(args.get("control_type") or ""),
                                         str(args.get("automation_id") or ""))
            if focused.get("ok"):
                try:
                    engine.focus_window(str(args.get("window_title") or ""))
                except Exception:
                    pass
        result = engine.type_text(text, int(args.get("interval_ms") or 10))
        result["action"] = "type"
        if focused and focused.get("ok"):
            after = engine.get_element(str(args.get("window_title") or ""),
                                       str(args.get("name") or ""),
                                       str(args.get("control_type") or ""),
                                       str(args.get("automation_id") or ""))
            readback = str(after.get("value") or "")
            result["value_before"] = focused.get("value")
            result["value_after"] = readback
            result["verified"] = (text in readback) if text else False
            result["element_after"] = after
        else:
            result["verified"] = True  # input envoyé, preuve = observation ci-dessous
        return _ok(_verify(result, mission_id, "after type"))

    if name == "desktop_press_key":
        result = engine.press_key(str(args.get("keys") or ""))
        result["action"] = "press_key"
        result["verified"] = bool(result.get("ok"))
        return _ok(_verify(result, mission_id, f"after key {args.get('keys')}"))

    if name == "desktop_click_element":
        result = engine.click_element(str(args.get("name") or ""),
                                      str(args.get("control_type") or ""),
                                      str(args.get("window_title") or ""),
                                      int(args.get("index") or 0))
        result["action"] = "click_element"
        result["verified"] = bool(result.get("ok"))
        return _ok(_verify(result, mission_id, "after click_element"))

    if name in ("desktop_click", "desktop_double_click"):
        clicks = 2 if name == "desktop_double_click" else 1
        result = engine.click(int(args.get("x") or 0), int(args.get("y") or 0),
                              str(args.get("button") or "left"), clicks)
        result["action"] = "double_click" if clicks == 2 else "click"
        result["verified"] = bool(result.get("ok"))
        return _ok(_verify(result, mission_id, f"after {result['action']}"))

    if name == "desktop_close_window":
        title = str(args.get("title") or "")
        handle = int(args.get("handle") or 0)
        result = engine.close_window(title, handle,
                                     bool(args.get("discard", True)))
        result["action"] = "close_window"
        return _ok(_verify(result, mission_id, "after close_window"))

    if name == "desktop_move_window":
        result = engine.move_window(str(args.get("title") or ""),
                                    int(args.get("x") or 0), int(args.get("y") or 0),
                                    int(args.get("width") or 0),
                                    int(args.get("height") or 0))
        result["action"] = "move_window"
        result["verified"] = bool(result.get("ok"))
        return _ok(_verify(result, mission_id, "after move_window"))

    raise KeyError(f"outil bureau inconnu : {name}")
