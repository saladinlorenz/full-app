"""Outils recherche/rigueur et publication (étape 6)."""
from __future__ import annotations

from typing import Any, Dict, Optional

from gateway.agent.rigor import RigorService

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "research_record",
        "description": ("Enregistre un résultat de recherche avec URL obligatoire, date de "
                        "source et statut vérifié/non vérifié. Deux sources différentes sur "
                        "le même sujet sont conservées (conflits non écrasés)."),
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"}, "url": {"type": "string"},
            "mission_id": {"type": "string"}, "verified": {"type": "boolean"},
            "source_date": {"type": "string"}, "confidence": {"type": "number"},
            "tags": {"type": "array", "items": {"type": "string"}},
        }, "required": ["text", "url"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "research_conflicts",
        "description": ("Cherche tous les faits connus sur un sujet, avec leurs sources, "
                        "pour exposer les conflits au lieu de les masquer."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "mission_id": {"type": "string"},
        }, "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "draft_create",
        "description": "Crée un brouillon de publication (aucune publication immédiate).",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"}, "content": {"type": "string"},
            "mission_id": {"type": "string"},
        }, "required": ["title", "content"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "draft_submit",
        "description": "Soumet un brouillon à validation (crée une approbation).",
        "parameters": {"type": "object", "properties": {
            "draft_id": {"type": "string"}, "reason": {"type": "string"},
        }, "required": ["draft_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "draft_publish",
        "description": ("Publie un brouillon UNIQUEMENT si son approbation est approuvée. "
                        "Le passage direct brouillon → publié est refusé par le code."),
        "parameters": {"type": "object", "properties": {
            "draft_id": {"type": "string"}, "approval_id": {"type": "string"},
        }, "required": ["draft_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "draft_list",
        "description": "Liste les brouillons et leur statut (draft, pending_approval, published).",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"}, "status": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}
_service: Optional[RigorService] = None


def configure(service: RigorService) -> None:
    global _service
    _service = service


def get_service() -> RigorService:
    global _service
    if _service is None:
        _service = RigorService()
    return _service


async def execute(name: str, args: Dict[str, Any]) -> str:
    svc = get_service()
    try:
        if name == "research_record":
            result = svc.record_research(
                str(args.get("text") or ""), str(args.get("url") or ""),
                mission_id=str(args.get("mission_id") or ""),
                verified=bool(args.get("verified")),
                source_date=str(args.get("source_date") or ""),
                confidence=float(args.get("confidence") or 0.5),
                tags=args.get("tags") or [])
            return (f"Résultat enregistré (fait {result['id']}) — URL {result['url']}, "
                    f"date {result.get('source_date') or 'enregistrement'}, "
                    f"{'vérifié' if result['verified'] else 'non vérifié'}.")
        if name == "research_conflicts":
            facts = svc.check_conflict(str(args.get("mission_id") or ""),
                                       str(args.get("query") or ""))
            if not facts:
                return "Aucun fait trouvé."
            return "\n".join(
                f"- {f['text'][:400]}\n  source={f.get('source_url') or f.get('source')} "
                f"date={f.get('source_date') or '?'} "
                f"vérifié={'oui' if f.get('verified') else 'non'} "
                f"confiance={f.get('confidence')}" for f in facts)
        if name == "draft_create":
            d = svc.create_draft(str(args.get("title") or ""), str(args.get("content") or ""),
                                 str(args.get("mission_id") or ""))
            return f"Brouillon '{d['id']}' créé (statut {d['status']}). Aucune publication."
        if name == "draft_submit":
            d = svc.submit_draft(str(args.get("draft_id") or ""),
                                 str(args.get("reason") or ""))
            return (f"Brouillon '{d['id']}' soumis à validation — approbation "
                    f"{d['approval_id']} en attente.")
        if name == "draft_publish":
            d = svc.publish_draft(str(args.get("draft_id") or ""),
                                  str(args.get("approval_id") or ""))
            return f"Brouillon '{d['id']}' publié : {d.get('path')}."
        if name == "draft_list":
            drafts = svc.list_drafts(str(args.get("mission_id") or ""),
                                     str(args.get("status") or ""))
            if not drafts:
                return "Aucun brouillon."
            return "\n".join(f"- {d['id']} [{d['status']}] {d['title']}" for d in drafts)
        return f"Erreur: outil rigueur inconnu '{name}'."
    except ValueError as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: service de rigueur indisponible ({type(exc).__name__}: {exc})"
