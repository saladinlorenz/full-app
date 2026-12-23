# -*- coding: utf-8 -*-
"""Preuve réelle de la boucle revenu + blog (gateway en marche).

Ce script n'utilise que HTTP :
  * `/tools` : présence des 17 nouveaux outils dans le registre unique ;
  * `/tools/run` : mandat, profil, opportunité, proposition, encaissement, blog ;
  * `/permissions/{id}/decide` : décision humaine simulée par l'opérateur ;
  * un faux blog local (webhook) reçoit réellement les articles : brouillon puis
    publication approuvée. Rien n'est déclaré publié sans que le serveur ait reçu
    la requête.

Usage : python smoke/revenue_proof.py
Prérequis : gateway sur 127.0.0.1:8000 avec BLOG_PROVIDER=webhook et
BLOG_WEBHOOK_URL=http://127.0.0.1:8999/hook.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = os.getenv("GATEWAY_URL", "http://127.0.0.1:8000")
HOOK_PORT = int(os.getenv("BLOG_HOOK_PORT", "8999"))
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime" / "proofs" / "revenue_proof.json"

RECEIVED: list[dict] = []
CHECKS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1200]})
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
    return bool(ok)


class Hook(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(size).decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        RECEIVED.append({"path": self.path,
                         "secret": self.headers.get("X-Blog-Secret") or "",
                         "body": body, "at": time.time()})
        payload = json.dumps({"ok": True, "id": f"mock-{len(RECEIVED)}"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args) -> None:  # silence
        return


def http(method: str, path: str, payload: dict | None = None,
         timeout: float = 300.0) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


def tool(name: str, args: dict | None = None,
         approval: str = "") -> tuple[int, dict]:
    body: dict = {"name": name, "args": args or {}}
    if approval:
        body["approval_request_id"] = approval
    return http("POST", "/tools/run", body)


def main() -> int:
    hook = ThreadingHTTPServer(("127.0.0.1", HOOK_PORT), Hook)
    threading.Thread(target=hook.serve_forever, daemon=True).start()
    print(f"faux blog à l'écoute : http://127.0.0.1:{HOOK_PORT}/hook")

    status, data = http("GET", "/tools", timeout=30)
    names = {t.get("function", {}).get("name") for t in (data.get("tools") or [])}
    expected = {"revenue_status", "venture_create", "profile_set", "profile_get",
                "opportunity_scan", "opportunity_add", "opportunity_list",
                "opportunity_update", "proposal_draft", "proposal_list",
                "proposal_mark_sent", "revenue_record", "revenue_report",
                "venture_review", "blog_status", "blog_post", "blog_posts"}
    check("registre : 17 outils revenu/blog exposés", expected <= names,
          f"{len(expected & names)}/17, total {len(names)}")

    status, data = tool("revenue_status")
    check("revenue_status en lecture", status == 200 and "Boucle revenu" in str(data.get("output")),
          str(data.get("output"))[:120])

    status, data = tool("venture_create", {
        "name": f"Preuve {int(time.time())}",
        "objective": "Premier euro encaissé sous 30 jours, puis 300 EUR/mois sous 90 jours",
        "channels": "freelance,blog",
        "deadline": "2027-03-01",
        "constraints": "budget 0, 1 h humaine par jour",
        "budget": 0,
        "currency": "EUR"})
    out = str(data.get("output") or "")
    venture_id = (re.search(r"Mandat (ven_[a-f0-9]+)", out) or [None, ""])[1]
    check("venture_create (mandat persisté)", status == 200 and bool(venture_id), out[:160])

    status, data = tool("profile_set", {
        "name": "Profil de preuve",
        "skills": ["montage video", "sous-titres", "python"],
        "services": ["montage de videos courtes"],
        "portfolio": ["https://example.com/portfolio"],
        "hourly_rate": 25,
        "languages": ["fr", "en"],
        "site": "https://example.com"})
    check("profile_set (profil vérifié)", status == 200 and "Profil enregistré" in str(data.get("output")),
          str(data.get("output"))[:120])

    status, data = tool("opportunity_add", {
        "venture_id": venture_id,
        "title": "Monteur vidéo pour chaîne YouTube (4 vidéos/mois)",
        "url": f"https://example.com/jobs/{int(time.time())}",
        "description": ("Recherche monteur pour 4 vidéos par mois : montage, sous-titres, "
                        "habillage simple. Livraison hebdomadaire."),
        "client": "Studio Preuve",
        "budget_text": "200 EUR par vidéo"})
    out = str(data.get("output") or "")
    opportunity_id = (re.search(r"\b(opp_[a-f0-9]+)\b", out) or [None, ""])[1]
    score = (re.search(r"score ([0-9.]+)", out) or [None, ""])[1]
    check("opportunity_add (score déterministe)", status == 200 and bool(opportunity_id),
          f"id={opportunity_id} score={score}")

    status, data = tool("opportunity_list", {"venture_id": venture_id})
    check("opportunity_list", status == 200 and opportunity_id in str(data.get("output")),
          str(data.get("output"))[:120])

    status, data = tool("proposal_draft", {"opportunity_id": opportunity_id,
                                           "language": "fr"})
    out = str(data.get("output") or "")
    proposal_id = (re.search(r"Proposition (prop_[a-f0-9]+)", out) or [None, ""])[1]
    check("proposal_draft (aucune invention)", status == 200 and bool(proposal_id)
          and "Studio Preuve" in out, f"id={proposal_id}")

    status, data = tool("proposal_mark_sent", {"proposal_id": proposal_id})
    check("proposal_mark_sent (envoi humain enregistré)",
          status == 200 and "marquée envoyée" in str(data.get("output")),
          str(data.get("output"))[:120])

    status, data = tool("revenue_record", {
        "amount": 200, "source": "freelance", "label": "vidéo 1 payée",
        "venture_id": venture_id, "currency": "EUR", "ref": "PREUVE-001",
        "occurred": "2026-12-01"})
    check("revenue_record (encaissement réel)", status == 200 and "Encaissement rev_" in str(data.get("output")),
          str(data.get("output"))[:120])

    status, data = tool("revenue_report", {"days": 30, "venture_id": venture_id})
    out = str(data.get("output") or "")
    check("revenue_report (200 EUR mesurés)", status == 200 and "200" in out, out[:160])

    status, data = tool("venture_review", {"venture_id": venture_id})
    check("venture_review (règle d'arrêt évaluée)", status == 200
          and "Revue du mandat" in str(data.get("output")), str(data.get("output"))[:140])

    status, data = tool("blog_status")
    out = str(data.get("output") or "")
    check("blog_status (fournisseur webhook joignable)", status == 200
          and "webhook" in out and "joignable True" in out, out[:180])

    stamp = int(time.time())
    draft_args = {"title": f"Brouillon de preuve {stamp}",
                  "content": "## Test\n\nUn paragraphe réel envoyé au blog.",
                  "status": "draft"}
    status, data = tool("blog_post", draft_args)
    out = str(data.get("output") or "")
    ok_draft = (status == 200 and "enregistré sur webhook" in out
                and RECEIVED and RECEIVED[-1]["body"].get("status") == "draft")
    check("blog_post brouillon reçu par le blog", ok_draft, out[:160])

    publish_args = {"title": f"Article publié de preuve {stamp}",
                    "content": "# Publication\n\nContenu réel publié après décision.",
                    "status": "publish", "tags": ["preuve"]}
    status, data = tool("blog_post", publish_args)
    request_id = str(((data.get("request") or {}).get("id")) or "")
    check("blog_post publish SANS décision → 403 + demande créée",
          status == 403 and data.get("decision") == "requires_approval" and bool(request_id),
          f"status={status} request={request_id}")

    if request_id:
        status, data = http("POST", f"/permissions/{request_id}/decide",
                            {"approved": True, "by": "preuve", "note": "ok"})
        check("décision humaine approuvée", status == 200
              and data.get("status") == "approved", str(data)[:120])

        before = len(RECEIVED)
        status, data = tool("blog_post", publish_args, approval=request_id)
        out = str(data.get("output") or "")
        received = RECEIVED[before:]
        ok_publish = (status == 200 and "enregistré sur webhook" in out and bool(received)
                      and received[-1]["body"].get("status") == "publish")
        check("blog_post publish AVEC décision → article réellement reçu", ok_publish,
              f"status={status} reçus={len(received)}")

    status, data = tool("blog_post", {**publish_args, "title": publish_args["title"] + " (rejeu)"})
    check("publish rejoué sans nouvelle décision → refusé", status == 403,
          f"status={status}")

    hook.shutdown()
    failures = [c for c in CHECKS if not c["ok"]]
    result = {"ok": not failures, "checks": CHECKS, "failures": failures,
              "hook_received": [{"path": r["path"], "status": r["body"].get("status"),
                                 "title": r["body"].get("title")} for r in RECEIVED]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": result["ok"], "passed": len(CHECKS) - len(failures),
                      "failed": len(failures), "proof": str(OUT)}, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
