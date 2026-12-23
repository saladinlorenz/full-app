# -*- coding: utf-8 -*-
"""Preuve HTTP du System Engine via la gateway réelle (:8000).

Parcours : registre → statut → écriture approuvée → lecture → exécution réelle
(double porte ACOS + jeton Harness, décision humaine explicite) → refus
destructeur → kill refusé (moteur) → historique persisté.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
MISSION = "phase4-http-proof"
RESULTS = []


def check(label, ok, detail):
    RESULTS.append({"label": label, "ok": bool(ok), "detail": detail})
    print(("OK   " if ok else "FAIL ") + label + " :: " +
          json.dumps(detail, ensure_ascii=False, default=str)[:420])


def call(method, path, payload=None, timeout=60):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"raw": body[:500]}


def run_tool(name, args, request_id=""):
    body = {"name": name, "args": args}
    if request_id:
        body["approval_request_id"] = request_id
    return call("POST", "/tools/run", body, timeout=180)


def approve(tool, args, acos_request_id=""):
    payload = {"tool": tool, "args": args, "mission_id": MISSION,
               "ttl_seconds": 600}
    if acos_request_id:
        payload["acos_request_id"] = acos_request_id
    status, body = call("POST", "/harness/approve", payload)
    return body.get("approval_token") or "", body


def human_decide(gate_response):
    """Décision humaine réelle via la route dédiée, renvoie l'id approuvé."""
    req = (gate_response or {}).get("request") or {}
    rid = req.get("id")
    if not rid:
        return ""
    status, body = call("POST", f"/permissions/{rid}/decide",
                        {"approved": True, "by": "prouve-phase4",
                         "note": "preuve réelle system engine"})
    return rid if status == 200 and body.get("ok") else ""


def approved_run(name, args):
    """Tente, fait trancher l'humain si la porte l'exige, puis rejoue."""
    status, first = run_tool(name, args)
    rid = ""
    if status == 403:
        rid = human_decide(first)
        if not rid:
            return status, first, ""
        status, first = run_tool(name, args, request_id=rid)
    return status, first, rid


def main() -> int:
    status, tools = call("GET", "/tools")
    names = {str((t.get("function") or {}).get("name")) for t in tools.get("tools", [])}
    system_names = sorted(n for n in names if n.startswith("system_"))
    check("registre: 8 outils system_*", len(system_names) == 8, system_names)
    check("registre: total outils >= 222", len(names) >= 222, {"count": len(names)})

    status, st = run_tool("system_status", {})
    st_out = json.loads(st.get("output") or "{}")
    check("system_status HTTP", status == 200 and st_out.get("ok") and
          st_out.get("state") == "active",
          {k: st_out.get(k) for k in ("state", "workspaces", "isolation", "limits")})

    sessions = call("GET", "/harness/sessions")[1]
    check("/harness/sessions expose system",
          bool((sessions.get("system") or {}).get("ok")),
          {"keys": list(sessions.keys()),
           "state": (sessions.get("system") or {}).get("state")})

    # --- écriture approuvée -------------------------------------------------
    wargs = {"path": "preuve_http.txt", "content": "écrit via la gateway HTTP\n",
             "mission_id": MISSION}
    token, _ = approve("system_write_file",
                       {k: v for k, v in wargs.items() if k != "mission_id"})
    check("jeton Harness émis", bool(token), token[:12] + "…")
    status, w = run_tool("system_write_file", {**wargs, "approval_token": token})
    wout = json.loads(w.get("output") or "{}")
    check("écriture HTTP réelle", status == 200 and wout.get("ok") and wout.get("size"),
          wout)
    conflict = run_tool("system_read_file", {"path": "preuve_http.txt",
                                             "mission_id": MISSION})[1]
    r0 = json.loads(conflict.get("output") or "{}")
    check("lecture HTTP relue", r0.get("ok") and "gateway HTTP" in (r0.get("content") or ""),
          {"content": r0.get("content"), "length": r0.get("length")})

    # --- exécution réelle : double porte --------------------------------
    py = sys.executable
    cmd = f'"{py}" -c "print(21*2)"'
    args = {"cmd": cmd, "timeout": 60, "note": "preuve phase 4 http",
            "mission_id": MISSION}
    status, blocked = run_tool("system_run", args)
    check("porte ACOS: 403 + demande persistée",
          status == 403 and bool((blocked.get("request") or {}).get("id")),
          {"status": status, "decision": blocked.get("decision"),
           "request": (blocked.get("request") or {}).get("id"),
           "categories": blocked.get("categories"),
           "reason": blocked.get("reason")})
    # Sans décision humaine, le jeton Harness est refusé.
    early_token, early = approve("system_run",
                                 {k: v for k, v in args.items() if k != "mission_id"})
    check("jeton Harness refusé sans décision humaine",
          not early_token and early.get("decision") == "requires_human_decision",
          early)
    rid = human_decide(blocked)
    check("décision humaine enregistrée", bool(rid), rid)
    token, approved = approve("system_run",
                              {k: v for k, v in args.items() if k != "mission_id"},
                              acos_request_id=rid)
    check("jeton Harness émis après décision", bool(token),
          {"token": token[:12] + "…", "reason": approved.get("reason")})

    status, run = run_tool("system_run", {**args, "approval_token": token},
                           request_id=rid)
    out = json.loads(run.get("output") or "{}")
    check("exécution HTTP rc=0 + stdout vérifié",
          status == 200 and out.get("returncode") == 0 and
          (out.get("stdout") or "").strip() == "42",
          {k: out.get(k) for k in ("run_id", "pid", "cwd", "returncode", "stdout",
                                   "duration_s", "memory_peak_mb", "output_truncated")})

    # --- refus dur d'une commande destructrice --------------------------
    danger = {"cmd": "shutdown /s /t 0", "timeout": 5, "mission_id": MISSION}
    status, blocked = run_tool("system_run", danger)
    rid_d = human_decide(blocked) if status == 403 else ""
    token_d, _ = approve("system_run",
                         {k: v for k, v in danger.items() if k != "mission_id"},
                         acos_request_id=rid_d) if rid_d else ("", {})
    status, blocked = run_tool("system_run", {**danger, "approval_token": token_d},
                               request_id=rid_d)
    dout = json.loads(blocked.get("output") or "{}") if status == 200 else blocked
    check("commande destructrice refusée malgré les deux approbations",
          dout.get("decision") == "denied",
          {"status": status, "decision": dout.get("decision"),
           "error": dout.get("error")})

    # --- kill d'un pid étranger -----------------------------------------
    kargs = {"pid": 4, "mission_id": MISSION}
    status, kill = run_tool("system_kill", kargs)
    rid_k = human_decide(kill) if status == 403 else ""
    token_k, _ = approve("system_kill",
                         {k: v for k, v in kargs.items() if k != "mission_id"},
                         acos_request_id=rid_k) if rid_k else ("", {})
    status, kill = run_tool("system_kill", {**kargs, "approval_token": token_k},
                            request_id=rid_k)
    kout = json.loads(kill.get("output") or "{}") if status == 200 else kill
    check("kill pid non possédé refusé par le moteur",
          kout.get("ok") is False and "appartient" in str(kout.get("error")),
          kout)

    # --- historique ------------------------------------------------------
    status, runs = run_tool("system_runs", {"mission_id": MISSION})
    rout = json.loads(runs.get("output") or "{}")
    check("historique HTTP persisté", rout.get("count", 0) >= 1,
          {"count": rout.get("count"), "last": (rout.get("runs") or [{}])[0]})

    ok = all(item["ok"] for item in RESULTS)
    print("\n" + json.dumps({"ok": ok, "checks": len(RESULTS),
                             "failures": [r for r in RESULTS if not r["ok"]]},
                            ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
