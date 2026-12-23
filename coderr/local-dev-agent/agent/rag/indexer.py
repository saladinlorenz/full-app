from __future__ import annotations

import sqlite3
from pathlib import Path

from agent.config import get_settings

EXTENSIONS = {".md", ".txt", ".py", ".json"}
CHUNK_SIZE = 800


def db_path() -> Path:
    return get_settings().workspace_root / ".agent" / "rag.db"


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            content TEXT NOT NULL
        )"""
    )
    return connection


def _chunk_text(text: str) -> list[str]:
    return [
        text[i : i + CHUNK_SIZE].strip()
        for i in range(0, len(text), CHUNK_SIZE)
        if text[i : i + CHUNK_SIZE].strip()
    ]


def index_docs(docs_root: Path | None = None) -> str:
    """Indexe les fichiers de DOCS_ROOT dans SQLite (chunks de ~800 caractères)."""
    root = Path(docs_root) if docs_root else get_settings().docs_root
    if not root.exists():
        return f"ERREUR : dossier docs introuvable : {root}"
    connection = _connect()
    try:
        connection.execute("DELETE FROM chunks")
        total = 0
        indexed_files = 0
        for file in sorted(root.rglob("*")):
            if file.suffix not in EXTENSIONS or not file.is_file():
                continue
            text = file.read_text(encoding="utf-8", errors="replace")
            chunks = _chunk_text(text)
            for index, chunk in enumerate(chunks):
                connection.execute(
                    "INSERT INTO chunks (file, chunk_index, content) VALUES (?, ?, ?)",
                    (str(file.relative_to(root)), index, chunk),
                )
            total += len(chunks)
            indexed_files += 1
        connection.commit()
    finally:
        connection.close()
    return f"{total} chunks indexés depuis {indexed_files} fichier(s) de {root}"
