# -*- coding: utf-8 -*-
"""Brique « activité de fond » : rendre VISIBLE ce que l'agent fait sans demande.

Problème résolu : le panneau Exécution ne suivait que le workflow en cours de la
discussion. Le heartbeat, les missions autonomes, le RAG et l'état du moteur
n'étaient jamais agrégés ni exposés (route `/agent/events` consommée par
personne, `heartbeat_cycle()` appelé uniquement par des scripts de démo).

Ce module est VOLONTAIREMENT pur : il ne fait aucun appel réseau, ne lit aucune
base. `gateway.server` collecte les valeurs réelles et les lui passe ; aucune
valeur n'est simulée — ce qui est inconnu reste `None`/`"inconnu"`.

Contrats :
  * `etat_global(...)` renvoie toujours un dict sérialisable ;
  * `phrase_etat()` produit une phrase lisible, sans JSON ;
  * `diffuser_miniverse()` ne prétend jamais qu'un agent est en ligne : il
    rapporte l'erreur réelle du serveur si le push échoue.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

# Etats du noyau, dans l'ordre de priorité d'affichage.
ACTIF = ("running", "pending")
TERMINAL = ("completed", "completed_with_errors", "failed", "cancelled", "blocked",
            "interrupted")


def workflow_en_cours(workflows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for wf in workflows or []:
        if str(wf.get("status") or "") in ACTIF:
            return wf
    return None


def mission_en_cours(missions: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for run in missions or []:
        if str(run.get("status") or run.get("state") or "") in ACTIF:
            return run
    return None


def etat_global(*, workflows: Sequence[Dict[str, Any]] = (),
                agent: Optional[Dict[str, Any]] = None,
                missions: Sequence[Dict[str, Any]] = (),
                switches: Optional[Dict[str, Any]] = None,
                routing: Optional[Dict[str, Any]] = None,
                engine: Optional[Dict[str, Any]] = None,
                inbox: Sequence[Dict[str, Any]] = (),
                stop_actif: bool = False,
                rag: Optional[Dict[str, Any]] = None,
                decision: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Agrège l'activité réelle de tous les boucles de fond."""
    agent = agent or {}
    switches = switches or {}
    routing = routing or {}
    engine = engine or {}
    rag = rag or {}

    wf = workflow_en_cours(workflows)
    run = mission_en_cours(missions)
    agent_etat = str(agent.get("state") or "")
    agent_travaille = bool(agent.get("running")) or agent_etat in ("running", "working")

    if stop_actif:
        etat = "stop"
        doing = "Coupe-circuit actif : aucune action n'est exécutée."
    elif wf:
        etat = "workflow"
        doing = f"Workflow {wf.get('id')} — {wf.get('title') or wf.get('request') or 'sans titre'}"
    elif agent_travaille:
        etat = "orchestrateur"
        progress = agent.get("progress") or {}
        doing = f"Orchestrateur ({agent_etat}) — tâche {progress.get('current', '?')}/{progress.get('total', '?')}"
        if agent.get("goal"):
            doing += f" — {str(agent['goal'])[:120]}"
    elif run:
        etat = "mission"
        doing = f"Mission autonome {run.get('id') or run.get('mission_id') or ''}".strip()
    elif decision and str(decision.get("action") or "rien") not in ("rien", "veille"):
        etat = "heartbeat"
        doing = str(decision.get("raison") or decision.get("action"))[:200]
    else:
        etat = "veille"
        doing = "En veille : aucune tâche en cours, heartbeat sans action."

    local_on = bool(switches.get("local", True))
    cloud_on = bool(switches.get("cloud", True))
    if not local_on and not cloud_on:
        mode_llm, degrade = "bloque", True
    elif not cloud_on:
        mode_llm, degrade = "local seul", True
    elif not local_on:
        mode_llm, degrade = "cloud seul", False
    else:
        mode_llm, degrade = str(routing.get("mode") or "auto"), False
    if degrade and str(routing.get("last_error") or ""):
        mode_detail = str(routing.get("last_error"))[:180]
    else:
        mode_detail = str(routing.get("last_route") or "")

    prioritaire = None
    for msg in sorted(inbox or [], key=lambda m: str(m.get("horodatage") or m.get("ts") or ""),
                      reverse=True):
        # Un ancien message « stop » de test ne doit pas être présenté comme le
        # but immédiat : le but courant vient d'une consigne ou d'un run actif.
        if str(msg.get("type") or "") in ("priorité", "consigne"):
            prioritaire = msg
            break

    return {
        "ts": time.time(),
        "state": etat,
        "doing": doing,
        "goal": (prioritaire or {}).get("contenu") or (agent.get("goal") or "")
                or (wf or {}).get("request") or "",
        "workflow": ({"id": wf.get("id"), "status": wf.get("status"),
                      "title": wf.get("title") or "", "request": str(wf.get("request") or "")[:200]}
                     if wf else None),
        "orchestrateur": {"state": agent_etat, "run_id": agent.get("run_id") or "",
                          "progress": agent.get("progress") or {},
                          "iteration": agent.get("iteration"), "last_error": agent.get("last_error") or ""},
        "mission": ({"id": (run or {}).get("id") or (run or {}).get("mission_id"),
                     "status": (run or {}).get("status")} if run else None),
        "missions_ouvertures": len([m for m in missions or []
                                    if str(m.get("status") or m.get("state") or "") not in TERMINAL]),
        "decision_heartbeat": decision or {},
        "llm": {"local": local_on, "cloud": cloud_on, "mode": mode_llm,
                "degrade": degrade, "derniere_route": mode_detail,
                "cloud_ok": routing.get("cloud_ok"), "repli_local": routing.get("local_fallback"),
                "erreur": str(routing.get("last_error") or "")[:200]},
        "moteur": {"pret": bool(engine.get("ready")), "modele": str(engine.get("model") or ""),
                   "slots": engine.get("slots"), "en_file": engine.get("queue")},
        "rag": {"documents": rag.get("documents"), "chunks": rag.get("chunks"),
                "embedded": rag.get("embedded"), "status": rag.get("embedding_status") or "inconnu",
                "dernier_scan": rag.get("last_scan") or ""},
        "inbox": {"total": len(inbox or []), "en_attente": [
            {"type": m.get("type"), "contenu": str(m.get("contenu") or "")[:120],
             "horodatage": m.get("horodatage") or m.get("ts")}
            for m in (inbox or [])[-5:][::-1]]},
        "stop": bool(stop_actif),
    }


def phrase_etat(etat: Dict[str, Any]) -> str:
    """Une phrase courte pour le journal et les bulles Miniverse — jamais de JSON."""
    llm = etat.get("llm") or {}
    parts = [f"activite={etat.get('state')}", str(etat.get("doing") or "")[:120]]
    if llm.get("degrade"):
        parts.append(f"mode degrades ({llm.get('mode')})")
    moteur = etat.get("moteur") or {}
    if moteur.get("pret") is False:
        parts.append("moteur local non prepare")
    rag = etat.get("rag") or {}
    if rag.get("documents") is not None:
        parts.append(f"rag={rag.get('documents')} docs")
    return " — ".join(p for p in parts if p)[:400]


def diffuser_miniverse(etat: Dict[str, Any], adapter) -> Dict[str, Any]:
    """Pousse l'état courant vers le monde pixel. Erreur rapportée, jamais masquée."""
    try:
        decision = etat.get("decision_heartbeat") or {}
        action = str(decision.get("action") or "rien")
        if action in ("rien", "veille"):
            heartbeat_state = "idle" if etat.get("state") == "veille" else "sleeping"
        elif action in ("tâche", "workflow"):
            heartbeat_state = "working"
        elif action == "preemption":
            heartbeat_state = "thinking"
        else:
            heartbeat_state = "speaking"
        if etat.get("stop"):
            heartbeat_state = "error"
        result = adapter.heartbeat("main-agent", state=heartbeat_state,
                                   task=str(etat.get("doing") or "")[:120])
        bulle = phrase_etat(etat)
        if result and not result.get("erreur"):
            adapter.speak("main-agent", bulle)
        return {"ok": bool(result and "succes" not in result or result.get("succes")),
               "state": heartbeat_state, "phrase": bulle}
    except Exception as exc:  # noqa: BLE001 — l'erreur remonte telle quelle
        return {"ok": False, "erreur": f"{type(exc).__name__}: {exc}"}
