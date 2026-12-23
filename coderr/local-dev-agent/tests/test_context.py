from __future__ import annotations

import pytest

from agent.config import get_settings
from agent.context import ContextManager, approx_tokens, smart_extract
from agent.executor import parse_response


class FakeLlm:
    def chat(self, messages: list[dict[str, str]]) -> str:
        return "Résumé : l'utilisateur a créé un fichier et lancé les tests."


@pytest.fixture(autouse=True)
def settings_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("MAX_HISTORY_MESSAGES", "4")
    monkeypatch.setenv("MAX_CONTEXT_TOKENS", "4000")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def make_context() -> ContextManager:
    ctx = ContextManager(get_settings())
    ctx.set_system("Tu es un agent.")
    return ctx


def test_approx_tokens():
    assert approx_tokens("abcd") == 2
    assert approx_tokens("") == 1


def test_history_trimmed_to_limit():
    ctx = make_context()
    for i in range(10):
        ctx.add_user(f"message {i}")
    ctx.summarize(FakeLlm())
    assert len(ctx.messages) <= 4
    assert "Résumé" in ctx.summary


def test_summary_persisted_to_memory(tmp_path):
    ctx = make_context()
    for i in range(10):
        ctx.add_user(f"message {i}")
    ctx.summarize(FakeLlm())
    # Les résumés éphémères vont dans TASKS.md, jamais dans DECISIONS.md.
    memory_file = tmp_path / "TASKS.md"
    assert memory_file.exists()
    assert "Résumé" in memory_file.read_text(encoding="utf-8")
    decisions = tmp_path / "DECISIONS.md"
    assert not decisions.exists() or "Résumé" not in decisions.read_text(encoding="utf-8")


def test_to_messages_respects_history_limit():
    ctx = make_context()
    for i in range(20):
        ctx.add_user(f"message {i}")
    messages = ctx.to_messages()
    history = [m for m in messages if m["role"] == "user"]
    assert len(history) <= 4


def test_to_messages_respects_token_budget(monkeypatch):
    monkeypatch.setenv("MAX_CONTEXT_TOKENS", "100")
    get_settings.cache_clear()
    ctx = ContextManager(get_settings())
    ctx.set_system("système")
    for i in range(4):
        ctx.add_user("x" * 400)
    messages = ctx.to_messages()
    total = sum(approx_tokens(m["content"]) for m in messages if m["role"] != "system")
    assert total <= 100


def test_smart_extract_keeps_structure():
    source = "import os\n\nprint('bruit')\n\ndef ma_fonction():\n    pass\n\nclass MaClasse:\n    pass\n"
    extracted = smart_extract(source)
    assert "import os" in extracted
    assert "def ma_fonction" in extracted
    assert "class MaClasse" in extracted


def test_parse_response_valid_action():
    text = (
        'THOUGHT:\nje vais créer le fichier\n\nPLAN:\n1. créer app.py\n\n'
        'ACTION:\n{"tool": "write_file", "args": {"path": "app.py", "content": "print(1)"}}\n'
    )
    parsed = parse_response(text)
    assert parsed.thought.startswith("je vais")
    assert parsed.plan == ["créer app.py"]
    assert parsed.actions == [{"tool": "write_file", "args": {"path": "app.py", "content": "print(1)"}}]
    assert not parsed.errors


def test_parse_response_action_in_backticks():
    text = 'ACTION:\n```json\n{"tool": "run_pytest", "args": {}}\n```'
    parsed = parse_response(text)
    assert parsed.actions == [{"tool": "run_pytest", "args": {}}]
    assert not parsed.errors


def test_parse_response_invalid_json_reported_not_executed():
    text = 'ACTION:\n{"tool": "run_shell", args cassé}'
    parsed = parse_response(text)
    assert not parsed.actions
    assert parsed.errors
    assert "invalide" in parsed.errors[0].lower()


def test_parse_response_final_only():
    parsed = parse_response("FINAL:\nTout est terminé, 3 tests passent.")
    assert parsed.final.startswith("Tout est terminé")
    assert not parsed.actions


def test_parse_response_plan_limited_to_8_steps():
    text = "PLAN:\n" + "\n".join(f"{i}. étape {i}" for i in range(1, 15))
    parsed = parse_response(text)
    assert len(parsed.plan) == 8


def test_parse_response_multiple_actions():
    text = (
        'ACTION:\n{"tool": "git_add_all", "args": {}}\n'
        'ACTION:\n{"tool": "run_pytest", "args": {}}\n'
        "FINAL:\nfait"
    )
    parsed = parse_response(text)
    assert len(parsed.actions) == 2
    assert parsed.final == "fait"
