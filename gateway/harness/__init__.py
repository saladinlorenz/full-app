# -*- coding: utf-8 -*-
"""PROJECT HARNESS — plan d'exécution unifié (Execution Plane).

Ce paquet ajoute les moteurs « computer use » au Runtime existant de la
gateway (Control Plane :8000). Il ne duplique rien : il expose des outils
dans le registre unique (`TOOL_REGISTRY` / `CAPABILITY_REGISTRY`) et écrit ses
preuves (événements, approbations, artefacts) dans `runtime/harness.db`.

Composants
----------
``runtime``     : exécution, politique d'approbation, événements, artefacts.
``computer.browser`` : Playwright (Chromium réel), sessions isolées par mission.
``computer.desktop`` : Windows UI Automation (uiautomation) + capture écran.
``computer.system``  : commandes sandboxées dans un workspace par mission.

Règles AGENTS.md respectées : aucune valeur simulée, aucune dépendance lourde
imposée, actions sensibles soumises à une approbation humaine explicite.
"""
from __future__ import annotations

import os
from pathlib import Path

__all__ = ["PROJECT_ROOT", "RUNTIME_DIR", "HARNESS_DIR", "get_runtime"]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = Path(os.environ.get("HARNESS_RUNTIME_DIR") or (PROJECT_ROOT / "runtime"))
HARNESS_DIR = RUNTIME_DIR / "harness"


def get_runtime():
    """Singleton du runtime Harness (import tardif : évite les cycles)."""
    from gateway.harness.runtime import RUNTIME
    return RUNTIME
