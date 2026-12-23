from __future__ import annotations

from agent.tools import shell


def _git(command: str, confirm_action: str | None = None) -> str:
    return shell.run_command(f"git {command}", confirm_action=confirm_action)


def git_status() -> str:
    return _git("status --short --branch")


def git_init() -> str:
    return _git("init", confirm_action="git init")


def git_add_all() -> str:
    return _git("add -A")


def git_commit(message: str) -> str:
    safe_message = message.replace('"', "'")
    return _git(f'commit -m "{safe_message}"', confirm_action=f"git commit : {message}")


def git_diff() -> str:
    return _git("diff")


def git_log() -> str:
    return _git("log --oneline -20")


def run_git(command: str) -> str:
    return _git(command, confirm_action=f"git {command}")
