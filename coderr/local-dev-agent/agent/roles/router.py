from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from agent import ui
from agent.config import get_settings
from agent.context_engine import select_relevant_files
from agent.roles.build_agent import BuildAgent
from agent.roles.general_agent import GeneralAgent
from agent.roles.plan_agent import PlanAgent

BUILD = "build"
PLAN_THEN_BUILD = "plan_then_build"
GENERAL = "general"

LONG_TASK_CHARS = 220
MANY_FILES_THRESHOLD = 5

ACTION_WORDS = {
    "cree", "creer", "modifie", "modifier", "ajoute", "ajouter", "supprime",
    "supprimer", "installe", "installer", "lance", "lancer", "execute",
    "executer", "implemente", "genere", "ecris", "ecrire", "renomme",
    "deplace", "initialise", "repare", "write", "create", "add", "remove",
    "delete", "install", "run", "build", "update", "corrige", "corriger",
    "fix", "refais",
}
RESEARCH_WORDS = {
    "explique", "expliquer", "comprends", "comprendre", "analyse", "analyser",
    "recherche", "cherche", "chercher", "trouve", "trouver", "pourquoi",
    "comment", "documentation", "resume", "explain", "what", "why", "how",
    "where", "find", "search", "understand", "review",
}
DEBUG_WORDS = {
    "erreur", "erreurs", "bug", "crash", "plante", "echec", "echoue",
    "failed", "failure", "exception", "traceback", "debug", "debogue",
    "corrige", "fix",
}
COMPLEX_WORDS = {
    "architecture", "refactor", "refactorise", "refactorisation",
    "reorganise", "restructurer", "restructuration", "migration", "migrer",
    "conception", "design", "complexe", "separe", "decoupe", "multimodule",
}


def _normalize(text: str) -> str:
    stripped = unicodedata.normalize("NFD", text.lower())
    return "".join(char for char in stripped if unicodedata.category(char) != "Mn")


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_]{2,}", _normalize(text)))


def _many_files(request: str, workspace_root: str | Path | None) -> bool:
    if workspace_root is None:
        return False
    selected = select_relevant_files(request, workspace_root, max_files=MANY_FILES_THRESHOLD + 3)
    return len(selected) > MANY_FILES_THRESHOLD


def choose_role(
    request: str,
    workspace_root: str | Path | None = None,
    recent_errors: list[str] | None = None,
) -> str:
    """Routeur local et déterministe : le modèle ne choisit jamais le rôle."""
    tokens = _tokens(request)
    has_action = bool(tokens & ACTION_WORDS)
    has_research = bool(tokens & RESEARCH_WORDS)
    has_debug = bool(tokens & DEBUG_WORDS)
    has_complex = bool(tokens & COMPLEX_WORDS)
    long_task = len(request) > LONG_TASK_CHARS

    if has_research and not has_action and not has_debug:
        return GENERAL
    if has_debug and recent_errors:
        return PLAN_THEN_BUILD
    if has_complex or long_task or _many_files(request, workspace_root):
        return PLAN_THEN_BUILD
    return BUILD


def dispatch(request: str) -> str:
    """Choisit le rôle puis exécute la demande avec le bon agent."""
    settings = get_settings()
    role_name = choose_role(request, workspace_root=settings.workspace_root)
    ui.print_ok(f"Rôle choisi : {role_name}")
    if role_name == GENERAL:
        return GeneralAgent().run(request)
    if role_name == PLAN_THEN_BUILD:
        plan_text = PlanAgent().run(request)
        ui.print_markdown(plan_text)
        if not ui.confirm("Exécuter ce plan avec le Build Agent ?"):
            return "Annulé par l'utilisateur."
        return BuildAgent().run(request, pre_plan=plan_text)
    return BuildAgent().run(request)
