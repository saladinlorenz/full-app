# -*- coding: utf-8 -*-
"""jina_tools — lecteur web + reranker sémantique via la clé DEV gratuite
Jina (compteur 'jina' dans capacity ; mission commerciale -> REFUS, la clé
de dev n'est pas une licence de production). Le reader passe par l'infrastructure
Jina (r.jina.ai) : l'URL visée est d'abord vérifiée par net_guard (anti-SSRF :
jamais de localhost/privé/métadonnées, même depuis un service externe)."""
from __future__ import annotations

from pathlib import Path

import httpx

from gateway.agent import capacity
from gateway import net_guard

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
RERANK_MODEL = "jina-reranker-v3"  # tag API (sans préfixe jina-ai/, vérifié par HTTP 422)


def _key() -> str:
    for line in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
        if line.strip().startswith("JINA_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("JINA_API_KEY absente de .env racine")


async def read_url(url: str) -> str:
    try:
        safe = net_guard.safe_url(url)
    except ValueError as exc:
        return f"Refusé (net_guard): {exc}"
    ok, why = capacity.route_allowed("jina")
    if not ok:
        return f"Refusé: {why}"
    try:
        res_id = capacity.reserve("jina", 1.0, "calls")
    except capacity.CapacityExhausted as exc:
        return f"Erreur: {exc} — repli: outil web_read local (pc_app scrape)."
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
            r = await c.get(f"https://r.jina.ai/{safe}",
                            headers={"Authorization": f"Bearer {_key()}",
                                     "X-Return-Format": "markdown"})
            if r.status_code != 200:
                capacity.release(res_id)
                return f"Erreur: reader HTTP {r.status_code} {r.text[:120]}"
    except httpx.HTTPError as exc:
        capacity.release(res_id)
        return f"Erreur: reader {type(exc).__name__}"
    capacity.settle(res_id, 1.0)
    body = r.text.strip()
    spent = capacity._DBX.spent("jina", "calls", daily=False)
    if len(body) > 12000:
        body = body[:12000] + "\n…(coupé à 12 000 caractères)"
    return f"[jina reader — {safe} — quota {spent:g}/1500]\n{body}"


async def rerank(query: str, documents: list, top_n: int = 5) -> list:
    """Rend les documents réordonnés: [{'index', 'score', 'text'}...].
    Garde code: palier dev non commercial + budget 'jina'."""
    ok, why = capacity.route_allowed("jina")
    if not ok:
        raise PermissionError(why)
    docs = [str(d)[:2000] for d in (documents or [])][:64]
    if not docs:
        return []
    try:
        res_id = capacity.reserve("jina", 1.0, "calls")
    except capacity.CapacityExhausted as exc:
        raise RuntimeError(str(exc))
    try:
        async with httpx.AsyncClient(timeout=45) as c:
            r = await c.post("https://api.jina.ai/v1/rerank",
                             headers={"Authorization": f"Bearer {_key()}"},
                             json={"model": RERANK_MODEL, "query": str(query)[:500],
                                   "documents": docs, "top_n": max(1, min(int(top_n), len(docs)))})
            if r.status_code != 200:
                capacity.release(res_id)
                raise RuntimeError(f"rerank HTTP {r.status_code}: {r.text[:150]}")
    except httpx.HTTPError as exc:
        capacity.release(res_id)
        raise RuntimeError(f"rerank {type(exc).__name__}")
    capacity.settle(res_id, 1.0)
    out = []
    for r_ in r.json().get("results", []):
        i = int(r_.get("index", -1))
        out.append({"index": i, "score": round(float(r_.get("relevance_score", 0)), 4),
                    "text": docs[i] if 0 <= i < len(docs) else ""})
    return out
