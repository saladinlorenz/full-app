"""Noyau agent : CoreSession.

Contient la logique d'orchestration (aucune interface). Elle enveloppe la
session d'exécution existante, publie des événements sur un bus, gère les
confirmations de façon asynchrone, le choix du modèle par rôle, le contexte
manuel et l'import de réponses externes.

Règle de sécurité : seul le modèle local exécute des actions. Un choix
« Cloud » ne déclenche jamais d'exécution : il produit une invite à copier,
puis l'utilisateur colle la réponse externe que le noyau analyse et applique
Localement, toujours après confirmation.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from agent import executor, ui
from agent.config import Settings, get_settings
from agent.context_engine import approx_tokens
from agent.core import external
from agent.core.events import (
    ACTION,
    CONFIRM_REQUIRED,
    CONFIRM_RESOLVED,
    DONE,
    ERROR,
    MARKDOWN,
    OK,
    PLAN,
    RESULT,
    STATUS,
    THOUGHT,
    Event,
    EventBus,
    TaskCancelled,
)
from agent.core.models import CLOUD, LOCAL, ROLES, ModelManager
from agent.llm import fetch_models
from agent.roles.base import Role
from agent.roles.build_agent import BuildAgent
from agent.roles.general_agent import GeneralAgent
from agent.roles.plan_agent import PlanAgent
from agent.tools import execute_tool
from agent.tools import files as files_tools
from agent.tools import tests as tests_tools

_console_renderer = ui.ConsoleSink()


def render_event_to_console(event: Event) -> None:
    """Abonné optionnel : rejoue un événement sur la console (utilisé par le CLI)."""
    data = event.data
    etype = event.type
    if etype == THOUGHT:
        _console_renderer.thought(data.get("text", ""))
    elif etype == PLAN:
        _console_renderer.plan(data.get("steps", []))
    elif etype == ACTION:
        _console_renderer.action(data.get("tool", ""), data.get("detail", ""))
    elif etype == RESULT:
        _console_renderer.result(data.get("text", ""))
    elif etype == MARKDOWN:
        _console_renderer.markdown(data.get("text", ""))
    elif etype == OK:
        _console_renderer.ok(data.get("message", ""))
    elif etype == ERROR:
        _console_renderer.error(data.get("message", ""))


class ConfirmationGate:
    """Pont entre le noyau (bloquant) et une interface (asynchrone)."""

    def __init__(self, bus: EventBus, set_status: Callable[[str], None]) -> None:
        self._bus = bus
        self._set_status = set_status
        self._event = threading.Event()
        self._decision = False
        self._pending: str | None = None
        self._lock = threading.Lock()

    def pending_action(self) -> str | None:
        with self._lock:
            return self._pending

    def request(self, action: str) -> bool:
        if get_settings().auto_confirm:
            self._bus.emit(Event(OK, {"message": f"AUTO_CONFIRM -> {action}"}))
            return True
        with self._lock:
            self._pending = action
            self._decision = False
        self._event.clear()
        self._bus.emit(Event(CONFIRM_REQUIRED, {"action": action}))
        self._set_status("awaiting_confirmation")
        self._event.wait()
        with self._lock:
            decision = self._decision
            self._pending = None
        self._bus.emit(Event(CONFIRM_RESOLVED, {"action": action, "approved": decision}))
        return decision

    def resolve(self, approved: bool) -> None:
        with self._lock:
            self._decision = bool(approved)
        self._event.set()


class EventBusSink:
    """Sink qui transforme chaque appel d'affichage en événement sur le bus."""

    def __init__(self, bus: EventBus, gate: ConfirmationGate, cancel: threading.Event) -> None:
        self._bus = bus
        self._gate = gate
        self._cancel = cancel

    def _emit(self, etype: str, **data: Any) -> None:
        self._bus.emit(Event(etype, data))
        if self._cancel.is_set():
            raise TaskCancelled()

    def markdown(self, text: str) -> None:
        self._emit(MARKDOWN, text=text)

    def ok(self, message: str) -> None:
        self._emit(OK, message=message)

    def error(self, message: str) -> None:
        self._emit(ERROR, message=message)

    def action(self, tool: str, detail: str) -> None:
        self._emit(ACTION, tool=tool, detail=detail)

    def result(self, text: str) -> None:
        self._emit(RESULT, text=text)

    def thought(self, text: str) -> None:
        self._emit(THOUGHT, text=text)

    def plan(self, steps: list[str]) -> None:
        self._emit(PLAN, steps=steps)

    def confirm(self, action: str) -> bool:
        if self._cancel.is_set():
            raise TaskCancelled()
        return self._gate.request(action)


class CoreSession:
    """Session noyau : logique métier + événements + confirmations asynchrones."""

    def __init__(self, role: Role | None = None, render_console: bool = False) -> None:
        self.settings: Settings = get_settings()
        self.role: Role = role if role is not None else BuildAgent()
        self.executor = executor.Session(role=self.role)
        self.bus = EventBus()
        self.models = ModelManager(self.settings.workspace_root, self.settings.llama_model)
        self._use_llm_model(self.role.name)
        self._cancel = threading.Event()
        self._lock = threading.RLock()
        self.status = "idle"
        self.result: str | None = None
        self.error: str | None = None
        self.task_provider: str | None = None
        self.manual_items: list[dict[str, Any]] = []
        self._item_seq = 0
        self.last_external: dict[str, Any] | None = None
        self.last_plan: str | None = None
        self.pending_cloud_prompt: str | None = None
        self.pending_cloud_role: str | None = None
        self.gate = ConfirmationGate(self.bus, self._set_status)
        self.sink = EventBusSink(self.bus, self.gate, self._cancel)
        if render_console:
            self.bus.subscribe(render_event_to_console)

    # raccourcis pour les interfaces
    @property
    def ctx(self):
        return self.executor.ctx

    @property
    def memory(self):
        return self.executor.memory

    # ------------------------------------------------------------------ état

    def _set_status(self, status: str) -> None:
        with self._lock:
            self.status = status
        self.bus.emit(Event(STATUS, {"status": status}))

    def _begin(self) -> None:
        with self._lock:
            if self.status in ("running", "awaiting_confirmation"):
                raise RuntimeError("Une tâche est déjà en cours sur cette session.")
        self._sync_manual()
        self._cancel.clear()
        self.result = None
        self.error = None
        self._set_status("running")

    def _run(self, operation: Callable[[], Any]) -> str | None:
        try:
            with ui.use_sink(self.sink):
                self.result = operation()
            self.bus.emit(Event(DONE, {"result": self.result or ""}))
            self._set_status("done")
        except TaskCancelled:
            self.result = "Annulé."
            self._set_status("canceled")
        except Exception as error:  # noqa: BLE001 - remonter un statut clair
            self.error = str(error)
            self.bus.emit(Event(ERROR, {"message": self.error}))
            self._set_status("error")
        return self.result

    # ------------------------------------------------------- contexte manuel

    def _render_manual(self) -> str:
        blocks = [
            f"## {item['label']} ({item['kind']})\n{item['content']}"
            for item in self.manual_items
        ]
        return "\n\n".join(blocks)

    def _sync_manual(self) -> None:
        self.executor.ctx.extra_notes = self._render_manual()

    def add_manual_item(self, kind: str, content: str, label: str | None = None) -> dict[str, Any]:
        with self._lock:
            self._item_seq += 1
            item = {
                "id": self._item_seq,
                "kind": kind,
                "label": label or kind,
                "content": content,
                "ts": time.time(),
            }
            self.manual_items.append(item)
        self._sync_manual()
        self.bus.emit(Event("context_item_added", {"id": item["id"], "kind": kind}))
        return item

    def remove_manual_item(self, item_id: int) -> str:
        with self._lock:
            before = len(self.manual_items)
            self.manual_items = [it for it in self.manual_items if it["id"] != item_id]
            removed = len(self.manual_items) < before
        self._sync_manual()
        return " Élément retiré du contexte." if removed else "ERREUR : élément introuvable."

    def add_context_file(self, path: str) -> str:
        message = self.executor.ctx.add_manual_file(path)
        self.bus.emit(Event("context_file", {"path": path, "message": message}))
        return message

    def remove_context_file(self, path: str) -> str:
        return self.executor.ctx.remove_file(path)

    def _read_workspace_file(self, path: str) -> str | None:
        try:
            target = files_tools.safe_path(path)
        except (ValueError, OSError):
            return None
        if not target.is_file():
            return None
        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    # ---------------------------------------------------------------- modèles

    def _use_llm_model(self, role_name: str) -> str:
        """Applique le modèle choisi (rôle > défaut > .env) au client LLM partagé."""
        model = self.models.effective_llm_model(role_name) or self.settings.llama_model
        self.executor.llm.model = model
        return model

    def get_model_status(self) -> dict[str, Any]:
        return {
            "roles": self.models.providers(),
            "task_provider": self.task_provider,
            "cloud": self.models.cloud_status(),
            "llm": {
                "roles": self.models.llm_models(),
                "default": self.models.default_model,
                "env_default": self.settings.llama_model,
                "effective": self.executor.llm.model,
            },
        }

    def list_available_models(self) -> dict[str, Any]:
        """Modèles exposés par le serveur llama.cpp + préférences enregistrées."""
        models, error = fetch_models(self.settings)
        return {
            "reachable": error is None,
            "error": error,
            "models": models,
            "env_default": self.settings.llama_model,
            "default": self.models.default_model,
            "roles": self.models.llm_models(),
            "effective": self.executor.llm.model,
            "providers": self.models.providers(),
        }

    def set_role_llm_model(self, role: str, model: str) -> dict[str, Any]:
        self.models.set_role_llm_model(role, model)
        self._use_llm_model(role)
        self.bus.emit(Event("model", {"role": role, "llm_model": model}))
        return self.get_model_status()

    def set_default_llm_model(self, model: str) -> dict[str, Any]:
        self.models.set_default_model(model)
        self._use_llm_model(getattr(self.role, "name", "build"))
        self.bus.emit(Event("model", {"default_llm_model": model}))
        return self.get_model_status()

    def set_role_model(self, role: str, provider: str) -> dict[str, Any]:
        self.models.set_role_provider(role, provider)
        self.bus.emit(Event("model", {"role": role, "provider": provider}))
        return self.get_model_status()

    def set_task_provider(self, provider: str | None) -> None:
        self.task_provider = provider if provider in (LOCAL, CLOUD) else None

    def set_cloud_enabled(self, enabled: bool) -> None:
        self.models.set_cloud_enabled(enabled)

    # ------------------------------------------------------------- opérations

    def send_message(self, text: str) -> str | None:
        """Un tour de conversation (message -> modèle local -> actions)."""
        self._use_llm_model(getattr(self.role, "name", "build"))
        self._begin()
        return self._run(lambda: self.executor.send(text))

    def run_task(self, request: str) -> str | None:
        """Cycle complet avec le rôle courant (Build par défaut)."""
        self._use_llm_model(getattr(self.role, "name", "build"))
        self._begin()
        return self._run(
            lambda: executor.run_task(
                request, role=self.role, ctx=self.executor.ctx, llm=self.executor.llm
            )
        )

    def run_role_task(
        self,
        role_name: str,
        request: str,
        provider: str | None = None,
        mode: str = "task",
    ) -> Any:
        """Exécute selon le rôle et le fournisseur (local = exécution, cloud = conseil)."""
        role_name = role_name if role_name in ROLES else "build"
        effective = self.models.resolve_provider(role_name, provider or self.task_provider)
        if effective == CLOUD:
            return self._cloud_flow(role_name, request)
        self._use_llm_model(role_name)
        self._begin()
        if mode == "chat":
            return self._run(lambda: self.executor.send(request))
        if role_name == "plan":
            agent = PlanAgent(self.executor.llm)
            return self._run(lambda: agent.run(request))
        if role_name == "general":
            agent = GeneralAgent(self.executor.llm)
            return self._run(lambda: agent.run(request))
        return self._run(
            lambda: executor.run_task(
                request,
                role=BuildAgent(),
                ctx=self.executor.ctx,
                llm=self.executor.llm,
            )
        )

    # ----------------------------------------------------------- cloud flow

    def compose_cloud_prompt(self, role_name: str, request: str) -> str:
        self._sync_manual()
        self.ctx.set_task(request)
        parts = [f"[{m['role']}]\n{m['content']}" for m in self.ctx.to_messages()]
        return f"Rôle : {role_name}\nTâche : {request}\n\n" + "\n\n".join(parts)

    def _cloud_flow(self, role_name: str, request: str) -> dict[str, Any]:
        prompt = self.compose_cloud_prompt(role_name, request)
        cached = self.models.cache_get(prompt)
        if cached is not None:
            info = self.import_external(cached, from_cache=True)
            return {"mode": "cloud", "cached": True, "role": role_name, **info}
        self.pending_cloud_prompt = prompt
        self.pending_cloud_role = role_name
        self.bus.emit(Event("external_prompt", {"prompt": prompt, "role": role_name}))
        self._set_status("awaiting_external")
        return {
            "mode": "cloud",
            "cached": False,
            "role": role_name,
            "status": "awaiting_external",
            "prompt": prompt,
        }

    def import_external(self, text: str, from_cache: bool = False) -> dict[str, Any]:
        """Analyse une réponse externe collée (jamais exécutée automatiquement)."""
        info = external.summarize(text, read_file=self._read_workspace_file)
        self.last_external = {"text": text, **info}
        item = self.add_manual_item(
            "external", text, label=f"Réponse externe ({info['kind']})"
        )
        if not from_cache:
            self.models.record_cloud(prompt=self.pending_cloud_prompt or "", response=text)
            self.models.cache_put(self.pending_cloud_prompt or text, text)
        self.bus.emit(
            Event(
                "external_imported",
                {"kind": info["kind"], "actions": info["actions"], "item_id": item["id"]},
            )
        )
        self._set_status("external_ready")
        result: dict[str, Any] = {
            "kind": info["kind"],
            "actions": info["actions"],
            "preview": info["preview"],
            "item_id": item["id"],
        }
        for key in ("patch_files", "code_files", "steps"):
            if key in info:
                result[key] = info[key]
        return result

    # ------------------------------------------------- application (confirmée)

    def _guarded(self, operation: Callable[[], Any]) -> str | None:
        self._begin()
        return self._run(operation)

    def apply_patch(self, text: str) -> str | None:
        def operation() -> str:
            results = external.apply_patch(text, self._read_workspace_file)
            if not results:
                return "Aucun fichier détecté dans le patch."
            summary = ", ".join(f"{r['action']} {r['path']}" for r in results)
            if not ui.confirm(f"Appliquer le patch ({summary}) ?"):
                return "Patch non appliqué (refusé)."
            return "\n".join(
                files_tools.write_file(r["path"], r["content"]) for r in results
            )

        return self._guarded(operation)

    def create_files(self, text: str) -> str | None:
        def operation() -> str:
            blocks = external.extract_code_files(text)
            if not blocks:
                return "Aucun bloc de code détecté."
            summary = ", ".join(b["path"] for b in blocks)
            if not ui.confirm(f"Créer/écrire les fichiers ({summary}) ?"):
                return "Création annulée (refusée)."
            return "\n".join(files_tools.write_file(b["path"], b["content"]) for b in blocks)

        return self._guarded(operation)

    def apply_plan(self, request: str, plan_text: str) -> str | None:
        self.last_plan = plan_text

        def operation() -> str:
            self._use_llm_model("build")
            return executor.run_task(
                request or "Applique le plan validé",
                role=BuildAgent(),
                pre_plan=plan_text,
                ctx=self.executor.ctx,
                llm=self.executor.llm,
            )

        return self._guarded(operation)

    def run_tests(self) -> str | None:
        def operation() -> str:
            result = tests_tools.run_pytest()
            for line in result.splitlines():
                if "FAILED" in line or "ERROR" in line or "Traceback" in line:
                    self.ctx.add_error(line.strip())
            return result

        return self._guarded(operation)

    def run_tool(self, tool: str, args: dict[str, Any] | None = None) -> str | None:
        def operation() -> str:
            return execute_tool(tool, args or {})

        return self._guarded(operation)

    # -------------------------------------------------------------- lecture

    def get_context(self) -> dict[str, Any]:
        pack = self.ctx.last_pack
        files_list = [
            {"path": s.path, "reasons": s.reasons, "score": s.score}
            for s in self.ctx.files_selected
        ]
        history = [
            {"role": m["role"], "content": m["content"][:200]}
            for m in self.ctx.messages[-6:]
        ]
        return {
            "task": self.ctx.task,
            "model": {"roles": self.models.providers(), "task_provider": self.task_provider},
            "files": files_list,
            "errors": list(self.ctx.recent_errors),
            "manual_items": [
                {"id": it["id"], "kind": it["kind"], "label": it["label"],
                 "preview": it["content"][:200]}
                for it in self.manual_items
            ],
            "rag": [{"source": name, "excerpt": chunk} for name, chunk in self.ctx.rag_excerpts],
            "memory": self.memory.load()[:1500],
            "history": history,
            "budget": pack.budget if pack else self.settings.max_context_tokens,
            "used": pack.used_tokens if pack else 0,
            "remaining": pack.remaining_tokens if pack else 0,
            "truncated": pack.truncated_sections if pack else [],
            "sections": [
                {"nom": s.name, "tokens": s.tokens, "tronquee": s.truncated}
                for s in (pack.sections if pack else [])
            ],
            "stats": self.ctx.stats(),
            "pack": pack.to_dict() if pack is not None else None,
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            status = self.status
        return {
            "status": status,
            "role": getattr(self.role, "name", None),
            "awaiting_confirmation": self.gate.pending_action(),
            "awaiting_external": status == "awaiting_external",
            "result": self.result,
            "error": self.error,
            "events": [event.to_dict() for event in self.bus.events()],
        }

    def list_files(self) -> str:
        return files_tools.get_project_tree()

    # -------------------------------------------------------------- contrôle

    def resolve_confirmation(self, approved: bool) -> None:
        self.gate.resolve(approved)
        if approved:
            self._set_status("running")

    def cancel(self) -> None:
        """Annule la tâche en cours, ou sort d'une attente de réponse externe."""
        with self._lock:
            status = self.status
        if status == "awaiting_external":
            self.pending_cloud_prompt = None
            self._set_status("idle")
            return
        self._cancel.set()
        self.gate.resolve(False)
