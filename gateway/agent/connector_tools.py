"""Outils connecteurs et approbations exposés à l'agent (étape 5)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from gateway.agent.connectors import ConnectorManager

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "connector_list",
        "description": ("Liste les connecteurs déclarés (type, domaines/commandes "
                        "autorisés, dry-run, sauvegarde configurée). Aucun secret."),
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "connector_run",
        "description": ("Exécute une action via un connecteur déclaré. Liste blanche, "
                        "risque et sauvegarde sont appliqués par le code. dry_run=true "
                        "n'appelle rien. Une action hors cadre part en approbation et "
                        "renvoie son identifiant."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"}, "action": {"type": "string"},
            "params": {"type": "object"}, "mission_id": {"type": "string"},
            "mode": {"type": "string"}, "dry_run": {"type": "boolean"},
            "approval_id": {"type": "string"},
        }, "required": ["name", "action"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "approval_list",
        "description": "Liste les demandes d'approbation (en attente, approuvées, refusées).",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "status": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "approval_decide",
        "description": ("Approuve ou refuse une action. Si approve=true et execute=true, "
                        "l'action est exécutée avec son approbation. Un refus est renvoyé "
                        "à l'agent."),
        "parameters": {"type": "object", "properties": {
            "approval_id": {"type": "string"}, "approve": {"type": "boolean"},
            "reason": {"type": "string"}, "execute": {"type": "boolean"},
        }, "required": ["approval_id", "approve"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "audit_list",
        "description": "Lit le journal d'audit des connecteurs (secrets masqués).",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "limit": {"type": "integer"},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}
_manager: Optional[ConnectorManager] = None


def configure(manager: ConnectorManager) -> None:
    global _manager
    _manager = manager


def get_manager() -> ConnectorManager:
    global _manager
    if _manager is None:
        _manager = ConnectorManager()
    return _manager


def _fmt_result(result: dict) -> str:
    status = result.get("status")
    if status == "pending_approval":
        return (f"En attente d'approbation (id {result.get('approval_id')}, "
                f"risque {result.get('risk')}) : {result.get('reason')}")
    if status == "dry_run":
        return f"DRY-RUN (aucun appel réel) : {result.get('detail')}"
    if status == "refused":
        return f"Refusé par le cadre : {result.get('error')}"
    if status == "error":
        return f"Erreur: {result.get('error') or result.get('output')}"
    return (f"OK (risque {result.get('risk')}, mode {result.get('mode')}, "
            f"HTTP {result.get('http_status', '-')}) : {str(result.get('output'))[:2000]}")


async def execute(name: str, args: Dict[str, Any]) -> str:
    mgr = get_manager()
    try:
        if name == "connector_list":
            items = mgr.public_connectors()
            if not items:
                return "Aucun connecteur déclaré."
            return "\n".join(
                f"- {c['name']} ({c['type']}) : dry_run={c['dry_run']}, "
                f"risque par défaut={c['default_risk']}, sauvegarde={c['backup_configured']}"
                for c in items)
        if name == "connector_run":
            result = await mgr.execute(
                str(args.get("name") or ""), str(args.get("action") or ""),
                params=args.get("params") if isinstance(args.get("params"), dict) else {},
                mission_id=str(args.get("mission_id") or ""),
                mode=str(args.get("mode") or ""),
                dry_run=args.get("dry_run") if isinstance(args.get("dry_run"), bool) else None,
                approval_id=str(args.get("approval_id") or ""))
            return _fmt_result(result)
        if name == "approval_list":
            items = mgr.list_approvals(str(args.get("mission_id") or ""),
                                       str(args.get("status") or ""))
            if not items:
                return "Aucune approbation."
            return "\n".join(
                f"- {a['id']} [{a['status']}] {a['action']} (risque {a['risk']}) "
                f"mission={a['mission_id']} : {a['reason']}" for a in items)
        if name == "approval_decide":
            decision = mgr.decide(str(args.get("approval_id") or ""),
                                  bool(args.get("approve")),
                                  str(args.get("reason") or ""))
            if args.get("approve") and args.get("execute"):
                payload = decision.get("payload") or {}
                result = await mgr.execute(
                    str(payload.get("connector") or ""), str(payload.get("action") or decision["action"]),
                    params=payload.get("params") if isinstance(payload.get("params"), dict) else {},
                    mission_id=str(decision.get("mission_id") or ""),
                    mode=str(payload.get("mode") or ""),
                    approval_id=decision["id"])
                return f"Approbation {decision['id']} approuvée. " + _fmt_result(result)
            return f"Approbation {decision['id']} : {decision['status']}."
        if name == "audit_list":
            items = mgr.list_audit(int(args.get("limit") or 50),
                                   str(args.get("mission_id") or ""))
            if not items:
                return "Journal d'audit vide."
            return "\n".join(
                f"- {a['ts']:.0f} {a['connector']} {a['action']} [{a['risk']}/{a['status']}] "
                f"{str(a['detail'])[:300]}" for a in items)
        return f"Erreur: outil connecteur inconnu '{name}'."
    except ValueError as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: connecteurs indisponibles ({type(exc).__name__}: {exc})"
