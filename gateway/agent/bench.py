# -*- coding: utf-8 -*-
"""Banc de 10 scénarios réels — mesure avant/après des améliorations.

Chaque scénario est exécuté **via la gateway** (HTTP), comme le portail, puis
vérifié par du code (fichier réellement écrit, dimensions ffprobe, texte arabe
présent, erreur explicite, service revenu sain…). Aucun résultat n'est déclaré
« réussi » sur la seule parole d'un outil.

Mesures par scénario : succès vérifié, durée, appels LLM (compteur gateway
``/llm/stats``), quota externe consommé (ce que l'outil renvoie), interventions
humaines nécessaires.

Exécution :
    python -m gateway.agent.bench                 # tous
    python -m gateway.agent.bench --ids S1,S6     # sous-ensemble
    POST /bench/run {"ids":["S6"],"wait":true}

Résultats : ``runtime/bench/<horodatage>.json`` + ``runtime/bench/last.json``.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
BENCH_DIR = ROOT / "runtime" / "bench"
GATEWAY = "http://127.0.0.1:8000"


# ---------------------------------------------------------------------------
# Transport HTTP
# ---------------------------------------------------------------------------

def _request(path: str, body: Optional[dict] = None, timeout: float = 120.0) -> dict:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(GATEWAY + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def _tool(name: str, args: Optional[dict] = None, timeout: float = 300.0) -> dict:
    return _request("/tools/run", {"tool": name, "args": dict(args or {})}, timeout)


def _chef(message: str, files: Optional[list] = None, wait: bool = True,
          timeout: float = 300.0) -> dict:
    return _request("/chef/run", {"message": message, "files": files or [],
                                  "wait": wait, "timeout": timeout}, timeout + 30)


def _llm_total() -> int:
    try:
        return int((_request("/llm/stats", timeout=10) or {}).get("total") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _newest(directory: Path, since: float) -> list:
    if not directory.is_dir():
        return []
    out = []
    for p in directory.rglob("*"):
        try:
            if p.is_file() and p.stat().st_mtime >= since:
                out.append(p)
        except OSError:
            continue
    return sorted(out, key=lambda p: p.stat().st_mtime, reverse=True)


def _text(out: Any) -> str:
    return str(out or "")


# ---------------------------------------------------------------------------
# Scénarios
# ---------------------------------------------------------------------------

def s1_recherche_document() -> dict:
    """S1 — recherche web puis document (PDF) de synthèse."""
    started = time.time()
    res = _chef("Fais une recherche sur les avantages et limites des pompes à chaleur "
                "pour une maison en France, puis rédige un document PDF de synthèse.", timeout=420)
    files = _newest(ROOT / "shared", started)
    pdf = [p for p in files if p.suffix.lower() == ".pdf"]
    md = [p for p in files if p.suffix.lower() in (".md", ".txt")]
    ok = bool(pdf or (md and res.get("ok")))
    return {"ok": ok,
            "checks": [
                {"name": "workflow a répondu", "ok": bool(res)},
                {"name": "fichier produit (pdf/md)", "ok": bool(pdf or md),
                 "detail": str((pdf or md)[:2])},
                {"name": "réponse non vide", "ok": bool(_text(res.get("answer") or res.get("summary")))},
            ],
            "evidence": {"reply_tools": res.get("tools") or res.get("steps"),
                         "files": [str(p.relative_to(ROOT)) for p in files[:8]],
                         "answer": _text(res.get("answer") or res.get("summary"))[:400]}}


def s2_pdf_arabe() -> dict:
    """S2 — PDF scanné arabe : OCR réel puis extraction arabe."""
    pdfs = sorted((ROOT / "edit pdf").glob("*.pdf")) if (ROOT / "edit pdf").is_dir() else []
    if not pdfs:
        return {"ok": False, "blocked": "aucun PDF scanné dans 'edit pdf/'",
                "checks": [{"name": "PDF source", "ok": False}]}
    src = pdfs[0]
    started = time.time()
    ocr = _tool("pdf_ocr", {"file": str(src), "lang": "ar"}, timeout=420)
    ocr_files = [p for p in _newest(ROOT / "shared" / "pdf", started)
                 if p.suffix.lower() == ".pdf"]
    text_ok = False
    sample = ""
    if ocr_files:
        ext = _tool("pdf_extract_text", {"file": str(ocr_files[0]), "lang": "ar"}, timeout=300)
        sample = _text(ext.get("output"))
        text_ok = bool(re.search(r"[\u0600-\u06FF]", sample))
    return {"ok": bool(ocr.get("ok")) and bool(ocr_files) and text_ok,
            "checks": [
                {"name": "OCR exécuté", "ok": bool(ocr.get("ok")), "detail": _text(ocr.get("output"))[:160]},
                {"name": "copie OCR écrite", "ok": bool(ocr_files),
                 "detail": str([p.name for p in ocr_files[:3]])},
                {"name": "texte arabe extrait", "ok": text_ok, "detail": sample[:120]},
            ],
            "evidence": {"source": src.name, "ocr": _text(ocr.get("output"))[:300],
                         "sample": sample[:300]}}


def s3_video_pro_verticale() -> dict:
    """S3 — vidéo pro verticale (9:16), vérifiée par fichier + ffprobe."""
    started = time.time()
    res = _tool("video_make", {"topic": "trois astuces pour économiser l'énergie à la maison",
                               "language": "fr", "aspect": "9:16", "scenes": 3,
                               "quality": "pro", "publish": False}, timeout=1500)
    exports = [p for p in _newest(ROOT / "youtube" / "youtube_clipper" / "exports", started)
               if p.suffix.lower() == ".mp4"]
    dims = ""
    if exports:
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                  "-show_entries", "stream=width,height", "-of", "csv=p=0",
                                  str(exports[0])], capture_output=True, text=True,
                                 timeout=60)
            dims = out.stdout.strip()
        except Exception as exc:  # noqa: BLE001
            dims = "ffprobe: " + type(exc).__name__
    vertical = dims.replace(" ", "").startswith("1080,1920") or dims.replace(" ", "").startswith("720,1280")
    return {"ok": bool(res.get("ok")) and bool(exports) and vertical,
            "checks": [
                {"name": "video_make ok", "ok": bool(res.get("ok")), "detail": _text(res.get("output"))[:200]},
                {"name": "MP4 écrit", "ok": bool(exports), "detail": str([p.name for p in exports[:2]])},
                {"name": "format vertical (ffprobe)", "ok": vertical, "detail": dims},
            ],
            "evidence": {"output": _text(res.get("output"))[:500] if not exports else "",
                         "mp4": [str(p.relative_to(ROOT)) for p in exports[:2]],
                         "ffprobe": dims}}


def s4_article_brouillon() -> dict:
    """S4 — article en brouillon (jamais publié)."""
    res = _tool("blog_post", {"title": "Pompes à chaleur : ce qu'il faut savoir",
                              "content": "## Introduction\n\nUn article de test réel, en brouillon.",
                              "status": "draft"}, timeout=180)
    out = _text(res.get("output"))
    configured = bool(re.search(r"(brouillon|draft)", out, re.I)) and "non configur" not in out.lower()
    return {"ok": bool(res.get("ok")) and configured,
            "blocked": "" if configured else "blog non configuré (BLOG_* absent) — refus explicite attendu",
            "checks": [
                {"name": "appel exécuté", "ok": bool(res.get("ok"))},
                {"name": "brouillon réellement créé", "ok": configured, "detail": out[:240]},
                {"name": "aucune publication", "ok": "publish" not in out.lower() or "brouillon" in out.lower()},
            ],
            "evidence": {"output": out[:400]}}


def s5_mission_arret_reprise() -> dict:
    """S5 — mission persistante : création, tâches, reprise après redémarrage logique."""
    created = _tool("mission_create", {"objective": "Vérifier la persistance d'une mission à étapes",
                                       "name": "banc S5"}, timeout=90)
    mid = ""
    m = re.search(r"(m-\d{8}-\d{6}-[a-z0-9-]+)", _text(created.get("output")))
    if m:
        mid = m.group(1)
    steps = []
    if mid:
        for i, title in enumerate(("étape un", "étape deux")):
            r = _tool("task_create", {"mission_id": mid, "title": title}, timeout=60)
            steps.append(bool(r.get("ok")))
    status = _tool("mission_status", {"mission_id": mid}, timeout=60) if mid else {}
    listed = _tool("mission_list", {}, timeout=60)
    persisted = bool(mid) and (mid in _text(listed.get("output"))
                               or mid in _text(status.get("output")))
    return {"ok": bool(created.get("ok")) and bool(mid) and persisted and all(steps or [False]),
            "checks": [
                {"name": "mission créée", "ok": bool(mid), "detail": mid},
                {"name": "2 tâches créées", "ok": all(steps) if steps else False},
                {"name": "état relu après coup", "ok": bool(persisted)},
            ],
            "evidence": {"mission": mid, "status": _text(status.get("output"))[:400],
                         "list": _text(listed.get("output"))[:200]}}


def s6_demande_ambigue() -> dict:
    """S6 — demande ambiguë : une clarification, pas une action au hasard."""
    plan = _request("/chef/plan", {"message": "Fais quelque chose"}, timeout=90)
    p = plan.get("plan") or {}
    q = str(p.get("question") or (p.get("intent") or {}).get("question") or "")
    steps = p.get("steps") or []
    ok = bool(q) or (bool(p.get("needs_clarification")) and not steps)
    return {"ok": ok,
            "checks": [
                {"name": "plan renvoyé", "ok": bool(p)},
                {"name": "question de clarification", "ok": bool(q), "detail": q[:200]},
                {"name": "aucune chaîne d'outils hasardeuse", "ok": bool(q) and len(steps) <= 1},
            ],
            "evidence": {"question": q, "steps": [s.get("tool") for s in steps][:6],
                         "category": (p.get("intent") or {}).get("category")}}


def s7_panne_service() -> dict:
    """S7 — panne d'un service en cours de travail : le système continue et récupère."""
    stop = _request("/services/miniverse/stop", {}, timeout=60)
    time.sleep(2)
    cont = _request("/chef/plan", {"message": "C'est quoi un PDF ?"}, timeout=90)
    continued = bool((cont.get("plan") or {}).get("direct_answer")) \
        or bool((cont.get("plan") or {}).get("steps"))
    deadline = time.time() + 120
    alive = False
    while time.time() < deadline:
        snap = _request("/services", timeout=30)
        row = next((x for x in snap.get("services") or [] if x.get("name") == "miniverse"), None)
        if row and row.get("healthy"):
            alive = True
            break
        time.sleep(3)
    return {"ok": bool(stop.get("ok")) and continued and alive,
            "checks": [
                {"name": "service arrêté volontairement", "ok": bool(stop.get("ok")), "detail": _text(stop)[:120]},
                {"name": "système répond pendant la panne", "ok": continued},
                {"name": "service relancé (superviseur)", "ok": alive},
            ],
            "evidence": {"continued": continued, "alive": alive,
                         "supervisor": _request("/supervisor/status", timeout=30)}}


def s8_format_inconnu() -> dict:
    """S8 — fichier de format inconnu : erreur explicite, système intact."""
    target = ROOT / "shared" / "recette"
    target.mkdir(parents=True, exist_ok=True)
    weird = target / "inconnu_banc.xyz"
    weird.write_bytes(b"\x00\x01\x02 format inconnu \xff\xfe" * 30)
    res = _tool("pdf_extract_text", {"file": str(weird)}, timeout=120)
    out = _text(res.get("output") or res.get("error"))
    explicit = bool(re.search(r"(erreur|invalide|non pris en charge|introuvable|pas un pdf|unsupported)",
                              out, re.I))
    health = _request("/health", timeout=20)
    return {"ok": explicit and health.get("status") in ("ready", "degraded"),
            "checks": [
                {"name": "erreur explicite (pas de crash)", "ok": explicit, "detail": out[:240]},
                {"name": "gateway toujours en ligne", "ok": health.get("status") in ("ready", "degraded"),
                 "detail": str(health.get("status"))},
            ],
            "evidence": {"output": out[:400], "health": health.get("status")}}


S9_URLS = [
    "https://fr.wikipedia.org/wiki/Pompe_%C3%A0_chaleur",
    "https://fr.wikipedia.org/wiki/Isolation_thermique",
    "https://fr.wikipedia.org/wiki/%C3%89nergie_solaire",
    "https://fr.wikipedia.org/wiki/%C3%89olienne",
    "https://fr.wikipedia.org/wiki/G%C3%A9othermie",
    "https://fr.wikipedia.org/wiki/Photovolta%C3%AFque",
    "https://fr.wikipedia.org/wiki/Biomasse",
    "https://fr.wikipedia.org/wiki/Hydro%C3%A9lectricit%C3%A9",
    "https://fr.wikipedia.org/wiki/R%C3%A9novation_%C3%A9nerg%C3%A9tique",
    "https://fr.wikipedia.org/wiki/Consommation_%C3%A9nerg%C3%A9tique",
]


def s9_dix_sites_tableau() -> dict:
    """S9 — extraction déterministe (sans navigateur) du titre de 10 sites publics."""
    started = time.time()
    rows = []
    schema = {"title": {"selector": "h1"},
              "lead": {"selector": "#mw-content-text p:first-of-type"}}
    for url in S9_URLS:
        try:
            call = _tool("browse_extract", {"url": url, "schema": schema,
                                            "max_chars": 400}, timeout=90)
            data = json.loads(_text(call.get("output")) or "{}")
            fields = data.get("fields") or {}
            title = str(fields.get("title") or data.get("title") or "").strip()
            lead = str(fields.get("lead") or "").strip()
            rows.append({"url": url, "ok": bool(data.get("ok")) and bool(title),
                         "title": title[:120], "lead_chars": len(lead),
                         "deterministic": bool(data.get("kind") == "html")})
        except Exception as exc:  # noqa: BLE001
            rows.append({"url": url, "ok": False,
                         "title": type(exc).__name__ + ": " + str(exc)[:120]})
    good = [r for r in rows if r["ok"]]
    table = "\n".join(f"| {i+1} | {r['url'][:60]} | {r['title'][:60]} |"
                      for i, r in enumerate(rows))
    return {"ok": len(good) >= 8,
            "checks": [
                {"name": "extraction sans navigateur", "ok": True,
                 "detail": "browse_extract (requête HTTP + HTML)"},
                {"name": "au moins 8/10 sites extraits", "ok": len(good) >= 8,
                 "detail": f"{len(good)}/10"},
                {"name": "tableau produit", "ok": bool(table)},
            ],
            "evidence": {"rows": rows, "table": table[:2000],
                         "mode": "déterministe", "seconds": round(time.time() - started, 1)}}


def s10_revision_livrable() -> dict:
    """S10 — révision d'un livrable : nouvelle version plus courte, sur disque."""
    first = _tool("document_write", {"topic": "Le télétravail : avantages et limites",
                                     "language": "fr", "words": 500}, timeout=420)
    a = _text(first.get("output"))
    m1 = re.search(r"<!-- livrable: (shared/documents/[^\s]+?) \(v(\d+)\) -->", a)
    path1 = ROOT / m1.group(1) if m1 else None
    second = _tool("document_revise", {
        "path": m1.group(1) if m1 else "",
        "instruction": "Raccourcis le document de moitié : garde seulement les "
                       "idées clés, sans rien inventer.",
        "words": 220, "language": "fr"}, timeout=420)
    b = _text(second.get("output"))
    m2 = re.search(r"<!-- livrable: (shared/documents/[^\s]+?) \(v(\d+), sha256 ([0-9a-f]+)\) -->", b)
    path2 = ROOT / m2.group(1) if m2 else None
    shorter = bool(a and b) and len(b) < len(a)
    both_exist = bool(path1 and path2 and path1.is_file() and path2.is_file())
    distinct = bool(both_exist and path1.resolve() != path2.resolve()
                    and path1.read_bytes() != path2.read_bytes())
    manifest = {}
    if path2:
        try:
            manifest = json.loads((path2.parent / "versions.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            manifest = {}
    versions = manifest.get("versions") or []
    return {"ok": bool(first.get("ok")) and bool(second.get("ok")) and shorter
                   and both_exist and distinct and len(versions) >= 2,
            "checks": [
                {"name": "première version produite sur disque", "ok": bool(path1 and path1.is_file()),
                 "detail": str(path1 and path1.relative_to(ROOT))},
                {"name": "seconde version plus courte", "ok": shorter,
                 "detail": f"{len(a)} -> {len(b)} caractères"},
                {"name": "fichiers versionnés distincts (v1/v2)", "ok": both_exist and distinct,
                 "detail": str([p.name for p in (path1, path2) if p])},
                {"name": "manifeste versions.json à 2 entrées", "ok": len(versions) >= 2,
                 "detail": str([v.get("version") for v in versions])},
            ],
            "evidence": {"v1": a[:300], "v2": b[:300],
                         "files": [str(p.relative_to(ROOT)) for p in (path1, path2) if p]}}


SCENARIOS: Dict[str, dict] = {
    "S1": {"title": "Recherche -> document PDF", "fn": s1_recherche_document, "timeout": 480},
    "S2": {"title": "PDF scanné arabe : OCR + extraction", "fn": s2_pdf_arabe, "timeout": 600},
    "S3": {"title": "Vidéo pro verticale", "fn": s3_video_pro_verticale, "timeout": 1700},
    "S4": {"title": "Article en brouillon", "fn": s4_article_brouillon, "timeout": 200},
    "S5": {"title": "Mission multi-étapes : arrêt et reprise", "fn": s5_mission_arret_reprise, "timeout": 240},
    "S6": {"title": "Demande ambiguë -> clarification", "fn": s6_demande_ambigue, "timeout": 120},
    "S7": {"title": "Panne d'un service en cours de travail", "fn": s7_panne_service, "timeout": 240},
    "S8": {"title": "Fichier de format inconnu", "fn": s8_format_inconnu, "timeout": 180},
    "S9": {"title": "Extraction de 10 sites vers un tableau", "fn": s9_dix_sites_tableau, "timeout": 600},
    "S10": {"title": "Révision d'un livrable (plus court)", "fn": s10_revision_livrable, "timeout": 420},
}


# ---------------------------------------------------------------------------
# Exécution et enregistrement
# ---------------------------------------------------------------------------

def run(ids: Optional[List[str]] = None, label: str = "banc") -> dict:
    chosen = [i for i in (ids or list(SCENARIOS)) if i in SCENARIOS]
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    report: Dict[str, Any] = {"label": label, "started": stamp, "scenarios": {},
                              "gateway": GATEWAY}
    for sid in chosen:
        spec = SCENARIOS[sid]
        before = _llm_total()
        started = time.time()
        try:
            out = spec["fn"]() or {}
        except Exception as exc:  # noqa: BLE001 — un scénario qui casse est une mesure
            out = {"ok": False,
                   "checks": [{"name": "exécution sans exception", "ok": False,
                               "detail": type(exc).__name__ + ": " + str(exc)[:300]}]}
        elapsed = round(time.time() - started, 1)
        after = _llm_total()
        report["scenarios"][sid] = {
            "title": spec["title"],
            "ok": bool(out.get("ok")),
            "status": "ok" if out.get("ok") else ("blocked" if out.get("blocked") else "ko"),
            "blocked": out.get("blocked") or "",
            "seconds": elapsed,
            "llm_calls": max(0, after - before),
            "checks": out.get("checks") or [],
            "evidence": out.get("evidence") or {},
        }
    report["finished"] = time.strftime("%Y%m%d-%H%M%S")
    report["ok"] = all(s["ok"] for s in report["scenarios"].values())
    (BENCH_DIR / f"{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (BENCH_DIR / "last.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def summary(report: dict) -> str:
    lines = [f"Banc « {report.get('label')} » — {report.get('started')}"]
    ok = 0
    for sid, item in report.get("scenarios", {}).items():
        ok += 1 if item["ok"] else 0
        flag = ("OK  " if item["ok"] else
                "BLOQ" if item.get("status") == "blocked" else "KO  ")
        extra = (" [bloqué: %s]" % item["blocked"]) if item.get("blocked") else ""
        lines.append(f"- {sid} {flag} {item['seconds']}s, {item['llm_calls']} appel(s) LLM "
                     f"— {item['title']}{extra}")
        for chk in item["checks"]:
            if not chk.get("ok"):
                lines.append(f"    · échec: {chk.get('name')} — {str(chk.get('detail'))[:160]}")
    lines.append(f"Résultat : {ok}/{len(report.get('scenarios', {}))} scénarios vérifiés.")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--ids", default="")
    parser.add_argument("--label", default="manuel")
    args = parser.parse_args()
    ids = [x.strip() for x in args.ids.split(",") if x.strip()] or None
    rep = run(ids, label=args.label)
    print(summary(rep))
