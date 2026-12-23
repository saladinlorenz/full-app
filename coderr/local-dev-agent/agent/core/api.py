"""API Python interne du noyau.

Ce module est le seul point d'entrée que les interfaces (CLI, HTTP, futur
desktop) doivent utiliser. Il ne contient aucune logique métier : il délègue
à `CoreSession`. Une session par défaut est créée à la demande.
"""

from __future__ import annotations

import threading
from typing import Any

from agent.core.session import CoreSession
from agent.roles.base import Role

_session: CoreSession | None = None
_lock = threading.Lock()


def create_session(
    role: Role | None = None, render_console: bool = False
) -> CoreSession:
    """Crée (ou remplace) la session par défaut et la retourne."""
    global _session
    with _lock:
        _session = CoreSession(role=role, render_console=render_console)
        return _session


def get_session() -> CoreSession:
    """Retourne la session par défaut, créée si nécessaire."""
    global _session
    with _lock:
        if _session is None:
            _session = CoreSession()
        return _session


def send_message(text: str) -> str | None:
    """Un tour de conversation avec l'agent."""
    return get_session().send_message(text)


def run_task(request: str) -> str | None:
    """Cycle complet ANALYSE -> PLAN -> EXÉCUTION -> VÉRIFICATION."""
    return get_session().run_task(request)


def list_files() -> str:
    """Arbre du workspace."""
    return get_session().list_files()


def get_context() -> dict[str, Any]:
    """Contexte courant (tâche, budget, ContextPack)."""
    return get_session().get_context()


def get_status() -> dict[str, Any]:
    """Statut courant + événements + confirmation éventuellement en attente."""
    return get_session().get_status()


def cancel_task() -> None:
    """Annule la tâche en cours."""
    get_session().cancel()


def resolve_confirmation(approved: bool) -> None:
    """Répond à la confirmation en attente (accepter / refuser)."""
    get_session().resolve_confirmation(approved)


# --------------------------------------------------------------- modèles


def get_model_status() -> dict[str, Any]:
    return get_session().get_model_status()


def select_model(
    role: str | None = None,
    provider: str | None = None,
    task_provider: str | None = None,
    cloud_enabled: bool | None = None,
) -> dict[str, Any]:
    session = get_session()
    if cloud_enabled is not None:
        session.set_cloud_enabled(cloud_enabled)
    if role and provider:
        session.set_role_model(role, provider)
    if task_provider is not None:
        session.set_task_provider(task_provider if task_provider else None)
    return session.get_model_status()


def list_available_models() -> dict[str, Any]:
    """Modèles llama.cpp disponibles + préférences (rôle/défaut)."""
    return get_session().list_available_models()


def select_llm_model(
    role: str | None = None,
    model: str | None = None,
    default: bool = False,
) -> dict[str, Any]:
    """Choisit un modèle llama.cpp : par rôle, ou global si `default` est vrai.

    Un modèle vide remet le choix à zéro (retour au défaut)."""
    session = get_session()
    if default:
        return session.set_default_llm_model(model or "")
    if role and model is not None:
        return session.set_role_llm_model(role, model)
    raise ValueError("Fournis 'role' + 'model', ou 'default': true (+ 'model' optionnel).")


# -------------------------------------------------------------- contexte


def add_context_file(path: str) -> str:
    return get_session().add_context_file(path)


def remove_context_file(path: str) -> str:
    return get_session().remove_context_file(path)


def add_note(text: str, kind: str = "note") -> dict[str, Any]:
    item = get_session().add_manual_item(kind, text)
    return {"id": item["id"], "kind": item["kind"], "label": item["label"]}


def add_code(text: str) -> dict[str, Any]:
    return add_note(text, kind="code")


def remove_context_item(item_id: int) -> str:
    return get_session().remove_manual_item(item_id)


# ------------------------------------------------------- réponses externes


def import_external(text: str) -> dict[str, Any]:
    return get_session().import_external(text)


def run_role_task(
    role: str, request: str, provider: str | None = None, mode: str = "task"
) -> Any:
    return get_session().run_role_task(role, request, provider, mode)


def apply_patch(text: str) -> Any:
    return get_session().apply_patch(text)


def create_files(text: str) -> Any:
    return get_session().create_files(text)


def apply_plan(request: str, plan_text: str) -> Any:
    return get_session().apply_plan(request, plan_text)


def run_tests() -> Any:
    return get_session().run_tests()


def run_tool(tool: str, args: dict[str, Any] | None = None) -> Any:
    return get_session().run_tool(tool, args)

