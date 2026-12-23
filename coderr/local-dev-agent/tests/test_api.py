from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from agent.config import get_settings
from agent.core import api
from agent.core.session import CoreSession
from agent.interfaces.http_app import app
from agent.llm import LlamaClient


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_CONFIRM", "true")
    get_settings.cache_clear()
    api.create_session()
    yield tmp_path
    get_settings.cache_clear()


@pytest.fixture
def fake_llm(monkeypatch):
    def _install(responses: list[str]) -> dict:
        state = {"i": 0, "seen": []}

        def chat(self, messages, temperature=0.3):
            state["seen"].append(messages)
            index = state["i"]
            if index < len(responses) - 1:
                state["i"] += 1
            return responses[min(index, len(responses) - 1)]

        monkeypatch.setattr(LlamaClient, "chat", chat)
        return state

    return _install


def _wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


# ------------------------------------------------------- API Python interne


def test_create_session_returns_core_session():
    session = api.create_session()
    assert isinstance(session, CoreSession)
    assert api.get_session() is session


def test_default_status_is_idle():
    status = api.get_status()
    assert status["status"] == "idle"
    assert status["role"] == "build"
    assert status["awaiting_confirmation"] is None


def test_send_message_returns_final(fake_llm):
    fake_llm(["FINAL:\nBonjour du noyau"])
    out = api.send_message("salut")
    assert "Bonjour du noyau" in out
    assert api.get_status()["status"] == "done"


def test_run_task_returns_final(fake_llm):
    fake_llm(["FINAL:\nTâche terminée"])
    out = api.run_task("crée un petit script")
    assert "Tâche terminée" in out
    assert api.get_status()["status"] == "done"


def test_list_files_and_get_context(fake_llm):
    fake_llm(["FINAL:\nok"])
    api.send_message("salut")
    assert isinstance(api.list_files(), str)
    context = api.get_context()
    assert "stats" in context and "pack" in context


def test_events_are_recorded(fake_llm):
    fake_llm(["FINAL:\nBonjour"])
    api.send_message("salut")
    types = {event["type"] for event in api.get_status()["events"]}
    assert "markdown" in types
    assert "done" in types


def test_cancel_task_when_idle_is_safe():
    api.cancel_task()
    assert api.get_status()["status"] in ("idle", "canceled")


def test_confirmation_gate_blocks_then_resolves(fake_llm, workspace, monkeypatch):
    monkeypatch.setenv("AUTO_CONFIRM", "false")
    get_settings.cache_clear()
    api.create_session()
    fake_llm(
        [
            'ACTION:\n{"tool": "write_file", "args": {"path": "fichier.txt", "content": "hello"}}\n\nFINAL:\nécrit',
            "FINAL:\nTerminé",
        ]
    )
    worker = threading.Thread(target=api.run_task, args=("écris un fichier",), daemon=True)
    worker.start()

    assert _wait_for(lambda: api.get_status()["status"] == "awaiting_confirmation")
    assert api.get_status()["awaiting_confirmation"] is not None
    assert not (workspace / "fichier.txt").exists()

    api.resolve_confirmation(True)
    worker.join(timeout=5)

    assert api.get_status()["status"] == "done"
    assert (workspace / "fichier.txt").exists()


def test_confirmation_gate_refuse_aborts(fake_llm, workspace, monkeypatch):
    monkeypatch.setenv("AUTO_CONFIRM", "false")
    get_settings.cache_clear()
    api.create_session()
    fake_llm(
        [
            'ACTION:\n{"tool": "write_file", "args": {"path": "refuse.txt", "content": "x"}}',
            "FINAL:\nTerminé",
        ]
    )
    worker = threading.Thread(target=api.run_task, args=("écris",), daemon=True)
    worker.start()

    assert _wait_for(lambda: api.get_status()["status"] == "awaiting_confirmation")
    api.resolve_confirmation(False)
    worker.join(timeout=5)

    assert not (workspace / "refuse.txt").exists()


# ------------------------------------------------------------ API HTTP


def test_http_status():
    client = TestClient(app)
    response = client.get("/api/status")
    assert response.status_code == 200
    assert response.json()["status"] == "idle"


def test_http_files():
    client = TestClient(app)
    response = client.get("/api/files")
    assert response.status_code == 200
    assert "tree" in response.json()


def test_http_context():
    client = TestClient(app)
    response = client.get("/api/context")
    assert response.status_code == 200
    assert "stats" in response.json()


def test_http_chat(fake_llm):
    fake_llm(["FINAL:\nBonjour web"])
    client = TestClient(app)
    response = client.post("/api/chat", json={"message": "salut"})
    assert response.status_code == 202

    state = {}

    def done():
        state.update(client.get("/api/status").json())
        return state.get("status") in ("done", "error")

    assert _wait_for(done)
    assert state["status"] == "done"
    assert "Bonjour web" in (state["result"] or "")


def test_http_run(fake_llm):
    fake_llm(["FINAL:\nTâche web faite"])
    client = TestClient(app)
    response = client.post("/api/run", json={"request": "fais une tâche"})
    assert response.status_code == 202

    state = {}

    def done():
        state.update(client.get("/api/status").json())
        return state.get("status") in ("done", "error")

    assert _wait_for(done)
    assert state["status"] == "done"
    assert "Tâche web faite" in (state["result"] or "")


def test_http_cancel_endpoint():
    client = TestClient(app)
    response = client.post("/api/cancel", json={})
    assert response.status_code == 200
    assert "status" in response.json()


def test_http_chat_requires_message_field():
    client = TestClient(app)
    response = client.post("/api/chat", json={})
    assert response.status_code == 422
