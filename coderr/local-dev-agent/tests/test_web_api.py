from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from agent.config import get_settings
from agent.core import api
from agent.interfaces.http_app import app
from agent.llm import LlamaClient
from agent.tools import tests as tests_tools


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
    def _install(responses):
        state = {"i": 0}

        def chat(self, messages, temperature=0.3):
            index = state["i"]
            if index < len(responses) - 1:
                state["i"] += 1
            return responses[min(index, len(responses) - 1)]

        monkeypatch.setattr(LlamaClient, "chat", chat)
        return state

    return _install


def _wait_done(client, timeout=5.0):
    deadline = time.time() + timeout
    state = {}
    while time.time() < deadline:
        state = client.get("/api/status").json()
        if state["status"] in ("done", "error", "canceled", "awaiting_external", "awaiting_confirmation"):
            return state
        time.sleep(0.02)
    return state


PATCH = """diff --git a/nouveau.py b/nouveau.py
new file mode 100644
--- /dev/null
+++ b/nouveau.py
@@ -0,0 +1,1 @@
+print("ok")
"""


def test_http_model_status_and_select():
    client = TestClient(app)
    assert client.get("/api/model/status").json()["roles"]["build"] == "local"
    r = client.post("/api/model/select", json={"role": "plan", "provider": "cloud"})
    assert r.status_code == 200
    assert r.json()["roles"]["plan"] == "cloud"


def test_http_model_select_invalid():
    client = TestClient(app)
    r = client.post("/api/model/select", json={"role": "x", "provider": "local"})
    assert r.status_code == 400


def test_http_context_add_file_and_note(workspace):
    (workspace / "app.py").write_text("a=1\n", encoding="utf-8")
    client = TestClient(app)
    assert client.post("/api/context/add-file", json={"path": "app.py"}).status_code == 200
    assert client.post("/api/context/add-note", json={"text": "utilise pytest", "kind": "instruction"}).status_code == 200
    assert client.post("/api/context/add-code", json={"text": "print(1)"}).status_code == 200
    ctx = client.get("/api/context").json()
    assert any(f["path"] == "app.py" for f in ctx["files"])
    assert ctx["manual_items"]


def test_http_context_remove():
    client = TestClient(app)
    item = client.post("/api/context/add-note", json={"text": "note"}).json()
    r = client.post("/api/context/remove", json={"id": item["id"]})
    assert r.status_code == 200
    ids = [i["id"] for i in client.get("/api/context").json()["manual_items"]]
    assert item["id"] not in ids


def test_http_context_remove_needs_target():
    client = TestClient(app)
    assert client.post("/api/context/remove", json={}).status_code == 400


def test_http_external_import():
    client = TestClient(app)
    r = client.post("/api/external/import", json={"text": PATCH})
    assert r.status_code == 200
    assert r.json()["kind"] == "patch"
    assert "apply_patch" in r.json()["actions"]


def test_http_patch_apply(workspace):
    client = TestClient(app)
    r = client.post("/api/patch/apply", json={"text": PATCH})
    assert r.status_code == 202
    state = _wait_done(client)
    assert state["status"] == "done"
    assert (workspace / "nouveau.py").exists()


def test_http_files_create(workspace):
    client = TestClient(app)
    r = client.post("/api/files/create", json={"text": "```python\n# gen.py\nprint(1)\n```"})
    assert r.status_code == 202
    _wait_done(client)
    assert (workspace / "gen.py").exists()


def test_http_tests_run(monkeypatch):
    monkeypatch.setattr(tests_tools, "run_pytest", lambda: "1 passed in 0.01s")
    client = TestClient(app)
    r = client.post("/api/tests/run", json={})
    assert r.status_code == 202
    state = _wait_done(client)
    assert state["status"] == "done"
    assert "1 passed" in (state["result"] or "")


def test_http_tool_run_list_files():
    client = TestClient(app)
    r = client.post("/api/tool/run", json={"tool": "list_files"})
    assert r.status_code == 202
    state = _wait_done(client)
    assert state["status"] == "done"


def test_http_task_run_local(fake_llm):
    fake_llm(["FINAL:\nFait localement"])
    client = TestClient(app)
    r = client.post("/api/task/run", json={"role": "build", "request": "fais", "provider": "local", "mode": "task"})
    assert r.status_code == 202
    state = _wait_done(client)
    assert state["status"] == "done"
    assert "Fait localement" in (state["result"] or "")


def test_http_task_run_cloud_awaits_external():
    client = TestClient(app)
    r = client.post("/api/task/run", json={"role": "build", "request": "écris", "provider": "cloud", "mode": "task"})
    assert r.status_code == 202
    state = _wait_done(client)
    assert state["status"] == "awaiting_external"


def test_http_action_confirm_reject_endpoints():
    client = TestClient(app)
    assert client.post("/api/action/confirm").status_code == 200
    assert client.post("/api/action/reject").status_code == 200


def test_http_plan_apply(fake_llm, workspace):
    fake_llm(["FINAL:\nPlan appliqué"])
    client = TestClient(app)
    r = client.post("/api/plan/apply", json={"request": "applique", "plan": "1. créer un fichier"})
    assert r.status_code == 202
    state = _wait_done(client)
    assert state["status"] == "done"
