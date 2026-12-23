from __future__ import annotations

import pytest

from agent import ui
from agent.config import get_settings
from agent.roles import READ_ONLY_TOOLS, BuildAgent, GeneralAgent, PlanAgent
from agent.roles.general_agent import parse_general_output
from agent.roles.plan_agent import parse_plan_output
from agent.roles.router import BUILD, GENERAL, PLAN_THEN_BUILD, choose_role


class FakeLlm:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.seen: list[list[dict[str, str]]] = []

    def chat(self, messages: list[dict[str, str]], temperature: float = 0.3) -> str:
        self.seen.append(messages)
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


PLAN_OUTPUT = """ANALYSE:
Le projet contient un fichier app.py à créer.

FICHIERS:
- app.py

PLAN:
1. créer app.py
2. ajouter un test
3. lancer pytest

RISQUES:
- aucune dépendance déclarée

TESTS:
- pytest"""


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setattr(ui, "confirm", lambda action: True)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


# ------------------------------------------------------------- permissions


def test_build_agent_allows_modification_tools():
    allowed = BuildAgent().allowed_tools
    for tool in ("write_file", "delete_file", "run_shell", "run_cmd", "run_git", "run_pytest", "adb_install", "run_pip"):
        assert tool in allowed


def test_build_agent_can_modify_project(workspace):
    result = BuildAgent().execute("write_file", {"path": "app.py", "content": "print(1)"})
    assert "Fichier écrit" in result
    assert (workspace / "app.py").exists()


def test_plan_agent_is_read_only():
    assert PlanAgent().allowed_tools == READ_ONLY_TOOLS
    for tool in ("write_file", "delete_file", "run_shell", "run_git", "adb_install", "run_pip"):
        assert tool not in READ_ONLY_TOOLS


def test_plan_agent_refuses_write(workspace):
    result = PlanAgent().execute("write_file", {"path": "interdit.py", "content": "x"})
    assert result.startswith("ERREUR")
    assert "interdite" in result
    assert not (workspace / "interdit.py").exists()


def test_plan_agent_refuses_delete(workspace):
    (workspace / "existant.py").write_text("x", encoding="utf-8")
    result = PlanAgent().execute("delete_file", {"path": "existant.py"})
    assert "interdite" in result
    assert (workspace / "existant.py").exists()


def test_plan_agent_can_read(workspace):
    (workspace / "app.py").write_text("print('ok')", encoding="utf-8")
    assert PlanAgent().execute("read_file", {"path": "app.py"}) == "print('ok')"


def test_general_agent_refuses_commands(workspace):
    for tool, args in [
        ("run_shell", {"command": "echo interdit"}),
        ("run_cmd", {"command": "dir"}),
        ("git_init", {}),
        ("run_adb", {"command": "devices"}),
        ("create_venv", {}),
    ]:
        result = GeneralAgent().execute(tool, args)
        assert result.startswith("ERREUR"), tool
        assert "interdite" in result, tool


def test_permissions_text_lists_tools():
    text = PlanAgent().permissions_text()
    assert "plan" in text
    assert "read_file" in text
    assert "write_file" not in text.split("Outils autorisés :")[1]


# ----------------------------------------------------------------- routeur


def test_router_simple_modification_is_build():
    assert choose_role("crée un fichier test.py qui affiche hello") == BUILD


def test_router_fix_without_failure_context_is_build():
    assert choose_role("corrige l'erreur dans app.py") == BUILD


def test_router_architecture_is_plan_then_build():
    assert (
        choose_role("refactorise l'architecture complète du projet pour séparer les modules")
        == PLAN_THEN_BUILD
    )


def test_router_research_is_general():
    assert choose_role("explique comment fonctionne le fichier app.py") == GENERAL
    assert choose_role("pourquoi ce code existe") == GENERAL


def test_router_debug_after_failure_is_plan_then_build():
    assert choose_role("le test échoue", recent_errors=["FAILED tests/test_app.py"]) == PLAN_THEN_BUILD


def test_router_long_task_is_plan_then_build():
    assert choose_role("crée un projet complet. " + "beaucoup de détails précis. " * 20) == PLAN_THEN_BUILD


def test_router_many_files_is_plan_then_build(workspace):
    for i in range(8):
        (workspace / f"module_{i}.py").write_text(
            f"# module {i}\ndef fonction():\n"
            f"    # modifie la fonction du module\n    return {i}\n",
            encoding="utf-8",
        )
    role = choose_role(
        "modifie la fonction de chaque module",
        workspace_root=workspace,
    )
    assert role == PLAN_THEN_BUILD


# ------------------------------------------------------- formats de sortie


def test_parse_plan_output_sections():
    sections = parse_plan_output(PLAN_OUTPUT)
    assert sections["analyse"].startswith("Le projet")
    assert "app.py" in sections["fichiers"]
    assert "1. créer app.py" in sections["plan"]
    assert sections["risques"]
    assert sections["tests"] == "- pytest"


def test_parse_general_output_sections():
    text = (
        "RÉPONSE:\nLe code initialise le serveur.\n\n"
        "FICHIERS CONSULTÉS:\n- app.py\n\n"
        "EXTRAITS:\n- def main()\n\n"
        "RECOMMANDATIONS:\n- ajouter des tests"
    )
    sections = parse_general_output(text)
    assert sections["reponse"].startswith("Le code")
    assert "app.py" in sections["fichiers"]
    assert "def main()" in sections["extraits"]
    assert "tests" in sections["recommandations"]


def test_plan_agent_run_produces_required_format_and_refuses_forbidden(workspace):
    forbidden_action = 'ACTION:\n{"tool": "write_file", "args": {"path": "interdit.py", "content": "x"}}'
    llm = FakeLlm([forbidden_action, PLAN_OUTPUT])
    result = PlanAgent(llm=llm).run("analyse le projet et propose un plan")
    sections = parse_plan_output(result)
    assert sections["analyse"] and sections["plan"] and sections["tests"]
    assert not (workspace / "interdit.py").exists()
    second_call = "\n".join(m["content"] for m in llm.seen[1])
    assert "interdite" in second_call


def test_general_agent_run_returns_structured_answer(workspace):
    answer = (
        "RÉPONSE:\napp.py contient une fonction health.\n\n"
        "FICHIERS CONSULTÉS:\n- app.py\n\nEXTRAITS:\n- def health()\n\n"
        "RECOMMANDATIONS:\n- aucune"
    )
    llm = FakeLlm([answer])
    result = GeneralAgent(llm=llm).run("que fait app.py")
    assert "health" in result
