"""Workflow regressions: temporary SQLite, no model, network or renderer."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from gateway.agent import obstacles, workflow


@pytest.fixture(autouse=True)
def isolated_obstacles(monkeypatch, tmp_path):
    monkeypatch.setattr(obstacles, "DB_PATH", tmp_path / "obstacles.db")


@pytest.mark.parametrize("output,failed", [
    ({"ok": False}, True),
    ('{ "ok" : false }', True),
    (False, True),
    ("null", True),
    ({"ok": True, "optional": {"ok": False}}, False),
    (json.dumps({"ok": True, "optional": {"ok": False}}), False),
    ("Erreur : service indisponible", True),
    ({"ok": True, "count": 0}, False),
])
def test_structured_result_status(output, failed):
    assert workflow.is_failure(output) is failed


def test_generated_step_ids_preserve_retry_options(tmp_path):
    async def scenario():
        calls = []
        async def execute(tool, args):
            calls.append(tool)
            return {"ok": len(calls) > 1}
        engine = workflow.WorkflowEngine(execute, tmp_path / "workflows.db")
        plan = {"steps": [{"tool": "probe", "retries": 1}]}
        run_id = engine.start(plan)
        result = await engine.wait(run_id)
        assert result["status"] == "completed"
        assert result["steps"][0]["attempts"] == 2
        assert result["plan"]["steps"][0]["id"] == "s1"
        assert "id" not in plan["steps"][0]  # caller data is preserved
    asyncio.run(scenario())


@pytest.mark.parametrize("steps", [
    [{"id": "a", "tool": "probe", "depends_on": ["missing"]}],
    [{"id": "a", "tool": "probe", "depends_on": ["a"]}],
    [{"id": "a", "tool": "probe", "depends_on": ["b"]},
     {"id": "b", "tool": "probe", "depends_on": ["a"]}],
    [{"id": "a", "tool": "probe"}, {"id": "a", "tool": "probe"}],
    [{"tool": ""}],
    [{"tool": "probe", "depends_on": "s1"}],
    [{"tool": "probe", "args": "invalid"}],
])
def test_invalid_graph_rejected_before_persistence(tmp_path, steps):
    async def execute(tool, args):
        raise AssertionError("Invalid plans must not execute")
    engine = workflow.WorkflowEngine(execute, tmp_path / "workflows.db")
    with pytest.raises(ValueError):
        engine.create({"steps": steps})
    assert engine.list() == []


@pytest.mark.parametrize("draft", [False, True])
def test_duplicate_start_does_not_relaunch_or_confirm_draft(tmp_path, draft):
    async def scenario():
        calls = []
        async def execute(tool, args):
            calls.append(tool)
            return {"ok": False}
        engine = workflow.WorkflowEngine(execute, tmp_path / "workflows.db")
        plan = {"steps": [{"id": "s1", "tool": "probe"}]}
        run_id = engine.create(plan, draft=draft, idempotency_key="request-1")
        if not draft:
            engine._launch(run_id)
            await engine.wait(run_id)
        before = engine.get(run_id)["status"]
        events = engine.events(run_id)
        assert engine.start(plan, idempotency_key="request-1") == run_id
        await asyncio.sleep(0)
        await engine.wait(run_id)
        assert engine.get(run_id)["status"] == before
        assert engine.events(run_id) == events
        assert len(calls) == (0 if draft else 1)
    asyncio.run(scenario())


def test_failure_does_not_block_independent_steps_and_resume_keeps_success(tmp_path):
    async def scenario():
        calls = []
        fail = True
        async def execute(tool, args):
            calls.append(tool)
            return {"ok": not (tool == "first" and fail)}
        engine = workflow.WorkflowEngine(execute, tmp_path / "workflows.db")
        run_id = engine.start({"steps": [
            {"id": "a", "tool": "first"},
            {"id": "b", "tool": "dependent", "depends_on": ["a"]},
            {"id": "c", "tool": "independent"},
        ]})
        result = await engine.wait(run_id)
        assert result["status"] == "completed_with_errors"
        assert calls == ["first", "independent"]
        fail = False
        assert engine.resume(run_id)["ok"]
        result = await engine.wait(run_id)
        assert result["status"] == "completed"
        assert calls == ["first", "independent", "first", "dependent"]
    asyncio.run(scenario())


def test_cancellation_stops_active_step_and_clears_progress(tmp_path):
    async def scenario():
        entered = asyncio.Event()
        stopped = asyncio.Event()
        async def execute(tool, args):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        engine = workflow.WorkflowEngine(execute, tmp_path / "workflows.db")
        run_id = engine.start({"steps": [{"id": "a", "tool": "probe"}]})
        await asyncio.wait_for(entered.wait(), 3)
        result = await engine.cancel(run_id)
        assert result["status"] == "cancelled"
        assert stopped.is_set()
        assert engine.live_steps(run_id) == []
        assert engine.get(run_id)["steps"][0]["status"] == "cancelled"
    asyncio.run(scenario())


def test_idempotency_across_engine_instances(tmp_path):
    async def execute(tool, args):
        raise AssertionError("Creation does not execute tools")
    engines = [workflow.WorkflowEngine(execute, tmp_path / "shared.db") for _ in range(4)]
    plan = {"steps": [{"tool": "probe"}]}
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda engine: engine.create(plan, idempotency_key="same"), engines))
    assert len(set(ids)) == 1
    assert len(engines[0].list()) == 1


def test_execution_does_not_scan_artifacts_at_every_iteration(tmp_path, monkeypatch):
    async def scenario():
        scans = []
        original = workflow.extract_artifacts
        def extract(text):
            scans.append(text)
            return original(text)
        monkeypatch.setattr(workflow, "extract_artifacts", extract)
        artifact = tmp_path / "result.txt"
        artifact.write_text("real result", encoding="utf-8")
        async def execute(tool, args):
            return {"ok": True, "file": str(artifact)}
        engine = workflow.WorkflowEngine(execute, tmp_path / "workflows.db")
        run_id = engine.create({"steps": [{"tool": "probe"} for _ in range(5)]})
        await engine._run(run_id)
        assert len(scans) == 5  # Only the final delivery scans the five outputs.
        assert engine.get(run_id)["artifacts"] == [str(artifact.resolve())]
    asyncio.run(scenario())
