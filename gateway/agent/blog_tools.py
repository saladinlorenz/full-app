# -*- coding: utf-8 -*-
"""Outils « blog » : état, brouillon, publication, liste des articles.

Le fournisseur est réel (WordPress REST, Ghost Admin API ou webhook signé).
Sans configuration, l'outil dit exactement quelles variables manquent.

Un brouillon est libre (réversible). `status="publish"` est une publication
externe : elle exige une décision humaine déjà approuvée pour CET outil et CET
arguments (même règle que `/tools/run`), sinon l'outil refuse en donnant la
route d'approbation.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict

from gateway.agent import blog as _blog

APPROVAL_WINDOW_SECONDS = 900.0

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "blog_status",
        "description": ("État réel du blog : fournisseur détecté (WordPress, Ghost, webhook), "
                        "site joignable, identifiants présents (jamais leur valeur) et "
                        "prochaines étapes si ce n'est pas configuré."),
        "parameters": {"type": "object", "properties": {}, "required": [],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "blog_post",
        "description": ("Crée un article sur le blog de l'utilisateur : brouillon par défaut, "
                        "ou publication si status='publish' (décision humaine préalable "
                        "obligatoire). Contenu markdown ou HTML, slug, extrait et tags "
                        "optionnels. WordPress, Ghost et webhook sont pris en charge."),
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "content": {"type": "string", "description": "markdown ou HTML"},
            "status": {"type": "string", "enum": ["draft", "publish", "private", "future"]},
            "slug": {"type": "string"},
            "excerpt": {"type": "string"},
            "content_format": {"type": "string", "enum": ["auto", "markdown", "html"]},
            "tags": {"type": "array", "items": {"type": "string"}},
            "approval_request_id": {"type": "string",
                                    "description": "décision humaine approuvée (publication)"},
            "env": {"type": "string", "enum": ["prod", "proof"], "default": "prod",
                    "description": "prod = site réel ; proof = test/démonstration"},
        }, "required": ["title", "content"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "blog_posts",
        "description": "Liste les derniers articles du blog (titre, statut, URL, date).",
        "parameters": {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        }, "required": [], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}

_CONTROL_KEYS = ("approval_request_id", "approval_token")


def _business(args: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in (args or {}).items() if k not in _CONTROL_KEYS}


def _same(a: Any, b: Any) -> bool:
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(
        b, sort_keys=True, default=str)


def _approval_problem(tool: str, args: Dict[str, Any]) -> str:
    """'' si une décision humaine approuvée couvre exactement cette action."""
    from gateway.agent.permissions import PermissionGate
    gate = PermissionGate()
    business = _business(args)
    request_id = str(args.get("approval_request_id") or "").strip()
    if request_id:
        record = gate.get(request_id)
        if record and record.get("status") == "approved" and record.get("tool") == tool \
                and _same({k: v for k, v in (record.get("args") or {}).items()
                           if k not in _CONTROL_KEYS}, business):
            return ""
    since = time.time() - APPROVAL_WINDOW_SECONDS
    for record in gate.history(limit=200):
        if (record.get("tool") == tool and record.get("status") == "approved"
                and float(record.get("decided") or 0) >= since
                and _same({k: v for k, v in (record.get("args") or {}).items()
                           if k not in _CONTROL_KEYS}, business)):
            return ""
    return ("publication refusée : décision humaine requise pour cet article. "
            "Soumettre l'action à /tools/run (elle renvoie l'identifiant de la demande), "
            "faire approuver via POST /permissions/{id}/decide, puis rappeler avec "
            "approval_request_id.")


def _dispatch(name: str, args: Dict[str, Any]) -> str:
    service = _blog.get_service()
    if name == "blog_status":
        status = service.status()
        lines = [f"Blog : fournisseur {status.get('provider')} | configuré "
                 f"{status.get('configured')} | joignable {status.get('reachable')}"]
        if status.get("site"):
            lines.append(f"Site : {status['site']}")
        if status.get("error"):
            lines.append(f"Erreur : {status['error']}")
        else:
            lines.append(f"Statut par défaut : {status.get('default_status')}")
        return "\n".join(lines)
    if name == "blog_post":
        status = str(args.get("status") or "").lower().strip()
        publish = status == "publish"
        if publish:
            problem = _approval_problem("blog_post", args)
            if problem:
                return "Erreur: " + problem
        result = service.publish(
            title=str(args.get("title") or ""),
            content=str(args.get("content") or ""),
            status=status,
            slug=str(args.get("slug") or ""),
            excerpt=str(args.get("excerpt") or ""),
            content_format=str(args.get("content_format") or "auto"),
            tags=[str(t) for t in (args.get("tags") or []) if str(t).strip()])
        if not result.get("ok"):
            return (f"Erreur: publication blog impossible ({result.get('provider')}) : "
                    f"{result.get('error')} {str(result.get('detail') or '')[:600]}").strip()
        try:
            from gateway.agent import revenue as _revenue
            _revenue.get_service().record_publication(
                provider=str(result.get("provider") or ""),
                title=str(args.get("title") or ""),
                status=str(result.get("status") or status or "draft"),
                external_id=str(result.get("id") or ""),
                url=str(result.get("link") or result.get("url") or ""),
                meta={"slug": args.get("slug") or "", "tags": args.get("tags") or []},
                env=str(args.get("env") or "prod"))
        except Exception:  # noqa: BLE001 — l'article est déjà écrit ; le journal ne bloque pas
            pass
        target = result.get("link") or result.get("url") or result.get("response")
        return (f"Article {result.get('id')} enregistré sur {result.get('provider')} "
                f"(statut {result.get('status')}) : {target}")
    if name == "blog_posts":
        result = service.list_posts(int(args.get("limit") or 10))
        if not result.get("ok"):
            return f"Erreur: {result.get('error')}"
        if not result.get("posts"):
            return "Aucun article."
        return "\n".join(
            f"- [{p.get('status')}] {p.get('title')} — {p.get('link') or p.get('url') or ''} "
            f"({p.get('date') or p.get('published_at') or ''})"
            for p in result["posts"])
    return f"Erreur: outil blog inconnu '{name}'."


async def execute(name: str, args: Dict[str, Any]) -> str:
    try:
        return await asyncio.to_thread(_dispatch, name, dict(args or {}))
    except ValueError as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: blog indisponible ({type(exc).__name__}: {exc})"
