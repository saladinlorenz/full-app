from __future__ import annotations

import pytest

from agent import planner, ui
from agent.config import get_settings
from agent.executor import SENSITIVE_TOOLS, _process_actions, parse_response
from agent.planner import PlanDoc, parse_plan_doc
from agent.roles import BuildAgent


class FakeLlm:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    def chat(self, messages: list[dict[str, str]], temperature: float = 0.3) -> str:
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


PLAN_TEXT = """OBJECTIF:
Créer un petit script.

FICHIERS:
- app.py

MODIFICATIONS:
- créer app.py avec une fonction main

COMMANDES:

TESTS:
- pytest

RISQUES:
- aucune dépendance déclarée"""


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


# ------------------------------------------------------------------ parsing


def test_parse_plan_doc_structured():
    doc = parse_plan_doc(PLAN_TEXT)
    assert doc.objectif.startswith("Créer")
    assert doc.fichiers == ["app.py"]
    assert doc.modifications == ["créer app.py avec une fonction main"]
    assert doc.commandes == []
    assert doc.tests == ["pytest"]
    assert doc.risques == ["aucune dépendance déclarée"]


def test_parse_plan_doc_tolerant_backticks_case_bullets():
    text = (
        "```markdown\n"
        "OBJECTIF:\nfaire\n\n"
        "Fichiers:\n* a.py\n* b.py\n\n"
        "MODIFICATIONS :\n1. première modif\n2. deuxième modif\n\n"
        "COMMANDES:\n- git status\n\n"
        "TESTS:\n- pytest\n\n"
        "RISQUES:\n- risque\n"
        "```"
    )
    doc = parse_plan_doc(text)
    assert doc.fichiers == ["a.py", "b.py"]
    assert doc.modifications == ["première modif", "deuxième modif"]
    assert doc.commandes == ["git status"]
    assert doc.risques == ["risque"]


def test_parse_plan_doc_missing_sections_defaults_empty():
    doc = parse_plan_doc("OBJECTIF:\njuste un objectif")
    assert doc.objectif == "juste un objectif"
    assert doc.fichiers == [] and doc.modifications == [] and doc.tests == []


def test_steps_order_modifications_commandes_tests():
    doc = PlanDoc(modifications=["m1", "m2"], commandes=["c1"], tests=["t1"])
    assert doc.steps() == ["m1", "m2", "c1", "t1"]


def test_to_dict_and_markdown():
    doc = parse_plan_doc(PLAN_TEXT)
    data = doc.to_dict()
    assert data["objectif"].startswith("Créer")
    assert data["tests"] == ["pytest"]
    markdown = doc.to_markdown()
    assert "Fichiers concernés" in markdown
    assert "Tests à lancer" in markdown


def test_generate_plan_returns_structured_doc(workspace):
    llm = FakeLlm([PLAN_TEXT])
    doc = planner.generate_plan("crée un script", llm=llm)
    assert doc.objectif.startswith("Créer")
    assert "app.py" in doc.fichiers
    assert doc.steps()[0].startswith("créer app.py")
    assert doc.tests == ["pytest"]


# --------------------------------------------------- gating des outils sensibles


def test_sensitive_tools_cover_required_categories():
    for tool in ("run_shell", "run_git", "run_adb", "delete_file", "write_file", "str_replace"):
        assert tool in SENSITIVE_TOOLS
    assert "read_file" not in SENSITIVE_TOOLS
    assert "run_pytest" not in SENSITIVE_TOOLS


def test_process_actions_refuses_sensitive_when_denied(workspace, monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: False)
    parsed = parse_response('ACTION:\n{"tool": "write_file", "args": {"path": "x.py", "content": "a"}}')
    feedback = _process_actions(parsed, None, BuildAgent(), confirm_sensitive=True)
    assert any("refusée" in item for item in feedback)
    assert not (workspace / "x.py").exists()


def test_process_actions_executes_sensitive_when_confirmed(workspace, monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: True)
    parsed = parse_response('ACTION:\n{"tool": "write_file", "args": {"path": "x.py", "content": "a"}}')
    _process_actions(parsed, None, BuildAgent(), confirm_sensitive=True)
    assert (workspace / "x.py").exists()


def test_process_actions_non_sensitive_not_gated(workspace, monkeypatch):
    (workspace / "a.py").write_text("print(1)", encoding="utf-8")
    monkeypatch.setattr(ui, "confirm", lambda action: False)
    parsed = parse_response('ACTION:\n{"tool": "read_file", "args": {"path": "a.py"}}')
    feedback = _process_actions(parsed, None, BuildAgent(), confirm_sensitive=True)
    assert any("print(1)" in item for item in feedback)


def test_process_actions_default_does_not_gate(workspace, monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: False)
    parsed = parse_response('ACTION:\n{"tool": "write_file", "args": {"path": "y.py", "content": "b"}}')
    _process_actions(parsed, None, BuildAgent())
    assert (workspace / "y.py").exists()


# ------------------------------------------------------------------ exécution


def test_execute_plan_empty_has_no_step():
    doc = PlanDoc(objectif="rien à faire")
    assert "sans étape" in planner.execute_plan(doc)


def test_execute_plan_cancelled_before_any_step(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: False)
    doc = parse_plan_doc(PLAN_TEXT)
    result = planner.execute_plan(doc, role=BuildAgent())
    assert "non exécuté" in result


def test_execute_plan_stops_when_user_refuses_next_step(workspace, monkeypatch):
    answers = iter(["FINAL:\nétape faite"])
    monkeypatch.setattr(ui, "confirm", lambda action: True)

    class StepLlm:
        def chat(self, messages, temperature: float = 0.3) -> str:
            return next(answers)

    doc = parse_plan_doc("OBJECTIF:\nx\n\nMODIFICATIONS:\n- faire\n- encore\n\nTESTS:\n- pytest")
    # Premier "Continuer ?" accepté n'est pas déclenché car on force un refus ciblé :
    # la validation globale passe (1er appel True), puis le 2e appel (continuer) renvoie False.
    calls = {"n": 0}

    def confirm(action):
        calls["n"] += 1
        return calls["n"] == 1

    monkeypatch.setattr(ui, "confirm", confirm)
    result = planner.execute_plan(doc, role=BuildAgent(), llm=StepLlm())
    assert "interrompue" in result
