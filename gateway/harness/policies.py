# -*- coding: utf-8 -*-
"""Politique de sécurité du Harness.

Principe : une action qui peut modifier l'état de la machine (clic bureau,
frappe clavier, commande système, téléchargement) exige une **approbation
humaine explicite** matérialisée par un jeton à usage unique. Tout le reste
(navigation, lecture DOM, capture, listing) est automatique mais journalisé.

Les blocages durs (localhost, domaines privés, extensions exécutables,
commandes destructrices) ne sont jamais approuvables : ils sont refusés.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

# Outils qui exigent une approbation humaine (jeton à usage unique).
APPROVAL_TOOLS = {
    "desktop_click",
    "desktop_double_click",
    "desktop_type",
    "desktop_press_key",
    "desktop_click_element",
    "desktop_close_window",
    "desktop_close_session",
    "desktop_move_window",
    "desktop_set_text",
    "desktop_launch",
    "system_run",
    "system_write_file",
    "system_kill",
    "browser_download",
    # Règle AGENTS.md §9 : cliquer, saisir ou cocher modifie l'état de la page.
    "browser_click",
    "browser_type",
    "browser_press_key",
    "browser_select",
    "browser_check",
    "browser_uncheck",
    "browser_evaluate",
    "harness_remember",
}

# Domaines toujours bloqués (jamais approuvables).
BLOCKED_HOST_PATTERNS = [
    r"^localhost$", r"\.local$", r"^127\.", r"^10\.", r"^192\.168\.",
    r"^172\.(1[6-9]|2\d|3[01])\.", r"^169\.254\.", r"^0\.0\.0\.0$",
    r"^\[?::1\]?$", r"metadata\.google\.internal",
]

# Extensions de fichiers jamais téléchargées automatiquement.
DANGEROUS_EXTENSIONS = {
    ".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".pif", ".vbs", ".vbe",
    ".js", ".jse", ".wsf", ".wsh", ".ps1", ".psm1", ".hta", ".cpl", ".jar",
    ".dll", ".sys", ".lnk", ".reg", ".msc",
}

# Commandes système toujours refusées (destructrices ou exfiltration).
FORBIDDEN_COMMAND_PATTERNS = [
    r"\brm\s+-rf\s+[/~]", r"\bformat\s+[a-z]:", r"\bshutdown\b", r"\breboot\b",
    r"Remove-Item\s+.*-Recurse.*[A-Za-z]:\\?\s*$", r"\bdiskpart\b", r"\bmkfs\b",
    r"\bdel\s+/[sfq]\b", r"\breg\s+delete\b", r"\bcipher\s+/w\b",
    r"curl\s+.*\|\s*(ba)?sh", r"iwr\s+.*\|\s*iex", r"Invoke-Expression",
    r":\(\)\s*\{.*\};:", r"\bchmod\s+777\s+/", r"\bnc\s+-e\b",
]

_COMMAND_WHITELIST = {
    "python", "python3", "py", "pip", "node", "npm", "npx", "git", "dir", "ls",
    "type", "cat", "echo", "where", "which", "ffmpeg", "ffprobe", "curl",
    "Get-ChildItem", "Get-Content", "Test-Path", "Get-Process", "Get-Date",
}


def _hash_args(args: Any) -> str:
    try:
        raw = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        raw = str(args)
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:32]


def is_host_blocked(url: str) -> Tuple[bool, str]:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception as exc:  # noqa: BLE001
        return True, f"URL illisible : {exc}"
    if parsed.scheme not in ("http", "https"):
        return True, f"schéma non autorisé : {parsed.scheme!r}"
    host = (parsed.hostname or "").lower().strip(".")
    if not host:
        return True, "hôte absent"
    for pattern in BLOCKED_HOST_PATTERNS:
        if re.search(pattern, host):
            return True, f"hôte interne/bloqué : {host}"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return True, f"adresse IP privée : {host}"
    except ValueError:
        pass
    return False, ""


def extension_blocked(filename: str) -> bool:
    return Path(str(filename or "")).suffix.lower() in DANGEROUS_EXTENSIONS


def command_verdict(cmd: str) -> Tuple[str, str]:
    """('ok'|'approval'|'denied', raison)."""
    text = str(cmd or "").strip()
    if not text:
        return "denied", "commande vide"
    lowered = text.lower()
    for pattern in FORBIDDEN_COMMAND_PATTERNS:
        if re.search(pattern, lowered, re.IGNORECASE):
            return "denied", f"commande destructrice détectée ({pattern})"
    first = text.split()[0].strip('"\'')
    name = Path(first).name
    if name not in _COMMAND_WHITELIST:
        return "approval", f"exécutable hors liste blanche : {name}"
    return "ok", ""


def needs_approval(tool: str) -> bool:
    return tool in APPROVAL_TOOLS


# Outils qui, en plus du jeton Harness, exigent une décision humaine déjà
# rendue dans la porte ACOS (même outil, mêmes arguments métier).
ACOS_APPROVAL_TOOLS = {"system_run", "system_kill"}

_CONTROL_KEYS = ("mission_id", "approval_token", "approval_request_id")


def _business_args(args: Any) -> Dict[str, Any]:
    return {k: v for k, v in dict(args or {}).items() if k not in _CONTROL_KEYS}


def acos_decision_approved(request_id: str, tool: str, args: Any) -> Tuple[bool, str]:
    """Vérifie qu'une décision ACOS **approuvée** couvre exactement cette action."""
    rid = str(request_id or "").strip()
    if not rid:
        return False, "identifiant de décision ACOS requis"
    try:
        from gateway.agent import store
        path = store.default_db_path()
        if not Path(path).is_file():
            return False, f"base de permissions introuvable : {path}"
        conn = sqlite3.connect(str(path), timeout=10)
        try:
            row = conn.execute(
                "SELECT tool, status, args_json FROM permission_requests WHERE id=?",
                (rid,)).fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        return False, f"lecture de la décision impossible : {type(exc).__name__}: {exc}"
    if not row:
        return False, f"décision ACOS inconnue : {rid}"
    row_tool, status, raw_args = row[0], row[1], row[2]
    if status != "approved":
        return False, f"décision ACOS non approuvée (statut : {status})"
    if str(row_tool) != tool:
        return False, f"décision ACOS émise pour {row_tool}, pas {tool}"
    try:
        stored = _business_args(json.loads(raw_args or "{}"))
    except Exception:
        stored = {}
    if json.dumps(stored, sort_keys=True, default=str) != json.dumps(
            _business_args(args), sort_keys=True, default=str):
        return False, "les arguments diffèrent de ceux de la décision ACOS"
    return True, "décision ACOS approuvée"


# ---------------------------------------------------------------------------
# Jetons d'approbation (persistés, usage unique, expiration courte)
# ---------------------------------------------------------------------------

def issue_approval(tool: str, mission_id: str, args: Any, ttl_seconds: int = 600,
                   reason: str = "") -> Dict[str, Any]:
    from gateway.harness import events
    events.init_db()
    token = "ap_" + secrets.token_hex(16)
    now = time.time()
    conn = events._connect()  # noqa: SLF001 — même paquet
    try:
        conn.execute(
            "INSERT INTO approvals (token, tool, mission_id, args_hash, created, expires, used, reason)"
            " VALUES (?,?,?,?,?,?,0,?)",
            (token, tool, mission_id, _hash_args(args), now, now + ttl_seconds, reason[:500]))
        conn.commit()
    finally:
        conn.close()
    events.record("APPROVAL_ISSUED", mission_id=mission_id, tool=tool, status="ok",
                  detail=f"jeton {token[:10]}… valide {ttl_seconds}s")
    return {"approval_token": token, "tool": tool, "mission_id": mission_id,
            "expires_in": ttl_seconds}


def consume_approval(token: str, tool: str, mission_id: str, args: Any) -> Tuple[bool, str]:
    if not token:
        return False, "jeton d'approbation absent"
    from gateway.harness import events
    events.init_db()
    conn = events._connect()
    try:
        row = conn.execute("SELECT * FROM approvals WHERE token=?", (token,)).fetchone()
        if row is None:
            return False, "jeton inconnu"
        record = dict(row)
        if record["used"]:
            return False, "jeton déjà utilisé"
        if record["expires"] < time.time():
            return False, "jeton expiré"
        if record["tool"] != tool:
            return False, f"jeton émis pour {record['tool']}, pas {tool}"
        if (record["mission_id"] or "") != (mission_id or ""):
            return False, "jeton émis pour une autre mission"
        if record["args_hash"] != _hash_args(args):
            return False, "les arguments diffèrent de ceux approuvés"
        conn.execute("UPDATE approvals SET used=1 WHERE token=?", (token,))
        conn.commit()
        return True, "approuvé"
    finally:
        conn.close()
