from __future__ import annotations

import json
import threading
import time

import pytest

from agent.config import get_settings
from agent.core import api, external
from agent.core.models import CLOUD, LOCAL, ModelManager


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTO_CONFIRM", "true")
    get_settings.cache_clear()
    api.create_session()
    yield tmp_path
    get_settings.cache_clear()


def _wait_for(predicate, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


NEW_FILE_PATCH = """diff --git a/nouveau.py b/nouveau.py
new file mode 100644
--- /dev/null
+++ b/nouveau.py
@@ -0,0 +1,2 @@
+def bonjour():
+    return "salut"
"""

UPDATE_PATCH = """--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 a=1
-b=2
+b=3
"""


# ------------------------------------------------------------------ modèles


def test_default_providers_are_local():
    roles = api.get_model_status()["roles"]
    assert roles == {"plan": LOCAL, "build": LOCAL, "general": LOCAL}


def test_select_model_per_role_persists(workspace):
    api.select_model(role="build", provider=CLOUD)
    assert api.get_model_status()["roles"]["build"] == CLOUD
    saved = json.loads((workspace / ".agent" / "model_settings.json").read_text(encoding="utf-8"))
    assert saved["roles"]["build"] == CLOUD


def test_select_model_invalid_role():
    with pytest.raises(ValueError):
        api.select_model(role="inconnu", provider=LOCAL)


def test_task_provider_override():
    api.select_model(task_provider=CLOUD)
    assert api.get_model_status()["task_provider"] == CLOUD
    api.select_model(task_provider="")
    assert api.get_model_status()["task_provider"] is None


def test_cloud_fallback_when_disabled(workspace):
    mm = ModelManager(workspace)
    mm.set_role_provider("build", CLOUD)
    mm.set_cloud_enabled(False)
    assert mm.resolve_provider("build") == LOCAL


def test_cloud_fallback_when_quota_exceeded(workspace):
    mm = ModelManager(workspace)
    mm.set_role_provider("build", CLOUD)
    settings_path = workspace / ".agent" / "model_settings.json"
    data = json.loads(settings_path.read_text(encoding="utf-8"))
    data["daily_limit_requests"] = 1
    settings_path.write_text(json.dumps(data), encoding="utf-8")
    assert mm.resolve_provider("build") == CLOUD
    mm.record_cloud(response="x")
    assert mm.quota_exceeded()
    assert mm.resolve_provider("build") == LOCAL


def test_task_provider_respected_in_resolve(workspace):
    mm = ModelManager(workspace)
    assert mm.resolve_provider("plan", task_provider=CLOUD) == CLOUD


def test_cloud_quota_status(workspace):
    mm = ModelManager(workspace)
    mm.record_cloud(prompt="bonjour", response="salut")
    status = mm.cloud_status()
    assert status["requests_today"] == 1
    assert status["tokens_today"] > 0
    assert status["last_call"] is not None
    assert status["last_error"] is None


def test_cloud_cache(workspace):
    mm = ModelManager(workspace)
    assert mm.cache_get("une invite") is None
    mm.cache_put("une invite", "une réponse")
    assert mm.cache_get("une invite") == "une réponse"
    assert mm.cloud_status()["cache_hits"] == 1


# ------------------------------------------------------- détection externe


def test_detect_kind_patch():
    assert external.detect_kind(NEW_FILE_PATCH) == external.PATCH


def test_detect_kind_python():
    assert external.detect_kind("```python\nprint(1)\n```") == external.PYTHON


def test_detect_kind_code():
    assert external.detect_kind("```js\nconst x = 1;\n```") == external.CODE


def test_detect_kind_plan():
    assert external.detect_kind("# Plan\n- étape A\n- étape B\n- étape C") == external.PLAN


def test_detect_kind_steps():
    assert external.detect_kind("1. faire ceci\n2. faire cela") == external.STEPS


def test_detect_kind_text():
    assert external.detect_kind("Voici une simple explication.") == external.TEXT


def test_parse_and_apply_new_file_patch():
    results = external.apply_patch(NEW_FILE_PATCH, lambda _p: None)
    assert results[0]["path"] == "nouveau.py"
    assert results[0]["action"] == "create"
    assert 'return "salut"' in results[0]["content"]


def test_apply_update_patch():
    results = external.apply_patch(UPDATE_PATCH, lambda p: "a=1\nb=2\n" if p == "app.py" else None)
    assert results[0]["action"] == "update"
    assert results[0]["content"] == "a=1\nb=3\n"


def test_extract_code_files():
    text = "Voici :\n```python\n# nouveau.py\nprint(1)\n```\n"
    files = external.extract_code_files(text)
    assert files[0]["path"] == "nouveau.py"
    assert "print(1)" in files[0]["content"]


def test_summarize_patch_actions():
    info = external.summarize(NEW_FILE_PATCH)
    assert info["kind"] == external.PATCH
    assert "apply_patch" in info["actions"]


# --------------------------------------------------------- contexte manuel


def test_add_and_remove_context_file(workspace):
    (workspace / "app.py").write_text("a=1\n", encoding="utf-8")
    message = api.add_context_file("app.py")
    assert "ajouté" in message
    files = [f["path"] for f in api.get_context()["files"]]
    assert "app.py" in files
    api.remove_context_file("app.py")
    files = [f["path"] for f in api.get_context()["files"]]
    assert "app.py" not in files


def test_add_context_file_outside_workspace():
    assert "ERREUR" in api.add_context_file("../secret.txt")


def test_add_note_and_code_appear_in_context():
    api.add_note("Utilise SQLAlchemy 2.0.", kind="instruction")
    api.add_code("print('hello')")
    ctx = api.get_context()
    kinds = {item["kind"] for item in ctx["manual_items"]}
    assert "instruction" in kinds and "code" in kinds
    session = api.get_session()
    assert "SQLAlchemy" in session.executor.ctx.extra_notes


def test_remove_context_item():
    item = api.add_note("une note")
    api.remove_context_item(item["id"])
    ids = [i["id"] for i in api.get_context()["manual_items"]]
    assert item["id"] not in ids


def test_context_shows_budget_and_memory():
    ctx = api.get_context()
    assert "budget" in ctx and "used" in ctx and "memory" in ctx
    assert "stats" in ctx and "pack" in ctx


# ------------------------------------------------- import + application


def test_import_external_records_cloud_and_adds_item():
    info = api.import_external(NEW_FILE_PATCH)
    assert info["kind"] == external.PATCH
    cloud = api.get_model_status()["cloud"]
    assert cloud["requests_today"] == 1
    ids = [i["id"] for i in api.get_context()["manual_items"]]
    assert info["item_id"] in ids


def test_apply_patch_writes_file_with_auto_confirm(workspace):
    api.apply_patch(NEW_FILE_PATCH)
    assert (workspace / "nouveau.py").exists()


def test_apply_patch_requires_confirmation(workspace, monkeypatch):
    monkeypatch.setenv("AUTO_CONFIRM", "false")
    get_settings.cache_clear()
    api.create_session()
    worker = threading.Thread(target=api.apply_patch, args=(NEW_FILE_PATCH,), daemon=True)
    worker.start()
    assert _wait_for(lambda: api.get_status()["status"] == "awaiting_confirmation")
    assert not (workspace / "nouveau.py").exists()
    api.resolve_confirmation(True)
    worker.join(timeout=5)
    assert (workspace / "nouveau.py").exists()


def test_apply_patch_refused_does_not_write(workspace, monkeypatch):
    monkeypatch.setenv("AUTO_CONFIRM", "false")
    get_settings.cache_clear()
    api.create_session()
    worker = threading.Thread(target=api.apply_patch, args=(NEW_FILE_PATCH,), daemon=True)
    worker.start()
    assert _wait_for(lambda: api.get_status()["status"] == "awaiting_confirmation")
    api.resolve_confirmation(False)
    worker.join(timeout=5)
    assert not (workspace / "nouveau.py").exists()


def test_create_files_from_code(workspace):
    api.create_files("```python\n# gen.py\nprint(1)\n```")
    assert (workspace / "gen.py").exists()


def test_cloud_task_sets_awaiting_external():
    result = api.run_role_task("build", "écris un fichier", provider=CLOUD)
    assert result["mode"] == "cloud"
    assert api.get_status()["status"] == "awaiting_external"
    assert result["cached"] is False


def test_cloud_prompt_served_from_cache():
    api.run_role_task("build", "même tâche", provider=CLOUD)
    first_prompt = api.get_session().pending_cloud_prompt
    api.get_session().models.cache_put(first_prompt, "réponse en cache")
    api.get_session().cancel()
    result = api.run_role_task("build", "même tâche", provider=CLOUD)
    assert result["cached"] is True
