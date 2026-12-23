# -*- coding: utf-8 -*-
"""freellm_tools — visibilité sur l'agrégateur LLM FreeLLMAPI (:3001).

L'agent doit voir l'état réel des routes : quelle chaîne de secours, quelles
clés sont saines ou en cooldown, ce qui a été consommé aujourd'hui. Lecture
seule (DB en mode ro + /livez) ; AUCUN secret renvoyé (jamais encrypted_key,
jamais la clé unifiée) ; aucune inférence déclenchée.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict

import httpx

DB_PATH = Path(os.environ.get(
    "FREEAPI_DB_PATH", str(Path(__file__).resolve().parent.parent / "freellmapi" / "data" / "freeapi.db")))
BASE = os.environ.get("FREELLM_URL", "http://127.0.0.1:3001")


def _ro() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise FileNotFoundError(f"coffre FreeLLMAPI introuvable : {DB_PATH}")
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _fmt_rows(rows) -> str:
    return "\n".join("  - " + " | ".join(str(v) for v in r) for r in rows) or "  (aucun)"


async def tool_freellm_status(args: Dict[str, Any]) -> str:
    section = str(args.get("section") or "all").strip().lower()
    # santé du service
    health = "HORS LIGNE"
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.get(f"{BASE}/livez")
            if r.status_code == 200:
                health = "OK"
    except Exception:
        pass
    parts = [f"FreeLLMAPI ({BASE}) : {health}"]
    if section in ("all", "health"):
        parts.append("Détail santé : voir sections chain/keys/cooldowns/usage.")
    try:
        conn = _ro()
    except Exception as exc:
        parts.append(f"Erreur coffre : {type(exc).__name__}: {exc}")
        return "\n".join(parts)

    try:
        if section in ("all", "chain", "models"):
            rows = conn.execute(
                "SELECT fc.priority, m.platform, m.model_id, COALESCE(m.rpm_limit,'-'), "
                "COALESCE(m.rpd_limit,'-'), m.enabled FROM fallback_config fc "
                "JOIN models m ON m.id=fc.model_db_id ORDER BY fc.priority LIMIT 10").fetchall()
            parts.append("Chaîne de routage (priorité 1 = le local qui ne dort jamais) :\n"
                         + _fmt_rows([tuple(r) for r in rows]))
        if section in ("all", "keys"):
            rows = conn.execute(
                "SELECT platform, label, status, enabled, COALESCE(last_error,'') "
                "FROM api_keys ORDER BY platform").fetchall()
            parts.append("Clés (statut uniquement, jamais le contenu) :\n"
                         + _fmt_rows([tuple(r) for r in rows]))
        if section in ("all", "cooldowns"):
            now_ms = int(time.time() * 1000)
            rows = conn.execute(
                "SELECT platform, model_id, key_id, expires_at_ms FROM rate_limit_cooldowns "
                "ORDER BY expires_at_ms DESC LIMIT 12").fetchall()
            active = [(r["platform"], r["model_id"], r["key_id"],
                       f"{max(0, r['expires_at_ms'] - now_ms) / 1000:.0f}s") for r in rows
                      if r["expires_at_ms"] > now_ms]
            parts.append(f"Cooldowns actifs ({len(active)}) :\n" + _fmt_rows(active))
        if section in ("all", "usage"):
            tot = conn.execute("SELECT COUNT(*), COALESCE(SUM(CASE WHEN status='success' THEN 1 ELSE 0 END),0), "
                               "COALESCE(SUM(input_tokens+output_tokens),0) FROM requests WHERE created_at > "
                               "datetime('now','-1 day')").fetchone()
            byp = conn.execute(
                "SELECT platform, COUNT(*) FROM requests WHERE created_at > datetime('now','-1 day') "
                "GROUP BY platform ORDER BY COUNT(*) DESC LIMIT 8").fetchall()
            parts.append(f"Usage 24 h : {tot[0]} requêtes ({tot[1]} OK), {tot[2]} tokens.\n"
                         "Par plateforme :\n" + _fmt_rows([tuple(r) for r in byp]))
    except sqlite3.Error as exc:
        parts.append(f"Erreur lecture DB : {type(exc).__name__}: {exc}")
    finally:
        conn.close()
    return "\n".join(parts)
