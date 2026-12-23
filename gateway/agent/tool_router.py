# -*- coding: utf-8 -*-
"""Routeur d'outils par tâche : réduire le bruit pour les petits modèles.

Le registre complet (69 outils) et même le sous-ensemble « core » (22) restent
trop larges pour un 0.6B. On classe la tâche par mots-clés (FR/EN) et on ne
présente que le groupe utile + les outils transverses. En cas de doute on
retombe sur le sous-ensemble « agent » complet : aucune perte de capacité.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable

GROUPS = ("video", "books", "document", "social", "revenue", "research", "code", "rigor",
          "memory", "missions", "system", "files")

_PATTERNS = {
    "books": [r"\blivres?\b", r"\be[- ]?books?\b", r"\bromans?\b", r"\bchapitres?\b",
              r"\bbookshelf\b", r"\bnovel\b", r"\bكتاب\b"],
    "video": [r"\bvideo", r"\bvidéo", r"\brendu", r"\brender", r"\bremotion",
              r"\bmontage", r"\bclip", r"\bmp4", r"\bfilm", r"\bsous[- ]?titre",
              r"\btiktok", r"\bshort", r"\btts", r"\bvoix off", r"\bmotion"],
    "document": [r"\bpdf", r"\bocr", r"\bdocument", r"\bscan", r"\bfusion",
                 r"\bfusionner", r"\bextrait", r"\btexte", r"\bpage"],
    "social": [r"\blinkedin", r"\btwitter", r"\binstagram", r"\bfacebook",
               r"\bpost", r"\bpublie", r"\bpublier", r"\bbrouillon", r"\bsocial"],
    "revenue": [r"\bargent", r"\brevenu", r"\bgagn", r"\bfreelance", r"\bclient",
                r"\bopportunit", r"\bproposition", r"\bdevis", r"\bencaiss",
                r"\bfactur", r"\bblog", r"\barticle", r"\bwordpress", r"\bghost",
                r"\bportfolio", r"\bmonétis", r"\bmonetis", r"\bmission pay",
                r"\brémunér", r"\bremuner", r"\bvente", r"\baffili"],
    "research": [r"\brecherche", r"\benquête", r"\benquete", r"\bsource", r"\bweb",
                 r"\bactualité", r"\bactualite", r"\bveille", r"\bosint",
                 r"\bdeep[ _-]?research", r"\bétude", r"\betude"],
    "code": [r"\bcode", r"\bscript", r"\bfichier", r"\bsite", r"\bhtml", r"\bcss",
             r"\bjavascript", r"\bpython", r"\bbug", r"\bprogramme", r"\bapi",
             r"\bmodule", r"\bfonction"],
    "rigor": [r"\bapprobation", r"\baudit", r"\bmétrique", r"\bmetrique",
              r"\bexpérience", r"\bexperience", r"\bplaybook", r"\bconformité"],
    # Groupes locaux : sans eux, un petit modèle reçoit les 22 outils « core »
    # même pour une simple écriture mémoire ou un statut de mission.
    "memory": [r"\bmémoire", r"\bmemoire", r"\bsouvenir", r"\bconsolid",
               r"\bplaybook", r"\bmemory", r"\bfait durable"],
    "missions": [r"\bmission", r"\btâche", r"\btache", r"\bplan", r"\bcycle",
                 r"\bobjectif", r"\bautonom", r"\bapprobation",
                 r"\bexpérience", r"\bexperience", r"\bbesoin", r"\bmétrique",
                 r"\bmetrique", r"\baudit", r"\bjalon", r"\bpriorit"],
    "system": [r"\bcapacité", r"\bcapacite", r"\bquota", r"\bclé", r"\bcle",
               r"\bsanté", r"\bsante", r"\bservice", r"\bmodèle", r"\bmodele",
               r"\bfreellm", r"\bcooldown"],
    "files": [r"\bfichier", r"\bfichiers", r"\bdossier", r"\bdossiers",
              r"\brépertoire", r"\brepertoire"],
}

_COMPILED = {g: [re.compile(p, re.IGNORECASE) for p in pats]
             for g, pats in _PATTERNS.items()}


def _norm(text: str) -> str:
    value = unicodedata.normalize("NFKD", str(text or "")).lower()
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def classify(text: str, max_groups: int = 2) -> list[str]:
    """Groupes pertinents, du plus spécifique au plus général."""
    norm = _norm(text)
    scored: list[tuple[int, int, str]] = []
    for order, group in enumerate(GROUPS):
        hits = sum(1 for pat in _COMPILED[group] if pat.search(norm))
        if hits:
            scored.append((hits, -order, group))
    scored.sort(reverse=True)
    return [g for _, _, g in scored[:max(1, int(max_groups))]]


def describe(groups: Iterable[str]) -> str:
    return ", ".join(groups) if groups else "général"
