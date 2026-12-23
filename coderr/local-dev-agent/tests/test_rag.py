from __future__ import annotations

import pytest

from agent.config import get_settings
from agent.rag import build_context_block, index_docs, search_docs


@pytest.fixture(autouse=True)
def docs_env(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    docs = tmp_path / "docs"
    docs.mkdir()
    workspace.mkdir()
    (docs / "adb_guide.md").write_text(
        "# ADB\n\nadb devices liste les appareils connectés.\n"
        "adb install app.apk installe une application.\nadb logcat affiche les logs.",
        encoding="utf-8",
    )
    (docs / "notes.txt").write_text("Le serveur llama.cpp tourne sur le port 8080.", encoding="utf-8")
    (docs / "ignore.pdf").write_bytes(b"%PDF-1.4 binaire")
    monkeypatch.setenv("WORKSPACE_ROOT", str(workspace))
    monkeypatch.setenv("DOCS_ROOT", str(docs))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_index_docs_reports_chunks():
    result = index_docs()
    assert "chunks indexés" in result
    assert "ERREUR" not in result


def test_index_creates_sqlite_db(tmp_path):
    index_docs()
    assert (tmp_path / "ws" / ".agent" / "rag.db").exists()


def test_search_returns_relevant_excerpt():
    index_docs()
    results = search_docs("comment utiliser adb devices")
    assert results
    name, content = results[0]
    assert name == "adb_guide.md"
    assert "adb" in content.lower()


def test_search_limited_to_3_results():
    index_docs()
    assert len(search_docs("adb")) <= 3


def test_search_without_index_returns_empty():
    assert search_docs("adb") == []


def test_search_empty_query_returns_empty():
    index_docs()
    assert search_docs("") == []


def test_pdf_not_indexed():
    index_docs()
    assert search_docs("pdf binaire") == []


def test_build_context_block_format():
    index_docs()
    block = build_context_block("adb logcat logs")
    assert block.startswith("Extraits de la documentation locale")
    assert "[adb_guide.md]" in block
