# -*- coding: utf-8 -*-
"""postiz_tools — outils sociaux (drafts ONLY) pour l'orchestrateur.

Règle appliquée par le CODE, pas par le prompt :
  * social_schedule ne peut créer que des BROUILLONS (draft=true forcé).
    La publication réelle exige un humain dans l'interface Postiz (:8002)
    ou une future passerelle 'approvals' explicite.
  * Aucune suppression de post publié ; social_delete ne touche que les
    brouillons de l'agent lui-même.
  * Identifiants via variables d'environnement (jamais en clair dans le
    code ni dans les journaux).
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

import httpx

def _base() -> str:
    return os.environ.get("POSTIZ_URL", "http://127.0.0.1:8002").rstrip("/")


def _creds() -> tuple[str, str]:
    return (os.environ.get("POSTIZ_EMAIL", "").strip(),
            os.environ.get("POSTIZ_PASSWORD", ""))


_session: Dict[str, Any] = {"token": None, "exp": 0.0, "cred": None}


class PostizError(RuntimeError):
    pass


async def _token(client: httpx.AsyncClient) -> str:
    base, (email, password) = _base(), _creds()
    cred = (base, email, password)
    if _session["token"] and _session["cred"] == cred and _session["exp"] > time.time() + 60:
        return str(_session["token"])
    if not email or not password:
        raise PostizError("identifiants absents : variables POSTIZ_EMAIL / POSTIZ_PASSWORD "
                          "à définir dans .env (hors git) ou dans le portail > Intégrations")
    r = await client.post(f"{base}/auth/login",
                          json={"email": email, "password": password}, timeout=15)
    if r.status_code != 200:
        # premier lancement : créer le compte local de l'agent.
        r2 = await client.post(f"{base}/auth/register",
                               json={"email": email, "password": password,
                                     "name": "Agent", "organization": "full-app"}, timeout=15)
        if r2.status_code not in (200, 400, 422):
            raise PostizError(f"login+register Postiz en échec ({r.status_code}/{r2.status_code})")
        r = await client.post(f"{base}/auth/login",
                              json={"email": email, "password": password}, timeout=15)
        if r.status_code != 200:
            raise PostizError(f"authentification Postiz impossible : HTTP {r.status_code}")
    data = r.json()
    _session.update(token=data.get("token"), cred=cred,
                    exp=time.time() + 6 * 24 * 3600)  # JWT 7 j, renouvelé à J+6
    return str(data["token"])


async def _call(method: str, path: str, **kw) -> Any:
    base = _base()
    async with httpx.AsyncClient(timeout=20) as client:
        tok = await _token(client)
        r = await client.request(method, f"{base}{path}",
                                 headers={"Authorization": f"Bearer {tok}"}, **kw)
    if r.status_code >= 400:
        raise PostizError(f"{method} {path} -> HTTP {r.status_code} : {r.text[:160]}")
    try:
        return r.json()
    except Exception:
        return r.text


async def tool_social_providers(args: Dict[str, Any]) -> str:
    try:
        provs = await _call("GET", "/integrations/providers")
        ints = await _call("GET", "/integrations/list")
    except (PostizError, httpx.HTTPError) as exc:
        return f"Erreur Postiz : {exc}"
    names = ", ".join(str(p.get("name")) for p in provs) or "(aucun)"
    connected = [f"{i.get('provider', {}).get('name') or i.get('providerIdentifier')} "
                 f"({i.get('name')}, id {i.get('id')})" for i in ints]
    lines = [f"Postiz : {len(provs)} plateformes disponibles ({names}).",
             f"Canaux connectés : {len(connected)}"]
    lines.extend("  - " + c for c in connected)
    if not connected:
        lines.append("Aucun canal connecté : la connexion OAuth se fait par un humain "
                     "sur http://127.0.0.1:8002.")
    lines.append("L'agent ne crée que des brouillons ; la publication réelle reste humaine.")
    return "\n".join(lines)


async def tool_social_status(args: Dict[str, Any]) -> str:
    try:
        ints = await _call("GET", "/integrations/list")
        posts = await _call("GET", "/posts")
    except (PostizError, httpx.HTTPError) as exc:
        return f"Erreur Postiz : {exc}"
    lignes = [f"Canaux connectés : {len(ints)}",
              f"Posts suivis : {len(posts)}"]
    for p in posts[-10:]:
        lignes.append(f"  - [{p.get('state')}] "
                      f"{str(p.get('content'))[:70]!r} prévu {p.get('publishDate')} "
                      f"(id {p.get('id')})")
    return "\n".join(lignes)


async def tool_social_schedule(args: Dict[str, Any]) -> str:
    content = str(args.get("content") or "").strip()
    integration_id = str(args.get("integration_id") or "").strip()
    when = str(args.get("publish_date") or "").strip()
    if not content:
        return "Erreur: 'content' est requis pour social_schedule."
    if not integration_id:
        return ("Erreur: 'integration_id' requis. L'agent ne choisit pas le canal tout seul : "
                "un humain doit d'abord connecter une plateforme dans Postiz (:8002).")
    if not when:
        return "Erreur: 'publish_date' requis (format ISO, ex. 2026-11-25T09:00:00Z)."
    try:
        created = await _call("POST", "/posts", json={"posts": [{
            "integrationId": integration_id,
            "content": content,
            "publishDate": when,
            "draft": True,          # FORCÉ : jamais de publication automatique par l'agent.
        }]})
    except (PostizError, httpx.HTTPError) as exc:
        return f"Erreur Postiz : {exc}"
    pid = created[0].get("id") if created else "?"
    return (f"Brouillon créé (id {pid}), statut draft. Publication réelle = décision humaine "
            f"dans Postiz (http://127.0.0.1:8002). L'agent ne publie jamais seul.")


async def tool_social_delete_draft(args: Dict[str, Any]) -> str:
    post_id = str(args.get("post_id") or "").strip()
    if not post_id:
        return "Erreur: 'post_id' requis."
    try:
        posts = await _call("GET", "/posts")
        target = next((p for p in posts if str(p.get("id")) == post_id), None)
        if not target:
            return f"Erreur: post {post_id} introuvable."
        if target.get("state") != "DRAFT":
            return (f"Refusé: le post {post_id} n'est pas un brouillon "
                    "(état " + str(target.get("state")) + "). L'agent ne supprime que "
                    "ses brouillons ; le reste relève d'un humain.")
        await _call("DELETE", f"/posts/{post_id}")
        return f"Brouillon {post_id} supprimé."
    except (PostizError, httpx.HTTPError) as exc:
        return f"Erreur Postiz : {exc}"
