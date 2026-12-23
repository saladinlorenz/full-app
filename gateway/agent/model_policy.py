# -*- coding: utf-8 -*-
"""Politique de modèles du cerveau à deux niveaux (ÉTAPE 5).

Un seul endroit décide **quel modèle** fait quoi, et **combien** d'appels une
demande peut consommer. Rien de tout cela n'est laissé à un prompt : les
plafonds sont comptés par le code et une demande qui les dépasse s'arrête avec
une erreur explicite, jamais avec une réponse inventée.

Règles appliquées ici :
  * planificateur, critique et juge : **chaîne de modèles forts** (FreeLLMAPI /
    `free_providers.yaml`), le premier disponible qui rend un JSON valide
    répond, repli automatique sur le suivant — **jamais** le petit modèle local ;
  * échantillons de brouillon : chaîne `draft` (modèle rapide) ;
  * exécution d'une tâche : petit modèle **local** (`local_fn`, file
    prioritaire) ou appel direct d'outil sans LLM ;
  * modèles forts indisponibles : repli local **signalé** (`fallback=True`),
    plan court et validation stricte décidés par l'appelant.

Ce module ne connaît ni le registre d'outils ni le workflow : il ne fait que
des appels JSON contraints et de la comptabilité d'appels.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from gateway.agent import json_guard

ChatModelFn = Callable[[str, dict], Awaitable[tuple]]
LocalFn = Callable[..., Awaitable[str]]

QUALITY_MODES = ("rapide", "equilibre", "max")
DEFAULT_MODE = "equilibre"

_DEFAULT_SETTINGS: Dict[str, Dict[str, Any]] = {
    "rapide": {"samples": 1, "candidates": 1, "max_calls": 6},
    "equilibre": {"samples": 2, "candidates": 2, "max_calls": 14},
    "max": {"samples": 3, "candidates": 3, "max_calls": 28},
}


class ModelUnavailable(RuntimeError):
    """Aucun modèle de la chaîne n'a rendu de réponse exploitable."""


class BudgetExceeded(RuntimeError):
    """Le plafond d'appels LLM de la demande est atteint."""


@dataclass
class CallRecord:
    role: str
    model: str
    purpose: str
    ok: bool
    seconds: float
    error: str = ""

    def public(self) -> Dict[str, Any]:
        return {"role": self.role, "model": self.model, "purpose": self.purpose,
                "ok": self.ok, "seconds": round(self.seconds, 2),
                "error": self.error[:300]}


@dataclass
class Budget:
    """Compteur d'appels LLM par demande, appliqué par le code."""

    limit: int = 14
    used: int = 0
    records: List[CallRecord] = field(default_factory=list)
    refused: int = 0

    def take(self, purpose: str = "") -> None:
        if self.used >= self.limit:
            self.refused += 1
            raise BudgetExceeded(
                f"plafond de {self.limit} appels LLM atteint pour cette demande "
                f"(dernier: {purpose or '?'})")
        self.used += 1

    def add(self, record: CallRecord) -> None:
        self.records.append(record)

    def public(self) -> Dict[str, Any]:
        return {"limit": self.limit, "used": self.used, "refused": self.refused,
                "calls": [r.public() for r in self.records]}


def normalize_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("fast", "rapide", "quick"):
        return "rapide"
    if text in ("max", "maximum", "qualite_max"):
        return "max"
    return DEFAULT_MODE


def settings_for(config: Optional[Dict[str, Any]], mode: Any = "") -> Dict[str, Any]:
    """Réglages du mode qualité (config `planner2`, sinon défauts du module)."""
    cfg = (config or {}).get("planner2") or {}
    chosen = normalize_mode(mode or cfg.get("quality") or DEFAULT_MODE)
    out: Dict[str, Any] = dict(_DEFAULT_SETTINGS[chosen])
    for key in ("samples", "candidates", "max_calls"):
        table = cfg.get(key) or {}
        if isinstance(table, dict) and table.get(chosen) is not None:
            try:
                out[key] = int(table[chosen])
            except (TypeError, ValueError):
                pass
    out["mode"] = chosen
    temps = cfg.get("sample_temperatures") or [0.1, 0.55, 0.9]
    out["temperatures"] = [float(t) for t in temps][:max(1, out["samples"])]
    while len(out["temperatures"]) < out["samples"]:
        out["temperatures"].append(out["temperatures"][-1] if out["temperatures"] else 0.2)
    out["max_repairs"] = int(cfg.get("max_repairs") or 3)
    out["max_patches"] = int(cfg.get("max_patches") or 2)
    out["cards"] = int(cfg.get("cards") or 14)
    out["timeout"] = float(cfg.get("timeout_seconds") or 90)
    out["local_fallback"] = bool(cfg.get("local_fallback", True))
    return out


class StrongLLM:
    """Chaîne de modèles forts, sorties JSON validées par `json_guard`."""

    def __init__(self, config: Optional[Dict[str, Any]],
                 chat_model_fn: Optional[ChatModelFn],
                 budget: Optional[Budget] = None,
                 local_fn: Optional[LocalFn] = None,
                 timeout: float = 90.0) -> None:
        self.config = config or {}
        self.cfg = self.config.get("planner2") or {}
        self.chat_model_fn = chat_model_fn
        self.budget = budget or Budget(limit=settings_for(config)["max_calls"])
        self.local_fn = local_fn
        self.timeout = float(self.cfg.get("timeout_seconds") or timeout)
        self.fallback_used = False
        self.fallback_reason = ""

    # ------------------------------------------------------------- chaînes
    def chain(self, role: str) -> List[str]:
        models = self.cfg.get("models") or {}
        raw = models.get(role) or models.get("plan") or []
        if isinstance(raw, str):
            raw = [raw]
        return [str(m).strip() for m in raw if str(m).strip()]

    def available(self) -> bool:
        return self.chat_model_fn is not None and bool(self.chain("plan"))

    # --------------------------------------------------------- appel texte
    async def text(self, role: str, messages: List[Dict[str, str]],
                   temperature: float = 0.2, max_tokens: int = 700,
                   purpose: str = "") -> str:
        """Texte brut du premier modèle de la chaîne qui répond."""
        errors: List[str] = []
        for model in self.chain(role):
            self.budget.take(purpose or role)
            t0 = time.time()
            try:
                status, data, err = await self.chat_model_fn(model, {
                    "messages": messages, "temperature": temperature,
                    "max_tokens": max_tokens,
                })
            except Exception as exc:  # noqa: BLE001 — transport réel en échec
                status, data, err = 0, {}, f"{type(exc).__name__}: {exc}"
            content = _content(data)
            self.budget.add(CallRecord(role=role, model=model, purpose=purpose,
                                       ok=bool(content and not err),
                                       seconds=time.time() - t0,
                                       error=str(err or "")))
            if status == 200 and content and not err:
                return content
            errors.append(f"{model}: {err or status or 'réponse vide'}")
        raise ModelUnavailable(" ; ".join(errors) or "aucun modèle fort configuré")

    async def json(self, role: str, messages: List[Dict[str, str]],
                   schema: Dict[str, dict], *, temperature: float = 0.2,
                   max_tokens: int = 900, purpose: str = "",
                   max_attempts: int = 2) -> Any:
        """JSON conforme au schéma, avec réparation par modèle de la chaîne.

        Pour chaque modèle : `json_guard` fait jusqu'à `max_attempts` essais en
        renvoyant l'erreur exacte. Un modèle épuisé passe la main au suivant.
        """
        errors: List[str] = []
        for model in self.chain(role):
            async def _call(_convo: List[Dict[str, str]], _model: str = model) -> str:
                self.budget.take(purpose or role)
                t0 = time.time()
                status, data, err = await self.chat_model_fn(_model, {
                    "messages": _convo, "temperature": temperature,
                    "max_tokens": max_tokens,
                })
                content = _content(data)
                self.budget.add(CallRecord(role=role, model=_model,
                                           purpose=purpose, ok=bool(content and not err),
                                           seconds=time.time() - t0,
                                           error=str(err or "")))
                if status != 200 or err or not content:
                    raise ModelUnavailable(f"{_model}: {err or status or 'réponse vide'}")
                return content

            try:
                return await json_guard.call_json_async(
                    _call, list(messages), schema, purpose=purpose or role,
                    max_attempts=max_attempts)
            except (json_guard.LLMOutputError, ModelUnavailable) as exc:
                errors.append(f"{model}: {exc}")
        raise ModelUnavailable(" ; ".join(errors) or "aucun modèle fort configuré")

    # ------------------------------------------------- repli local explicite
    async def local_json(self, messages: List[Dict[str, str]],
                         schema: Dict[str, dict], *, temperature: float = 0.1,
                         max_tokens: int = 500, purpose: str = "") -> Any:
        """JSON du petit modèle local (file prioritaire) — repli signalé."""
        if self.local_fn is None:
            raise ModelUnavailable("repli local indisponible (aucun moteur branché)")
        self.fallback_used = True
        self.fallback_reason = self.fallback_reason or (
            "modèles forts indisponibles : repli sur le petit modèle local")

        async def _call(convo: List[Dict[str, str]]) -> str:
            self.budget.take(purpose or "local")
            t0 = time.time()
            content = await self.local_fn(convo, schema=schema,
                                          temperature=temperature,
                                          max_tokens=max_tokens)
            self.budget.add(CallRecord(role="local", model="local", purpose=purpose,
                                       ok=bool(content), seconds=time.time() - t0))
            if not content:
                raise ModelUnavailable("le moteur local n'a rien rendu")
            return content

        return await json_guard.call_json_async(
            _call, list(messages), schema, purpose=purpose or "local", max_attempts=2)

    def public(self) -> Dict[str, Any]:
        return {"chains": {r: self.chain(r) for r in
                           ("draft", "plan", "critic", "judge")},
                "fallback_used": self.fallback_used,
                "fallback_reason": self.fallback_reason,
                "budget": self.budget.public()}


def _content(data: Any) -> str:
    """Texte d'une réponse compatible OpenAI, sans jamais lever."""
    if not isinstance(data, dict):
        return ""
    try:
        message = ((data.get("choices") or [{}])[0].get("message") or {})
    except Exception:  # noqa: BLE001
        return ""
    content = message.get("content")
    if isinstance(content, list):  # certains services renvoient des blocs
        return "".join(str((b or {}).get("text") or "") for b in content
                       if isinstance(b, dict)).strip()
    return str(content or "").strip()
