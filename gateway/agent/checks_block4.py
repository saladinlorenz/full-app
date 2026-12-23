# -*- coding: utf-8 -*-
"""Auto-vérifications du bloc 4 : obstacles, casebook, fabrique d'outils, compétences.

Chaque contrôle fait un appel RÉEL minimal et enregistre sa preuve. Aucun ne
bloque le démarrage : un échec est journalisé avec sa raison exacte.
"""
from __future__ import annotations

import http.server
import json
import tempfile
import threading
import time
from pathlib import Path

from gateway.agent import obstacles, selfcheck, skills_tools, tool_factory


def _check_obstacles() -> dict:
    """Classement réel de 6 erreurs vues cette semaine, puis casebook aller-retour."""
    started = time.time()
    samples = [
        ("publié blog impossible : blog non configuré (BLOG_* absent)", "config_missing"),
        ("HTTP Error 403: Forbidden — autorisation requise", "permission"),
        ("[WinError 10061] connexion refusée (connection refused)", "service_down"),
        ("Le fichier 'x.mp4' existe déjà.", "conflict"),
        ("argument requis manquant pour browser_get_text : 'session_id'", "bad_args"),
        ("TimeoutError: Timed out after 25000 ms while trying to connect to the browser!",
         "service_down"),
    ]
    rows = []
    hits = 0
    for error, expected in samples:
        got = obstacles.classify(error)
        ok = got["category"] == expected
        hits += 1 if ok else 0
        rows.append({"error": error[:70], "expected": expected,
                     "got": got["category"], "ok": ok})
    ladder = obstacles.diagnose("video_make", samples[0][0])
    ladder_ok = bool(ladder.get("steps")) and all(
        isinstance(s.get("step"), str) and isinstance(s.get("tool"), str)
        for s in ladder["steps"])
    marker = "sonde bloc4 %d" % int(time.time())
    recorded = obstacles.record("selfcheck", marker, cause="vérification",
                                remedy="aucun remède : cas de test", resolved=False,
                                category="unknown")
    found = obstacles.search(marker.split()[-1], limit=5)
    found_ok = any(str(c.get("symptom")) == marker for c in (found.get("cases") or []))
    ok = hits == len(samples) and ladder_ok and bool(recorded.get("ok")) and found_ok
    return {"ok": ok,
            "detail": ("%d/%d erreurs classées, échelle %s, casebook %s"
                       % (hits, len(samples), "OK" if ladder_ok else "KO",
                          "OK" if found_ok else "KO")),
            "evidence": {"classes": rows, "case_id": recorded.get("id"),
                         "found": [c.get("symptom") for c in (found.get("cases") or [])][:3],
                         "seconds": round(time.time() - started, 2)}}


def _check_tool_factory() -> dict:
    """Crée un outil Python, l'exécute dans le venv isolé, importe une vraie route OpenAPI."""
    started = time.time()
    code = (
        "def run(args):\n"
        "    text = str(args.get('text') or '')\n"
        "    words = [w for w in text.split() if w.strip()]\n"
        "    return {'ok': True, 'words': len(words), 'chars': len(text),\n"
        "            'first': words[0] if words else ''}\n"
    )
    created = tool_factory.create_python_tool(
        "selfcheck_wordcount", "compte les mots d'un texte (sonde bloc 4)", code,
        {"text": "bonjour le monde"})
    ran = tool_factory.run_tool("selfcheck_wordcount", {"text": "un deux trois quatre"}) \
        if created.get("ok") else {"ok": False, "error": "création refusée"}
    python_ok = bool(created.get("verified")) and ran.get("ok") is True \
        and int(ran.get("words") or 0) == 4

    # Serveur local réel : la route OpenAPI importée est appelée pour de vrai.
    payload = {"ping": True}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"ok": True, "path": self.path, "ping": payload["ping"]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *exc):  # noqa: D401
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    spec_path = Path(tempfile.gettempdir()) / ("selfcheck_openapi_%d.json" % port)
    spec = {"openapi": "3.0.0", "info": {"title": "sonde", "version": "1"},
            "servers": [{"url": "http://127.0.0.1:%d" % port}],
            "paths": {"/ping": {"get": {"operationId": "ping", "summary": "sonde",
                                        "parameters": [{"name": "q", "in": "query"}]}}}}
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    imported = tool_factory.import_openapi(str(spec_path), prefix="selfcheck", limit=3)
    called = {"ok": False}
    if imported.get("ok") and imported.get("imported"):
        called = tool_factory.run_tool(imported["imported"][0]["name"], {"q": "sonde"})
    try:
        server.shutdown()
    except Exception:  # noqa: BLE001
        pass
    try:
        spec_path.unlink()
    except OSError:
        pass
    openapi_ok = bool(imported.get("ok")) and bool(called.get("ok")) \
        and isinstance(called.get("data"), dict) and called["data"].get("ping") is True
    ok = python_ok and openapi_ok
    return {"ok": ok,
            "detail": ("outil python %s (4 mots attendus, obtenu %s) ; openapi %s"
                       % ("vérifié" if python_ok else "KO", ran.get("words"),
                          "appelé" if openapi_ok else "KO")),
            "evidence": {"python": {"created": created, "run": ran},
                         "openapi": {"imported": imported, "call": called,
                                     "port": port},
                         "seconds": round(time.time() - started, 2)}}


def _check_skills_library() -> dict:
    """La bibliothèque répond et une exécution réelle modifie la fiabilité mesurée."""
    started = time.time()
    engine = skills_tools._engine()
    stats_before = engine.stats()
    items = engine.list(limit=5)
    matched = engine.match("produire une vidéo verticale", limit=3)
    now = time.time()
    skill_id = ""
    if items:
        skill_id = str(items[0].get("id") or "")
    if not skill_id:
        return {"ok": True,
                "detail": "bibliothèque vide : rien à mesurer (état réel, pas un échec)",
                "evidence": {"stats": stats_before, "match": matched,
                             "seconds": round(time.time() - started, 2)}}
    before = engine.get(skill_id) or {}
    run = engine.record_run(skill_id, success=True, score=1.0, seconds=0.2,
                            mission_id="selfcheck-block4")
    after = engine.get(skill_id) or {}
    ok = bool(run.get("ok", True)) and int(after.get("success_count") or 0) > \
        int(before.get("success_count") or 0)
    return {"ok": ok,
            "detail": ("%d compétence(s) ; succès %s → %s sur %s"
                       % (len(items), before.get("success_count"),
                          after.get("success_count"), skill_id)),
            "evidence": {"stats": stats_before, "match": matched, "run": run,
                         "seconds": round(time.time() - started, 2)}}


selfcheck.register(
    "obstacles", "Échelle d'obstacles et casebook (classement réel)",
    _check_obstacles,
    usage=("outils obstacle_diagnose / obstacle_record / casebook_search / casebook_stats ; "
           "routes POST /obstacles/diagnose, GET /casebook, GET /casebook/stats ; "
           "base runtime/obstacles.db."),
    timeout_s=120.0)

selfcheck.register(
    "tool_factory", "Outils créés à la volée (venv isolé) + import OpenAPI réel",
    _check_tool_factory,
    usage=("outils dyn_tool_create / dyn_tool_run / dyn_tool_list / openapi_import ; "
           "routes POST /dyn/tools/create, POST /dyn/tools/run, GET /dyn/tools, "
           "POST /dyn/openapi ; code dans runtime/dyn_tools/, venv runtime/agent_sandbox_venv."),
    timeout_s=240.0)

selfcheck.register(
    "skills_library", "Bibliothèque de compétences (fiabilité mesurée)",
    _check_skills_library,
    usage=("outils skill_list / skill_match / skill_record / skill_stats ; "
           "routes GET /skills, GET /skills/stats."),
    timeout_s=120.0)
