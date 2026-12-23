# -*- coding: utf-8 -*-
"""Démonstration RÉELLE Phase 3 — Desktop Engine, via le Harness Runtime.

Scénario :
  1. état bureau réel (UI Automation)
  2. ouverture d'une session isolée pour la mission
  3. lancement de Notepad + détection de sa fenêtre (par PID)
  4. arbre UI Automation + lecture de l'élément d'édition
  5. écriture STRUCTURÉE (ValuePattern) avec approbation humaine + relecture
  6. interaction : menu Fichier par UI Automation (clic structuré) + observation
  7. action clavier (approbation) + vérification du texte
  8. capture d'écran + observation
  9. fermeture propre + vérification de disparition
 10. fermeture de session (PIDs suivis uniquement)

Aucune valeur simulée : chaque étape lit l'état réel et échoue franchement.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.harness import runtime  # noqa: E402

MISSION = "demo-phase3-desktop"
TEXT = "HARNESS Phase 3 - Desktop Engine operationnel.\nLigne 2 verifiee par UI Automation."
RESULTS: list[dict] = []


def call(tool: str, args: dict, token: str = "") -> dict:
    payload = dict(args)
    if token:
        payload["approval_token"] = token
    raw = runtime.execute(tool, payload, mission_id=MISSION, approval_token=token)
    try:
        out = json.loads(raw)
    except Exception:
        out = {"raw": raw}
    RESULTS.append({"tool": tool, "ok": bool(out.get("ok")), "result": out})
    print(f"[{tool}] ok={out.get('ok')} " +
          str({k: v for k, v in out.items() if k in
               ('error', 'decision', 'verified', 'title', 'pid', 'path', 'count')})[:220])
    return out


def approve(tool: str, args: dict) -> str:
    out = call("harness_approve", {"tool": tool, "args": args, "reason": "démonstration Phase 3"})
    token = out.get("approval_token") or ""
    print(f"    -> approbation {tool}: {'OK' if token else 'REFUSÉE'}")
    return token


def main() -> int:
    failures: list[str] = []

    status = call("desktop_status", {})
    if not status.get("uiautomation"):
        print("ABANDON : UI Automation indisponible.")
        return 2

    session = call("desktop_open_session", {"mission_id": MISSION})
    if not session.get("ok"):
        failures.append("session")

    launch = call("desktop_launch", {"app": "notepad", "timeout": 20})
    window = (launch.get("window") or {})
    title = window.get("title") or ""
    pid = int(launch.get("pid") or 0)
    if not launch.get("ok") or not title or not pid:
        failures.append("lancement Notepad / détection fenêtre")
        print(json.dumps(launch, ensure_ascii=False)[:800])
        return 1

    # 1) fenêtre identifiée par PID, pas par supposition
    windows = call("desktop_list_windows", {})
    match = next((w for w in windows.get("windows", [])
                  if int(w.get("process_id") or 0) == pid), None)
    if not match:
        failures.append("fenêtre non retrouvée par PID")

    # 2) arbre UIA réel
    tree = call("desktop_element_tree", {"title": title, "depth": 3, "max_nodes": 120})
    edit_nodes = [n for n in tree.get("nodes", [])
                  if str(n.get("control_type") or "").lower().startswith("edit")]
    if not edit_nodes:
        failures.append("aucun contrôle Edit dans l'arbre UIA")

    # 3) écriture structurée + vérification
    args_set = {"window_title": title, "value": TEXT, "control_type": "Edit"}
    token = approve("desktop_set_text", args_set)
    written = call("desktop_set_text", args_set, token) if token else {"ok": False}
    verified_set = bool(written.get("verified"))

    if not (written.get("ok") and verified_set):
        # Repli documenté : focus de l'éditeur + frappe Unicode, puis relecture.
        print("    (ValuePattern indisponible -> repli focus + SendInput Unicode)")
        args_type = {"window_title": title, "text": TEXT, "control_type": "Edit"}
        token = approve("desktop_type", args_type)
        typed = call("desktop_type", args_type, token) if token else {"ok": False}
        verified_set = bool(typed.get("verified"))
        if not verified_set:
            failures.append("écriture du texte non vérifiée")

    # 4) lecture indépendante de l'élément
    element = call("desktop_get_element", {"window_title": title, "control_type": "Edit"})
    readback = str(element.get("value") or "")
    if "HARNESS Phase 3" not in readback:
        failures.append(f"relecture UIA sans le texte attendu ({readback[:80]!r})")

    # 5) interaction structurée : ouvrir le menu via UI Automation
    menu_items = [n for n in tree.get("nodes", [])
                  if n.get("control_type") == "MenuItemControl"]
    menu_nodes = menu_items
    menu_ok = False
    if menu_items:
        target = next((n for n in menu_items if "fichier" in (n.get("name") or "").lower()),
                      menu_items[-1])
        args_click = {"name": target.get("name") or "", "window_title": title,
                      "control_type": target.get("control_type") or ""}
        token = approve("desktop_click_element", args_click)
        clicked = call("desktop_click_element", args_click, token) if token else {"ok": False}
        menu_ok = bool(clicked.get("ok"))
        obs = clicked.get("observation") or {}
        popup = [w for w in obs.get("windows", [])
                 if int(w.get("process_id") or 0) == pid and w.get("title") != title]
        print(f"    menus UIA: {len(menu_nodes)} ; fenêtres popup détectées: {len(popup)}")
        # referme un éventuel menu ouvert
        call("desktop_press_key", {"keys": "escape"},
             approve("desktop_press_key", {"keys": "escape"}))
    else:
        print("    (pas de barre de menu UIA sur cette version de Notepad)")

    # 6) action clavier réelle + vérification du résultat
    args_key = {"keys": "ctrl+end"}
    token = approve("desktop_press_key", args_key)
    pressed = call("desktop_press_key", args_key, token) if token else {"ok": False}
    if not pressed.get("ok"):
        failures.append("action clavier refusée/échouée")

    # 7) observation + capture post-actions
    obs = call("desktop_observe", {"label": "apres-actions", "screenshot": True})
    if not obs.get("active_window"):
        failures.append("observation post-action sans fenêtre active")
    shot = call("desktop_screenshot", {"name": "phase3_final"})
    if not Path(str(shot.get("path") or "")).is_file():
        failures.append("capture finale absente")

    # 8) fermeture propre + vérification de disparition
    args_close = {"title": title, "handle": int(window.get("handle") or 0),
                  "discard": True}
    token = approve("desktop_close_window", args_close)
    closed = call("desktop_close_window", args_close, token) if token else {"ok": False}
    if not closed.get("verified"):
        failures.append("fenêtre toujours présente après fermeture")

    # 9) fin de session : seuls les PID lancés par la mission sont terminés
    args_sess = {"mission_id": MISSION}
    token = approve("desktop_close_session", args_sess)
    ended = call("desktop_close_session", args_sess, token) if token else {"ok": False}

    report = {
        "mission": MISSION,
        "window_title": title,
        "pid": pid,
        "uiautomation": status.get("uiautomation"),
        "screen": status.get("screen"),
        "edit_nodes": len(edit_nodes),
        "menu_nodes": len(menu_nodes),
        "menu_interaction_ok": menu_ok,
        "text_verified": verified_set,
        "readback_preview": readback[:200],
        "observation_screenshot": obs.get("screenshot"),
        "final_screenshot": shot.get("path"),
        "terminated_pids": ended.get("terminated_pids"),
        "failures": failures,
        "ok": not failures,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "steps": [{k: r[k] for k in ("tool", "ok")} for r in RESULTS],
    }
    out_dir = ROOT / "runtime" / "harness"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "phase3_demo_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== RÉSULTAT PHASE 3 ===")
    print(json.dumps({k: report[k] for k in
                      ("ok", "window_title", "pid", "edit_nodes", "menu_nodes",
                       "menu_interaction_ok", "text_verified", "terminated_pids",
                       "failures")}, ensure_ascii=False, indent=2))
    print("Rapport:", out_dir / "phase3_demo_report.json")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
