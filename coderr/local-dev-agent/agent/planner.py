"""Mode plan-then-execute.

Deux temps, conformément aux contraintes du petit modèle local :

1. PLAN — analyse du contexte en LECTURE SEULE (outils existants), puis
   production d'un plan structuré : objectif, fichiers concernés, modifications
   prévues, commandes à exécuter, tests à lancer, risques. Le format imposé est
   un Markdown à en-têtes fixes, plus fiable qu'un JSON pour un modèle ~2B, et
   le parser est tolérant (accents, casse, backticks, puces).
2. EXÉCUTION — après validation utilisateur, le plan est déroulé étape par
   étape. Les outils sensibles (shell, git, adb, écriture/suppression de
   fichiers) attendent une confirmation ; un refus n'exécute jamais l'action.
   Après chaque étape, le résultat est affiché et l'utilisateur peut arrêter
   pour ajuster le plan.

Le routage reste déterministe : le modèle ne choisit jamais d'exécuter ou non,
il ne fait que proposer des actions à l'intérieur d'une étape validée.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from agent import ui
from agent.config import get_settings
from agent.context import ContextManager
from agent.executor import SYSTEM_PROMPT, _process_actions, parse_response
from agent.llm import LlamaClient
from agent.memory import ProjectMemory
from agent.roles.base import readonly_loop
from agent.roles.build_agent import BuildAgent
from agent.roles.plan_agent import PlanAgent
from agent.tools import files, python

MAX_STEP_ATTEMPTS = 5

PLAN_SECTIONS = ("OBJECTIF", "FICHIERS", "MODIFICATIONS", "COMMANDES", "TESTS", "RISQUES")

PLANNER_PROMPT = """Tu es l'agent PLAN, en LECTURE SEULE. Tu ne modifies jamais le projet.
Outils autorisés pour analyser : list_files, read_file, search_in_files, get_project_tree,
detect_python_project, detect_requirements.
Pour utiliser un outil, écris :
ACTION:
{"tool": "read_file", "args": {"path": "app.py"}}
Une seule ACTION par réponse.

Quand tu as assez d'informations, réponds EXACTEMENT dans ce format Markdown, en français,
avec ces six en-têtes en MAJUSCULES suivis d'un deux-points. Utilise des puces "-" pour les
listes. N'ajoute aucune autre section, aucun backtick autour de la réponse :

OBJECTIF:
une phrase courte

FICHIERS:
- chemin/fichier.py

MODIFICATIONS:
- modification prévue, une par ligne

COMMANDES:
- commande shell/git/adb à exécuter (vide si aucune)

TESTS:
- test à lancer (ex. pytest)

RISQUES:
- risque court"""

_STOPS = "|".join(PLAN_SECTIONS)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*")


@dataclass
class PlanDoc:
    """Plan structuré produit par l'agent, consommé par l'exécution étape par étape."""

    objectif: str = ""
    fichiers: list[str] = field(default_factory=list)
    modifications: list[str] = field(default_factory=list)
    commandes: list[str] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)
    risques: list[str] = field(default_factory=list)

    def steps(self) -> list[str]:
        """Étapes exécutable dans l'ordre : modifications, commandes, tests."""
        return [*self.modifications, *self.commandes, *self.tests]

    def is_empty(self) -> bool:
        return not any(
            (self.objectif, self.fichiers, self.modifications, self.commandes, self.tests, self.risques)
        )

    def to_markdown(self) -> str:
        def block(title: str, items: list[str]) -> str:
            body = "\n".join(f"- {item}" for item in items) or "- (aucun)"
            return f"**{title}**\n{body}"

        parts = [f"# Plan\n\n**Objectif**\n{self.objectif or '(non précisé)'}"]
        parts.append(block("Fichiers concernés", self.fichiers))
        parts.append(block("Modifications prévues", self.modifications))
        parts.append(block("Commandes à exécuter", self.commandes))
        parts.append(block("Tests à lancer", self.tests))
        parts.append(block("Risques", self.risques))
        return "\n\n".join(parts)

    def to_dict(self) -> dict:
        return {
            "objectif": self.objectif,
            "fichiers": self.fichiers,
            "modifications": self.modifications,
            "commandes": self.commandes,
            "tests": self.tests,
            "risques": self.risques,
        }


def _bullets(text: str) -> list[str]:
    items: list[str] = []
    for line in text.splitlines():
        cleaned = _BULLET.sub("", line).strip()
        if cleaned:
            items.append(cleaned)
    return items


def parse_plan_doc(text: str) -> PlanDoc:
    """Parser tolérant du plan Markdown à six sections."""
    text = text or ""
    bodies: dict[str, str] = {}
    for marker in PLAN_SECTIONS:
        match = re.search(
            rf"{marker}[ \t]*:?[ \t]*(.*?)(?=\n\s*(?:{_STOPS})\s*:|\Z)",
            text,
            re.DOTALL | re.IGNORECASE,
        )
        body = match.group(1).replace("```", "").strip() if match else ""
        bodies[marker.lower()] = body
    return PlanDoc(
        objectif=bodies.get("objectif", "").strip(),
        fichiers=_bullets(bodies.get("fichiers", "")),
        modifications=_bullets(bodies.get("modifications", "")),
        commandes=_bullets(bodies.get("commandes", "")),
        tests=_bullets(bodies.get("tests", "")),
        risques=_bullets(bodies.get("risques", "")),
    )


def generate_plan(request: str, llm: LlamaClient | None = None) -> PlanDoc:
    """Analyse le contexte en lecture seule puis produit un PlanDoc structuré.

    N'exécute aucune modification : c'est la phase 1 du mode plan-then-execute.
    """
    llm = llm or LlamaClient(get_settings())
    role = PlanAgent(llm)
    extra_blocks = [
        f"Arborescence du workspace :\n{files.get_project_tree(max_depth=2)[:1200]}",
        f"Projet : {python.detect_python_project()}",
    ]
    raw = readonly_loop(
        role, llm, request, PLANNER_PROMPT, max_steps=5, extra_blocks=extra_blocks
    )
    return parse_plan_doc(raw)


def _step_ok(result: str) -> bool:
    """Vrai si une étape n'a remonté aucune erreur (état à écrire dans TASKS.md)."""
    return not any(marker in result for marker in ("ERREUR", "FAILED", "Traceback"))


def _run_step(step: str, doc: PlanDoc, role, llm: LlamaClient) -> str:
    """Exécute une étape du plan via la boucle d'actions, avec confirmation des
    outils sensibles. Retourne le texte à afficher pour cette étape."""
    settings = get_settings()
    ctx = ContextManager(settings)
    ctx.set_system(SYSTEM_PROMPT)
    ctx.set_task(step)
    ctx.plan = doc.steps()
    ctx.add_user(
        f"Plan validé :\n{doc.to_markdown()[:1200]}\n\n"
        f"Réalise UNIQUEMENT cette étape, puis réponds FINAL : {step}"
    )
    last_feedback = ""
    for _ in range(MAX_STEP_ATTEMPTS):
        with ui.console.status("Exécution de l'étape..."):
            answer = llm.chat(ctx.to_messages())
        parsed = parse_response(answer)
        if parsed.thought:
            ui.print_thought(parsed.thought)
        ctx.add_assistant(answer)
        if not parsed.actions:
            return parsed.final or answer or "Étape terminée."
        feedback = _process_actions(parsed, ctx, role, confirm_sensitive=True)
        last_feedback = "\n".join(feedback)
        ctx.add_user("RÉSULTATS DES ACTIONS :\n" + last_feedback)
        ctx.summarize(llm)
    return f"Étape terminée (limite de {MAX_STEP_ATTEMPTS} itérations).\n{last_feedback}"


def execute_plan(doc: PlanDoc, role=None, llm: LlamaClient | None = None) -> str:
    """Phase 2 : exécute un plan validé, étape par étape.

    - demande une validation globale avant de commencer ;
    - confirme chaque outil sensible avant exécution (via `_run_step`) ;
    - affiche le résultat après chaque étape et permet d'arrêter pour ajuster.
    """
    steps = doc.steps()
    ui.print_markdown(doc.to_markdown())
    if not steps:
        return "Plan sans étape exécutable (aucune modification, commande ou test)."
    if not ui.confirm(f"Exécuter ce plan en {len(steps)} étape(s) ?"):
        return "Plan non exécuté (annulé par l'utilisateur)."

    role = role or BuildAgent()
    llm = llm or LlamaClient(get_settings())
    # Début de tâche : les trois fichiers de mémoire sont lus, TASKS.md ouvert.
    memory = ProjectMemory(get_settings().workspace_root)
    memory.start_task(doc.objectif or f"Exécution du plan ({len(steps)} étapes)")
    done = 0
    for index, step in enumerate(steps, 1):
        ui.console.rule(f"[magenta]Étape {index}/{len(steps)}[/magenta]")
        ui.print_markdown(f"**Étape :** {step}")
        result = _run_step(step, doc, role, llm)
        ui.print_markdown(f"**Résultat :**\n{result}")
        # Mise à jour de TASKS.md après chaque étape importante.
        memory.record_step(f"{index}/{len(steps)} — {step}", ok=_step_ok(result))
        done = index
        if index < len(steps):
            if not ui.confirm("Continuer vers l'étape suivante ? (refuser pour arrêter et ajuster le plan)"):
                memory.finish_task(
                    f"Exécution interrompue après l'étape {done}/{len(steps)}.", ok=False
                )
                return (
                    f"Exécution interrompue après l'étape {done}/{len(steps)}. "
                    "Relance /plan <tâche> pour ajuster le plan."
                )
    memory.finish_task(f"Plan exécuté : {done}/{len(steps)} étape(s) terminée(s).")
    return f"Plan exécuté : {done}/{len(steps)} étape(s) terminée(s)."
