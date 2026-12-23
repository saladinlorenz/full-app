# -*- coding: utf-8 -*-
"""Runtime Harness : porte d'exécution unique des moteurs « computer use ».

Toutes les capacités du Harness passent par ::

    execute(name, args, mission_id)

qui applique la politique (blocages durs, approbation humaine), route vers le
moteur concerné (navigateur / bureau / système), journalise l'événement et
renvoie le résultat réel au format texte/JSON. Aucune valeur simulée.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

from gateway.harness import HARNESS_DIR, RUNTIME_DIR
from gateway.harness import events, policies
from gateway.agent import module_usage

SENSITIVE_PREFIX = ("desktop_", "system_run", "system_write_file", "system_kill",
                    "browser_download", "browser_evaluate")

_RECOVERED: Dict[str, Any] = {}


def _json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _err(tool: str, message: str, **extra: Any) -> str:
    events.record("HARNESS_ERROR", tool=tool, status="error", detail=message)
    payload = {"ok": False, "tool": tool, "error": message}
    payload.update(extra)
    return _json(payload)


# ---------------------------------------------------------------------------
# Garde-fous
# ---------------------------------------------------------------------------

def _preflight(tool: str, args: Dict[str, Any], mission_id: str,
               approval_token: str) -> Optional[str]:
    """Renvoie un refus explicite (str) ou None si l'action peut s'exécuter."""
    # Blocages durs, jamais approuvables.
    if tool == "browser_navigate":
        blocked, reason = policies.is_host_blocked(str(args.get("url") or ""))
        if blocked:
            return _err(tool, f"navigation refusée : {reason}", decision="denied")
    if tool in ("browser_download",):
        name = str(args.get("filename") or args.get("url") or "")
        if policies.extension_blocked(name):
            return _err(tool, f"téléchargement refusé : extension dangereuse ({Path(name).suffix})",
                        decision="denied")
    if tool == "system_run":
        verdict, reason = policies.command_verdict(str(args.get("cmd") or ""))
        if verdict == "denied":
            return _err(tool, f"commande refusée : {reason}", decision="denied")
        ok, why = policies.consume_approval(approval_token, tool, mission_id, args)
        if not ok:
            return _json({"ok": False, "tool": tool, "decision": "requires_approval",
                          "reason": why,
                          "next": "appeler harness_approve puis relancer avec approval_token"})
        return None
    # Approbation explicite.
    if policies.needs_approval(tool):
        # Lancer une application de la liste blanche bénigne reste automatique.
        if tool == "desktop_launch":
            from gateway.harness.computer.desktop.engine import LAUNCH_ALLOWLIST
            app = str(args.get("app") or "").lower().strip()
            if app.endswith(".exe"):
                app = app[:-4]
            if app in LAUNCH_ALLOWLIST:
                return None
        ok, why = policies.consume_approval(approval_token, tool, mission_id, args)
        if not ok:
            return _json({"ok": False, "tool": tool, "decision": "requires_approval",
                          "reason": why,
                          "next": "appeler harness_approve puis relancer avec approval_token"})
    return None


# ---------------------------------------------------------------------------
# Routage
# ---------------------------------------------------------------------------

@module_usage.instrument("harness", "execute")
def execute(name: str, args: Optional[Dict[str, Any]] = None,
            mission_id: str = "", approval_token: str = "") -> str:
    args = dict(args or {})
    # Toujours retirer ces clés de contrôle des arguments métier, sinon le
    # hachage d'approbation ne correspond plus à ce qui a été approuvé.
    token_from_args = args.pop("approval_token", "")
    mission_from_args = args.pop("mission_id", "")
    approval_token = str(approval_token or token_from_args or "")
    mission_id = str(mission_id or mission_from_args or "")
    denied = _preflight(name, args, mission_id, approval_token)
    if denied is not None:
        return denied
    started = time.time()
    try:
        if name.startswith("browser_"):
            from gateway.harness.computer.browser import tools as browser_tools
            result = browser_tools.execute(name, args, mission_id)
        elif name.startswith("desktop_"):
            from gateway.harness.computer.desktop import tools as desktop_tools
            result = desktop_tools.execute(name, args, mission_id)
        elif name.startswith("system_"):
            from gateway.harness.computer.system import tools as system_tools
            result = system_tools.execute(name, args, mission_id)
        elif name == "harness_approve":
            result = _approve(args, mission_id)
        elif name == "harness_events":
            result = _json({"ok": True, "events": events.list_events(
                limit=int(args.get("limit") or 50),
                mission_id=str(args.get("mission_id") or mission_id),
                event_type=str(args.get("type") or ""))})
        elif name == "harness_verify":
            result = _verify()
        elif name == "harness_recover":
            result = _recover(mission_id)
        elif name == "harness_status":
            result = _json(status())
        elif name == "harness_remember":
            result = _remember(args, mission_id)
        elif name == "harness_recall":
            result = _recall(args, mission_id)
        else:
            return _err(name, f"outil Harness inconnu : {name}")
    except Exception as exc:  # noqa: BLE001 — une panne moteur est rapportée, jamais masquée
        import traceback
        return _err(name, f"{type(exc).__name__}: {exc}",
                    trace=traceback.format_exc()[-1500:])
    elapsed = round(time.time() - started, 3)
    events.record("TOOL_EXECUTED", mission_id=mission_id, tool=name, status="ok",
                  detail=f"{elapsed}s")
    try:
        parsed = json.loads(result)
        if isinstance(parsed, dict):
            parsed.setdefault("elapsed_s", elapsed)
            parsed.setdefault("mission_id", mission_id)
            return _json(parsed)
    except Exception:
        pass
    return result


# ---------------------------------------------------------------------------
# Outils de gouvernance du Harness
# ---------------------------------------------------------------------------

def _approve(args: Dict[str, Any], mission_id: str) -> str:
    tool = str(args.get("tool") or "").strip()
    if not tool:
        return _err("harness_approve", "paramètre tool requis")
    if not policies.needs_approval(tool) and tool != "system_run":
        return _json({"ok": True, "note": f"{tool} ne requiert pas d'approbation"})
    ttl = max(30, min(int(args.get("ttl_seconds") or 600), 3600))
    target_mission = str(args.get("mission_id") or mission_id)
    # Le jeton couvre EXACTEMENT les arguments métier réellement transmis
    # (les clés de contrôle mission_id/approval_token sont retirées partout).
    target_args = dict(args.get("args") or {})
    target_args.pop("approval_token", None)
    target_args.pop("mission_id", None)
    target_args.pop("approval_request_id", None)
    # Commande système / kill : la décision humaine ACOS doit déjà exister.
    if tool in policies.ACOS_APPROVAL_TOOLS:
        rid = str(args.get("acos_request_id") or args.get("request_id") or "")
        allowed, why = policies.acos_decision_approved(rid, tool, target_args)
        if not allowed:
            return _json({"ok": False, "tool": tool, "decision": "requires_human_decision",
                          "reason": why,
                          "next": ("déclencher la porte ACOS (POST /tools/run ou "
                                   "/permissions/check), faire décider un humain via "
                                   "/permissions/{id}/decide, puis rappeler harness_approve "
                                   "avec acos_request_id"),
                          "acos_gated": True})
    payload = policies.issue_approval(tool, target_mission, target_args,
                                      ttl_seconds=ttl,
                                      reason=str(args.get("reason") or "approbation humaine"))
    return _json({"ok": True, **payload,
                  "usage": "relancer l'outil avec approval_token et les mêmes args"})


def _verify() -> str:
    checks: Dict[str, Any] = {}
    # Python / plateforme
    checks["python"] = {"ok": True, "version": sys.version.split()[0],
                        "platform": platform.platform()}
    # Playwright + navigateur
    try:
        import playwright  # noqa: F401
        from playwright.sync_api import sync_playwright
        info = {"installed": True}
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                info["chromium"] = True
                info["version"] = browser.version
                browser.close()
        except Exception as exc:  # noqa: BLE001
            info["chromium"] = False
            info["error"] = str(exc)[:300]
        checks["playwright"] = {"ok": bool(info.get("chromium")), **info}
    except Exception as exc:  # noqa: BLE001
        checks["playwright"] = {"ok": False, "error": str(exc)[:300]}
    # Desktop
    try:
        import uiautomation as auto  # noqa: F401
        checks["uiautomation"] = {"ok": True, "module": auto.__name__}
    except Exception as exc:  # noqa: BLE001
        checks["uiautomation"] = {"ok": False, "error": str(exc)[:200]}
    # System Engine (Phase 4)
    try:
        from gateway.harness.computer.system.engine import engine as system_engine
        st = system_engine.status()
        probe = system_engine.workspace("harness-verify")
        checks["system"] = {"ok": bool(st.get("ok")) and probe.is_dir(),
                            "state": st.get("state"),
                            "psutil": st.get("psutil"),
                            "workspace": str(probe),
                            "limits": st.get("limits")}
    except Exception as exc:  # noqa: BLE001
        checks["system"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    # Journal
    try:
        st = events.stats()
        checks["journal"] = {"ok": st.get("db_exists", False), **st}
    except Exception as exc:  # noqa: BLE001
        checks["journal"] = {"ok": False, "error": str(exc)[:200]}
    # Espace disque
    try:
        usage = shutil.disk_usage(str(RUNTIME_DIR))
        checks["disk"] = {"ok": usage.free > 500 * 1024 * 1024,
                          "free_mb": round(usage.free / 1048576.0, 1),
                          "total_mb": round(usage.total / 1048576.0, 1)}
    except Exception as exc:  # noqa: BLE001
        checks["disk"] = {"ok": False, "error": str(exc)[:200]}
    ok = all(bool(v.get("ok")) for v in checks.values())
    events.record("HARNESS_VERIFIED", status="ok" if ok else "error",
                  detail=_json({k: v.get("ok") for k, v in checks.items()}))
    return _json({"ok": ok, "checks": checks})


def _recover(mission_id: str) -> str:
    actions = []
    # 1. Sessions navigateur orphelines
    try:
        from gateway.harness.computer.browser.engine import engine as browser_engine
        actions.append(browser_engine.recover_stale())
    except Exception as exc:  # noqa: BLE001
        actions.append({"browser": f"erreur: {exc}"})
    # 2. Dossiers temporaires de mission
    try:
        tmp = HARNESS_DIR / "tmp"
        removed = 0
        if tmp.exists():
            for item in tmp.iterdir():
                try:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink()
                    removed += 1
                except Exception:
                    pass
        actions.append({"tmp_removed": removed})
    except Exception as exc:  # noqa: BLE001
        actions.append({"tmp": f"erreur: {exc}"})
    # 3. Jetons expirés
    try:
        conn = events._connect()  # noqa: SLF001
        try:
            cur = conn.execute("DELETE FROM approvals WHERE expires < ?", (time.time(),))
            conn.commit()
            actions.append({"expired_approvals_purged": cur.rowcount})
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        actions.append({"approvals": f"erreur: {exc}"})
    _RECOVERED["last"] = {"ts": time.time(), "actions": actions}
    events.record("HARNESS_RECOVERED", mission_id=mission_id, status="ok",
                  detail=_json(actions))
    return _json({"ok": True, "actions": actions})


def _memory_service():
    try:
        from gateway.agent.memory import MemoryService
        return MemoryService()
    except Exception:
        return None


def _remember(args: Dict[str, Any], mission_id: str) -> str:
    text = str(args.get("text") or "").strip()
    source = str(args.get("source") or "harness").strip()
    if not text:
        return _err("harness_remember", "texte requis")
    svc = _memory_service()
    if svc is None:
        return _json({"ok": False, "error": "service mémoire indisponible"})
    echo = getattr(svc, "echo", None)
    try:
        if hasattr(svc, "write_fact"):
            out = svc.write_fact(text=text, source=source, mission_id=mission_id,
                                 tags=args.get("tags") or ["harness"])
        elif hasattr(svc, "remember"):
            out = svc.remember(text, source=source, mission_id=mission_id)
        elif hasattr(svc, "add"):
            out = svc.add(text, source=source, mission_id=mission_id)
        else:
            return _json({"ok": False, "error": "aucune API d'écriture mémoire reconnue",
                          "available": [m for m in dir(svc) if not m.startswith('_')][:30]})
        return _json({"ok": True, "result": out})
    except Exception as exc:  # noqa: BLE001
        return _json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


def _recall(args: Dict[str, Any], mission_id: str) -> str:
    query = str(args.get("query") or "").strip()
    svc = _memory_service()
    if svc is None:
        return _json({"ok": False, "error": "service mémoire indisponible"})
    try:
        if hasattr(svc, "search"):
            out = svc.search(query, mission_id=mission_id,
                             limit=int(args.get("limit") or 8))
        else:
            return _json({"ok": False, "error": "aucune API de recherche mémoire"})
        return _json({"ok": True, "results": out})
    except Exception as exc:  # noqa: BLE001
        return _json({"ok": False, "error": f"{type(exc).__name__}: {exc}"})


# ---------------------------------------------------------------------------
# Statut agrégé
# ---------------------------------------------------------------------------

def _browser_status() -> Dict[str, Any]:
    try:
        from gateway.harness.computer.browser.engine import engine as browser_engine
        return browser_engine.status()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _desktop_status() -> Dict[str, Any]:
    try:
        from gateway.harness.computer.desktop.engine import engine as desktop_engine
        return desktop_engine.status()
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _system_status() -> Dict[str, Any]:
    try:
        from gateway.harness.computer.system.engine import engine as system_engine
        info = system_engine.status()
        info["available"] = True
        return info
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "phase": 4, "state": "error",
                "error": f"{type(exc).__name__}: {exc}"}


def status() -> Dict[str, Any]:
    st = events.stats()
    return {
        "harness": "phase4",
        "runtime_dir": str(RUNTIME_DIR),
        "harness_dir": str(HARNESS_DIR),
        "python": sys.version.split()[0],
        "journal": st,
        "browser": _browser_status(),
        "desktop": _desktop_status(),
        "system": _system_status(),
        "recovered": _RECOVERED.get("last"),
    }


RUNTIME = sys.modules[__name__]
