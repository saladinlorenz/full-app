# -*- coding: utf-8 -*-
"""DirectorAgent — façade de décision au-dessus du planificateur unique.

Il ne décide plus d'une liste d'outils à la main : le plan (capacités réelles,
dépendances, arguments) vient de `gateway.agent.planner`. DirectorAgent y ajoute
le catalogue vidéo réel, le titre/objectif lisible et la forme TaskFlow.
"""
from __future__ import annotations

from typing import Any, Dict, List

from gateway.agent.intent import _build_task, _detect_style, intent_to_taskflow

VIDEO_CATALOGUE: List[Dict[str, Any]] = [
    {"key": "video_h", "label": "Horizontale (16:9)", "description": "Classique pour présentations, YouTube, formations."},
    {"key": "video_v", "label": "Verticale (9:16)", "description": "Stories, TikTok, Reels, mobile."},
    {"key": "video_hd", "label": "Full HD (1920x1080)", "description": "Haute résolution horizontale."},
    {"key": "video_4k", "label": "4K (3840x2160)", "description": "Professionnel, grande échelle."},
]


def directions_artistiques(limit: int = 12) -> Dict[str, Any]:
    """Catalogue réel des directions artistiques rendables par le studio."""
    try:
        from gateway import video_studio as vs
    except ImportError:
        import video_studio as vs  # type: ignore
    try:
        data = vs.styles_list(limit=limit)
        return {"ok": True, "styles": data.get("styles") or [],
                "total": data.get("total_catalogue"), "note": ""}
    except Exception as exc:  # noqa: BLE001 — on rapporte, on n'invente rien
        return {"ok": False, "styles": [], "total": 0,
                "note": f"Studio vidéo injoignable ({type(exc).__name__}) : pas de catalogue de styles."}


def _déterminer_style(user_msg: str) -> Dict[str, Any]:
    det = _detect_style(user_msg)
    style = det.get("style") if det.get("style") in (
        "texte", "voix", "video_h", "video_v", "code", "recherche", "autre") else "autre"
    return {"style": style, "question": det.get("question", ""),
            "confidence": det.get("confidence", 0.0)}


def _style_vers_titre(style: str) -> str:
    return {
        "code": "Génération de code",
        "recherche": "Recherche d'information",
        "voix": "Production audio (TTS)",
        "video_h": "Vidéo horizontale",
        "video_v": "Vidéo verticale",
        "autre": "Projet personnalisé",
        "texte": "Rédaction / document",
    }.get(style, "Tâche")


def _style_vers_conférence(style: str) -> str:
    return {
        "code": "Le code sera généré et exécuté par l'agent de code.",
        "recherche": "Les informations seront recherchées, recoupées et résumées.",
        "voix": "La parole sera synthétisée par le studio.",
        "video_h": "Une vidéo horizontale sera produite par le studio.",
        "video_v": "Une vidéo verticale sera produite par le studio.",
        "autre": "La demande sera exécutée par les capacités réelles du système.",
        "texte": "Un document structuré sera produit.",
    }.get(style, "La tâche sera exécutée.")


def _catalogue_vidéo_en_ligne() -> str:
    lignes = ["Formats vidéo :"]
    for v in VIDEO_CATALOGUE:
        lignes.append(f"  • {v['key']} : {v['label']} — {v['description']}")
    da = directions_artistiques()
    if da["ok"] and da["styles"]:
        lignes.append(f"Directions artistiques rendables ({da['total']} au catalogue, exemples) :")
        for s in da["styles"]:
            lignes.append(f"  • {s['id']} : {s['name']} — {s['category']} ({s['fidelity']})")
        lignes.append("  -> video_style_apply pour créer au style, video_style_change pour redessiner.")
    else:
        lignes.append("Directions artistiques : " + da["note"])
    return "\n".join(lignes)


def _construire_workflow(style: str, question: str, user_msg: str) -> Dict[str, Any]:
    task = _build_task(user_msg)
    if question:
        task.update({"style": style, "question": question,
                     "titre": (user_msg or "Tâche")[:80],
                     "objectif": (user_msg or "À définir")[:120],
                     "style_confidence": 0.5})
        return task

    task["style"] = style
    task["titre"] = str(task.get("titre") or _style_vers_titre(style))[:100]
    task["objectif"] = str(task.get("objectif") or _style_vers_conférence(style))[:200]
    task["taskflow_task"] = intent_to_taskflow(task)
    if style in ("video_h", "video_v"):
        task["titre_catalogue_vidéo"] = _catalogue_vidéo_en_ligne()
        task["directions_artistiques"] = directions_artistiques()
        task["proposer_choix_style"] = True
    else:
        task["titre_catalogue_vidéo"] = ""
        task["directions_artistiques"] = {"ok": True, "styles": [], "total": 0, "note": ""}
        task["proposer_choix_style"] = False
    return task


def diriger(user_msg: str) -> Dict[str, Any]:
    """Décide de tout à partir du message utilisateur, via le plan réel."""
    det = _déterminer_style(user_msg)
    return _construire_workflow(det["style"], det.get("question", ""), user_msg)


if __name__ == "__main__":
    import json
    import sys
    message = " ".join(sys.argv[1:]) or "Que veux-tu comme tâche ?"
    print(json.dumps(diriger(message), ensure_ascii=False, indent=2))
