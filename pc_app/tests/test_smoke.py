"""Smoke tests for Local Chat routes that do not need a model.

The server module is imported with an isolated SQLite path to avoid touching
the real data/ directory. Models and workspace are redirected to pytest's
temporary directories for each test.
"""
from __future__ import annotations

import atexit
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

_TEMP_DB_DIR = tempfile.TemporaryDirectory(prefix="localchat-tests-")
atexit.register(_TEMP_DB_DIR.cleanup)

try:
    import storage

    storage.DB_PATH = Path(_TEMP_DB_DIR.name) / "localchat.db"
    import server
except Exception as exc:  # pragma: no cover - environment dependent
    pytest.skip(f"import de server impossible : {exc}", allow_module_level=True)

from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch):
    with tempfile.TemporaryDirectory(prefix="localchat-test-") as temp_dir:
        root = Path(temp_dir)

        models = root / "models_gguf"
        models.mkdir()
        (models / "demo.gguf").write_bytes(b"GGUF")
        (models / "mmproj-demo.gguf").write_bytes(b"GGUF")

        workspace = root / "workspace"
        workspace.mkdir()
        (workspace / "notes.txt").write_text("bonjour", encoding="utf-8")
        (workspace / ".secret").write_text("cache", encoding="utf-8")
        docs = workspace / "docs"
        docs.mkdir()
        (docs / "guide.md").write_text("# Guide", encoding="utf-8")

        monkeypatch.setattr(server, "MODELS", models)
        monkeypatch.setattr(server, "WORKSPACE", workspace)
        monkeypatch.setattr(server, "probe_external_engine", lambda **_kwargs: None)
        monkeypatch.setitem(server.PIN, "value", "")
        yield


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["version"]


def test_info(client):
    response = client.get("/api/info")
    assert response.status_code == 200
    payload = response.json()
    assert payload["app"] == "Local Chat"
    assert payload["pin_required"] is False
    assert [model["name"] for model in payload["models"]] == ["demo.gguf"]
    assert payload["projectors"] == ["mmproj-demo.gguf"]


def test_models(client):
    response = client.get("/api/models")
    assert response.status_code == 200
    payload = response.json()
    assert [model["name"] for model in payload["models"]] == ["demo.gguf"]
    assert payload["projectors"] == ["mmproj-demo.gguf"]
    assert payload["error"] == ""
    assert payload["engine"]["running"] is False


def test_files(client):
    response = client.get("/api/files")
    assert response.status_code == 200
    payload = response.json()
    names = [entry["name"] for entry in payload["files"]]
    assert names == ["docs/guide.md", "notes.txt"]
    assert ".secret" not in names
    assert "docs" in payload["folders"]
    assert Path(payload["workspace"]).name == "workspace"


def test_web_search_endpoint(client, monkeypatch):
    def fake_search(query, **kwargs):
        assert query == "python"
        return {
            "query": query,
            "provider": "searxng",
            "sources": [
                {
                    "title": "Python",
                    "url": "https://python.org/",
                    "domain": "python.org",
                    "snippet": "Langage",
                    "text": "secret full page text",
                    "provider": "searxng",
                }
            ],
            "errors": [],
            "error": "",
            "cached": False,
            "at": "2026-10-22T10:00:00+00:00",
        }

    monkeypatch.setattr(server.web_search, "search", fake_search)
    response = client.get("/api/web/search", params={"q": "python"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["provider"] == "searxng"
    assert payload["sources"][0]["url"] == "https://python.org/"
    assert "text" not in payload["sources"][0]


def test_config_exposes_web_research_keys(client):
    payload = client.get("/api/config").json()
    assert payload["web_search_depth"] == 2
    assert payload["web_search_results"] == 8
    assert payload["web_search_planner"] is True
    assert payload["web_search_research_rounds"] == 4
    assert payload["web_search_research_budget"] == 240
    assert payload["taskflow_max_tasks"] == 6
    assert payload["taskflow_budget"] == 420


def test_model_profile_labels_qwen35_family():
    # le libelle suit le fichier : taille et variante, pas un libelle fige
    assert server.model_profile("Qwen3.5-4B-abliterated.Q4_K_M.gguf")["label"] == "Qwen3.5 4B Abliterated"
    assert server.model_profile("Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf")["label"] == "Qwen3.5 2B Unredacted"
    assert server.model_profile("Qwen3.5.gguf")["label"] == "Qwen3.5"
    assert server.model_profile("Qwen_Qwen3-0.6B-Q4_K_M.gguf")["label"] == "Qwen3 0.6B"


def test_research_endpoints_without_model(client):
    data = client.get("/api/research/status").json()
    assert data["running"] is False and data["state"] is None
    assert client.post("/api/research", json={"query": "test"}).status_code == 409
    assert client.post("/api/research", json={"query": "   "}).status_code == 400
    assert client.post("/api/research/cancel").json()["ok"] is False


def test_research_start_and_status(client, monkeypatch):
    import threading
    import time

    class FakeRun:
        def __init__(self, query, **kwargs):
            self.id = "res-fake"
            self.query = query
            self.cancel = threading.Event()
            self.state = {
                "id": self.id, "query": query, "question": query, "status": "running",
                "round": 1, "notes": [], "sources": [], "report": "", "plan": "heuristique",
                "error": "", "started": "", "elapsed": 0.0,
            }
            self.events = []

        def run(self):
            self.state["status"] = "done"
            self.state["report"] = "# Rapport de recherche\n## Sources"
            self.state["notes"] = [{"text": "fait verifie", "sources": [1], "type": "fait",
                                    "round": 1, "confirmed": False}]
            self.state["sources"] = [{"n": 1, "title": "Doc", "url": "https://a.test/",
                                      "domain": "a.test", "date": ""}]
            self.events = [{"type": "done"}]

        def snapshot(self):
            return {**self.state, "events": self.events, "sources_count": 1,
                    "notes_count": 1, "elapsed": 0.1}

    monkeypatch.setattr(server.deep_research, "Investigation", FakeRun)
    monkeypatch.setattr(server, "status", lambda: {"running": True, "ready": True})
    started = client.post("/api/research", json={"query": "question test"})
    assert started.status_code == 200
    assert started.json()["status"] == "running"
    assert started.json()["mission"] == "auto"
    for _ in range(80):
        data = client.get("/api/research/status").json()
        if not data["running"]:
            break
        time.sleep(0.05)
    data = client.get("/api/research/status").json()
    assert data["state"]["status"] == "done"
    assert "Rapport" in data["state"]["report"]
    assert data["state"]["sources"][0]["url"] == "https://a.test/"


def test_tasks_endpoints_without_model(client):
    data = client.get("/api/tasks/status").json()
    assert data["running"] is False and data["state"] is None
    assert client.post("/api/tasks", json={"task": "test"}).status_code == 409
    assert client.post("/api/tasks", json={"task": "   "}).status_code == 400
    assert client.post("/api/tasks/cancel").json()["ok"] is False


def test_tasks_start_and_status(client, monkeypatch):
    import threading
    import time

    class FakeFlow:
        def __init__(self, task, **kwargs):
            self.id = "task-fake"
            self.query = task
            self.cancel = threading.Event()
            self.state = {
                "id": self.id, "task": task, "titre": "Plan de test", "objectif": "o",
                "mode": "planifie", "status": "running", "current": "", "partial": False,
                "report": "", "error": "", "started": "", "elapsed": 0.0,
            }
            self.events = []

        def run(self):
            self.state["status"] = "done"
            self.state["report"] = "# Synthese\n\n## Resultat final\n\nTout est fait."
            self.state["tasks"] = [
                {"id": 1, "title": "Sous-tache 1", "detail": "", "type": "generer",
                 "status": "done", "result": "ok", "sources": [
                     {"title": "Doc", "url": "https://b.test/", "domain": "b.test"}]},
                {"id": 2, "title": "Sous-tache 2", "detail": "", "type": "rechercher",
                 "status": "done", "result": "ok", "sources": []},
            ]
            self.events = [{"type": "plan"}, {"type": "done"}]

        def snapshot(self):
            tasks = self.state.get("tasks") or []
            return {**self.state, "events": self.events, "tasks": tasks,
                    "done_count": sum(1 for t in tasks if t.get("status") == "done"),
                    "total": len(tasks), "elapsed": 0.1}

    monkeypatch.setattr(server.taskflow, "TaskFlow", FakeFlow)
    monkeypatch.setattr(server, "status", lambda: {"running": True, "ready": True})
    started = client.post("/api/tasks", json={"task": "grande tache test"})
    assert started.status_code == 200
    assert started.json()["status"] == "running"
    for _ in range(80):
        data = client.get("/api/tasks/status").json()
        if not data["running"]:
            break
        time.sleep(0.05)
    data = client.get("/api/tasks/status").json()
    assert data["state"]["status"] == "done"
    assert data["state"]["mode"] == "planifie"
    assert data["state"]["done_count"] == 2
    assert "Synthese" in data["state"]["report"]
    assert client.post("/api/tasks/cancel").json()["ok"] is False
