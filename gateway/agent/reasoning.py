# -*- coding: utf-8 -*-
"""Reasoning Engine — raisonnement multi-modes, borné et traçable.

Huit modes réels, chacun avec un **budget explicite** (appels LLM et durée).
Aucun mode n'invente un résultat : si le modèle est indisponible ou si le budget
est épuisé, le moteur renvoie ``ok: False`` avec la raison exacte.

Modes :

==========================  ============================================
``A direct``                une réponse concise, un appel
``B structured``            plan court puis réponse (2 appels)
``C analytical``            décomposition réelle puis résolution (n appels)
``D adversarial``           réponse → critique → révision (3 appels)
``E analogical``            analogie puis transposition (2 appels)
``F verify``                réponse + vérification point par point (2 appels)
``G perspectives``          plusieurs points de vue puis synthèse (n appels)
``H deep``                  décomposition + critique + vérification sous budget
==========================  ============================================

Le mode ``auto`` choisit d'après la question (longueur, verbes d'analyse,
demande de vérification) puis retombe sur ``A`` si le budget est minimal.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

__all__ = ["ReasoningEngine", "MODES", "DEFAULT_BUDGETS"]

MODES = {
    "A": {"name": "direct", "calls": 1, "description": "réponse concise"},
    "B": {"name": "structured", "calls": 2, "description": "plan puis réponse"},
    "C": {"name": "analytical", "calls": 5, "description": "décomposer et résoudre"},
    "D": {"name": "adversarial", "calls": 3, "description": "réponse, critique, révision"},
    "E": {"name": "analogical", "calls": 2, "description": "analogie puis transposition"},
    "F": {"name": "verify", "calls": 3, "description": "réponse puis vérification"},
    "G": {"name": "perspectives", "calls": 4, "description": "points de vue puis synthèse"},
    "H": {"name": "deep", "calls": 7, "description": "décomposition, critique, vérification"},
}

DEFAULT_BUDGETS = {
    "A": {"calls": 1, "seconds": 60},
    "B": {"calls": 2, "seconds": 90},
    "C": {"calls": 5, "seconds": 180},
    "D": {"calls": 3, "seconds": 120},
    "E": {"calls": 2, "seconds": 90},
    "F": {"calls": 3, "seconds": 120},
    "G": {"calls": 4, "seconds": 150},
    "H": {"calls": 7, "seconds": 240},
}

_ANALYTIC = re.compile(
    r"\b(compare|comparer|analyse|analyser|pourquoi|comment expliquer|évalue|"
    r"strateg|architecture|conçois|planifie|décompose|optimise|diagnostic)\b", re.I)
_VERIFY = re.compile(r"\b(vérifie|verifier|vérification|source|preuve|exact|fiable)\b", re.I)
_DEBATE = re.compile(r"\b(pour et contre|avantages|inconvénients|débat|perspectives|"
                     r"risques|contre-argument)\b", re.I)

AskFn = Callable[[Sequence[dict], Dict[str, Any]], Awaitable[tuple]]


class ReasoningEngine:
    """Raisonnement borné réutilisant le ``RoleClient`` existant (aucun 2e client)."""

    def __init__(self, role_client: Any = None, config: Optional[Dict[str, Any]] = None,
                 ask_fn: Optional[AskFn] = None) -> None:
        self.role_client = role_client
        self.config = config or {}
        self.ask_fn = ask_fn
        cfg = (self.config.get("reasoning") or {})
        self.models = [str(m) for m in (cfg.get("models") or []) if str(m).strip()]
        if not self.models:
            planner = (self.config.get("planner2") or {}).get("models") or {}
            for chain in planner.values():
                for model in (chain if isinstance(chain, list) else [chain]):
                    model = str(model)
                    if model and model not in self.models:
                        self.models.append(model)
        budgets = cfg.get("budgets") or {}
        self.budgets: Dict[str, Dict[str, float]] = {}
        for mode, default in DEFAULT_BUDGETS.items():
            merged = dict(default)
            merged.update({k: v for k, v in (budgets.get(mode) or {}).items()
                           if isinstance(v, (int, float))})
            self.budgets[mode] = merged
        self.default_model = str(cfg.get("model") or (self.models[0] if self.models else ""))

    # ------------------------------------------------------------- utilitaires
    def _budget(self, mode: str, max_calls: Optional[int],
                max_seconds: Optional[float]) -> Dict[str, float]:
        base = self.budgets.get(mode) or {"calls": 2, "seconds": 90}
        calls = int(max_calls or base["calls"])
        seconds = float(max_seconds or base["seconds"])
        return {"calls": max(1, min(int(base["calls"]), calls)),
                "seconds": max(5.0, min(float(base["seconds"]), seconds))}

    def choose_mode(self, question: str, mode: str = "auto",
                    budget_calls: Optional[int] = None) -> str:
        key = str(mode or "auto").upper()
        if key in MODES:
            return key
        q = str(question or "")
        if budget_calls is not None and int(budget_calls) <= 1:
            return "A"
        score = 0
        if len(q) > 240:
            score += 2
        if _ANALYTIC.search(q):
            score += 2
        if _VERIFY.search(q):
            score += 1
        if _DEBATE.search(q):
            score += 2
        if q.count("?") > 1:
            score += 1
        if score >= 5:
            return "H" if (budget_calls or 99) >= 6 else "D"
        if score >= 3:
            return "C" if _ANALYTIC.search(q) else "F"
        if score >= 2:
            return "B"
        return "A"

    async def _ask(self, messages: Sequence[dict], *, max_tokens: int = 700,
                   temperature: float = 0.2, model: str = "") -> Dict[str, Any]:
        started = time.time()
        if self.ask_fn is not None:
            try:
                status, data, err = await self.ask_fn(messages, {
                    "max_tokens": max_tokens, "temperature": temperature,
                    "model": model})
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "text": "", "model": model,
                        "error": f"{type(exc).__name__}: {exc}",
                        "seconds": round(time.time() - started, 2)}
            return self._extract(status, data, err, model, started)
        if self.role_client is None or not hasattr(self.role_client, "chat_model"):
            return {"ok": False, "text": "", "model": model,
                    "error": "aucun client LLM fourni (ni ask_fn ni RoleClient)",
                    "seconds": round(time.time() - started, 2)}
        candidates = [model] if model else list(self.models)
        errors: List[str] = []
        for choice in candidates:
            if not choice:
                continue
            try:
                status, data, err = await self.role_client.chat_model(
                    choice, {"messages": list(messages), "max_tokens": max_tokens,
                             "temperature": temperature})
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{choice}: {type(exc).__name__}: {exc}")
                continue
            if status == 200 and not err:
                out = self._extract(status, data, err, choice, started)
                if out["ok"]:
                    return out
                errors.append(f"{choice}: réponse vide")
            else:
                errors.append(f"{choice}: {err or status}")
        return {"ok": False, "text": "", "model": candidates[0] if candidates else "",
                "error": " | ".join(errors) or "aucun modèle disponible",
                "seconds": round(time.time() - started, 2)}

    @staticmethod
    def _extract(status: int, data: Any, err: str, model: str,
                 started: float) -> Dict[str, Any]:
        text = ""
        if isinstance(data, dict):
            choices = data.get("choices") or []
            if choices:
                message = choices[0].get("message") or {}
                text = str(message.get("content") or "").strip()
        return {"ok": bool(text) and not err, "text": text, "model": model,
                "error": str(err or ""), "seconds": round(time.time() - started, 2),
                "provider": (data or {}).get("_provider") if isinstance(data, dict) else ""}

    # ------------------------------------------------------------------ modes
    async def run(self, question: str, *, context: str = "", mode: str = "auto",
                  max_calls: Optional[int] = None, max_seconds: Optional[float] = None,
                  min_confidence: float = 0.5) -> Dict[str, Any]:
        q = str(question or "").strip()
        if not q:
            raise ValueError("question vide")
        chosen = self.choose_mode(q, mode, max_calls)
        budget = self._budget(chosen, max_calls, max_seconds)
        t0 = time.time()
        calls: List[Dict[str, Any]] = []
        state: Dict[str, Any] = {"answer": "", "notes": [], "issues": [],
                                 "unresolved": [], "confidence": 0.4}

        def remaining() -> float:
            return budget["seconds"] - (time.time() - t0)

        async def ask(label: str, system: str, user: str, *, max_tokens: int = 700,
                      temperature: float = 0.2) -> str:
            if len(calls) >= budget["calls"]:
                raise BudgetExceeded(f"budget d'appels atteint ({budget['calls']})")
            if remaining() <= 2:
                raise BudgetExceeded("budget de temps épuisé")
            result = await self._ask(
                [{"role": "system", "content": system},
                 {"role": "user", "content": user}],
                max_tokens=max_tokens, temperature=temperature)
            calls.append({"step": label, "ok": result["ok"], "model": result["model"],
                          "seconds": result["seconds"], "error": result["error"],
                          "chars": len(result["text"]),
                          "excerpt": result["text"][:280]})
            if not result["ok"]:
                raise ModelUnavailable(result["error"] or "réponse vide")
            return result["text"]

        ctx = f"\n\nContexte fourni (à ne pas contredire sans le dire) :\n{context[:6000]}" \
            if context else ""
        ok = True
        error = ""
        try:
            if chosen == "A":
                state["answer"] = await ask(
                    "réponse", "Tu réponds précisément, sans inventer de fait.",
                    f"Question : {q}{ctx}")
                state["confidence"] = 0.55
            elif chosen == "B":
                plan = await ask(
                    "plan", "Tu produis un plan de raisonnement en 3 à 5 étapes numérotées.",
                    f"Question : {q}{ctx}")
                state["notes"].append({"plan": plan[:1500]})
                state["answer"] = await ask(
                    "réponse", "Tu résous en suivant le plan ; toute hypothèse est signalée.",
                    f"Question : {q}{ctx}\n\nPlan :\n{plan[:3000]}")
                state["confidence"] = 0.6
            elif chosen == "C":
                parts = await ask(
                    "décomposition", "Tu découpes la question en 2 à 5 sous-questions "
                    "indépendantes, une par ligne, sans les résoudre.",
                    f"Question : {q}{ctx}", max_tokens=400)
                subqs = [line.strip(" -•\t") for line in parts.splitlines()
                         if line.strip()][:5]
                answers = []
                for idx, sub in enumerate(subqs):
                    if len(calls) >= budget["calls"] - 1:
                        state["unresolved"].append(f"non traité faute de budget : {sub}")
                        break
                    answers.append({"sub": sub, "answer": await ask(
                        f"sous-question {idx + 1}",
                        "Tu réponds uniquement à la sous-question, sans dériver.",
                        f"Sous-question : {sub}\nContexte : {q}{ctx}", max_tokens=500)})
                state["notes"].extend(answers)
                joined = "\n".join(f"- {a['sub']} → {a['answer'][:600]}" for a in answers)
                state["answer"] = await ask(
                    "synthèse", "Tu synthétises les réponses partielles en une réponse "
                    "cohérente, en signalant ce qui reste incertain.",
                    f"Question : {q}\n\nÉléments :\n{joined}{ctx}")
                state["confidence"] = 0.65 if not state["unresolved"] else 0.5
            elif chosen == "D":
                draft = await ask(
                    "réponse", "Tu réponds à la question en assumant tes hypothèses.",
                    f"Question : {q}{ctx}")
                critique = await ask(
                    "critique", "Tu es un critique sévère : liste les erreurs, "
                    "raccourcis, faits non étayés et risques. Ne réécris pas la réponse.",
                    f"Question : {q}\n\nRéponse proposée :\n{draft[:4000]}{ctx}",
                    temperature=0.1)
                state["notes"].append({"critique": critique[:1500]})
                state["answer"] = await ask(
                    "révision", "Tu corriges la réponse à partir de la critique ; "
                    "tu conserves ce qui est validé et signales les points non résolus.",
                    f"Question : {q}\n\nRéponse initiale :\n{draft[:3000]}\n\n"
                    f"Critique :\n{critique[:3000]}{ctx}")
                state["issues"] = [line.strip() for line in critique.splitlines()
                                   if line.strip()][:6]
                state["confidence"] = 0.7
            elif chosen == "E":
                analogy = await ask(
                    "analogie", "Tu proposes une analogie structurelle précise, "
                    "avec ses limites explicites.",
                    f"Question : {q}{ctx}", max_tokens=500)
                state["notes"].append({"analogy": analogy[:1500]})
                state["answer"] = await ask(
                    "transposition", "Tu réponds à la question en utilisant l'analogie "
                    "sans la confondre avec la réalité ; tu signales les limites.",
                    f"Question : {q}\n\nAnalogie :\n{analogy[:3000]}{ctx}")
                state["confidence"] = 0.55
            elif chosen == "F":
                draft = await ask(
                    "réponse", "Tu réponds à la question, chaque affirmation vérifiable "
                    "sur sa propre ligne.", f"Question : {q}{ctx}")
                checks = await ask(
                    "vérification", "Pour chaque affirmation, indique CONFIRMÉ, "
                    "NON ÉTAYÉ ou FAUX avec une justification courte. "
                    "N'invente pas de source.",
                    f"Affirmations :\n{draft[:4000]}{ctx}", temperature=0.1)
                state["notes"].append({"verification": checks[:2000]})
                state["answer"] = await ask(
                    "réponse finale", "Tu réécris la réponse en retirant les affirmations "
                    "non étayées et en conservant les points confirmés.",
                    f"Question : {q}\n\nBrouillon :\n{draft[:3000]}\n\n"
                    f"Vérification :\n{checks[:3000]}{ctx}")
                unsupported = len(re.findall(r"NON ÉTAYÉ|NON ET AYE|FAUX|INCERTAIN",
                                             checks, re.I))
                state["confidence"] = max(0.3, 0.75 - 0.08 * unsupported)
            elif chosen == "G":
                views = []
                for label, angle in (("optimiste", "les bénéfices et conditions de succès"),
                                     ("critique", "les risques, coûts et échecs probables"),
                                     ("pragmatique", "ce qui est réalisable avec les "
                                                     "moyens actuels")):
                    if len(calls) >= budget["calls"] - 1:
                        state["unresolved"].append(f"point de vue non traité : {label}")
                        break
                    views.append({"angle": label, "text": await ask(
                        f"point de vue {label}",
                        f"Tu examines uniquement {angle}, sans conclusion globale.",
                        f"Question : {q}{ctx}", max_tokens=500)})
                state["notes"].extend(views)
                joined = "\n\n".join(f"[{v['angle']}]\n{v['text'][:1200]}" for v in views)
                state["answer"] = await ask(
                    "synthèse", "Tu synthétises les points de vue en une réponse "
                    "équilibrée, en nommant explicitement les désaccords restants.",
                    f"Question : {q}\n\n{joined}{ctx}")
                state["confidence"] = 0.65
            else:  # H
                plan = await ask(
                    "plan", "Tu décomposes la question en étapes de raisonnement "
                    "numérotées et tu identifies les points à vérifier.",
                    f"Question : {q}{ctx}", max_tokens=500)
                draft = await ask(
                    "réponse", "Tu réponds en suivant le plan, hypothèses explicites.",
                    f"Question : {q}\n\nPlan :\n{plan[:2500]}{ctx}")
                critique = await ask(
                    "critique", "Critique sévère : erreurs, faits non étayés, "
                    "raccourcis, angles morts.",
                    f"Question : {q}\n\nRéponse :\n{draft[:3500]}{ctx}",
                    temperature=0.1, max_tokens=600)
                checks = await ask(
                    "vérification", "Vérifie les affirmations clés : CONFIRMÉ, "
                    "NON ÉTAYÉ ou FAUX, sans inventer de source.",
                    f"Affirmations :\n{draft[:3000]}\n\nCritique :\n{critique[:1500]}{ctx}",
                    temperature=0.1, max_tokens=500)
                state["notes"].extend([{"plan": plan[:1200]},
                                       {"critique": critique[:1200]},
                                       {"verification": checks[:1200]}])
                state["answer"] = await ask(
                    "réponse finale", "Tu produis la réponse finale corrigée et vérifiée ; "
                    "tu signales explicitement ce qui reste incertain.",
                    f"Question : {q}\n\nBrouillon :\n{draft[:2500]}\n\n"
                    f"Critique :\n{critique[:2000]}\n\nVérification :\n{checks[:2000]}{ctx}")
                state["issues"] = [line.strip() for line in critique.splitlines()
                                   if line.strip()][:8]
                unsupported = len(re.findall(r"NON ÉTAYÉ|FAUX|INCERTAIN", checks, re.I))
                state["confidence"] = max(0.35, 0.8 - 0.06 * unsupported)
        except BudgetExceeded as exc:
            ok = bool(state.get("answer"))
            error = f"budget : {exc}"
            if not ok:
                state["unresolved"].append(str(exc))
        except ModelUnavailable as exc:
            ok = False
            error = f"modèle indisponible : {exc}"
        elapsed = round(time.time() - t0, 2)
        confidence = round(float(state.get("confidence") or 0.0), 2)
        return {
            "ok": ok and bool(state.get("answer")),
            "mode": chosen,
            "mode_name": MODES[chosen]["name"],
            "question": q[:500],
            "answer": state.get("answer", ""),
            "confidence": confidence,
            "confidence_ok": confidence >= float(min_confidence),
            "notes": state.get("notes") or [],
            "issues": state.get("issues") or [],
            "unresolved": state.get("unresolved") or [],
            "budget": budget,
            "calls_used": len(calls),
            "calls": calls,
            "seconds": elapsed,
            "error": error,
            "models": list(self.models),
        }

    def catalog(self) -> Dict[str, Any]:
        return {"ok": True, "modes": MODES,
                "budgets": self.budgets,
                "models": list(self.models),
                "default_model": self.default_model,
                "note": "auto choisit d'après la question ; H n'est jamais lancé "
                        "sans budget suffisant"}


class BudgetExceeded(Exception):
    pass


class ModelUnavailable(Exception):
    pass
