from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent.config import get_settings
from agent.core import api
from agent.interfaces.http_app import app
from agent.llm import LlamaClient

CLOSED_PORT = "http://127.0.0.1:9/api/llm/v1"  # port fermé = serveur injoignable


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_CONFIRM", "true")
    monkeypatch.setenv("LLAMA_BASE_URL", CLOSED_PORT)
    monkeypatch.setenv("LLAMA_MODEL", "env-model")
    get_settings.cache_clear()
    api.create_session()
    yield tmp_path
    get_settings.cache_clear()


# ------------------------------------------------------------ GET /api/models


def test_list_models_structure_when_server_down():
    client = TestClient(app)
    data = client.get("/api/models").json()
    assert data["reachable"] is False
    assert data["models"] == []
    assert "error" in data
    assert data["env_default"] == "env-model"
    assert data["default"] == ""
    assert data["roles"] == {"plan": "", "build": "", "general": ""}
    assert data["effective"] == "env-model"


def test_list_models_returns_server_models(monkeypatch):
    from agent.core import session as session_module

    monkeypatch.setattr(
        session_module, "fetch_models", lambda settings, timeout=5.0: (["a-model", "b-model"], None)
    )
    client = TestClient(app)
    data = client.get("/api/models").json()
    assert data["reachable"] is True
    assert data["models"] == ["a-model", "b-model"]


def test_fetch_models_sorts_and_dedupes(monkeypatch):
    from agent import llm as llm_module

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [{"id": "zeta"}, {"id": "alpha"}, {"id": "zeta"}, {"id": ""}]}

    monkeypatch.setattr(llm_module.httpx, "get", lambda *args, **kwargs: FakeResponse())
    models, error = llm_module.fetch_models(get_settings())
    assert error is None
    assert models == ["alpha", "zeta"]


# -------------------------------------------------------- sélection par rôle


def test_select_model_for_role_and_persist():
    client = TestClient(app)
    r = client.post("/api/models/select", json={"role": "build", "model": "qwen3-8b"})
    assert r.status_code == 200
    assert r.json()["llm"]["roles"]["build"] == "qwen3-8b"

    # Persistance dans .agent/model_settings.json
    stored = json.loads(
        (get_settings().workspace_root / ".agent" / "model_settings.json").read_text(encoding="utf-8")
    )
    assert stored["llm_models"]["build"] == "qwen3-8b"

    # Rechargement d'une nouvelle session : le choix est toujours là
    api.create_session()
    assert api.get_model_status()["llm"]["roles"]["build"] == "qwen3-8b"


def test_selected_model_is_used_for_chat():
    client = TestClient(app)
    client.post("/api/models/select", json={"role": "build", "model": "chosen-model"})

    seen: list[str] = []

    def chat(self, messages, temperature=0.3):
        seen.append(self.model)
        return "FINAL:\nOK"

    original = LlamaClient.chat
    LlamaClient.chat = chat
    try:
        api.send_message("salut")
    finally:
        LlamaClient.chat = original

    assert seen and seen[0] == "chosen-model"


def test_role_model_fallback_to_default_then_env():
    client = TestClient(app)
    client.post("/api/models/select", json={"default": True, "model": "default-model"})
    assert client.get("/api/models").json()["effective"] == "default-model"
    client.post("/api/models/select", json={"role": "plan", "model": "plan-model"})
    status = client.get("/api/model/status").json()["llm"]
    assert status["roles"]["plan"] == "plan-model"
    assert status["default"] == "default-model"


def test_reset_role_model_with_empty_string():
    client = TestClient(app)
    client.post("/api/models/select", json={"role": "build", "model": "x"})
    client.post("/api/models/select", json={"role": "build", "model": ""})
    assert client.get("/api/model/status").json()["llm"]["roles"]["build"] == ""


# -------------------------------------------------------------- validations


def test_select_unknown_role_is_400():
    client = TestClient(app)
    r = client.post("/api/models/select", json={"role": "nope", "model": "x"})
    assert r.status_code == 400


def test_select_without_role_or_default_is_400():
    client = TestClient(app)
    r = client.post("/api/models/select", json={"model": "x"})
    assert r.status_code == 400


def test_oversized_model_name_is_400():
    client = TestClient(app)
    r = client.post("/api/models/select", json={"role": "build", "model": "x" * 500})
    assert r.status_code == 400
