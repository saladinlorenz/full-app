from __future__ import annotations

import re

from agent.config import get_settings
from agent.llm import LlamaClient
from agent.roles.base import READ_ONLY_TOOLS, Role, readonly_loop
from agent.tools import files, python

PLAN_SYSTEM_PROMPT = """Tu es l'agent PLAN, en LECTURE SEULE. Tu ne modifies jamais le projet.
Outils autorisés : list_files, read_file, search_in_files, get_project_tree,
detect_python_project, detect_requirements.
Pour utiliser un outil, écris :
ACTION:
{"tool": "read_file", "args": {"path": "app.py"}}
Une seule ACTION par réponse.
Quand tu as assez d'informations, réponds EXACTEMENT dans ce format, en français :

ANALYSE:
quelques lignes courtes

FICHIERS:
- chemin/fichier.py

PLAN:
1. étape
2. étape
3. étape

RISQUES:
- risque court

TESTS:
- pytest"""

PLAN_MARKERS = ("ANALYSE", "FICHIERS", "PLAN", "RISQUES", "TESTS")


def parse_plan_output(text: str) -> dict[str, str]:
    """Parse tolérant des 5 sections obligatoires du Plan Agent."""
    stops = "|".join(PLAN_MARKERS)
    sections: dict[str, str] = {}
    for marker in PLAN_MARKERS:
        match = re.search(
            rf"{marker}\s*:?\s*(.*?)(?=\n\s*(?:{stops})\s*:|\Z)", text, re.DOTALL
        )
        body = match.group(1).replace("```", "").strip() if match else ""
        sections[marker.lower()] = body
    return sections


class PlanAgent(Role):
    """Agent de planification en lecture seule."""

    name = "plan"
    description = (
        "Agent de planification (lecture seule) : analyse courte, fichiers "
        "concernés, plan en étapes, risques et tests à lancer. Ne modifie jamais le projet."
    )
    allowed_tools = READ_ONLY_TOOLS

    def __init__(self, llm: LlamaClient | None = None) -> None:
        self.llm = llm or LlamaClient(get_settings())

    def run(self, request: str, max_steps: int = 4) -> str:
        # La mémoire projet est injectée automatiquement par readonly_loop.
        extra_blocks = [
            f"Arborescence du workspace :\n{files.get_project_tree(max_depth=2)[:1200]}",
            f"Projet : {python.detect_python_project()}",
        ]
        return readonly_loop(
            self, self.llm, request, PLAN_SYSTEM_PROMPT, max_steps, extra_blocks=extra_blocks
        )
