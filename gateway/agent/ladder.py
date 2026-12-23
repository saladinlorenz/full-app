# -*- coding: utf-8 -*-
"""ladder — escalade vérifiée par paliers (règle 4 du routage intelligent).

Contrat d'exécution, appliqué par le code :
  1. essai CLOUD d'abord (standard puis strong), puis repli local en dernier
     recours ; si un palier gagnant est mémorisé pour ce type de tâche
     (capacity.ladder_wins), on redémarre à ce palier (après 2 victoires
     consécutives uniquement, sinon on garde la route par défaut : le cache
     ne doit pas figer une mauvaise route) ;
  2. la sortie est VÉRIFIÉE par le code (validateur : json_guard/mesure),
     jamais par confiance ;
  3. échec vérifié -> montée d'un palier (cloud budgété), au plus
     `max_escalations` (config agent_routing) ;
  4. victoire -> mémorisée par type de tâche ; échec total -> erreur
     explicite listant les paliers essayés (jamais de faux succès).

Les paliers parlent aux TRANSPORTS existants : local = engine_fn,
cloud = RoleClient (donc _sensitive/_commercial déjà respectés en amont).
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import capacity

# Paliers : (nom, modèle à goupiller si cloud, None = local/engine).
DEFAULT_TIERS: List[Dict[str, Any]] = [
    {"name": "standard", "model": "gemini-3.5-flash-lite",  "note": "cloud gratuit quota"},
    {"name": "strong",  "model": "openai/gpt-oss-120b",     "note": "120B gratuit"},
    {"name": "eco",     "model": None,                      "note": "repli local :8900"},
]


async def run_escalating(
    task_type: str,
    convo: List[Dict[str, str]],
    validator: Callable[[str], bool],
    call_local: Callable[[List[Dict[str, str]]], Awaitable[str]],
    call_cloud: Optional[Callable[[List[Dict[str, str]], str], Awaitable[str]]] = None,
    *,
    max_escalations: int = 2,
    flags: Optional[Dict[str, Any]] = None,
    tiers: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Retourne {ok, tier, content, attempts:[{tier, error|ok}]}. Ne lève pas :
    l'échec total est un résultat explicite (anti-blocage).

    `tiers` : paliers fournis par l'appelant (source de vérité :
    `gateway.llm_hub.LLMHub.tiers()` lit `agent_llm.tiers` dans la config).
    Absent → DEFAULT_TIERS (secours codé en dur, plus une vérité).
    """
    flags = flags or {}
    tiers = tiers or DEFAULT_TIERS
    start = 0
    winner = capacity.ladder_win(task_type)
    if winner and call_cloud is not None:
        idx = next((i for i, t in enumerate(tiers) if t["name"] == winner), None)
        if idx:
            start = idx  # redémarrage intelligent (marge mémorisée)
    attempts: List[dict] = []
    for step in range(start, len(tiers)):
        if step > start and step - start > max_escalations:
            break
        tier = tiers[step]
        try:
            if tier["model"] is None or call_cloud is None:
                content = await call_local(convo)
            else:
                content = await call_cloud(convo, tier["model"])
            if validator(content):
                capacity.ladder_record(task_type, tier["name"])
                attempts.append({"tier": tier["name"], "ok": True})
                return {"ok": True, "tier": tier["name"], "content": content,
                        "attempts": attempts}
            attempts.append({"tier": tier["name"], "ok": False,
                             "error": "validation échouée (schéma/critère)"})
        except Exception as exc:  # noqa: BLE001 — transport mort -> palier suivant
            attempts.append({"tier": tier["name"], "ok": False,
                             "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
            continue
    return {"ok": False, "tier": None, "content": "",
            "error": f"escalade épuisée pour '{task_type}' : " +
                     " | ".join(f"{a['tier']}={a.get('error', 'ok')}" for a in attempts),
            "attempts": attempts}
