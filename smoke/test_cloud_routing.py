"""Cloud-only routing regression tests. No provider or local model is called."""
import asyncio
import sqlite3
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "freellmapi"))
from freellm.routes import proxy
from freellm.services import router, ratelimit
from freellm.lib.think_tags import extract_think_from_message
from freellm.providers.openai_compat import OpenAICompatProvider
import httpx


@pytest.mark.parametrize("content", ["<think>unfinished analysis", "<THINK>unfinished analysis"])
def test_unfinished_reasoning_never_becomes_final_content(content):
    message = {"content": content}
    extract_think_from_message(message)
    assert message["content"] == ""
    assert message["reasoning_content"] == "unfinished analysis"


def test_provider_does_not_promote_reasoning_to_final_answer(monkeypatch):
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={
        "choices": [{"message": {"content": None, "reasoning_content": "internal planning"},
                     "finish_reason": "length"}], "model": "test"}))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=transport, **kwargs))
    provider = OpenAICompatProvider("groq", "Test", "https://example.invalid/v1")
    result = asyncio.run(provider.chat_completion("test", [{"role": "user", "content": "test"}], "test"))
    assert result["choices"][0]["message"]["content"] is None
    assert result["choices"][0]["finish_reason"] == "length"


def test_cloud_only_excludes_local_platforms_and_blocks_bad_routes(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings(key TEXT, value TEXT)")
    released = Mock()
    monkeypatch.setattr(proxy, "get_db", lambda: conn)
    monkeypatch.setattr(proxy, "validate_unified_key", lambda *a: True)
    def bad_route(*args, **kwargs):
        assert "custom" in kwargs["skip_platforms"]
        assert "ollama" in kwargs["skip_platforms"]
        return {"platform": "custom", "provider": object(), "release": released}
    monkeypatch.setattr(proxy, "route_request", bad_route)
    class Request:
        headers = {"x-cloud-only": "1"}
        query_params = {}
        async def json(self):
            return {"model": "auto", "messages": [{"role": "user", "content": "ping"}]}
        async def is_disconnected(self):
            return False
    try:
        result = asyncio.run(proxy.chat_completions(Request()))
        assert result.status_code == 503
        assert b"cloud_only_required" in result.body
        released.assert_called_once()
    finally:
        conn.close()


def test_pinned_model_cannot_bypass_platform_exclusion(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE settings(key TEXT, value TEXT)")
    conn.execute("CREATE TABLE models(id INTEGER, platform TEXT, enabled INTEGER)")
    conn.execute("INSERT INTO models VALUES(1,'custom',1)")
    monkeypatch.setattr(router, "_resolve_profile", lambda *a: None)
    monkeypatch.setattr(router, "_chain_rows", lambda *a: [])
    monkeypatch.setattr(router, "_load_stats", lambda *a: {"buckets": {}, "monthly": {}})
    monkeypatch.setattr(ratelimit, "get_soonest_expiry", lambda *a: None)
    try:
        with pytest.raises(router.RouteError):
            router.route_request(conn, estimated_tokens=5, preferred_model_id=1, skip_platforms={"custom"})
    finally:
        conn.close()
