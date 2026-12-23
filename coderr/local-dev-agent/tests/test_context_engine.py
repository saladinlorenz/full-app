from __future__ import annotations

import pytest

from agent.config import get_settings
from agent.context_engine import (
    MAX_TOOL_OUTPUT_CHARS,
    MAX_TOOL_OUTPUT_LINES,
    approx_tokens,
    build_context_pack,
    compress_tool_output,
    extract_history_facts,
    select_relevant_files,
    smart_extract_file,
    truncate_text,
)
from agent.memory import MAX_MEMORY_LINES, ProjectMemory


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


# ------------------------------------------------------- sélection fichiers


def build_project(root):
    (root / "app.py").write_text(
        "import helper\n\n\ndef connexion():\n    raise ValueError('erreur connexion')\n",
        encoding="utf-8",
    )
    (root / "helper.py").write_text("def utilitaire():\n    return 1\n", encoding="utf-8")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_app.py").write_text("def test_connexion():\n    assert True\n", encoding="utf-8")
    (root / "notes_personnelles.md").write_text(
        "Liste de courses, cinéma, voyage.", encoding="utf-8"
    )
    (root / "requirements.txt").write_text("flask\n", encoding="utf-8")


def test_select_files_mentioned_first(workspace):
    build_project(workspace)
    selected = select_relevant_files("corrige l'erreur dans app.py", workspace)
    assert selected
    assert selected[0].path == "app.py"
    assert any("mentionné" in reason for reason in selected[0].reasons)


def test_select_files_includes_linked_test(workspace):
    build_project(workspace)
    selected = select_relevant_files("corrige l'erreur dans app.py", workspace)
    paths = [s.path for s in selected]
    assert "tests/test_app.py" in paths


def test_select_files_includes_imported_module(workspace):
    build_project(workspace)
    selected = select_relevant_files("corrige l'erreur dans app.py", workspace)
    paths = [s.path for s in selected]
    assert "helper.py" in paths


def test_select_files_excludes_irrelevant(workspace):
    build_project(workspace)
    selected = select_relevant_files("corrige l'erreur dans app.py", workspace)
    paths = [s.path for s in selected]
    assert "notes_personnelles.md" not in paths


def test_select_files_respects_max_files(workspace):
    build_project(workspace)
    selected = select_relevant_files("corrige app.py", workspace, max_files=2)
    assert len(selected) <= 2


def test_select_files_error_boost(workspace):
    build_project(workspace)
    selected = select_relevant_files(
        "pourquoi ça plante", workspace, recent_errors=["FAILED tests/test_app.py::test_connexion"]
    )
    paths = [s.path for s in selected]
    assert "tests/test_app.py" in paths


# ------------------------------------------------------- extraction AST


def test_smart_extract_python_keeps_imports_and_relevant_function(workspace):
    build_project(workspace)
    source = workspace / "gros.py"
    body = "import os\n\n" + "".join(
        f"\n\ndef fonction_{i}():\n    x = {i}\n    y = x * 2\n    return y\n" for i in range(50)
    )
    body += "\n\ndef erreur_connexion():\n    raise ConnectionError('connexion perdue')\n"
    source.write_text(body, encoding="utf-8")
    extracted = smart_extract_file(source, "corrige l'erreur de connexion")
    assert "import os" in extracted
    assert "def erreur_connexion" in extracted
    assert "connexion perdue" in extracted
    assert len(extracted.splitlines()) < len(body.splitlines())


def test_smart_extract_python_keeps_signatures(workspace):
    build_project(workspace)
    extracted = smart_extract_file(workspace / "app.py", "connexion")
    assert "def connexion" in extracted


def test_smart_extract_generic_file(workspace):
    config = workspace / "notes.md"
    config.write_text(
        "# Titre\n\nligne inutile\n\n## Section adb\nadb devices important\n\n" + "bruit\n" * 100,
        encoding="utf-8",
    )
    extracted = smart_extract_file(config, "utiliser adb devices")
    assert "adb devices" in extracted
    assert len(extracted.splitlines()) < 110


# ------------------------------------------------------- budget strict


def test_pack_never_exceeds_budget():
    pack = build_context_pack(
        budget=200,
        system_prompt="S" * 3000,
        memory_text="M" * 3000,
        task="corrige app.py",
        errors=["E" * 2000],
        files=[("app.py", ["mentionné"], "x" * 8000), ("b.py", ["secondaire"], "y" * 8000)],
        current_file="app.py",
        history=[{"role": "user", "content": "h" * 2000}] * 10,
        summary="résumé " * 200,
    )
    assert pack.used_tokens <= pack.budget
    assert pack.budget <= 200


def test_pack_truncation_marked():
    pack = build_context_pack(
        budget=150,
        system_prompt="prompt",
        memory_text="\n".join(f"ligne mémoire {i}" for i in range(400)),
        task="tâche courte",
    )
    memoire = next(s for s in pack.sections if s.name == "memoire")
    assert memoire.truncated
    assert "[tronqué]" in memoire.content


def test_pack_priority_task_and_errors_survive():
    pack = build_context_pack(
        budget=300,
        system_prompt="S" * 800,
        memory_text="M" * 2000,
        task="TÂCHE-CRITIQUE",
        errors=["ERREUR-CRITIQUE"],
        files=[("a.py", ["r"], "A" * 4000), ("b.py", ["r"], "B" * 4000)],
        current_file="a.py",
        history=[{"role": "user", "content": "historique " * 300}],
    )
    assert "TÂCHE-CRITIQUE" in pack.section("tache")
    assert "ERREUR-CRITIQUE" in pack.section("erreurs")
    secondary = pack.section("fichiers_secondaires")
    assert not secondary or "B" * 4000 not in secondary


def test_pack_sections_ordered_in_messages():
    pack = build_context_pack(
        budget=2000,
        system_prompt="SYSTÈME",
        memory_text="MÉMOIRE",
        task="TÂCHE",
        history=[{"role": "user", "content": "bonjour"}],
    )
    messages = pack.to_messages()
    assert messages[0]["content"] == "SYSTÈME"
    assert "MÉMOIRE" in messages[1]["content"]
    assert messages[-1] == {"role": "user", "content": "bonjour"}


# ------------------------------------------------------- troncature propre


def test_truncate_keeps_head_and_tail():
    text = "\n".join(f"ligne {i}" for i in range(100))
    result, truncated = truncate_text(text, 30)
    assert truncated
    assert "[tronqué]" in result
    assert "ligne 0" in result
    assert "ligne 99" in result
    assert approx_tokens(result) <= 30


def test_truncate_no_marker_when_fits():
    result, truncated = truncate_text("court", 100)
    assert result == "court"
    assert not truncated


def test_truncate_cuts_at_line_boundary():
    text = "\n".join(f"ligne complète {i}" for i in range(50))
    result, _ = truncate_text(text, 20)
    for line in result.splitlines():
        assert line == "[tronqué]" or line.startswith("ligne complète")


# ------------------------------------------------------- compression sorties


def test_compress_limits_lines_and_chars():
    output = "\n".join(f"ligne de sortie numéro {i} avec du texte" for i in range(500))
    compressed = compress_tool_output(output)
    assert len(compressed.splitlines()) <= MAX_TOOL_OUTPUT_LINES + 1
    assert len(compressed) <= MAX_TOOL_OUTPUT_CHARS + 20
    assert "[tronqué]" in compressed


def test_compress_pytest_keeps_failures_and_summary():
    output = (
        "============================= test session starts =============================\n"
        "collected 10 items\n\n"
        "test_a.py ..........                                                     [100%]\n"
        "================================== FAILURES ==================================\n"
        "_______________________________ test_connexion _______________________________\n"
        "E       AssertionError: attendu 1\n"
        "FAILED test_a.py::test_connexion - AssertionError: attendu 1\n"
        "========================= 1 failed, 9 passed in 0.5s =========================\n"
    )
    compressed = compress_tool_output(output, kind="pytest")
    assert "FAILED test_a.py::test_connexion" in compressed
    assert "1 failed, 9 passed" in compressed


def test_compress_logcat_keeps_errors():
    lines = [f"01-01 12:00:{i:02d}.000  1234  5678 I Tag: message normal {i}" for i in range(60)]
    lines.insert(30, "01-01 12:00:30.000  1234  5678 E Tag: java.lang.Exception: crash")
    compressed = compress_tool_output("\n".join(lines), kind="logcat")
    assert "Exception: crash" in compressed
    assert len(compressed.splitlines()) < 61


def test_compress_removes_blank_runs_and_progress():
    output = "Collecting flask\nDownloading flask.whl\n\n\n\n\nInstalling collected packages\nfait"
    compressed = compress_tool_output(output)
    assert "Collecting" not in compressed
    assert "\n\n\n" not in compressed


# ------------------------------------------------------- faits d'historique


def test_extract_history_facts():
    messages = [
        {"role": "user", "content": "Résultat : Fichier écrit : app.py"},
        {"role": "assistant", "content": "FINAL:\nJ'ai décidé de créer app.py."},
        {"role": "user", "content": "ERREUR : module flask introuvable dans app.py"},
        {"role": "user", "content": '{"tool": "run_pytest"} résultat [exit 1]'},
    ]
    facts = extract_history_facts(messages)
    assert "app.py" in facts["files"]
    assert any("flask" in error for error in facts["errors"])
    assert any("run_pytest" in command for command in facts["commands"])
    assert any("décidé" in decision for decision in facts["decisions"])


# ------------------------------------------------------- mémoire projet


def test_memory_deduplicates_lines(workspace):
    memory = ProjectMemory(workspace)
    memory.append_line("Décisions", "- utiliser Flask")
    memory.append_line("Décisions", "- utiliser Flask")
    content = memory.load()
    assert content.count("utiliser Flask") == 1


def test_memory_respects_line_limit(workspace):
    memory = ProjectMemory(workspace)
    for i in range(300):
        memory.append_line("Erreurs récentes", f"- erreur unique numéro {i}")
    lines = memory.load().splitlines()
    assert len(lines) <= MAX_MEMORY_LINES


def test_memory_template_sections(workspace):
    memory = ProjectMemory(workspace)
    content = memory.load()
    for section in [
        "## Objectif",
        "## Stack technique",
        "## Fichiers importants",
        "## Architecture",
        "## Décisions",
        "## Convention de code",
        "## Erreurs récentes",
        "## Commandes utiles",
        "## Prochaines étapes",
    ]:
        assert section in content
