"""Persistance SQLite legere pour Local Chat.

Ce module est autonome : il n'importe jamais server.py afin d'eviter
toute dependance circulaire. Chaque operation ouvre sa propre connexion.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

FROZEN = bool(getattr(sys, "frozen", False))
BASE = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
DB_PATH = BASE / "data" / "localchat.db"


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _as_float(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if result != result or result in (float("inf"), float("-inf")):
        return default
    return result


def _as_timestamp(value: Any, default: float) -> float:
    result = _as_float(value, default)
    if result > 10_000_000_000:
        result /= 1000.0
    return result


def _decode_payload(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _encode_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _row_to_conversation(row: sqlite3.Row, with_payload: bool = True) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": str(row["id"]),
        "title": str(row["title"] or ""),
        "created": float(row["created"] or 0.0),
        "updated": float(row["updated"] or 0.0),
    }
    if with_payload:
        record["payload"] = _decode_payload(row["payload"])
    return record


def _upsert(
    conn: sqlite3.Connection,
    conversation_id: str,
    title: str,
    created: float,
    updated: float,
    payload: dict[str, Any],
) -> None:
    conn.execute(
        """
        INSERT INTO conversations(id, title, created, updated, payload)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            created = excluded.created,
            updated = excluded.updated,
            payload = excluded.payload
        """,
        (conversation_id, title, created, updated, _encode_payload(payload)),
    )


def init_db() -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations(
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                created REAL NOT NULL DEFAULT 0,
                updated REAL NOT NULL DEFAULT 0,
                payload TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_updated ON conversations(updated DESC)"
        )
        conn.commit()
    finally:
        conn.close()


def list_conversations() -> list[dict[str, Any]]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, title, created, updated, payload FROM conversations ORDER BY updated DESC, id ASC"
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_conversation(row) for row in rows]


def get_conversation(conversation_id: str) -> dict[str, Any] | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, title, created, updated, payload FROM conversations WHERE id = ?",
            (str(conversation_id),),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_conversation(row) if row is not None else None


def upsert_conversation(
    conversation_id: str,
    title: Any,
    created: Any,
    updated: Any,
    payload: Any,
) -> dict[str, Any]:
    cid = str(conversation_id or "").strip()
    if not cid:
        raise ValueError("Identifiant de conversation invalide")
    if not isinstance(payload, dict):
        raise ValueError("Payload de conversation invalide")
    now = time.time()
    created_at = _as_timestamp(created, now)
    updated_at = _as_timestamp(updated, created_at)
    label = str(title or "")[:500]
    conn = _connect()
    try:
        _upsert(conn, cid, label, created_at, updated_at, payload)
        conn.commit()
    finally:
        conn.close()
    return {
        "id": cid,
        "title": label,
        "created": created_at,
        "updated": updated_at,
        "payload": payload,
    }


def delete_conversation(conversation_id: str) -> bool:
    conn = _connect()
    try:
        cursor = conn.execute("DELETE FROM conversations WHERE id = ?", (str(conversation_id),))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def import_conversations(items: Any) -> int:
    if not isinstance(items, list):
        return 0
    now = time.time()
    count = 0
    conn = _connect()
    try:
        for item in items:
            if not isinstance(item, dict):
                continue
            cid = item.get("id")
            if not isinstance(cid, str) or not cid.strip() or len(cid) > 200:
                continue
            payload = item.get("payload")
            if not isinstance(payload, dict):
                if isinstance(item.get("messages"), list):
                    payload = item
                else:
                    continue
            title = item.get("title")
            label = str(title)[:500] if isinstance(title, str) else ""
            created_at = _as_timestamp(item.get("created", item.get("createdAt")), now)
            updated_at = _as_timestamp(item.get("updated", item.get("updatedAt")), created_at)
            _upsert(conn, cid.strip(), label, created_at, updated_at, payload)
            count += 1
        conn.commit()
    finally:
        conn.close()
    return count


def get_settings() -> dict[str, Any]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT key, value FROM settings ORDER BY key").fetchall()
    finally:
        conn.close()
    settings: dict[str, Any] = {}
    for row in rows:
        key = str(row["key"])
        try:
            settings[key] = json.loads(row["value"])
        except (TypeError, ValueError):
            settings[key] = row["value"]
    return settings


def save_settings(mapping: Any) -> dict[str, Any]:
    if not isinstance(mapping, dict):
        raise ValueError("Reglages invalides")
    conn = _connect()
    try:
        for key, value in mapping.items():
            if not isinstance(key, str) or not key or len(key) > 200:
                continue
            try:
                encoded = json.dumps(value, ensure_ascii=False, default=str)
            except (TypeError, ValueError):
                continue
            conn.execute(
                """
                INSERT INTO settings(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, encoded),
            )
        conn.commit()
    finally:
        conn.close()
    return get_settings()
