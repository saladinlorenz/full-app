"""Régression : un moteur muet ne doit JAMAIS produire un 500 nu.

Incident réel du 2026-12-05 (production) :

- le moteur local dépasse `REQUEST_TIMEOUT` ;
- httpx lève `ReadTimeout("")` (message vide) ;
- `_run_item` laissait `it.status = None` et `it.error = ""` ;
- `chat_completions` évaluait `err or status >= 500` → `None >= 500` →
  `TypeError: '>=' not supported between instances of 'NoneType' and 'int'` ;
- le client recevait un HTTP 500 générique, que le studio traduisait à tort
  en « Script historique non conforme ».

Ces tests n'appellent ni moteur ni fournisseur : le transport est remplacé.
Ils utilisent un fichier de verrou dédié pour pouvoir importer la gateway
pendant qu'une instance réelle tourne (aucune écoute de port ici).
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from pathlib import Path

import httpx
import pytest

# Doit être posé AVANT l'import : server.py acquiert le verrou au chargement.
os.environ.setdefault(
    "GATEWAY_LOCK_PATH",
    str(Path(tempfile.gettempdir()) / f"gateway-test-{uuid.uuid4().hex}.lock"),
)

import gateway.server as server  # noqa: E402


class _FakeRequest:
    def __init__(self, body: dict, headers: dict | None = None) -> None:
        self._raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.headers = headers or {}

    async def body(self) -> bytes:
        return self._raw


def _make_item() -> "server.QItem":
    return server.QItem(
        1, "youtube",
        {"model": "local", "messages": [{"role": "user", "content": "ping"}]},
        stream=False,
    )


def _run_with_client(exc: Exception) -> "server.QItem":
    """Exécute `_run_item` avec un transport qui lève `exc`."""

    class BrokenClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc_info) -> bool:
            return False

        async def post(self, *args, **kwargs):
            raise exc

    async def scenario() -> "server.QItem":
        server._slots = asyncio.Semaphore(1)
        server._queue_cv = asyncio.Condition()
        item = _make_item()
        original_client = server.httpx.AsyncClient
        original_log = server._log_request
        server.httpx.AsyncClient = BrokenClient  # type: ignore[assignment]
        server._log_request = lambda *a, **k: None  # type: ignore[assignment]
        try:
            await server._run_item(item)
        finally:
            server.httpx.AsyncClient = original_client  # type: ignore[assignment]
            server._log_request = original_log  # type: ignore[assignment]
        return item

    return asyncio.run(scenario())


def test_run_item_timeout_sets_504_and_non_empty_error():
    item = _run_with_client(httpx.ReadTimeout(""))

    assert item.status == 504, "un timeout doit être un 504, pas None"
    assert item.error, "l'erreur ne doit jamais être une chaîne vide"
    assert item.error == "ReadTimeout"
    assert item.done.is_set()
    assert (item.json or {}).get("error", {}).get("type") == "engine_unavailable"


def test_run_item_transport_error_sets_502_and_non_empty_error():
    item = _run_with_client(httpx.ConnectError("connexion refusée"))

    assert item.status == 502
    assert item.error == "connexion refusée"
    assert item.done.is_set()


def _call_chat_completions(fake_llm) -> tuple[object, list]:
    calls: list = []

    async def wrapper(payload, priority, app_name):
        calls.append(payload)
        return await fake_llm(payload, priority, app_name)

    async def scenario():
        original_llm = server._llm_json
        original_capture = server.secret_vault.capture_messages
        server._llm_json = wrapper  # type: ignore[assignment]
        server.secret_vault.capture_messages = lambda messages, origin="": (messages, [])  # type: ignore[assignment]
        try:
            request = _FakeRequest({
                "model": "local",
                "messages": [{"role": "user", "content": "ping"}],
            })
            return await server.chat_completions(request)  # type: ignore[arg-type]
        finally:
            server._llm_json = original_llm  # type: ignore[assignment]
            server.secret_vault.capture_messages = original_capture  # type: ignore[assignment]

    response = asyncio.run(scenario())
    return response, calls


def test_chat_completions_never_raises_typeerror_on_missing_status():
    """Reproduit exactement l'état d'après incident : (None, None, "")."""

    async def fake_llm(payload, priority, app_name):
        return None, None, ""

    response, _calls = _call_chat_completions(fake_llm)

    assert response.status_code == 502, "jamais un 500 nu"
    body = json.loads(bytes(response.body))
    assert body["error"]["type"] == "engine_error"
    assert body["error"]["engine_status"] == 0


def test_timeout_is_not_replayed_and_returns_engine_error():
    async def fake_llm(payload, priority, app_name):
        return 504, {"error": "moteur trop lent"}, "ReadTimeout"

    response, calls = _call_chat_completions(fake_llm)

    assert len(calls) == 1, "un 504 ne doit pas être rejoué (2 × 120 s inutiles)"
    assert response.status_code == 502
    body = json.loads(bytes(response.body))
    assert body["error"]["type"] == "engine_error"
    assert body["error"]["engine_status"] == 504
    assert body["error"]["attempts"] == 1
    assert "trop lent" in body["error"]["message"]
    assert "ReadTimeout" in body["error"]["detail"]
