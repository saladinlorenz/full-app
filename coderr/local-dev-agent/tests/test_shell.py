from __future__ import annotations

import pytest

from agent import ui
from agent.config import get_settings
from agent.tools import shell


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("COMMAND_TIMEOUT", "15")
    monkeypatch.setattr(ui, "confirm", lambda action: True)
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


def test_destructive_commands_detected():
    for command in [
        "format C:",
        "shutdown /s /t 0",
        "rm -rf /",
        "del /s /q C:\\",
        "diskpart",
        "mkfs.ext4 /dev/sda1",
    ]:
        assert shell.is_destructive(command), command


def test_normal_commands_allowed():
    for command in ["pytest", "git status", "echo bonjour", "python app.py"]:
        assert not shell.is_destructive(command), command


def test_destructive_command_blocked_without_execution():
    result = shell.run_command("shutdown /s /t 0")
    assert result.startswith("BLOQUÉ")


def test_run_command_echo():
    result = shell.run_command("echo bonjour")
    assert "bonjour" in result
    assert "[exit 0]" in result


def test_output_is_truncated():
    result = shell.run_command("python -c \"print('a' * 20000)\"")
    assert len(result) < shell.MAX_OUTPUT_CHARS + 200
    assert "tronquée" in result


def test_failed_command_returns_exit_code():
    result = shell.run_command("python -c \"raise SystemExit(3)\"")
    assert "[exit 3]" in result


def test_command_cancelled_by_user(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: False)
    result = shell.run_shell("echo jamais")
    assert "annulée" in result


def test_run_pip_asks_confirmation(monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(ui, "confirm", lambda action: asked.append(action) or False)
    shell.run_pip("install requests")
    assert asked and "pip" in asked[0]
