"""Interface HTTP locale (FastAPI).

Couche fine : aucun traitement métier, uniquement des appels à l'API interne
`agent.core.api`. Écoute exclusivement sur 127.0.0.1:8787 (jamais exposée sur
le réseau). Une future interface desktop réutilisera cette même API locale ou
appellera directement `agent.core.api`.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent.config import PROJECT_ROOT
from agent.core import api

HOST = "127.0.0.1"
PORT = 8787

WEB_DIR = PROJECT_ROOT / "web"

app = FastAPI(title="local-dev-agent", docs_url="/api/docs", openapi_url="/api/openapi.json")


# ------------------------------------------------------------------ corps


class ChatBody(BaseModel):
    message: str


class RunBody(BaseModel):
    request: str


class CancelBody(BaseModel):
    decision: str | None = None  # "approve" | "refuse" | None


class ModelSelectBody(BaseModel):
    role: str | None = None
    provider: str | None = None
    task_provider: str | None = None
    cloud_enabled: bool | None = None


class LlmModelBody(BaseModel):
    role: str | None = None
    model: str | None = None
    default: bool = False


class ContextFileBody(BaseModel):
    path: str


class NoteBody(BaseModel):
    text: str
    kind: str = "note"


class CodeBody(BaseModel):
    text: str


class RemoveBody(BaseModel):
    id: int | None = None
    path: str | None = None


class ExternalBody(BaseModel):
    text: str


class PatchBody(BaseModel):
    text: str


class PlanApplyBody(BaseModel):
    request: str = ""
    plan: str = ""


class TaskRunBody(BaseModel):
    role: str = "build"
    request: str
    provider: str | None = None
    mode: str = "task"


class ToolBody(BaseModel):
    tool: str
    args: dict[str, Any] | None = None


# ----------------------------------------------------------------- helpers


def _busy() -> bool:
    return api.get_status()["status"] in ("running", "awaiting_confirmation")


def _launch(target: Callable[..., Any], *args: Any) -> JSONResponse:
    """Démarre une opération bloquante dans un thread démon (l'API reste
    interrogeable pendant l'exécution : statut, confirmations, annulation)."""
    if _busy():
        raise HTTPException(status_code=409, detail="Une tâche est déjà en cours.")
    threading.Thread(target=target, args=args, daemon=True).start()
    return JSONResponse(api.get_status(), status_code=202)


# ---------------------------------------------------------- conversation


@app.post("/api/chat")
def chat(body: ChatBody) -> JSONResponse:
    return _launch(api.send_message, body.message)


@app.post("/api/run")
def run(body: RunBody) -> JSONResponse:
    return _launch(api.run_task, body.request)


@app.post("/api/task/run")
def task_run(body: TaskRunBody) -> JSONResponse:
    return _launch(api.run_role_task, body.role, body.request, body.provider, body.mode)


@app.get("/api/status")
def status() -> dict[str, Any]:
    return api.get_status()


@app.get("/api/files")
def files() -> dict[str, Any]:
    return {"tree": api.list_files()}


@app.get("/api/context")
def context() -> dict[str, Any]:
    return api.get_context()


@app.post("/api/cancel")
def cancel(body: CancelBody | None = None) -> dict[str, Any]:
    decision = body.decision if body else None
    if api.get_status()["awaiting_confirmation"] and decision in ("approve", "refuse"):
        api.resolve_confirmation(decision == "approve")
    else:
        api.cancel_task()
    return api.get_status()


@app.post("/api/action/confirm")
def action_confirm() -> dict[str, Any]:
    api.resolve_confirmation(True)
    return api.get_status()


@app.post("/api/action/reject")
def action_reject() -> dict[str, Any]:
    api.resolve_confirmation(False)
    return api.get_status()


# ---------------------------------------------------------------- modèles


@app.post("/api/model/select")
def model_select(body: ModelSelectBody) -> dict[str, Any]:
    try:
        return api.select_model(
            role=body.role,
            provider=body.provider,
            task_provider=body.task_provider,
            cloud_enabled=body.cloud_enabled,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/model/status")
def model_status() -> dict[str, Any]:
    return api.get_model_status()


@app.get("/api/models")
def list_models() -> dict[str, Any]:
    """Modèles llama.cpp disponibles (GET /models du serveur) + préférences."""
    return api.list_available_models()


@app.post("/api/models/select")
def models_select(body: LlmModelBody) -> dict[str, Any]:
    try:
        return api.select_llm_model(role=body.role, model=body.model, default=body.default)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


# --------------------------------------------------------------- contexte


@app.post("/api/context/add-file")
def context_add_file(body: ContextFileBody) -> dict[str, Any]:
    return {"message": api.add_context_file(body.path)}


@app.post("/api/context/add-note")
def context_add_note(body: NoteBody) -> dict[str, Any]:
    return api.add_note(body.text, body.kind)


@app.post("/api/context/add-code")
def context_add_code(body: CodeBody) -> dict[str, Any]:
    return api.add_code(body.text)


@app.post("/api/context/remove")
def context_remove(body: RemoveBody) -> dict[str, Any]:
    if body.id is not None:
        return {"message": api.remove_context_item(body.id)}
    if body.path is not None:
        return {"message": api.remove_context_file(body.path)}
    raise HTTPException(status_code=400, detail="Fournis 'id' ou 'path'.")


# ------------------------------------------------------- réponses externes


@app.post("/api/external/import")
def external_import(body: ExternalBody) -> dict[str, Any]:
    return api.import_external(body.text)


@app.post("/api/patch/apply")
def patch_apply(body: PatchBody) -> JSONResponse:
    return _launch(api.apply_patch, body.text)


@app.post("/api/files/create")
def files_create(body: CodeBody) -> JSONResponse:
    return _launch(api.create_files, body.text)


@app.post("/api/plan/apply")
def plan_apply(body: PlanApplyBody) -> JSONResponse:
    return _launch(api.apply_plan, body.request, body.plan)


@app.post("/api/tests/run")
def tests_run() -> JSONResponse:
    return _launch(api.run_tests)


@app.post("/api/tool/run")
def tool_run(body: ToolBody) -> JSONResponse:
    return _launch(api.run_tool, body.tool, body.args)


if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


def serve() -> None:
    """Démarre le serveur local (bloquant). Réservé à 127.0.0.1:8787."""
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT, log_level="info")
