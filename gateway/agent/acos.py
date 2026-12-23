# -*- coding: utf-8 -*-
"""ACOS — Autonomous Cognitive Operating System (façade unique).

Cette façade compose les modules ACOS autour du cerveau à deux niveaux existant,
sans le remplacer :

* ``world``        — world model persistant (faits, provenance, vérification) ;
* ``discovery``    — découverte locale de logiciels candidats (jamais exécutés) ;
* ``memory``       — mémoire cognitive à 8 couches + embeddings locaux ;
* ``skills``       — compétences versionnées, réversibles, évaluées ;
* ``recovery``     — diagnostic et récupération à 8 niveaux ;
* ``reasoning``    — raisonnement multi-modes borné (A→H) ;
* ``team``         — spécialistes réels, revue et fusion ;
* ``initiative``   — propositions d'action motivées et dédupliquées ;
* ``quality``      — contrôle déterministe des livrables ;
* ``permissions``  — porte d'autorisation des actions sensibles.

Aucun module n'est simulé : chaque état renvoyé provient d'une lecture réelle de
la base SQLite, du système de fichiers ou d'une sonde. Les modules qui ne
peuvent pas fonctionner (modèle absent, embeddings indisponibles) le disent.
"""
from __future__ import annotations

import time

from gateway.agent import module_usage
from typing import Any, Dict, Optional

__all__ = ["ACOS", "bootstrap", "MODULES"]


MODULES = {
    "world": "world model persistant (provenance, confiance, vérification)",
    "discovery": "découverte locale de logiciels candidats (aucune exécution)",
    "memory": "mémoire cognitive 8 couches + embeddings locaux",
    "skills": "compétences versionnées et réversibles",
    "recovery": "diagnostic et récupération à 8 niveaux",
    "reasoning": "raisonnement multi-modes borné (A→H)",
    "team": "équipe de spécialistes avec revue et fusion",
    "initiative": "propositions d'action motivées",
    "quality": "contrôle déterministe des livrables",
    "permissions": "porte d'autorisation des actions sensibles",
}


class ACOS:
    """Composition paresseuse et honnête des modules ACOS."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 role_client: Any = None, registry: Any = None,
                 execute_fn: Any = None,
                 prebuilt: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}
        self.role_client = role_client
        self.registry = registry
        self.execute_fn = execute_fn
        for name, module in (prebuilt or {}).items():
            if name in MODULES and module is not None:
                self.__dict__[f"_{name}"] = module
        self._world: Any = None
        self._discovery: Any = None
        self._memory: Any = None
        self._skills: Any = None
        self._recovery: Any = None
        self._reasoning: Any = None
        self._team: Any = None
        self._initiative: Any = None
        self._quality: Any = None
        self._permissions: Any = None
        self._errors: Dict[str, str] = {}
        self.started_at = time.time()

    # ------------------------------------------------------------ accesseurs
    def _build(self, name: str) -> Any:
        from gateway.agent import (cognitive_memory, discovery, initiative,
                                   permissions, quality_engine, reasoning,
                                   recovery, skills, team, world_model)
        cfg = self.config
        if name == "world":
            return world_model.WorldModel(cfg)
        if name == "discovery":
            return discovery.DiscoveryEngine(world=self.world, config=cfg)
        if name == "memory":
            return cognitive_memory.CognitiveMemory(
                embed_url=f"http://127.0.0.1:{int((cfg.get('gateway') or {}).get('port') or 8000)}/v1/embeddings")
        if name == "skills":
            return skills.SkillEngine()
        if name == "recovery":
            return recovery.RecoveryEngine(cfg, registry=self.registry,
                                           execute_fn=self.execute_fn)
        if name == "reasoning":
            return reasoning.ReasoningEngine(
                role_client=self.role_client, config=cfg)
        if name == "team":
            return team.TeamEngine(reasoning=self.reasoning, config=cfg)
        if name == "quality":
            return quality_engine.QualityEngine(cfg)
        if name == "permissions":
            return permissions.PermissionGate(cfg, registry=self.registry)
        if name == "initiative":
            return initiative.InitiativeEngine(
                world=self.world, memory=self.memory, permissions=self.permissions,
                recovery=self.recovery, skills=self.skills, quality=self.quality,
                config=cfg)
        raise ValueError(f"module inconnu : {name}")

    def __getattr__(self, item: str) -> Any:
        if item in MODULES:
            key = f"_{item}"
            module = self.__dict__.get(key)
            if module is None:
                try:
                    module = self._build(item)
                    self.__dict__[key] = module
                except Exception as exc:  # noqa: BLE001 — un module en panne ne bloque pas les autres
                    self._errors[item] = f"{type(exc).__name__}: {exc}"
                    raise
            return module
        raise AttributeError(item)

    def safe(self, name: str) -> Any:
        try:
            return getattr(self, name)
        except Exception:  # noqa: BLE001
            return None

    # --------------------------------------------------------------- pilotage
    @module_usage.instrument("acos", "status")
    def status(self) -> Dict[str, Any]:
        errors = dict(self._errors)
        report: Dict[str, Any] = {}

        def collect(label: str, fn: Any) -> None:
            try:
                report[label] = fn()
            except Exception as exc:  # noqa: BLE001
                errors[label] = f"{type(exc).__name__}: {exc}"
                report[label] = {"ok": False, "error": errors[label]}

        collect("world", lambda: self.safe("world").counts())
        collect("world_status", lambda: self.safe("world").status())
        collect("memory", lambda: self.safe("memory").stats())
        collect("skills", lambda: self.safe("skills").stats())
        collect("recovery", lambda: self.safe("recovery").stats())
        collect("reasoning", lambda: self.safe("reasoning").catalog())
        collect("team", lambda: self.safe("team").stats())
        collect("initiative", lambda: self.safe("initiative").stats())
        collect("quality", lambda: self.safe("quality").stats())
        collect("permissions", lambda: {
            **self.safe("permissions").stats(),
            "pending": len(self.safe("permissions").pending(limit=200)),
        })
        world_status = report.get("world_status") or {}
        return {
            "ok": not errors,
            "name": "ACOS",
            "started_at": self.started_at,
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "modules": MODULES,
            "report": report,
            "errors": errors,
            "services_down": world_status.get("services_down") or [],
            "pending_approvals": (report.get("permissions") or {}).get("pending", 0),
            "open_initiatives": len(self.safe("initiative").list(limit=200)
                                    if self.safe("initiative") else []),
            "note": "chaque valeur provient d'une lecture ou d'une sonde réelle",
        }

    def refresh(self, *, probe_services: bool = True, tick: bool = True) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        w = self.safe("world")
        if w is not None:
            try:
                out["world"] = w.refresh(probe_services=probe_services)
            except Exception as exc:  # noqa: BLE001
                out["world"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if tick:
            i = self.safe("initiative")
            if i is not None:
                try:
                    out["initiative"] = i.tick()
                except Exception as exc:  # noqa: BLE001
                    out["initiative"] = {"ok": False,
                                         "error": f"{type(exc).__name__}: {exc}"}
        return out

    # ---------------------------------------------------------- raisonnement
    @module_usage.instrument("acos", "reason")
    async def reason(self, question: str, *, context: str = "", mode: str = "auto",
                     max_calls: Optional[int] = None) -> Dict[str, Any]:
        engine = self.safe("reasoning")
        if engine is None:
            return {"ok": False, "error": "moteur de raisonnement indisponible",
                    "question": question, "answer": ""}
        return await engine.run(question, context=context, mode=mode,
                                max_calls=max_calls)

    @module_usage.instrument("acos", "consult")
    async def consult(self, objective: str, *, context: str = "",
                      max_calls: int = 10) -> Dict[str, Any]:
        team = self.safe("team")
        if team is None:
            return {"ok": False, "error": "équipe indisponible", "synthesis": ""}
        return await team.run(objective, context=context, max_calls=max_calls)

    def gate(self, tool: str, args: Optional[Dict[str, Any]] = None,
             capability: Any = None, *, dry_run: bool = True) -> Dict[str, Any]:
        gate_engine = self.safe("permissions")
        if gate_engine is None:
            return {"ok": False, "decision": "denied", "allowed": False,
                    "reason": "porte de permissions indisponible",
                    "requires_approval": True}
        return gate_engine.gate(tool, args, capability, dry_run=dry_run)

    def modules_status(self) -> Dict[str, Any]:
        out = {}
        for name, description in MODULES.items():
            out[name] = {"description": description,
                         "loaded": self.__dict__.get(f"_{name}") is not None,
                         "error": self._errors.get(name, "")}
        return {"ok": True, "modules": out}


def bootstrap(config: Optional[Dict[str, Any]] = None, role_client: Any = None,
              registry: Any = None, execute_fn: Any = None,
              prebuilt: Optional[Dict[str, Any]] = None) -> ACOS:
    """Fabrique unique utilisée par la gateway."""
    return ACOS(config=config, role_client=role_client, registry=registry,
                execute_fn=execute_fn, prebuilt=prebuilt)
