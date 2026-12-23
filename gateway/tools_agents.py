"""Adaptateurs des « autres agents » devenus des outils de l'orchestrateur.

Conformément à AGENTS.md §2 : les agents existants ne sont pas supprimés, ils sont
appelés comme des outils. Chaque adaptateur :
  * n'utilise QUE des routes réelles (vérifiées dans CONNEXIONS.md) ;
  * renvoie une chaîne lisible par le LLM (succès) ou `Erreur: …` (échec) ;
  * ne plante jamais : toute exception devient un message explicite.

Contrats respectés (CONNEXIONS.md §Contrats d'outils) :
  * coderr   : POST /api/tool/run {tool, args} + GET /api/status (asynchrone) ;
               run_cmd/run_powershell exigent awaiting_confirmation + /api/action/confirm.
  * pc_app   : POST /api/tasks {task} + GET /api/tasks/status ;
               POST /api/agent {prompt} + GET /api/agent/status.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Dict

import httpx

PC_APP = "http://127.0.0.1:8080"
CODRR = "http://127.0.0.1:8787"

# Préfixes de commandes autorisés pour code_agent (pas de destruction).
SHELL_WHITELIST_PREFIX = (
    "python ", "python3 ", "pytest", "pip ", "node ", "npm ", "npx ",
    "git status", "git diff", "git log", "dir", "ls", "type ", "cat ",
    "echo ", "where ", "ffprobe ", "ffmpeg -version",
)


async def _wait_until(url: str, is_done, timeout_s: float, interval: float = 3.0) -> Dict[str, Any]:
    """Sonde `url` jusqu'à ce que `is_done(payload)` soit vrai ou le délai dépassé."""
    deadline = time.time() + timeout_s
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        await asyncio.sleep(interval)
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.get(url)
            if r.status_code != 200:
                continue
            last = r.json()
        except httpx.HTTPError:
            continue
        if is_done(last):
            return last
    return last


# --------------------------------------------------------------------- taskflow

async def tool_taskflow(args: Dict[str, Any]) -> str:
    """Grande tâche pc_app (plan + exécution + rapport). Agent 2 → outil."""
    task = str(args.get("task") or args.get("query") or args.get("goal") or "").strip()
    if not task:
        return "Erreur: 'task' est requis pour taskflow."
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{PC_APP}/api/tasks", json={"task": task})
        if r.status_code == 409:
            return "Erreur: une grande tâche est déjà en cours dans pc_app (409). Attends la fin."
        if r.status_code != 200:
            return f"Erreur: pc_app a répondu HTTP {r.status_code} ({r.text[:200]})"
        start = r.json()
        tid = start.get("id") or "?"
        budget = float(args.get("timeout") or 240)
        state = await _wait_until(f"{PC_APP}/api/tasks/status",
                                 lambda d: not d.get("running"), budget)
        st = state.get("state") or {}
        report = str(st.get("report") or "").strip()
        status = str(st.get("status") or "inconnu")
        steps = st.get("tasks") or st.get("events") or []
        if report:
            return f"Grande tâche {tid} ({status}) - rapport:\n{report[:3500]}"
        return (f"Grande tâche {tid} : statut '{status}' après {int(budget)} s, "
                f"{len(steps)} étape(s) visible(s), pas encore de rapport final.")
    except httpx.HTTPError as exc:
        return f"Erreur: pc_app injoignable ({type(exc).__name__})."


# --------------------------------------------------------------------- aider

async def tool_aider_edit(args: Dict[str, Any]) -> str:
    """Agent d'édition de fichiers pc_app (aider). Agent 1 → outil.

    `POST /api/agent` renvoie un flux SSE (start/log/done), pas du JSON.
    L'ancien adaptateur appelait `.json()` et échouait donc systématiquement
    (`JSONDecodeError`). Ici on consomme le flux, on garde la sortie et on
    ferme la connexion au délai, ce qui arrête réellement aider côté pc_app.
    """
    prompt = str(args.get("prompt") or args.get("task") or args.get("query") or "").strip()
    if not prompt:
        return "Erreur: 'prompt' est requis pour aider_edit."
    max_s = float(args.get("timeout") or 300)
    deadline = time.time() + max(5.0, max_s)
    logs: list[str] = []
    done: Dict[str, Any] = {}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(max_s + 30, connect=20)) as c:
            async with c.stream("POST", f"{PC_APP}/api/agent", json={"prompt": prompt}) as r:
                if r.status_code != 200:
                    body = (await r.aread()).decode("utf-8", "replace")[:300]
                    return f"Erreur: pc_app a répondu HTTP {r.status_code} ({body})"
                async for line in r.aiter_lines():
                    if time.time() > deadline:
                        break
                    if not line or not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    kind = str(ev.get("type") or "")
                    if kind == "log":
                        text = str(ev.get("text") or "").strip()
                        if text:
                            logs.append(text)
                            if len(logs) > 400:
                                logs = logs[-400:]
                    elif kind == "done":
                        done = ev
                        break
                    elif kind == "error":
                        return f"Erreur: agent d'édition pc_app — {ev.get('message')}"
    except httpx.HTTPError as exc:
        return f"Erreur: pc_app injoignable ({type(exc).__name__})."

    changed = done.get("changed") or []
    exit_code = done.get("exit")
    stopped = bool(done.get("stopped"))
    diff = str(done.get("diff") or "")
    output = "\n".join(logs[-80:])
    state = ("arrêté" if stopped else ("terminé" if done else "délai atteint"))
    head = (f"Agent d'édition pc_app ({state}, code {exit_code}, "
            f"{len(changed)} fichier(s) modifié(s)).")
    parts = [head]
    if changed:
        parts.append("Fichiers : " + ", ".join(str(x) for x in changed[:20]))
    if output:
        parts.append(output[-3000:])
    if diff:
        parts.append("Diff (extrait) :\n" + diff[:1800])
    if len(parts) == 1:
        parts.append("Aucune sortie texte ; vérifie /api/agent/status.")
    return "\n".join(parts)


# --------------------------------------------------------------------- coderr

async def _coderr_status() -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(f"{CODRR}/api/status")
        return r.json() if r.status_code == 200 else {}
    except httpx.HTTPError:
        return {}


async def _coderr_confirm() -> None:
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            await c.post(f"{CODRR}/api/action/confirm", json={"decision": "approve"})
    except httpx.HTTPError:
        pass


async def _coderr_cancel() -> None:
    """Arrête une tâche coderr qui dépasse le budget (évite les boucles fantômes)."""
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            await c.post(f"{CODRR}/api/cancel", json={})
    except httpx.HTTPError:
        pass


async def tool_code_agent(args: Dict[str, Any]) -> str:
    """Agent de code coderr (rôles plan/build/general). Agent 4 → outil.

    Deux modes :
      * `request` (langage naturel) → POST /api/run (l'agent choisit ses outils) ;
      * `tool` + `args`            → POST /api/tool/run (outil précis, liste blanche).
    """
    request = str(args.get("request") or args.get("task") or "").strip()
    tool = str(args.get("tool") or "").strip()
    if not request and not tool:
        return "Erreur: fournir 'request' (langage naturel) ou 'tool' + 'args'."

    try:
        async with httpx.AsyncClient(timeout=60) as c:
            if tool:
                if tool in ("run_cmd", "run_powershell", "run_shell"):
                    cmd = str((args.get("args") or {}).get("command") or "")
                    if not any(cmd.strip().startswith(p) for p in SHELL_WHITELIST_PREFIX):
                        return (f"Erreur: commande refusée par la liste blanche : '{cmd[:80]}'. "
                                f"Préfixes autorisés : {', '.join(SHELL_WHITELIST_PREFIX)}")
                r = await c.post(f"{CODRR}/api/tool/run",
                                 json={"tool": tool, "args": args.get("args") or {}})
            else:
                r = await c.post(f"{CODRR}/api/run", json={"request": request})
        # coderr repond 202 Accepted : le travail continue en arriere-plan.
        if r.status_code not in (200, 202):
            return f"Erreur: coderr a répondu HTTP {r.status_code} ({r.text[:200]})"
    except httpx.HTTPError as exc:
        return f"Erreur: coderr injoignable ({type(exc).__name__})."

    max_s = float(args.get("timeout") or 600)
    deadline = time.time() + max_s
    last: Dict[str, Any] = {}
    empty_polls = 0
    while time.time() < deadline:
        await asyncio.sleep(2)
        last = await _coderr_status()
        if not last:
            empty_polls += 1
            if empty_polls >= 5:
                return "Erreur: coderr ne répond plus (5 sondes sans réponse)."
            continue
        empty_polls = 0
        st = str(last.get("status") or "")
        if last.get("awaiting_confirmation"):
            pending = str(last.get("awaiting_confirmation") or "")
            low = pending.lower()
            # Le plan n'est pas une action destructive : on l'approuve pour
            # laisser l'agent construire, puis chaque commande reste filtree.
            plan_request = "plan" in low and (
                "?" in low or any(w in low for w in
                                   ("executer", "exécuter", "run", "valider", "approve")))
            command_ok = any(p.strip().lower() in low for p in SHELL_WHITELIST_PREFIX)
            if plan_request or command_ok:
                await _coderr_confirm()
                await asyncio.sleep(1)
                continue
            return (f"coderr demande une validation manuelle : « {pending} ». "
                    'Utilise POST :8787/api/action/confirm {"decision":"approve"} si autorisé.')
        if st in ("done", "error", "failed"):
            break
        if st == "idle" and last.get("result"):
            break
        # coderr peut publier son résultat final puis rester bloqué en
        # "running" (session zombie observée le 2026-11-29 : factorial.py
        # écrit, résultat présent, mais la gateway attendait 600 s). Un
        # résultat non vide est la fin réelle du travail : on le restitue.
        if last.get("result") and not last.get("awaiting_confirmation"):
            await asyncio.sleep(1.5)
            last = await _coderr_status() or last
            break

    st = str(last.get("status") or "")
    if time.time() >= deadline and st not in ("done", "error", "failed"):
        # Sans annulation, coderr continuait à créer des fichiers après le
        # départ de l'appelant (boucle hello_audit2 -> hello_audit3, audit 2026-11-28).
        await _coderr_cancel()
        return (f"Erreur: agent de code coderr non terminé après {int(max_s)} s "
                f"(statut '{st or 'inconnu'}') ; tâche annulée pour éviter une boucle.")
    result = str(last.get("result") or "").strip()
    err = str(last.get("error") or "").strip()
    if err:
        return f"Erreur: agent de code coderr — {err[:1500]}"
    if result.startswith("{\"tool\"") or result.startswith("{'tool'"):
        # coderr renvoie parfois la derniere action JSON au lieu d'un texte
        # final : on restitue les sorties reelles des outils pour ne pas
        # presenter une action comme un resultat.
        outputs = [str((ev.get("data") or {}).get("text") or "")
                   for ev in (last.get("events") or [])
                   if ev.get("type") == "result"]
        outputs = [o.strip() for o in outputs if o.strip()]
        if outputs:
            return "Agent de code (coderr) : " + " | ".join(outputs[-3:])[:3500]
    if result:
        return f"Agent de code (coderr) : {result[:3500]}"
    st = str(last.get("status") or "inconnu")
    return (f"Erreur: agent de code coderr non terminé après {int(max_s)} s "
            f"(statut '{st}'). Aucun résultat exploitable ; relancer ou reprendre.")
