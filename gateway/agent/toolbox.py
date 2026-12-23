"""Outils mémoire exposés à l'agent (façade unique `MemoryService`).

Les outils sont branchés dans le registre de la gateway (`TOOL_REGISTRY`) et
exécutés par `_execute_tool_func`. Ils sont aussi utilisables directement par
les tests et le planificateur.
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, Optional

from gateway.agent.memory import MemoryService, normalize

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "memory_write",
        "description": ("Écrit un fait durable en mémoire. La SOURCE est obligatoire : "
                        "un fait sans source est refusé par le code. Utiliser pour les "
                        "leçons, chiffres, décisions et contraintes vérifiés."),
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string"},
            "source": {"type": "string"},
            "mission_id": {"type": "string"},
            "source_url": {"type": "string"},
            "source_date": {"type": "string"},
            "confidence": {"type": "number"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "verified": {"type": "boolean"},
        }, "required": ["text", "source"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "memory_search",
        "description": ("Recherche dans la mémoire (FTS5, français/anglais/arabe). "
                        "Renvoie les faits et actions avec leur source et leur date."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "mission_id": {"type": "string"},
            "limit": {"type": "integer"},
        }, "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "memory_recent",
        "description": "Affiche les derniers faits et actions de la mémoire.",
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"},
            "limit": {"type": "integer"},
            "kind": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "memory_consolidate",
        "description": ("Condense les anciens journaux en leçons courtes sourcées "
                        "(consolidation périodique)."),
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"},
            "older_than_days": {"type": "number"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "playbook_save",
        "description": ("Enregistre une recette = enchaînement d'outils qui a réussi. "
                        "Les étapes sont {tool, args}; les paramètres peuvent être "
                        "des marqueurs {{nom}}."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "steps": {"type": "array", "items": {"type": "object"}},
            "description": {"type": "string"},
        }, "required": ["name", "steps"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "playbook_run",
        "description": ("Rejoue une recette avec de nouveaux paramètres. execute=true "
                        "(défaut) exécute réellement chaque outil dans l'ordre."),
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "params": {"type": "object"},
            "execute": {"type": "boolean"},
        }, "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "memory_compact",
        "description": ("Produit l'état court à relire quand le contexte approche de "
                        "sa limite : objectif, plan, tâches, décisions, fichiers."),
        "parameters": {"type": "object", "properties": {
            "mission_id": {"type": "string"},
            "max_lines": {"type": "integer"},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}

_memory: Optional[MemoryService] = None
_tool_executor: Optional[Callable[[str, Dict[str, Any]], Awaitable[str]]] = None
_allowed_tools: Optional[Callable[[], set[str]]] = None


def configure(
    memory: MemoryService,
    tool_executor: Optional[Callable[[str, Dict[str, Any]], Awaitable[str]]] = None,
    allowed_tools: Optional[Callable[[], set[str]]] = None,
) -> None:
    global _memory, _tool_executor, _allowed_tools
    _memory = memory
    _tool_executor = tool_executor
    _allowed_tools = allowed_tools


def get_memory() -> MemoryService:
    global _memory
    if _memory is None:
        _memory = MemoryService()
    return _memory


def _fmt_items(items: list[dict]) -> str:
    if not items:
        return "Aucun résultat en mémoire."
    lines = []
    for i, item in enumerate(items, 1):
        if item.get("type") == "fact":
            src = item.get("source") or "?"
            if item.get("source_url"):
                src += f" <{item['source_url']}>"
            lines.append(
                f"{i}. [fait] {str(item.get('text') or '')[:500]}\n"
                f"   source={src} ; date_source={item.get('source_date') or '?'} ; confiance={item.get('confidence')} ; "
                f"vérifié={'oui' if item.get('verified') else 'non'} ; date={item.get('created')}")
        else:
            lines.append(
                f"{i}. [action] {item.get('tool') or item.get('kind')} : "
                f"{str(item.get('text') or '')[:300]}\n"
                f"   date={item.get('ts')} ; durée={item.get('duration')}s ; "
                f"source={item.get('source') or 'journal'}")
    return "\n".join(lines)


def _substitute(value: Any, params: Dict[str, Any]) -> Any:
    if isinstance(value, str):
        for key, val in params.items():
            value = value.replace("{{" + str(key) + "}}", str(val))
        return value
    if isinstance(value, list):
        return [_substitute(v, params) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, params) for k, v in value.items()}
    return value


async def execute(name: str, args: Dict[str, Any]) -> str:
    mem = get_memory()
    try:
        if name == "memory_write":
            result = mem.write_fact(
                text=str(args.get("text") or ""),
                source=str(args.get("source") or ""),
                mission_id=str(args.get("mission_id") or ""),
                source_url=str(args.get("source_url") or ""),
                source_date=str(args.get("source_date") or ""),
                confidence=args.get("confidence", 0.5),
                tags=args.get("tags") or [],
                verified=bool(args.get("verified")),
            )
            if result.get("deduplicated"):
                return f"Fait déjà connu (id {result['id']}), confiance renforcée. Aucun doublon créé."
            return f"Fait enregistré (id {result['id']}) avec sa source."
        if name == "memory_search":
            items = mem.search(str(args.get("query") or ""),
                               mission_id=str(args.get("mission_id") or "") or None,
                               limit=int(args.get("limit") or 8))
            return _fmt_items(items)
        if name == "memory_recent":
            items = mem.recent(mission_id=str(args.get("mission_id") or "") or None,
                               limit=int(args.get("limit") or 20),
                               kind=str(args.get("kind") or "") or None)
            return _fmt_items(items)
        if name == "memory_consolidate":
            created = mem.consolidate(mission_id=str(args.get("mission_id") or ""),
                                      older_than_days=float(args.get("older_than_days") or 7))
            if not created:
                return "Rien à consolider (aucun journal assez ancien ou aucun groupe >= 2)."
            return f"{len(created)} leçon(s) consolidée(s) :\n" + "\n".join(
                f"- {c['text']}" for c in created)
        if name == "playbook_save":
            steps = args.get("steps")
            if isinstance(steps, str):
                try:
                    steps = json.loads(steps)
                except json.JSONDecodeError as exc:
                    return f"Erreur: steps n'est pas un JSON valide ({exc})."
            allowed = _allowed_tools() if _allowed_tools else None
            result = mem.save_playbook(str(args.get("name") or ""), steps or [],
                                       description=str(args.get("description") or ""),
                                       allowed_tools=allowed)
            return f"Recette '{result['name']}' enregistrée ({result['steps']} étape(s))."
        if name == "playbook_run":
            book = mem.get_playbook(str(args.get("name") or ""))
            if not book:
                return f"Erreur: recette inconnue '{args.get('name')}'."
            params = args.get("params") if isinstance(args.get("params"), dict) else {}
            steps = [_substitute(s, params) for s in book["steps"]]
            if not bool(args.get("execute", True)):
                return "Recette (non exécutée) :\n" + "\n".join(
                    f"{i}. {s['tool']}({json.dumps(s.get('args') or {}, ensure_ascii=False)})"
                    for i, s in enumerate(steps, 1))
            if _tool_executor is None:
                return "Erreur: aucun exécuteur d'outils branché pour playbook_run."
            outputs = []
            for i, step in enumerate(steps, 1):
                tool = str(step.get("tool") or "")
                if not tool:
                    return f"Erreur: étape {i} sans outil. Recette interrompue."
                res = await _tool_executor(tool, dict(step.get("args") or {}))
                outputs.append(f"{i}. {tool} -> {str(res)[:1200]}")
                if str(res).startswith("Erreur"):
                    return f"Recette '{book['name']}' interrompue à l'étape {i} :\n" + "\n".join(outputs)
            mem.playbook_success(book["name"])
            return f"Recette '{book['name']}' exécutée ({len(steps)} étape(s)) :\n" + "\n".join(outputs)
        if name == "memory_compact":
            return mem.compact(str(args.get("mission_id") or "agent"),
                               max_lines=int(args.get("max_lines") or 25))
        return f"Erreur: outil mémoire inconnu '{name}'."
    except ValueError as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: mémoire indisponible ({type(exc).__name__}: {exc})"
