# -*- coding: utf-8 -*-
"""IntentAgent — façade légère au-dessus du planificateur unique.

Le planificateur (`gateway.agent.planner`) est la seule source de vérité :
il choisit les capacités réelles du registre, détecte la langue et la modalité,
et compose les étapes. Ce module ne fait plus de détection par mots-clés : il
traduit son plan vers l'ancien contrat (`style`, `titre`, `objectif`,
`workflow_étapes`) utilisé par /agent/intent et TaskFlow.
"""
from __future__ import annotations

from typing import Any, Dict, List

_STYLES = ("texte", "voix", "video_h", "video_v", "code", "recherche", "autre")


def _planner_plan(user_msg: str) -> Dict[str, Any]:
    from gateway.agent import planner
    return planner.plan(user_msg or "", [])


def _style_from_plan(plan: Dict[str, Any]) -> str:
    intent = plan.get("intent") or {}
    category = str(intent.get("category") or "autre")
    if category == "video":
        fmt = ""
        for step in plan.get("steps") or []:
            fmt = str((step.get("args") or {}).get("format") or "")
        return "video_h" if fmt in ("horizontal", "16:9", "h") else "video_v"
    if category == "developpement":
        return "code"
    if category in ("recherche", "donnees"):
        return "recherche"
    if category == "audio":
        return "voix"
    if category in ("documents",):
        return "texte"
    return "autre" if category not in ("memoire", "systeme") else "autre"


def _steps_payload(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for step in plan.get("steps") or []:
        out.append({
            "outil": step.get("tool"),
            "paramètres": step.get("args") or {},
            "description": "",
            "dépend_de": step.get("depends_on") or [],
            "timeout": step.get("timeout"),
        })
    return out


def _detect_style(user_msg: str) -> Dict[str, Any]:
    """Détecte le style via le plan réel, jamais par une liste de mots-clés."""
    try:
        plan = _planner_plan(user_msg)
        intent = plan.get("intent") or {}
        style = _style_from_plan(plan)
        question = str(plan.get("question") or "")
        if not (plan.get("steps") or []) and not question and not plan.get("reply"):
            question = "Que veux-tu faire exactement ?"
        return {"style": style if style in _STYLES else "autre",
                "question": question,
                "confidence": float(intent.get("confidence") or 0.0),
                "plan": plan}
    except Exception as exc:  # noqa: BLE001 — le planificateur est le seul décideur
        return {"style": "autre", "question": "",
                "confidence": 0.0,
                "error": f"{type(exc).__name__}: {exc}"}


def _build_task(user_msg: str) -> Dict[str, Any]:
    det = _detect_style(user_msg)
    plan = det.get("plan") or {}
    intent = plan.get("intent") or {}
    style = det["style"]

    if det.get("question"):
        return {
            "style": style,
            "question": det["question"],
            "titre": (user_msg or "Tâche")[:80],
            "objectif": (user_msg or "À définir")[:120],
            "task_type": "generer",
            "style_confidence": det["confidence"],
            "workflow_étapes": _steps_payload(plan),
            "plan": plan,
        }

    steps = _steps_payload(plan)
    topic = str(intent.get("topic") or user_msg or "").strip()
    title = (topic or user_msg or "Tâche")[:80]
    tools = [s["outil"] for s in steps if s.get("outil")]
    objective = ("Exécuter : " + " → ".join(tools)) if tools else "Clarifier la demande"
    task_type = "rechercher" if intent.get("category") == "recherche" else "generer"

    task: Dict[str, Any] = {
        "style": style,
        "question": "",
        "reply": str(plan.get("reply") or ""),
        "titre": title,
        "objectif": objective[:160],
        "task_type": task_type,
        "style_confidence": det["confidence"],
        "workflow_étapes": steps,
        "detail_extra": ", ".join(tools),
        "plan": plan,
    }
    if det.get("error"):
        task["warning"] = det["error"]
    return task


async def handle_intent(request: Dict[str, Any]) -> Dict[str, Any]:
    """Traite {"body": {"message": "..."}} et renvoie la tâche interprétée."""
    body = request.get("body", {}) if isinstance(request, dict) else {}
    msg = str(body.get("message") or "").strip()
    if not msg:
        return {"error": "aucun message fourni", "style": "autre",
                "question": "Que souhaitez-vous faire ?"}
    task = _build_task(msg)
    enriched = f"{task.get('titre', '')}. {task.get('objectif', '')}".strip()
    task["task_enriched"] = enriched
    return task


def intent_to_taskflow(task: Dict[str, Any]) -> Dict[str, Any]:
    """Transforme le résultat au format attendu par TaskFlow."""
    return {
        "task": str(task.get("task_enriched") or
                    f"{task.get('titre', '')}. {task.get('objectif', '')}").strip(),
        "style": task.get("style", "autre"),
        "max_tasks": 6,
        "budget": 420.0,
        "detail_extra": task.get("detail_extra", ""),
        "steps": task.get("workflow_étapes") or [],
    }


if __name__ == "__main__":
    import json
    import sys
    message = " ".join(sys.argv[1:]) or "Que veux-tu comme tâche ?"
    print(json.dumps(_build_task(message), ensure_ascii=False, indent=2))
