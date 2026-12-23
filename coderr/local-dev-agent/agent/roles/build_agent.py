from __future__ import annotations

from agent.roles.base import Role
from agent.tools import TOOLS


class BuildAgent(Role):
    """Agent principal : ANALYSE -> PLAN -> EXÉCUTION -> VÉRIFICATION.

    Peut appeler le Plan Agent avant une tâche complexe et le General Agent
    pour rechercher ou analyser (voir router.dispatch).
    """

    name = "build"
    description = (
        "Agent de construction. Modifie le projet : fichiers, shell, git, "
        "pytest, adb, dépendances — avec les confirmations de sécurité habituelles."
    )
    allowed_tools = frozenset(TOOLS)

    def run(self, request: str, pre_plan: str = "") -> str:
        from agent.executor import run_task

        return run_task(request, role=self, pre_plan=pre_plan)
