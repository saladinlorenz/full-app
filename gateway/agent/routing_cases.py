# -*- coding: utf-8 -*-
"""Cas de régression du routage (FR / EN / AR).

Chaque cas dit ce qu'un utilisateur demanderait et quels outils sont
acceptables. Le rejeu est **déterministe** (aucun LLM) : il mesure deux choses :

- ``preselect`` : l'outil attendu figure-t-il dans les 8 premiers de
  ``tool_index.search`` (FTS5 + embeddings) ?
- ``plan`` : le planificateur le place-t-il dans son workflow ?

Un cas échoue franchement si aucun outil attendu n'apparaît. Aucun cas n'est
« assoupli » pour faire passer le score.
"""
from __future__ import annotations

from typing import Any, Dict, List

CASES: List[Dict[str, Any]] = [
    {"id": "fr-video", "message": "Fais une vidéo verticale de 30 secondes sur le café",
     "expect": ["video_make", "video_pipeline", "video_render", "video_faceless",
                "video_produce"]},
    {"id": "en-video", "message": "Make a vertical video about coffee for TikTok",
     "expect": ["video_make", "video_pipeline", "video_render", "video_faceless",
                "video_produce"]},
    {"id": "ar-video", "message": "اصنع فيديو عمودي عن القهوة",
     "expect": ["video_make", "video_pipeline", "video_render", "video_faceless",
                "video_produce"]},
    {"id": "fr-pdf", "message": "Transforme ce texte en PDF propre",
     "expect": ["pdf_export", "document_write"]},
    {"id": "fr-ocr", "message": "OCR ce PDF scanné en arabe",
     "expect": ["pdf_ocr", "pdf_extract_text"]},
    {"id": "en-ocr", "message": "Extract the Arabic text from this scanned PDF",
     "expect": ["pdf_ocr", "pdf_extract_text"]},
    {"id": "fr-recherche", "message": "Cherche des sources fiables sur les pompes à chaleur",
     "expect": ["web_search", "deep_research", "page_extract"]},
    {"id": "fr-actualite", "message": "Quelles sont les dernières nouvelles sur l'IA ?",
     "expect": ["news_search", "web_search"]},
    {"id": "fr-enquete", "message": "Fais une enquête approfondie sur cette entreprise",
     "expect": ["deep_research", "web_search"]},
    {"id": "fr-blog", "message": "Écris un article de blog sur le télétravail",
     "expect": ["blog_post", "document_write"]},
    {"id": "fr-revenu", "message": "Combien ai-je encaissé ce mois-ci ?",
     "expect": ["revenue_report", "revenue_status", "revenue_record"]},
    {"id": "fr-missions", "message": "Trouve des missions freelance dans le design",
     "expect": ["opportunity_scan", "opportunity_add", "opportunity_list"]},
    {"id": "fr-services", "message": "Quels services sont en panne ?",
     "expect": ["services_status", "supervisor_status", "system_status"]},
    {"id": "fr-capacites", "message": "Que peux-tu faire maintenant ?",
     "expect": ["self_model", "capability_search"]},
    {"id": "fr-revision", "message": "Raccourcis mon document de moitié",
     "expect": ["document_revise", "document_write"]},
    {"id": "fr-social", "message": "Planifie un post Instagram pour demain",
     "expect": ["social_schedule", "social_status"]},
    {"id": "en-social", "message": "Schedule a LinkedIn post for tomorrow",
     "expect": ["social_schedule", "social_status"]},
    {"id": "fr-liste-sites", "message": "Extrais le titre de ces 10 sites dans un tableau",
     "expect": ["browse_extract", "web_search", "browser_navigate", "browser_get_text",
                "browser_get_url", "page_extract"]},
    {"id": "ar-recherche", "message": "ابحث عن مصادر حول الطاقة الشمسية",
     "expect": ["web_search", "deep_research"]},
    {"id": "fr-transcription", "message": "Transcris cet audio en texte",
     "expect": ["transcribe"]},
]


def replay(limit: int = 8) -> Dict[str, Any]:
    """Rejoue tous les cas sans LLM et renvoie les mesures réelles."""
    from gateway.agent import planner, tool_index

    rows = []
    for case in CASES:
        message = str(case["message"])
        expect = [str(x) for x in case.get("expect") or []]
        idx = tool_index.search(message, limit=limit)
        candidates = list(idx.get("candidates") or [])
        preselect_hit = bool(set(candidates) & set(expect))
        plan_hit = False
        steps: List[str] = []
        try:
            plan = planner.plan(message, [], {})
            steps = [str((s or {}).get("tool") or "") for s in (plan.get("steps") or [])]
            plan_hit = bool(set(steps) & set(expect))
        except Exception as exc:  # noqa: BLE001
            steps = ["erreur: " + type(exc).__name__]
        rows.append({"id": case["id"], "preselect_ok": preselect_hit,
                     "plan_ok": plan_hit, "candidates": candidates[:limit],
                     "steps": steps})
    total = len(rows) or 1
    pre = sum(1 for r in rows if r["preselect_ok"])
    pla = sum(1 for r in rows if r["plan_ok"])
    return {"ok": True, "cases": rows, "preselect": pre, "plan": pla, "total": total,
            "preselect_rate": round(pre / total, 3), "plan_rate": round(pla / total, 3)}
