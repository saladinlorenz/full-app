"""Outils « missions » exposés à l'agent (étape 3)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from gateway.agent.missions import MissionService

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "mission_create",
        "description": ("Crée une mission durable (données, pas du code) : objectif, "
                        "contraintes, interdits, autonomie, plafonds, horaire. Crée aussi "
                        "shared/missions/<id>/ avec OBJECTIF.md immuable et les miroirs."),
        "parameters": {"type": "object", "properties": {
            "objective": {"type": "string"},
            "name": {"type": "string"},
            "constraints": {"type": "string"},
            "forbidden": {"type": "string"},
            "autonomy": {"type": "string"},
            "budgets": {"type": "object"},
            "schedule": {"type": "object"},
            "mission_id": {"type": "string"},
            "commercial": {"type": "boolean", "description": "mission à usage commercial (bloque les paliers gratuits non commercial-ok)"},
        }, "required": ["objective"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "mission_list",
        "description": "Liste les missions et leur statut.",
        "parameters": {"type": "object", "properties": {"status": {"type": "string"}},
                       "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "mission_status",
        "description": ("Statut complet d'une mission : tâches, expériences, approbations, "
                        "besoins, budget du jour, alertes de miroirs, dernier cycle."),
        "parameters": {"type": "object", "properties": {"mission_id": {"type": "string"}},
                       "required": ["mission_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "plan_get",
        "description": "Lit le plan glissant d'un jour pour une mission.",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "day": {"type": "string"},
        }, "required": ["mission_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "plan_update",
        "description": "Remplace le plan d'un jour (liste d'items).",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "day": {"type": "string"},
            "items": {"type": "array", "items": {"type": "object"}},
            "horizon_days": {"type": "integer"},
        }, "required": ["mission_id", "items"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "task_create",
        "description": ("Crée une tâche durable avec dépendances et critère de réussite "
                        "vérifiable (result_ok, file_exists:..., metric>=:nom:valeur, "
                        "http_status:url:code, manual)."),
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "title": {"type": "string"},
            "description": {"type": "string"}, "tool": {"type": "string"},
            "args": {"type": "object"}, "prompt": {"type": "string"},
            "depends_on": {"type": "array", "items": {"type": "string"}},
            "success_criteria": {"type": "string"},
            "priority": {"type": "integer"}, "due_day": {"type": "string"},
        }, "required": ["mission_id", "title"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "task_update",
        "description": "Met à jour une tâche (statut, résultat, motif de blocage).",
        "parameters": {"type": "object", "properties": {
            "task_id": {"type": "string"}, "status": {"type": "string"},
            "result": {"type": "string"}, "blocked_reason": {"type": "string"},
        }, "required": ["task_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "experiment_open",
        "description": ("Ouvre une expérience : hypothèse, action, métrique choisie AVANT, "
                        "durée d'observation, critère d'arrêt. Plafond d'expériences "
                        "ouvertes appliqué par le code."),
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "hypothesis": {"type": "string"},
            "action": {"type": "string"}, "metric": {"type": "string"},
            "observation_days": {"type": "number"},
            "stop_criteria": {"type": "string"},
        }, "required": ["mission_id", "hypothesis", "action", "metric"],
            "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "experiment_record",
        "description": "Enregistre une mesure datée et SOURCÉE pour une expérience.",
        "parameters": {"type": "object", "properties": {
            "experiment_id": {"type": "string"}, "value": {"type": "number"},
            "source": {"type": "string"}, "note": {"type": "string"},
        }, "required": ["experiment_id", "value", "source"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "experiment_conclude",
        "description": ("Conclut une expérience. Refusé avant la fin de la durée sauf "
                        "override=true avec override_reason non vide."),
        "parameters": {"type": "object", "properties": {
            "experiment_id": {"type": "string"}, "decision": {"type": "string"},
            "note": {"type": "string"}, "override": {"type": "boolean"},
            "override_reason": {"type": "string"},
        }, "required": ["experiment_id", "decision"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "need_register",
        "description": "Enregistre un besoin bloquant ou une demande d'accès.",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "text": {"type": "string"},
        }, "required": ["mission_id", "text"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "metric_import",
        "description": ("Importe des métriques depuis un CSV/JSON de shared/. Chaque ligne "
                        "doit avoir une source non vide, sinon elle est refusée."),
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "path": {"type": "string"},
            "source_default": {"type": "string"},
        }, "required": ["mission_id", "path"], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}
_service: Optional[MissionService] = None


def configure(service: MissionService) -> None:
    global _service
    _service = service


def get_service() -> MissionService:
    global _service
    if _service is None:
        _service = MissionService()
    return _service


def _fmt_plan(plan: dict) -> str:
    if not plan.get("items"):
        return f"Plan du {plan.get('day')} : (vide)"
    return (f"Plan du {plan.get('day')} ({plan.get('horizon_days')} jour(s)) :\n"
            + "\n".join(f"{i}. {x.get('title')} [{x.get('task_id')}]"
                        for i, x in enumerate(plan["items"], 1)))


def _fmt_status(st: dict) -> str:
    if st.get("error"):
        return f"Erreur: {st['error']}"
    m = st["mission"]
    c = st["tasks"]["counts"]
    return (
        f"Mission '{m['name']}' ({m['id']}) — statut {m['status']}, autonomie {m['autonomy']}\n"
        f"Objectif (v{m['objective_version']}) : {m['objective']}\n"
        f"Tâches : {c['done']} faites, {c['todo']} à faire, {c['doing']} en cours, "
        f"{c['blocked']} bloquées\n"
        f"Expériences ouvertes : {st['experiments']['open']}/{st['experiments']['total']} ; "
        f"approbations en attente : {st['approvals_pending']} ; besoins ouverts : {st['needs_open']}\n"
        f"Usage du jour : {st['usage']['steps']} pas, {st['usage']['tokens']} tokens, "
        f"{round(float(st['usage']['seconds']), 1)} s, {st['usage']['external_calls']} appels externes\n"
        f"Budget : {'OK' if st['budget']['ok'] else st['budget'].get('reason')}\n"
        f"Alertes miroirs : {len(st['warnings'])}"
    )


async def execute(name: str, args: Dict[str, Any]) -> str:
    svc = get_service()
    try:
        if name == "mission_create":
            budgets = args.get("budgets") if isinstance(args.get("budgets"), dict) else {}
            schedule = args.get("schedule") if isinstance(args.get("schedule"), dict) else {}
            mission = svc.create_mission(
                objective=str(args.get("objective") or ""),
                name=str(args.get("name") or ""),
                constraints=str(args.get("constraints") or ""),
                forbidden=str(args.get("forbidden") or ""),
                autonomy=str(args.get("autonomy") or "semi"),
                budgets=budgets, schedule=schedule,
                mission_id=str(args.get("mission_id") or ""),
                commercial=bool(args.get("commercial")))
            lic = "commerciale" if mission.get("commercial") else "non commerciale"
            return (f"Mission '{mission['id']}' créée ({lic}). Dossier : {mission['dir']}. "
                    f"OBJECTIF.md version 1, miroirs générés.")
        if name == "mission_list":
            missions = svc.list_missions(str(args.get("status") or ""))
            if not missions:
                return "Aucune mission."
            return "\n".join(f"- {m['id']} [{m['status']}] {m['name']} — {m['objective'][:120]}"
                             for m in missions)
        if name == "mission_status":
            return _fmt_status(svc.status(str(args.get("mission_id") or "")))
        if name == "plan_get":
            return _fmt_plan(svc.plan_get(str(args.get("mission_id") or ""),
                                          str(args.get("day") or "")))
        if name == "plan_update":
            items = args.get("items")
            if isinstance(items, str):
                try:
                    items = json.loads(items)
                except json.JSONDecodeError as exc:
                    return f"Erreur: items JSON invalide ({exc})."
            plan = svc.plan_update(str(args.get("mission_id") or ""),
                                   str(args.get("day") or ""), items or [],
                                   args.get("horizon_days"))
            return _fmt_plan(plan)
        if name == "task_create":
            task = svc.create_task(
                str(args.get("mission_id") or ""), str(args.get("title") or ""),
                description=str(args.get("description") or ""),
                tool=str(args.get("tool") or ""),
                args=args.get("args") if isinstance(args.get("args"), dict) else {},
                prompt=str(args.get("prompt") or ""),
                depends_on=args.get("depends_on") or [],
                success_criteria=str(args.get("success_criteria") or "result_ok"),
                priority=int(args.get("priority") or 0),
                due_day=str(args.get("due_day") or ""))
            return (f"Tâche '{task['id']}' créée : {task['title']} "
                    f"(critère {task['success_criteria']}, priorité {task['priority']}).")
        if name == "task_update":
            task = svc.update_task(str(args.get("task_id") or ""),
                                   status=args.get("status"),
                                   result=args.get("result"),
                                   blocked_reason=args.get("blocked_reason"))
            return f"Tâche '{task['id']}' → {task['status']}."
        if name == "experiment_open":
            exp = svc.open_experiment(
                str(args.get("mission_id") or ""), str(args.get("hypothesis") or ""),
                str(args.get("action") or ""), str(args.get("metric") or ""),
                float(args.get("observation_days") or 1),
                str(args.get("stop_criteria") or ""))
            return (f"Expérience '{exp['id']}' ouverte : métrique {exp['metric']}, "
                    f"fin prévue dans {exp['observation_days']} jour(s).")
        if name == "experiment_record":
            exp = svc.record_experiment(str(args.get("experiment_id") or ""),
                                        float(args.get("value")),
                                        str(args.get("source") or ""),
                                        str(args.get("note") or ""))
            return (f"Mesure enregistrée pour '{exp['id']}' : "
                    f"{exp['records'][-1]['value']} (source {exp['records'][-1]['source']}).")
        if name == "experiment_conclude":
            exp = svc.conclude_experiment(
                str(args.get("experiment_id") or ""), str(args.get("decision") or ""),
                str(args.get("note") or ""), bool(args.get("override")),
                str(args.get("override_reason") or ""))
            return f"Expérience '{exp['id']}' conclue : {exp['decision']}."
        if name == "need_register":
            need = svc.register_need(str(args.get("mission_id") or ""),
                                     str(args.get("text") or ""))
            return f"Besoin '{need['id']}' enregistré."
        if name == "metric_import":
            raw_path = str(args.get("path") or "")
            from gateway.agent.paths import PathEscape, safe_path
            try:
                p = safe_path(raw_path if raw_path.startswith("shared/") or Path(raw_path).is_absolute()
                              else "shared/" + raw_path)
            except (PathEscape, ValueError) as exc:
                return f"Erreur: chemin refusé: {exc}"
            result = svc.import_metrics_file(p, str(args.get("mission_id") or ""),
                                             str(args.get("source_default") or ""))
            txt = f"{result['imported']} métrique(s) importée(s)."
            if result["refused"]:
                txt += " Refusées : " + "; ".join(result["refused"][:5])
            return txt
        return f"Erreur: outil mission inconnu '{name}'."
    except ValueError as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: moteur de missions indisponible ({type(exc).__name__}: {exc})"
