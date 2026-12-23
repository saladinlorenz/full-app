# -*- coding: utf-8 -*-
"""Journal d'événements du Harness (SQLite, source de vérité des preuves).

Chaque action d'un moteur (navigateur, bureau, système) laisse une ligne.
Aucune donnée n'est inventée : l'échec est enregistré comme échec.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from gateway.harness import HARNESS_DIR

_DB_PATH = HARNESS_DIR / "harness.db"
_LOCK = threading.RLock()
_INITIALISED = False

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL    NOT NULL,
    iso        TEXT    NOT NULL,
    type       TEXT    NOT NULL,
    mission_id TEXT    NOT NULL DEFAULT '',
    session_id TEXT    NOT NULL DEFAULT '',
    tool       TEXT    NOT NULL DEFAULT '',
    status     TEXT    NOT NULL DEFAULT 'ok',
    detail     TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_mission ON events(mission_id);

CREATE TABLE IF NOT EXISTS approvals (
    token      TEXT PRIMARY KEY,
    tool       TEXT NOT NULL,
    mission_id TEXT NOT NULL DEFAULT '',
    args_hash  TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL,
    expires    REAL NOT NULL,
    used       INTEGER NOT NULL DEFAULT 0,
    reason     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS artifacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         REAL NOT NULL,
    iso        TEXT NOT NULL,
    mission_id TEXT NOT NULL DEFAULT '',
    kind       TEXT NOT NULL,
    path       TEXT NOT NULL,
    size       INTEGER NOT NULL DEFAULT 0,
    sha256     TEXT NOT NULL DEFAULT '',
    meta       TEXT NOT NULL DEFAULT ''
);
"""


def _connect() -> sqlite3.Connection:
    HARNESS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    global _INITIALISED
    with _LOCK:
        if _INITIALISED:
            return
        conn = _connect()
        try:
            conn.executescript(_SCHEMA)
            conn.commit()
        finally:
            conn.close()
        _INITIALISED = True


def record(event_type: str, *, mission_id: str = "", session_id: str = "",
           tool: str = "", status: str = "ok", detail: str = "") -> Dict[str, Any]:
    """Écrit un événement. Ne lève jamais : un journal en panne ne doit pas
    casser une action réelle, mais l'erreur est rapportée dans le retour."""
    init_db()
    now = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
    try:
        with _LOCK:
            conn = _connect()
            try:
                cur = conn.execute(
                    "INSERT INTO events (ts, iso, type, mission_id, session_id, tool, status, detail)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (now, iso, event_type, mission_id, session_id, tool, status,
                     (detail or "")[:8000]))
                conn.commit()
                return {"id": cur.lastrowid, "ts": now, "iso": iso, "type": event_type,
                        "status": status}
            finally:
                conn.close()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def list_events(limit: int = 50, mission_id: str = "", event_type: str = "") -> list:
    init_db()
    limit = max(1, min(int(limit or 50), 500))
    sql = "SELECT * FROM events"
    where, params = [], []
    if mission_id:
        where.append("mission_id = ?")
        params.append(mission_id)
    if event_type:
        where.append("type = ?")
        params.append(event_type)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def stats() -> Dict[str, Any]:
    init_db()
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        errors = conn.execute("SELECT COUNT(*) FROM events WHERE status='error'").fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM approvals WHERE used=0 AND expires>?",
            (time.time(),)).fetchone()[0]
        artifacts = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        by_type = {r["type"]: r["n"] for r in conn.execute(
            "SELECT type, COUNT(*) n FROM events GROUP BY type ORDER BY n DESC LIMIT 20")}
        return {"events": total, "errors": errors, "approvals_pending": pending,
                "artifacts": artifacts, "by_type": by_type,
                "db": str(_DB_PATH), "db_exists": _DB_PATH.exists()}
    finally:
        conn.close()


def record_artifact(path: Path, kind: str, mission_id: str = "", meta: Optional[dict] = None) -> Dict[str, Any]:
    import hashlib
    init_db()
    p = Path(path)
    if not p.is_file():
        return {"error": f"artefact absent: {p}"}
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    now = time.time()
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now))
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO artifacts (ts, iso, mission_id, kind, path, size, sha256, meta)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (now, iso, mission_id, kind, str(p), p.stat().st_size, digest,
                 json.dumps(meta or {}, ensure_ascii=False)))
            conn.commit()
        finally:
            conn.close()
    record("ARTIFACT_CREATED", mission_id=mission_id, status="ok",
           detail=f"{kind}: {p} ({p.stat().st_size} o, sha256={digest[:12]})")
    return {"path": str(p), "size": p.stat().st_size, "sha256": digest}
