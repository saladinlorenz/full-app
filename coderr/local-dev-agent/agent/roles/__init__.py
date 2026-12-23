"""Rôles d'agents : séparation des permissions inspirée d'OpenCode."""

from agent.roles.base import READ_ONLY_TOOLS, Role, readonly_loop
from agent.roles.build_agent import BuildAgent
from agent.roles.general_agent import GeneralAgent
from agent.roles.plan_agent import PlanAgent
from agent.roles.router import choose_role, dispatch

__all__ = [
    "READ_ONLY_TOOLS",
    "Role",
    "readonly_loop",
    "BuildAgent",
    "PlanAgent",
    "GeneralAgent",
    "choose_role",
    "dispatch",
]
