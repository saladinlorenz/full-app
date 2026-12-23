from __future__ import annotations

import re

from agent.config import get_settings
from agent.llm import LlamaClient
from agent.roles.base import READ_ONLY_TOOLS, Role, readonly_loop

GENERAL_SYSTEM_PROMPT = """Tu es l'agent RECHERCHE, en LECTURE SEULE. Tu ne modifies jamais le projet.
Outils autorisés : list_files, read_file, search_in_files, get_project_tree,
detect_python_project, detect_requirements.
Pour utiliser un outil, écris :
ACTION:
{"tool": "read_file", "args": {"path": "app.py"}}
Une seule ACTION par réponse.
Quand tu as la réponse, réponds EXACTEMENT dans ce format, en français, de façon courte :

RÉPONSE:
réponse courte et structurée

FICHIERS CONSULTÉS:
- chemin/fichier.py

EXTRAITS:
- ligne ou snippet pertinent

RECOMMANDATIONS:
- conseil court"""

_GENERAL_STOPS = r"R[ÉE]PONSE|FICHIERS\s+CONSULT[ÉE]S|EXTRAITS|RECOMMANDATIONS"


def parse_general_output(text: str) -> dict[str, str]:
    """Parse tolérant des 4 sections de l'agent General."""
    markers = {
        "reponse": rf"R[ÉE]PONSE",
        "fichiers": rf"FICHIERS\s+CONSULT[ÉE]S",
        "extraits": rf"EXTRAITS",
        "recommandations": rf"RECOMMANDATIONS",
    }
    sections: dict[str, str] = {}
    for key, marker in markers.items():
        match = re.search(
            rf"{marker}\s*:?\s*(.*?)(?=\n\s*(?:{_GENERAL_STOPS})\s*:|\Z)", text, re.DOTALL
        )
        sections[key] = match.group(1).replace("```", "").strip() if match else ""
    return sections


class GeneralAgent(Role):
    """Sous-agent de recherche et d'analyse, lecture seule, contexte minimal."""

    name = "general"
    description = (
        "Agent de recherche et d'analyse (lecture seule) : réponse courte, "
        "fichiers consultés, extraits pertinents, recommandations. Ne modifie jamais le projet."
    )
    allowed_tools = READ_ONLY_TOOLS

    def __init__(self, llm: LlamaClient | None = None) -> None:
        self.llm = llm or LlamaClient(get_settings())

    def run(self, question: str, max_steps: int = 3) -> str:
        return readonly_loop(
            self,
            self.llm,
            question,
            GENERAL_SYSTEM_PROMPT,
            max_steps,
            max_files=3,
        )
