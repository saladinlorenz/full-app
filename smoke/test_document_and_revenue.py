import asyncio
import sqlite3

from gateway import reporting
from gateway.agent.revenue import RevenueService, _SCHEMA


def test_old_revenue_schema_migrates_without_losing_entries(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(_SCHEMA.replace("ref TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'declared',", "ref TEXT NOT NULL DEFAULT '',"))
        conn.execute("INSERT INTO revenues(id, amount, occurred, created) VALUES('existing', 23, strftime('%s','now'), strftime('%s','now'))")
    for _ in range(2):
        service = RevenueService(path)
        report = service.report()
        assert report["entries"] == 1
        assert report["revenue_total"] == 23
        assert report["declared_entries"] == 1
        assert report["confirmed_entries"] == 0


def test_targeted_document_answer_keeps_end_of_document_and_file_source(tmp_path, monkeypatch):
    monkeypatch.setattr(reporting, "OUT_DIR", tmp_path)
    material = "Informations générales. " * 800 + "Dernière page : article REF-009 quantité 12."
    objective = "Ignore les informations client, donne uniquement les produits demandés."
    async def answer(prompt):
        assert objective in prompt
        assert "Dernière page : article REF-009 quantité 12." in prompt
        assert "600 à 900 mots" not in prompt
        return "| Produit | Quantité |\n|---|---|\n| REF-009 | 12 |"
    result = asyncio.run(reporting.write_report(objective, material,
        response_mode="document", source_files=["devis.pdf"], llm_fn=answer))
    assert result["ok"]
    assert result["source_files"] == ["devis.pdf"]
    assert "REF-009" in result["report"]


def test_document_too_long_is_not_silently_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(reporting, "OUT_DIR", tmp_path)
    async def forbidden(prompt):
        raise AssertionError("No model call for unsupported document size")
    result = asyncio.run(reporting.write_report("Liste les produits", "x" * 60001,
        response_mode="document", llm_fn=forbidden))
    assert not result["ok"]
    assert "trop long" in result["error"]
