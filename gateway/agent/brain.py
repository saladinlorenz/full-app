# -*- coding: utf-8 -*-
"""Cerveau à deux niveaux — assemblage des étapes 1 à 4.

    demande ──► IntentEngine (modèle FORT, multi-passes) ──► brief
    brief   ──► CardSelector (10–15 cartes max) ──► PlanEngine (modèle FORT)
                                                        │  plan validé par du code
                                                        ▼
                                              TaskRunner (petit modèle LOCAL
                                              ou appel d'outil sans LLM)

Ce module ne décide de rien lui-même : il **branche** les briques, fixe le mode
qualité (`rapide|equilibre|max`), partage **un seul budget d'appels** entre la
compréhension et la planification, et signale explicitement toute dégradation
(modèles forts indisponibles, plan de repli déterministe, repli local).

Rien n'est simulé : si aucune brique ne peut produire un résultat, le résultat
porte `ok:false` et l'erreur réelle.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

from gateway.agent.intent_engine import Brief, IntentEngine, IntentError
from gateway.agent import module_usage
from gateway.agent.model_policy import (
    Budget, ModelUnavailable, StrongLLM, normalize_mode, settings_for,
)
from gateway.agent.plan_engine import Plan, PlanEngine, PlanError, PlanStore
from gateway.agent.task_runner import RunResult, TaskRunner
from gateway.agent.tool_cards import CardSelector

__all__ = ["BrainResult", "Brain"]

ChatModelFn = Callable[[str, dict], Awaitable[tuple]]
ExecuteFn = Callable[[str, dict], Awaitable[str]]
LocalFn = Callable[..., Awaitable[str]]
ApproveFn = Callable[[Any], Awaitable[bool]]


@dataclass
class BrainResult:
    ok: bool = False
    status: str = "idle"        # done | question | planned | failed | blocked | partial
    message: str = ""
    brief: Optional[Brief] = None
    plan: Optional[Plan] = None
    run: Optional[RunResult] = None
    question: str = ""
    reply: str = ""
    quality: str = "equilibre"
    calls: int = 0
    seconds: float = 0.0
    degraded: bool = False
    degradation: str = ""
    errors: List[str] = field(default_factory=list)
    memory_write: Dict[str, Any] = field(default_factory=dict)
    assessment: Dict[str, Any] = field(default_factory=dict)

    def public(self) -> Dict[str, Any]:
        return {
            "ok": self.ok, "status": self.status, "message": self.message,
            "quality": self.quality, "calls": self.calls,
            "seconds": round(self.seconds, 2),
            "degraded": self.degraded, "degradation": self.degradation,
            "errors": list(self.errors),
            "question": self.question, "reply": self.reply,
            "brief": self.brief.public() if self.brief is not None else None,
            "plan": self.plan.public() if self.plan is not None else None,
            "run": self.run.public() if self.run is not None else None,
            "memory_write": self.memory_write,
            "assessment": self.assessment,
        }


class Brain:
    """Point d'entrée unique : comprendre, planifier, exécuter."""

    def __init__(self, config: Optional[Dict[str, Any]],
                 registry: Any,
                 chat_model_fn: Optional[ChatModelFn],
                 execute_fn: Optional[ExecuteFn] = None,
                 local_fn: Optional[LocalFn] = None,
                 approve_fn: Optional[ApproveFn] = None,
                 plan_store: Optional[PlanStore] = None,
                 event_fn: Optional[Callable[[Dict[str, Any]], None]] = None,
                 recovery: Any = None,
                 memory: Any = None,
                 quality_gate: Any = None) -> None:
        self.config = config or {}
        self.registry = registry
        self.chat_model_fn = chat_model_fn
        self.execute_fn = execute_fn
        self.local_fn = local_fn
        self.approve_fn = approve_fn
        self.store = plan_store or PlanStore()
        self.event_fn = event_fn
        self.recovery = recovery
        self.memory = memory
        self.quality_gate = quality_gate
        self.selector = CardSelector(registry, self.config)

    # ------------------------------------------------------------- qualité
    @property
    def quality(self) -> str:
        cfg = self.config.get("planner2") or {}
        return normalize_mode(cfg.get("quality") or "equilibre")

    def set_quality(self, mode: Any) -> str:
        """Fixe le mode par défaut (déjà validé : inconnu → `equilibre`)."""
        chosen = normalize_mode(mode)
        section = self.config.setdefault("planner2", {})
        section["quality"] = chosen
        return chosen

    def status(self) -> Dict[str, Any]:
        cfg = self.config.get("planner2") or {}
        llm = StrongLLM(self.config, self.chat_model_fn,
                        budget=Budget(limit=settings_for(self.config)["max_calls"]))
        chains = {role: llm.chain(role) for role in ("draft", "plan", "critic", "judge")}
        strong = bool(self.chat_model_fn) and bool(chains.get("plan"))
        return {
            "ok": True,
            "enabled": bool(cfg.get("enabled", True)),
            "quality": self.quality,
            "modes": ["rapide", "equilibre", "max"],
            "settings": {m: settings_for(self.config, m) for m in
                         ("rapide", "equilibre", "max")},
            "chains": chains,
            "strong_available": strong,
            "local_available": self.local_fn is not None,
            "execute_available": self.execute_fn is not None,
            "cards_per_plan": int(cfg.get("cards") or 14),
            "store": self.store.stats(),
        }

    # ------------------------------------------------------ compréhension
    def _llm(self, mode: str) -> StrongLLM:
        settings = settings_for(self.config, mode)
        return StrongLLM(self.config, self.chat_model_fn,
                         budget=Budget(limit=settings["max_calls"]),
                         local_fn=self.local_fn)

    @module_usage.instrument("brain", "understand")
    async def understand(self, message: str, files: Optional[Sequence[str]] = None,
                         mode: str = "", context: str = "") -> BrainResult:
        """Brief seul (aucune planification, aucune exécution)."""
        return await self.handle(message, files=files, mode=mode, context=context,
                                 execute=False, plan_only=False)

    @module_usage.instrument("brain", "plan")
    async def plan(self, message: str, files: Optional[Sequence[str]] = None,
                   mode: str = "", context: str = "") -> BrainResult:
        """Brief + plan validé, sans exécution."""
        return await self.handle(message, files=files, mode=mode, context=context,
                                 execute=False, plan_only=True)

    # ------------------------------------------------------------ pipeline
    @module_usage.instrument("brain", "handle")
    async def handle(self, message: str, files: Optional[Sequence[str]] = None,
                     mode: str = "", context: str = "", execute: bool = True,
                     plan_only: bool = True,
                     event_fn: Optional[Callable[[Dict[str, Any]], None]] = None) -> BrainResult:
        t0 = time.time()
        chosen = normalize_mode(mode or self.quality)
        result = BrainResult(quality=chosen, message=str(message or "")[:2000])
        if not str(message or "").strip():
            result.status = "failed"
            result.errors.append("demande vide")
            result.seconds = time.time() - t0
            return result

        llm = self._llm(chosen)
        if not llm.available():
            result.degraded = True
            result.degradation = (
                "aucun modèle fort configuré (planner2.models) : compréhension et "
                "plan limités au repli local, qualité réduite")
        elif not self.chat_model_fn:
            result.degraded = True
            result.degradation = "transport des modèles forts absent : repli local"

        # 1. compréhension
        try:
            brief = await IntentEngine(self.config, llm).understand(
                message, files=list(files or []), context=context, mode=chosen)
        except (IntentError, ModelUnavailable) as exc:
            result.status = "failed"
            result.errors.append(f"compréhension: {type(exc).__name__}: {exc}")
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result
        result.brief = brief

        if brief.needs_clarification:
            result.ok = True
            result.status = "question"
            result.question = brief.besoin_clarification
            result.reply = brief.ce_que_jai_compris
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result
        if not plan_only and not execute:
            result.ok = True
            result.status = "understood"
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result

        # 2. planification
        engine = PlanEngine(self.config, llm, selector=self.selector,
                            plan_store=self.store)
        try:
            plan = await engine.build(brief, str(message), files=list(files or []),
                                      mode=chosen)
        except PlanError as exc:
            result.status = "failed"
            result.errors.append(f"planification: {exc}")
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result
        result.plan = plan
        if plan.direct_answer:
            result.ok = True
            result.status = "done"
            result.reply = plan.reply
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result
        if plan.question and not plan.tasks:
            result.ok = True
            result.status = "question"
            result.question = plan.question
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result

        # dégradations réelles, dites telles quelles
        if brief.fallback:
            result.degraded = True
            result.degradation = result.degradation or brief.fallback_reason or (
                "brief produit par le repli local")
        if plan.source == "deterministe":
            result.degraded = True
            result.degradation = result.degradation or (
                "plan produit par le planificateur déterministe (aucun modèle fort "
                "n'a rendu de plan valide)")
        if llm.fallback_used and not result.degraded:
            result.degraded = True
            result.degradation = llm.fallback_reason

        if not execute:
            result.ok = not plan.errors
            result.status = "planned" if result.ok else "failed"
            result.errors.extend(plan.errors)
            result.calls = llm.budget.used
            result.seconds = time.time() - t0
            return result

        # 3. exécution (petit modèle local / outils), aucune autorité de plan
        runner = TaskRunner(self.config, execute_fn=self.execute_fn,
                            local_fn=self.local_fn, plan_engine=engine,
                            approve_fn=self.approve_fn,
                            event_fn=event_fn or self.event_fn,
                            registry=self.registry, recovery=self.recovery)
        run = await runner.run(plan, language=plan.langue or brief.langue or "fr",
                               objective=plan.objectif or brief.objectif)
        result.run = run
        result.status = run.status
        result.ok = run.ok
        if run.error:
            result.errors.append(run.error)
        result.calls = llm.budget.used
        result.seconds = time.time() - t0
        # 4. mémoire cognitive + contrôle qualité (jamais bloquants)
        if self.memory is not None and run.results:
            try:
                result.memory_write = await asyncio.to_thread(
                    self.memory.record_outcome,
                    request=str(message)[:400], status=run.status,
                    summary=run.summary,
                    mission_id=str(getattr(plan, "id", "") or ""),
                    tools=[r.tool for r in run.results if r.tool],
                    errors=[r.error for r in run.results if r.error],
                    seconds=result.seconds, calls=result.calls,
                    success=run.ok)
            except Exception as exc:  # noqa: BLE001 — la mémoire ne casse pas l'exécution
                result.errors.append(f"mémoire: {type(exc).__name__}: {exc}")
        if self.quality_gate is not None:
            try:
                artifacts = [path for r in run.results
                             for path in (r.outputs or {}).values()]
                result.assessment = self.quality_gate.evaluate(
                    str(message), text=run.summary,
                    tasks=[r.public() for r in run.results],
                    artifacts=artifacts, calls=result.calls,
                    seconds=result.seconds)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"qualité: {type(exc).__name__}: {exc}")
        if self.event_fn is not None:
            try:
                self.event_fn({"kind": "brain_done", "status": result.status,
                               "task": "", "detail": run.summary,
                               "ts": round(time.time(), 3)})
            except Exception:  # noqa: BLE001
                pass
        return result
