from __future__ import annotations

from typing import TYPE_CHECKING

from agent import ui
from agent.config import get_settings
from agent.context import ContextManager
from agent.context_engine import compress_tool_output
from agent.executor import normalize_args, parse_response
from agent.memory import ProjectMemory
from agent.tools import execute_tool

if TYPE_CHECKING:
    from agent.llm import LlamaClient

READ_ONLY_TOOLS = frozenset(
    {
        "list_files",
        "read_file",
        "search_in_files",
        "get_project_tree",
        "detect_python_project",
        "detect_requirements",
        "parse_test_output",
        "list_failing_tests",
    }
)


class Role:
    """Un rôle = un nom, une description et une liste blanche d'outils."""

    name: str = "role"
    description: str = ""
    allowed_tools: frozenset[str] = frozenset()

    def is_allowed(self, tool: str) -> bool:
        return tool in self.allowed_tools

    def execute(self, name: str, args: dict) -> str:
        """Exécute un outil si le rôle l'autorise ; refuse toujours sinon."""
        if not isinstance(name, str) or not self.is_allowed(name):
            return (
                f"ERREUR : action interdite pour le rôle '{self.name}' : '{name}'. "
                f"Ce rôle autorise uniquement : {', '.join(sorted(self.allowed_tools))}."
            )
        return execute_tool(name, args)

    def permissions_text(self) -> str:
        lines = [
            f"Rôle actif : {self.name}",
            self.description,
            "Outils autorisés :",
        ]
        lines.extend(f"  - {tool}" for tool in sorted(self.allowed_tools))
        lines.append("Toute action hors de cette liste est refusée avec un message clair.")
        return "\n".join(lines)


def readonly_loop(
    role: Role,
    llm: LlamaClient,
    request: str,
    system_prompt: str,
    max_steps: int = 4,
    extra_blocks: list[str] | None = None,
    max_files: int = 5,
) -> str:
    """Boucle lecture seule partagée : les actions interdites sont refusées
    et renvoyées au modèle, jamais exécutées."""
    settings = get_settings()
    ctx = ContextManager(settings)
    ctx.set_system(system_prompt)
    ctx.set_task(request)
    ctx.files_selected = ctx.files_selected[:max_files]
    blocks = list(extra_blocks or [])
    # Lecture automatique de la mémoire au démarrage de la tâche.
    memory_text = ProjectMemory(settings.workspace_root).load()[:800]
    if memory_text:
        blocks.insert(
            0, f"Mémoire projet (PROJECT.md, DECISIONS.md, TASKS.md) :\n{memory_text}"
        )
    ctx.add_user("\n\n".join(blocks + [f"Demande : {request}"]))

    last_answer = ""
    for _step in range(max_steps):
        with ui.console.status(f"Agent {role.name} : le modèle réfléchit..."):
            answer = llm.chat(ctx.to_messages())
        last_answer = answer
        parsed = parse_response(answer)
        if not parsed.actions:
            return parsed.final or answer
        feedback: list[str] = []
        for action in parsed.actions:
            tool = action.get("tool")
            args = action.get("args", {})
            if not isinstance(tool, str) or not isinstance(args, dict):
                message = f"ERREUR : ACTION malformée : {action}"
                ui.print_error(message)
                feedback.append(message)
                continue
            ui.print_action(f"{role.name}:{tool}", str(args)[:300])
            args = normalize_args(tool, args)
            result = role.execute(tool, args)
            ui.print_result(result)
            feedback.append(f"{tool} -> {compress_tool_output(result)}")
        for error in parsed.errors:
            ui.print_error(error)
            feedback.append(error)
        ctx.add_assistant(answer)
        ctx.add_user("RÉSULTATS DES ACTIONS :\n" + "\n".join(feedback))
        ctx.summarize(llm)
    return last_answer
