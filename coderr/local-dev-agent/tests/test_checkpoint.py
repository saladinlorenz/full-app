from __future__ import annotations

import subprocess

import pytest

from agent import checkpoint, ui
from agent.config import get_settings
from agent.executor import _process_actions, parse_response
from agent.roles import BuildAgent
from agent.tools import shell


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture
def repo(workspace):
    subprocess.run(["git", "init"], cwd=str(workspace), capture_output=True, check=True)
    return workspace


# ------------------------------------------------------------ hors dépôt git


def test_before_change_noop_outside_repo(workspace):
    assert checkpoint.before_change("raison") == ""


def test_create_checkpoint_without_repo_does_not_init(workspace):
    result = checkpoint.create_checkpoint("manuel")
    assert "Aucun dépôt git" in result
    assert not (workspace / ".git").exists()


def test_undo_and_diff_outside_repo(workspace):
    assert checkpoint.undo().startswith("ERREUR")
    assert checkpoint.diff_since_checkpoint().startswith("ERREUR")


# ------------------------------------------------------------- dans un dépôt


def test_create_checkpoint_commits_and_records(repo):
    (repo / "a.txt").write_text("1", encoding="utf-8")
    result = checkpoint.create_checkpoint("point initial")
    assert "Checkpoint créé" in result
    commit = checkpoint.last_checkpoint()
    assert commit
    log = subprocess.run(
        ["git", "log", "-1", "--format=%s", commit],
        cwd=str(repo), capture_output=True, text=True,
    ).stdout.strip()
    assert log.startswith("[checkpoint]")
    assert "point initial" in log


def test_before_change_coalesces_clean_tree(repo):
    (repo / "a.txt").write_text("1", encoding="utf-8")
    checkpoint.create_checkpoint("initial")
    first = checkpoint.last_checkpoint()
    # arbre propre : avant un changement, HEAD est réenregistré sans nouveau commit
    status = checkpoint.before_change("avant write_file")
    assert "arbre propre" in status
    assert checkpoint.last_checkpoint() == first


def test_diff_since_checkpoint_shows_change(repo):
    (repo / "a.txt").write_text("1", encoding="utf-8")
    checkpoint.create_checkpoint("initial")
    (repo / "a.txt").write_text("2 modifié", encoding="utf-8")
    diff = checkpoint.diff_since_checkpoint()
    assert "Modifications depuis le checkpoint" in diff
    assert "2 modifié" in diff


def test_diff_without_checkpoint(repo):
    (repo / "a.txt").write_text("1", encoding="utf-8")
    assert "Aucun checkpoint" in checkpoint.diff_since_checkpoint()


def test_undo_reverts_modification(repo, monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: True)
    (repo / "a.txt").write_text("1", encoding="utf-8")
    checkpoint.create_checkpoint("initial")
    (repo / "a.txt").write_text("2", encoding="utf-8")
    result = checkpoint.undo()
    assert "Retour au checkpoint" in result
    assert (repo / "a.txt").read_text(encoding="utf-8") == "1"


def test_undo_requires_confirmation(repo, monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: False)
    (repo / "a.txt").write_text("1", encoding="utf-8")
    checkpoint.create_checkpoint("initial")
    (repo / "a.txt").write_text("2", encoding="utf-8")
    result = checkpoint.undo()
    assert "Annulé" in result
    assert (repo / "a.txt").read_text(encoding="utf-8") == "2"


def test_process_actions_checkpoints_before_write(repo, monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda action: True)
    (repo / "a.txt").write_text("1", encoding="utf-8")
    checkpoint.create_checkpoint("initial")
    parsed = parse_response('ACTION:\n{"tool": "write_file", "args": {"path": "b.py", "content": "x"}}')
    _process_actions(parsed, None, BuildAgent())
    assert (repo / "b.py").exists()
    assert checkpoint.last_checkpoint()


# ------------------------------------------------------- push vers un remote


def test_is_git_push_detection():
    assert shell.is_git_push("git push origin main")
    assert shell.is_git_push("git push")
    assert not shell.is_git_push("git status")
    assert not shell.is_git_push("git commit -m x")


def test_git_push_blocked_under_auto_confirm(monkeypatch):
    monkeypatch.setenv("AUTO_CONFIRM", "true")
    get_settings.cache_clear()
    result = shell.run_command("git push origin main")
    assert result.startswith("BLOQUÉ")
    assert "confirmation explicite" in result
