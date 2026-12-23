"""Noyau agent (agent.core).

Sépare la logique métier des interfaces. Les interfaces n'appellent que cette
API interne :

    create_session, send_message, run_task, list_files,
    get_context, get_status, cancel_task

Une future interface desktop réutilisera exactement la même API (ou l'API HTTP
locale exposée par agent.interfaces.http_app).
"""

from __future__ import annotations

from agent.core.api import (
    add_code,
    add_context_file,
    add_note,
    apply_patch,
    apply_plan,
    cancel_task,
    create_files,
    create_session,
    get_context,
    get_model_status,
    get_session,
    get_status,
    import_external,
    list_available_models,
    list_files,
    remove_context_file,
    remove_context_item,
    resolve_confirmation,
    run_role_task,
    run_task,
    run_tests,
    run_tool,
    select_llm_model,
    select_model,
    send_message,
)
from agent.core.events import Event, EventBus, TaskCancelled
from agent.core.models import CLOUD, LOCAL, ROLES, ModelManager
from agent.core.session import CoreSession

__all__ = [
    "CLOUD",
    "CoreSession",
    "Event",
    "EventBus",
    "LOCAL",
    "ModelManager",
    "ROLES",
    "TaskCancelled",
    "add_code",
    "add_context_file",
    "add_note",
    "apply_patch",
    "apply_plan",
    "cancel_task",
    "create_files",
    "create_session",
    "get_context",
    "get_model_status",
    "get_session",
    "get_status",
    "import_external",
    "list_available_models",
    "list_files",
    "remove_context_file",
    "remove_context_item",
    "resolve_confirmation",
    "run_role_task",
    "run_task",
    "run_tests",
    "run_tool",
    "select_llm_model",
    "select_model",
    "send_message",
]
