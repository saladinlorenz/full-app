"""Mémoire projet en trois fichiers : PROJECT.md, DECISIONS.md, TASKS.md."""

from __future__ import annotations

import pytest

from agent.config import get_settings
from agent.memory import (
    DECISIONS_FILE,
    MAX_MEMORY_LINES,
    PROJECT_FILE,
    TASKS_FILE,
    ProjectMemory,
    load_texts,
    resolve_root,
)
from agent.tools import TOOLS, execute_tool


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


class FakeLlm:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.seen: list[list[dict[str, str]]] = []

    def chat(self, messages: list[dict[str, str]], temperature: float = 0.3) -> str:
        self.seen.append(messages)
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


# ------------------------------------------------------------- trois fichiers


def test_three_files_created(workspace):
    memory = ProjectMemory(workspace)
    content = memory.load()
    for name in (PROJECT_FILE, DECISIONS_FILE, TASKS_FILE):
        assert (workspace / name).exists()
    for heading in ("## Objectif", "## Décisions", "## Tâche en cours", "## Blocages"):
        assert heading in content


def test_load_stays_within_budget(workspace):
    memory = ProjectMemory(workspace)
    for i in range(150):
        memory.append_line("Erreurs récentes", f"- erreur unique {i}")
        memory.append_line("Fichiers importants", f"- fichier_{i}.py")
        memory.append_line("Décisions", f"- choix {i}")
    assert len(memory.load().splitlines()) <= MAX_MEMORY_LINES


def test_load_texts_reads_without_creating(workspace):
    assert load_texts(workspace) == ""
    assert not (workspace / PROJECT_FILE).exists()


# ------------------------------------------------- lecture au démarrage


def test_start_task_reads_all_three_files(workspace):
    memory = ProjectMemory(workspace)
    memory.update_section("Stack technique", "- Python 3.12")
    memory.record_decision("Rester en SQLite", reason="zéro dépendance")
    excerpt = memory.start_task("corrige l'erreur de app.py")
    assert "Python 3.12" in excerpt  # PROJECT.md relu
    assert "SQLite" in excerpt  # DECISIONS.md relu
    assert "corrige l'erreur de app.py" in excerpt  # TASKS.md ouvert
    tasks = (workspace / TASKS_FILE).read_text(encoding="utf-8")
    assert "en cours" in tasks
    assert "analyser le projet" in tasks


def test_run_task_reads_memory_at_start_and_updates_tasks(workspace):
    from agent.executor import run_task

    memory = ProjectMemory(workspace)
    memory.update_section("Stack technique", "- Python 3.12")
    llm = FakeLlm(["FINAL:\nTâche terminée, aucun test."])
    run_task("vérifie l'état du projet", llm=llm)

    first_message = "\n".join(m["content"] for m in llm.seen[0])
    assert "Mémoire projet" in first_message
    assert "Python 3.12" in first_message

    tasks = (workspace / TASKS_FILE).read_text(encoding="utf-8")
    assert "vérifie l'état du projet" in tasks
    assert "terminée" in tasks


# ------------------------------------------- mise à jour après chaque étape


def test_record_step_then_finish(workspace):
    memory = ProjectMemory(workspace)
    memory.start_task("ajouter /health")
    memory.record_step("1/2 — create_file app.py")
    memory.record_step("2/2 — run_pytest", ok=False)
    memory.finish_task("2 tests passent")

    tasks = (workspace / TASKS_FILE).read_text(encoding="utf-8")
    assert "[fait] 1/2 — create_file app.py" in tasks
    assert "[échec] 2/2 — run_pytest" in tasks
    assert "terminée" in tasks
    assert "2 tests passent" in tasks


def test_record_blocker(workspace):
    memory = ProjectMemory(workspace)
    memory.start_task("installer les dépendances")
    memory.record_blocker("pip install échoue (hors ligne)")
    tasks = (workspace / TASKS_FILE).read_text(encoding="utf-8")
    assert "pip install échoue (hors ligne)" in tasks
    assert "bloquée" in tasks


# ------------------------------------------- décisions durables uniquement


def test_record_decision_keeps_reason_and_rejected_alternatives(workspace):
    memory = ProjectMemory(workspace)
    result = memory.record_decision(
        "RAG par mots-clés SQLite",
        reason="zéro dépendance lourde",
        rejected="embeddings sqlite-vec, ChromaDB",
    )
    assert "enregistrée" in result
    decisions = (workspace / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "RAG par mots-clés SQLite" in decisions
    assert "raison : zéro dépendance lourde" in decisions
    assert "alternatives rejetées : embeddings sqlite-vec" in decisions
    assert decisions.count("RAG par mots-clés SQLite") == 1

    memory.record_decision("RAG par mots-clés SQLite")
    decisions = (workspace / DECISIONS_FILE).read_text(encoding="utf-8")
    assert decisions.count("RAG par mots-clés SQLite") == 1  # pas de doublon


def test_ephemeral_facts_never_reach_decisions(workspace):
    memory = ProjectMemory(workspace)
    memory.append_line("Contexte", "- Résumé automatique : l'utilisateur a créé app.py")
    memory.record_step("create_file app.py")
    memory.update_section("Erreurs récentes", "- ERREUR : pytest a échoué")

    decisions = (workspace / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "Résumé automatique" not in decisions
    assert "create_file app.py" not in decisions
    assert "pytest a échoué" not in decisions

    tasks = (workspace / TASKS_FILE).read_text(encoding="utf-8")
    assert "Résumé automatique" in tasks
    assert "pytest a échoué" in tasks


def test_record_decision_tool_is_registered(workspace):
    assert "record_decision" in TOOLS
    result = TOOLS["record_decision"](
        decision="Typer pour la CLI", reason="déjà en place", rejected="argparse"
    )
    assert "enregistrée" in result
    decisions = (workspace / DECISIONS_FILE).read_text(encoding="utf-8")
    assert "Typer pour la CLI" in decisions
    assert execute_tool("record_decision", {}).startswith("ERREUR")


# ------------------------------------------------------------------ secrets


def test_secrets_are_never_stored(workspace):
    memory = ProjectMemory(workspace)
    memory.update_section(
        "Objectif", "se connecter avec password=hunter2secret et api_key=abc123def456"
    )
    memory.append_line(
        "Commandes utiles", "- curl -H 'Authorization: Bearer sk-abcdefghijklmnop' x"
    )
    memory.record_decision("garder le proxy local", reason="token=abcdef123456")

    text = memory.load()
    for secret in ("hunter2secret", "abc123def456", "sk-abcdefghijklmnop", "abcdef123456"):
        assert secret not in text
    assert "***" in text
    for path in memory.paths.values():
        content = path.read_text(encoding="utf-8")
        assert "hunter2secret" not in content
        assert "sk-abcdefghijklmnop" not in content


# ------------------------------------------------------------ racine mémoire


def test_resolve_root_prefers_workspace_having_memory_files(workspace):
    (workspace / TASKS_FILE).write_text("# TASKS.md", encoding="utf-8")
    assert resolve_root(workspace) == workspace.resolve()


def test_resolve_root_uses_repo_for_default_workspace(tmp_path, monkeypatch):
    repo = tmp_path / "depot"
    (repo / "workspace").mkdir(parents=True)
    (repo / PROJECT_FILE).write_text("# PROJECT.md", encoding="utf-8")
    monkeypatch.setattr("agent.memory.PROJECT_ROOT", repo)
    assert resolve_root(repo / "workspace") == repo.resolve()
    # Un autre dossier (même à l'intérieur du dépôt) garde sa propre mémoire.
    other = repo / "autre"
    other.mkdir()
    assert resolve_root(other) == other.resolve()


def test_resolve_root_defaults_to_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.memory.PROJECT_ROOT", tmp_path / "ailleurs")
    target = tmp_path / "projet"
    target.mkdir()
    assert resolve_root(target) == target.resolve()
