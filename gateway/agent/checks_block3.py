# -*- coding: utf-8 -*-
"""Auto-vérifications du bloc 3 (présélection FTS5+embeddings, régression)."""
from __future__ import annotations

import time
from typing import Any, Dict

from gateway.agent import selfcheck, tool_index, routing_cases


def _check_tool_preselect() -> dict:
    started = time.time()
    built = tool_index.build()
    probes = {
        "fr": ("Fais une vidéo verticale sur le café", ["video_make", "video_pipeline"]),
        "en": ("Extract the Arabic text from this scanned PDF", ["pdf_ocr", "pdf_extract_text"]),
        "ar": ("ابحث عن مصادر حول الطاقة الشمسية", ["web_search", "deep_research"]),
    }
    results = {}
    hits = 0
    for lang, (query, expect) in probes.items():
        found = tool_index.search(query, limit=8)
        top = list(found.get("candidates") or [])
        hit = bool(set(top) & set(expect))
        hits += 1 if hit else 0
        results[lang] = {"top": top[:5], "hit": hit,
                         "embeddings": found.get("embeddings")}
    ok = hits == len(probes) and int(built.get("tools") or 0) > 0
    total_vectors = int((tool_index.stats().get("with_embeddings") or 0))
    return {"ok": ok,
            "detail": ("%d/%d requêtes FR/EN/AR trouvent l'outil attendu dans le top 8 ; "
                       "%s outils indexés, %s vecteurs au total (%s ajoutés ce passage)"
                       % (hits, len(probes), built.get("tools"), total_vectors,
                          built.get("embeddings"))),
            "evidence": {"build": built, "probes": results,
                         "seconds": round(time.time() - started, 2)}}


def _check_routing_replay() -> dict:
    result = routing_cases.replay(limit=8)
    rate = float(result.get("preselect_rate") or 0)
    plan_rate = float(result.get("plan_rate") or 0)
    ok = rate >= 0.85
    failures = [r["id"] for r in result["cases"] if not r["preselect_ok"]]
    return {"ok": ok,
            "detail": ("présélection %d/%d (%.0f%%), plan %d/%d (%.0f%%)%s"
                       % (result["preselect"], result["total"], rate * 100,
                          result["plan"], result["total"], plan_rate * 100,
                          (" ; échecs: " + ", ".join(failures[:6])) if failures else "")),
            "evidence": {"preselect_rate": rate, "plan_rate": plan_rate,
                         "failures": failures}}


selfcheck.register("tool_preselect", "Présélection d'outils FTS5 + embeddings",
                   _check_tool_preselect,
                   usage="POST /tools/preselect {query} ; POST /tools/index pour réindexer ; "
                         "GET /tools/index pour l'état.",
                   timeout_s=300.0)
selfcheck.register("routing_replay", "Rejeu des demandes de référence (FR/EN/AR)",
                   _check_routing_replay,
                   usage="GET /routing/replay ; gateway/agent/routing_cases.py pour ajouter un cas.",
                   timeout_s=300.0)
