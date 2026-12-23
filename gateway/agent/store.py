"""Base SQLite unique de l'agent de longue durée (`agent.db`).

Règle d'architecture : **agent.db est la source de vérité**. Les fichiers de
`shared/missions/<id>/` sont des miroirs générés (voir missions.py).

Ce module ne contient aucune logique métier : uniquement le schéma, la
connexion et les petites aides communes. Il est utilisable seul par les tests.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Optional

DEFAULT_DB_PATH = Path(os.getenv("AGENT_DB_PATH", "gateway/agent.db"))


def default_db_path() -> Path:
    return Path(os.getenv("AGENT_DB_PATH", str(DEFAULT_DB_PATH)))


def connect(db_path: Optional[Path | str] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_working (
    scope TEXT PRIMARY KEY,
    state_json TEXT NOT NULL,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_episodic (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'action',
    tool TEXT NOT NULL DEFAULT '',
    args TEXT NOT NULL DEFAULT '{}',
    result TEXT NOT NULL DEFAULT '',
    duration REAL NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    consolidated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_episodic_mission_ts ON memory_episodic(mission_id, ts DESC);

CREATE TABLE IF NOT EXISTS memory_facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    norm_text TEXT NOT NULL,
    source TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    source_date TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    tags TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    hash TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_facts_mission ON memory_facts(mission_id, created DESC);

CREATE TABLE IF NOT EXISTS playbooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    steps_json TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    success_count INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cache_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Runs de l'orchestrateur : survit à un redémarrage de la gateway.
CREATE TABLE IF NOT EXISTS agent_runs (
    run_id TEXT PRIMARY KEY,
    goal TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'semi',
    state TEXT NOT NULL DEFAULT 'idle',
    tasks_json TEXT NOT NULL DEFAULT '[]',
    current_task INTEGER NOT NULL DEFAULT -1,
    iteration INTEGER NOT NULL DEFAULT 0,
    output TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    finished_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_agent_runs_updated ON agent_runs(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_runs_state ON agent_runs(state, updated_at DESC);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    content,
    mission_id UNINDEXED,
    ref_type UNINDEXED,
    ref_id UNINDEXED,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

# Tables des missions (étape 3). Elles vivent dans la même base : mémoire et
# missions partagent une seule vérité.
MISSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS missions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL,
    constraints TEXT NOT NULL DEFAULT '',
    forbidden TEXT NOT NULL DEFAULT '',
    autonomy TEXT NOT NULL DEFAULT 'semi',
    budgets_json TEXT NOT NULL DEFAULT '{}',
    schedule_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    objective_hash TEXT NOT NULL,
    objective_version INTEGER NOT NULL DEFAULT 1,
    dir TEXT NOT NULL,
    created REAL NOT NULL,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    day TEXT NOT NULL,
    horizon_days INTEGER NOT NULL DEFAULT 1,
    items_json TEXT NOT NULL DEFAULT '[]',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    UNIQUE(mission_id, day)
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tool TEXT NOT NULL DEFAULT '',
    args_json TEXT NOT NULL DEFAULT '{}',
    prompt TEXT NOT NULL DEFAULT '',
    depends_on TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'todo',
    success_criteria TEXT NOT NULL DEFAULT 'result_ok',
    attempts INTEGER NOT NULL DEFAULT 0,
    result TEXT NOT NULL DEFAULT '',
    blocked_reason TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    due_day TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_mission_status ON tasks(mission_id, status, priority);

CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    action TEXT NOT NULL,
    metric TEXT NOT NULL,
    observation_days REAL NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    stop_criteria TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    decision TEXT NOT NULL DEFAULT '',
    records_json TEXT NOT NULL DEFAULT '[]',
    created REAL NOT NULL,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_metrics_mission_name ON metrics(mission_id, name, ts DESC);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'action',
    action TEXT NOT NULL,
    risk TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    decided_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS needs (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created REAL NOT NULL,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cycle_runs (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    day TEXT NOT NULL,
    started REAL NOT NULL,
    finished REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    steps INTEGER NOT NULL DEFAULT 0,
    report TEXT NOT NULL DEFAULT '',
    resume_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_cycles_mission_day ON cycle_runs(mission_id, day, started DESC);

CREATE TABLE IF NOT EXISTS daily_usage (
    mission_id TEXT NOT NULL,
    day TEXT NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    external_calls INTEGER NOT NULL DEFAULT 0,
    updated REAL NOT NULL,
    PRIMARY KEY(mission_id, day)
);

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id TEXT PRIMARY KEY,
    preferred_voice TEXT,
    preferred_format TEXT,
    auto_publish INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduler_state (
    mission_id TEXT PRIMARY KEY,
    next_run REAL NOT NULL DEFAULT 0,
    last_run REAL NOT NULL DEFAULT 0,
    last_day TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0,
    updated REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    mission_id TEXT NOT NULL DEFAULT '',
    connector TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    risk TEXT NOT NULL DEFAULT 'read',
    mode TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS mirror_files (
    mission_id TEXT NOT NULL,
    name TEXT NOT NULL,
    hash TEXT NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY(mission_id, name)
);

CREATE TABLE IF NOT EXISTS mirror_warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    name TEXT NOT NULL,
    detected REAL NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    resolved INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    approval_id TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
"""


AUTONOMY_SCHEMA = """
-- Contrôleur autonome persistant : une ligne par mission autonome.
CREATE TABLE IF NOT EXISTS autonomy_runs (
    id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL DEFAULT '',
    objective TEXT NOT NULL,
    acceptance_json TEXT NOT NULL DEFAULT '[]',
    state_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    cycle INTEGER NOT NULL DEFAULT 0,
    max_cycles INTEGER NOT NULL DEFAULT 200,
    deadline REAL NOT NULL DEFAULT 0,
    next_run REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL,
    finished REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_autonomy_status_next ON autonomy_runs(status, next_run);

CREATE TABLE IF NOT EXISTS autonomy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'info',
    step_id TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_autonomy_events_run ON autonomy_events(run_id, id);

CREATE TABLE IF NOT EXISTS autonomy_artifacts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'file',
    path TEXT NOT NULL,
    source_path TEXT NOT NULL DEFAULT '',
    producer TEXT NOT NULL DEFAULT '',
    step_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unverified',
    sha256 TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_autonomy_artifacts_run ON autonomy_artifacts(run_id, created);

CREATE TABLE IF NOT EXISTS autonomy_skills (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    objective TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    inputs_json TEXT NOT NULL DEFAULT '[]',
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    tools_json TEXT NOT NULL DEFAULT '[]',
    procedure_json TEXT NOT NULL DEFAULT '[]',
    expected_outputs_json TEXT NOT NULL DEFAULT '[]',
    error_handling TEXT NOT NULL DEFAULT '',
    limitations TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    maturity TEXT NOT NULL DEFAULT 'experimental',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
"""


def init_schema(db_path: Optional[Path | str] = None) -> bool:
    """Crée toutes les tables. Retourne True si FTS5 est disponible."""
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.executescript(MISSION_SCHEMA)
        conn.executescript(AUTONOMY_SCHEMA)
        fts = True
        try:
            conn.executescript(FTS_SCHEMA)
        except sqlite3.OperationalError:
            fts = False
        conn.commit()
        return fts
    finally:
        conn.close()


def quick_check(db_path: Optional[Path | str] = None) -> tuple[bool, str]:
    """Contrôle d'intégrité SQLite rapide (lecture seule)."""
    try:
        conn = connect(db_path)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
        detail = str(row[0]) if row else "aucun résultat"
        return detail.lower() == "ok", detail[:500]
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def get_state(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM cache_state WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO cache_state(key, value) VALUES (?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def as_dict(row: Any) -> dict:
    return dict(row) if row is not None else {}
