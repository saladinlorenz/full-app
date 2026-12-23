# -*- coding: utf-8 -*-
"""Portée des données : ``prod`` (réel) ou ``proof`` (preuve/démonstration).

Règle unique appliquée par le code : les rapports, revues et décisions ne
lisent que ``env='prod'``. Les données de preuve restent consultables avec
``env='proof'`` et peuvent être archivées puis purgées par ``proof_purge``.

Aucune suppression silencieuse : ``purge_proof`` écrit d'abord une sauvegarde
SQLite complète, puis supprime uniquement les lignes ``proof``.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List

ENVS = ("prod", "proof")
DEFAULT_ENV = "prod"

# Tables de la base revenu qui portent un champ env.
REVENUE_TABLES = ("ventures", "opportunities", "proposals", "revenues", "scans",
                  "publications")
# Tables de la base agent (missions) qui portent un champ env.
AGENT_TABLES = ("missions",)


def normalize_env(value: Any) -> str:
    env = str(value or DEFAULT_ENV).strip().lower()
    return env if env in ENVS else DEFAULT_ENV


def ensure_env_column(conn: sqlite3.Connection, table: str,
                      default: str = DEFAULT_ENV) -> bool:
    """Ajoute ``env`` à une table existante. Renvoie True si la colonne a été créée."""
    try:
        cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return False
    if not cols or "env" in cols:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN env TEXT NOT NULL DEFAULT '{default}'")
    conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_env ON {table}(env)")
    return True


def ensure_env_columns(conn: sqlite3.Connection, tables: Iterable[str]) -> List[str]:
    created = []
    for table in tables:
        if ensure_env_column(conn, table):
            created.append(table)
    return created


def _proof_venture_ids(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute(
        "SELECT id FROM ventures WHERE lower(name) LIKE 'preuve%' "
        "OR lower(objective) LIKE 'preuve%' OR env='proof'").fetchall()
    return [str(r[0]) for r in rows]


def migrate_revenue_proof_rows(db_path: Path | str) -> Dict[str, int]:
    """Marque ``proof`` les données de démonstration déjà présentes.

    Critères explicites (aucune supposition) :
      * mandat dont le nom/objectif commence par « Preuve » ;
      * lignes déjà marquées ``proof`` ;
      * opportunités, propositions, revenus et scans rattachés à ces mandats ;
      * revenus dont la référence contient ``PREUVE``.
    """
    path = Path(db_path)
    if not path.is_file():
        return {}
    conn = sqlite3.connect(str(path), timeout=20)
    counts: Dict[str, int] = {}
    try:
        ensure_env_columns(conn, REVENUE_TABLES)
        venture_ids = _proof_venture_ids(conn)
        placeholders = ",".join("?" for _ in venture_ids) or "''"
        if venture_ids:
            for table in ("opportunities", "proposals", "revenues", "scans"):
                cur = conn.execute(
                    f"UPDATE {table} SET env='proof' WHERE venture_id IN ({placeholders}) "
                    f"AND env<>'proof'", venture_ids)
                counts[table] = counts.get(table, 0) + max(0, cur.rowcount)
            cur = conn.execute(
                f"UPDATE ventures SET env='proof' WHERE id IN ({placeholders}) AND env<>'proof'",
                venture_ids)
            counts["ventures"] = max(0, cur.rowcount)
        cur = conn.execute(
            "UPDATE revenues SET env='proof' WHERE upper(ref) LIKE '%PREUVE%' AND env<>'proof'")
        counts["revenues"] = counts.get("revenues", 0) + max(0, cur.rowcount)
        conn.commit()
    finally:
        conn.close()
    return counts


def _backup(db_path: Path) -> Path:
    folder = db_path.parent / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{db_path.stem}-{time.strftime('%Y%m%d-%H%M%S')}.db"
    shutil.copy2(db_path, target)
    return target


def purge_proof(db_path: Path | str, backup: bool = True) -> Dict[str, Any]:
    """Archive puis supprime toutes les lignes ``env='proof'``.

    La sauvegarde est obligatoire par défaut ; sans elle, la fonction refuse.
    """
    path = Path(db_path)
    if not path.is_file():
        return {"ok": False, "error": f"base absente : {path}"}
    backup_path = _backup(path) if backup else None
    if backup and (not backup_path or not backup_path.is_file()):
        return {"ok": False, "error": "sauvegarde impossible : purge annulée"}
    conn = sqlite3.connect(str(path), timeout=20)
    deleted: Dict[str, int] = {}
    try:
        ensure_env_columns(conn, REVENUE_TABLES)
        # Ordre : enfants d'abord, mandats en dernier.
        for table in ("publications", "scans", "revenues", "proposals",
                      "opportunities", "ventures"):
            cur = conn.execute(f"DELETE FROM {table} WHERE env='proof'")
            deleted[table] = max(0, cur.rowcount)
        conn.commit()
        left = conn.execute(
            "SELECT (SELECT COUNT(*) FROM ventures WHERE env='proof') + "
            "(SELECT COUNT(*) FROM opportunities WHERE env='proof') + "
            "(SELECT COUNT(*) FROM proposals WHERE env='proof') + "
            "(SELECT COUNT(*) FROM revenues WHERE env='proof')").fetchone()[0]
    finally:
        conn.close()
    return {"ok": True, "backup": str(backup_path) if backup_path else "",
            "deleted": deleted, "proof_rows_left": int(left or 0),
            "purged_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def migrate_agent_env(db_path: Path | str) -> Dict[str, int]:
    """Ajoute ``env`` à la table missions et marque les missions de preuve."""
    path = Path(db_path)
    if not path.is_file():
        return {}
    conn = sqlite3.connect(str(path), timeout=20)
    counts: Dict[str, int] = {}
    try:
        ensure_env_columns(conn, AGENT_TABLES)
        cur = conn.execute(
            "UPDATE missions SET env='proof' WHERE (lower(name) LIKE 'preuve%' "
            "OR lower(objective) LIKE 'preuve%') AND env<>'proof'")
        counts["missions"] = max(0, cur.rowcount)
        conn.commit()
    finally:
        conn.close()
    return counts


def status(db_path: Path | str) -> Dict[str, Any]:
    """Compte les lignes prod/proof par table, sans rien modifier."""
    path = Path(db_path)
    out: Dict[str, Any] = {"ok": True, "db": str(path), "tables": {}}
    if not path.is_file():
        out["ok"] = False
        out["error"] = "base absente"
        return out
    conn = sqlite3.connect(str(path), timeout=20)
    try:
        for table in REVENUE_TABLES:
            try:
                rows = conn.execute(
                    f"SELECT env, COUNT(*) FROM {table} GROUP BY env").fetchall()
                out["tables"][table] = {str(r[0]): int(r[1]) for r in rows}
            except sqlite3.Error:
                out["tables"][table] = {}
    finally:
        conn.close()
    return out


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)
