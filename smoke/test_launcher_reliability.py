"""Process identity checks must never mistake a recycled PID for our supervisor."""
from types import SimpleNamespace

import pytest
import psutil

import launcher


@pytest.mark.parametrize("command,expected", [
    (["C:/Windows/System32/sihost.exe"], None),
    (["python.exe", "C:/another-app/supervisor.py"], None),
    (["python.exe", str(launcher.ROOT / "supervisor.py")], 6572),
])
def test_supervisor_pid_must_belong_to_this_project(tmp_path, monkeypatch, command, expected):
    monkeypatch.setattr(launcher, "RUNTIME", tmp_path)
    (tmp_path / "supervisor.pid").write_text("6572", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(cmdline=lambda: command))
    assert launcher.supervisor_alive() == expected


def test_unreadable_supervisor_identity_is_not_claimed_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "RUNTIME", tmp_path)
    (tmp_path / "supervisor.pid").write_text("6572", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    def inaccessible(pid):
        raise psutil.AccessDenied(pid)
    monkeypatch.setattr(psutil, "Process", inaccessible)
    assert launcher.supervisor_alive() is None
