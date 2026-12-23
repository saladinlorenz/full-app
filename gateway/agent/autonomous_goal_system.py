# -*- coding: utf-8 -*-
"""
Autonomous Goal System — PROJECT SOVEREIGN Phase 2

Hierarchy and management of the agent's own operational objectives.

The agent must maintain and manage its own operational goals,
not just execute user-provided objectives.

Features:
- Goal hierarchy (mission → strategic → operational → tasks)
- Goal creation, decomposition, prioritization
- Conflict detection and resolution
- Progress tracking
- Suspend/resume/abandon capabilities
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.sovereign_core import get_sovereign_core

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Goal

class Goal:
    """Represents an operational goal in the agent's hierarchy."""

    def __init__(
        self,
        description: str,
        expected_outcome: str = None,
        constraints: Dict[str, Any] = None,
        success_criteria: List[str] = None,
        priority: int = 5,
        deadline: str = None,
        dependencies: List[str] = None,
        status: str = "active",
        justification: str = "",
        resources: Dict[str, Any] = None,
    ):
        self.id = datetime.now().isoformat()
        self.description = description
        self.expected_outcome = expected_outcome
        self.constraints = constraints or {}
        self.success_criteria = success_criteria or []
        self.priority = priority
        self.deadline = deadline
        self.dependencies = dependencies or []
        self.status = status
        self.justification = justification
        self.resources = resources or {}
        self.created_at = datetime.now()
        self.updated_at = datetime.now()
        self.started_at: Optional[datetime] = None
        self.completed_at: Optional[datetime] = None
        self.progress: float = 0.0  # 0.0 to 1.0
        self.execution_history: List[Dict[str, Any]] = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "expected_outcome": self.expected_outcome,
            "constraints": self.constraints,
            "success_criteria": self.success_criteria,
            "priority": self.priority,
            "deadline": self.deadline,
            "dependencies": self.dependencies,
            "status": self.status,
            "justification": self.justification,
            "resources": self.resources,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "progress": self.progress,
            "execution_history": self.execution_history,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Goal":
        goal = cls(
            description=data.get("description", ""),
            expected_outcome=data.get("expected_outcome"),
            constraints=data.get("constraints", {}),
            success_criteria=data.get("success_criteria", []),
            priority=data.get("priority", 5),
            deadline=data.get("deadline"),
            dependencies=data.get("dependencies", []),
            status=data.get("status", "active"),
            justification=data.get("justification", ""),
            resources=data.get("resources", {}),
        )
        goal.id = data.get("id", goal.id)
        goal.created_at = datetime.fromisoformat(data.get("created_at", goal.created_at.isoformat()))
        goal.updated_at = datetime.fromisoformat(data.get("updated_at", goal.updated_at.isoformat()))
        goal.started_at = datetime.fromisoformat(data.get("started_at")) if data.get("started_at") else None
        goal.completed_at = datetime.fromisoformat(data.get("completed_at")) if data.get("completed_at") else None
        goal.progress = data.get("progress", 0.0)
        goal.execution_history = data.get("execution_history", [])
        return goal

    def is_active(self) -> bool:
        return self.status == "active"

    def is_blocked(self) -> bool:
        return self.status == "blocked"

    def is_completed(self) -> bool:
        return self.status == "completed"

    def can_be_paused(self) -> bool:
        return self.status in ("active", "paused")


# ----------------------------------------------------------- GoalHierarchy

class GoalHierarchy:
    """Manages a hierarchy of goals with prioritization and conflict detection."""

    def __init__(self, sovereign_core=None):
        self.core = sovereign_core or get_sovereign_core()
        self._goals: Dict[str, Goal] = {}
        self._goal_order: List[str] = []  # Ordered by priority
        self._conflict_matrix: Dict[str, set] = {}  # goal_id -> set of conflicting goal_ids

    def create_goal(
        self,
        description: str,
        expected_outcome: str = None,
        constraints: Dict[str, Any] = None,
        success_criteria: List[str] = None,
        priority: int = 5,
        deadline: str = None,
        dependencies: List[str] = None,
        justification: str = "",
        resources: Dict[str, Any] = None,
    ) -> Goal:
        """Create a new top-level goal."""
        goal = Goal(
            description=description,
            expected_outcome=expected_outcome,
            constraints=constraints,
            success_criteria=success_criteria,
            priority=priority,
            deadline=deadline,
            dependencies=dependencies,
            justification=justification,
            resources=resources,
        )
        self._goals[goal.id] = goal
        self._reorder_goals()
        logger.info("Goal created: %s (priority=%d)" % (description, priority))
        return goal

    def decompose_goal(
        self, parent_goal_id: str, sub_goals: List[Dict[str, Any]]
    ) -> List[Goal]:
        """Decompose a parent goal into sub-goals."""
        parent = self._goals.get(parent_goal_id)
        if not parent:
            logger.error("Parent goal %s not found" % parent_goal_id)
            return []

        sub_goals_created = []
        for sg_data in sub_goals:
            # Inherit constraints and some properties from parent
            sg_data.setdefault("constraints", parent.constraints.copy())
            sg_data.setdefault("dependencies", parent.dependencies.copy())
            sg_data.setdefault("justification", parent.justification)

            sub_goal = self.create_goal(
                description=sg_data.get("description", ""),
                expected_outcome=sg_data.get("expected_outcome"),
                constraints=sg_data.get("constraints"),
                success_criteria=sg_data.get("success_criteria", []),
                priority=sg_data.get("priority", parent.priority),
                deadline=sg_data.get("deadline"),
                dependencies=sg_data.get("dependencies"),
                justification=sg_data.get("justification"),
                resources=sg_data.get("resources"),
            )
            sub_goals_created.append(sub_goal)

        # Mark parent as decomposed
        parent.status = "decomposed"
        parent.updated_at = datetime.now()

        logger.info("Goal %s decomposed into %d sub-goals" % (parent_goal_id, len(sub_goals_created)))
        return sub_goals_created

    def prioritize_goals(self) -> List[Goal]:
        """Return goals sorted by priority (highest first)."""
        active_goals = [g for g in self._goals.values() if g.is_active()]
        return sorted(active_goals, key=lambda g: g.priority, reverse=True)

    def update_goal_progress(self, goal_id: str, progress: float, status: str = None) -> bool:
        """Update a goal's progress and potentially its status."""
        goal = self._goals.get(goal_id)
        if not goal:
            return False

        old_status = goal.status
        goal.progress = max(0.0, min(1.0, progress))
        goal.updated_at = datetime.now()

        if status:
            goal.status = status

        # Auto-complete if progress reaches 100%
        if goal.progress >= 1.0 and goal.status not in ("completed", "abandoned"):
            goal.status = "completed"
            goal.completed_at = datetime.now()

        # Auto-block if all dependencies are blocked
        if old_status != goal.status:
            logger.info("Goal %s status changed: %s -> %s" % (goal_id, old_status, goal.status))

        # Persist state
        self.core.get_state().set("active_goals", [g.to_dict() for g in self._goals.values()])

        return True

    def detect_conflicts(self) -> List[Dict[str, Any]]:
        """Detect conflicting goals based on constraints and dependencies."""
        conflicts = []

        goal_ids = list(self._goals.keys())
        for i, gid1 in enumerate(goal_ids):
            for gid2 in goal_ids[i + 1:]:
                g1 = self._goals[gid1]
                g2 = self._goals[gid2]

                # Check constraint conflicts
                for constraint_key in g1.constraints:
                    if constraint_key in g2.constraints:
                        val1 = g1.constraints[constraint_key]
                        val2 = g2.constraints[constraint_key]
                        if val1 != val2:
                            conflicts.append({
                                "goal_id_1": gid1,
                                "goal_id_2": gid2,
                                "conflicting_constraint": constraint_key,
                                "value_1": str(val1),
                                "value_2": str(val2),
                                "severity": "high" if g1.is_active() and g2.is_active() else "medium",
                            })

                # Check dependency conflicts
                for dep in g1.dependencies:
                    if dep in g2.dependencies or dep in [g.id for g in self._goals.values() if g.dependencies]:
                        conflicts.append({
                            "goal_id_1": gid1,
                            "goal_id_2": gid2,
                            "conflicting_dependency": dep,
                            "severity": "medium",
                        })

        return conflicts

    def resolve_conflict(self, goal_id_1: str, goal_id_2: str, resolution: str = "priority") -> bool:
        """Attempt to resolve a conflict between two goals."""
        g1 = self._goals.get(goal_id_1)
        g2 = self._goals.get(goal_id_2)

        if not g1 or not g2:
            return False

        # Simple resolution: lower-priority goal gets blocked/abandoned
        if resolution == "priority":
            if g1.priority > g2.priority:
                # g1 has higher priority, block g2
                g2.status = "blocked"
                g2.updated_at = datetime.now()
                logger.info("Conflict resolved: %s (priority %d) blocks %s (priority %d)" % (
                    g1.description, g1.priority, g2.description, g2.priority))
                return True
            elif g2.priority > g1.priority:
                g1.status = "blocked"
                g1.updated_at = datetime.now()
                logger.info("Conflict resolved: %s (priority %d) blocks %s (priority %d)" % (
                    g2.description, g2.priority, g1.description, g1.priority))
                return True

        # Mark both as requiring user intervention
        g1.status = "blocked"
        g2.status = "blocked"
        g1.updated_at = datetime.now()
        g2.updated_at = datetime.now()
        logger.warning("Conflict between %s and %s requires user intervention" % (g1.description, g2.description))
        return True

    def get_next_goal(self) -> Optional[Goal]:
        """Get the highest-priority active goal."""
        active = [g for g in self._goals.values() if g.is_active() and not g.is_blocked()]
        if not active:
            return None
        return sorted(active, key=lambda g: g.priority, reverse=True)[0]

    def get_goal(self, goal_id: str) -> Optional[Goal]:
        return self._goals.get(goal_id)

    def list_goals(self, status: str = None) -> List[Goal]:
        if status:
            return [g for g in self._goals.values() if g.status == status]
        return list(self._goals.values())

    def _reorder_goals(self):
        """Re-sort goals by priority after creation/modification."""
        self._goal_order = sorted(self._goals.keys(), key=lambda g_id: self._goals[g_id].priority, reverse=True)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goals": {gid: goal.to_dict() for gid, goal in self._goals.items()},
            "conflict_matrix": {gid: list(conflicts) for gid, conflicts in self._conflict_matrix.items()},
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], sovereign_core=None) -> "GoalHierarchy":
        hierarchy = cls(sovereign_core)
        for gdata in data.get("goals", {}).values():
            goal = Goal.from_dict(gdata)
            hierarchy._goals[goal.id] = goal
        hierarchy._reorder_goals()
        return hierarchy


# ----------------------------------------------------------- Public API

def create_operational_goal(
    description: str,
    priority: int = 5,
    deadline: str = None,
    constraints: Dict[str, Any] = None,
    success_criteria: List[str] = None,
) -> Goal:
    """Create a new operational goal via the global hierarchy."""
    from gateway.agent.sovereign_core import get_sovereign_core
    core = get_sovereign_core()
    hierarchy = GoalHierarchy(core)
    goal = hierarchy.create_goal(
        description=description,
        priority=priority,
        deadline=deadline,
        constraints=constraints,
        success_criteria=success_criteria,
    )
    # Persist
    state = core.get_state()
    all_goals = state.get("all_goals", [])
    all_goals.append(goal.to_dict())
    state.set("all_goals", all_goals)
    return goal


def update_global_goal_progress(goal_id: str, progress: float, status: str = None) -> bool:
    """Update progress on a globally tracked goal."""
    from gateway.agent.sovereign_core import get_sovereign_core
    core = get_sovereign_core()
    hierarchy = GoalHierarchy(core)
    return hierarchy.update_goal_progress(goal_id, progress, status)


def detect_global_conflicts() -> List[Dict[str, Any]]:
    """Detect conflicts among all active goals."""
    from gateway.agent.sovereign_core import get_sovereign_core
    core = get_sovereign_core()
    hierarchy = GoalHierarchy(core)
    return hierarchy.detect_conflicts()


def get_next_priority_goal() -> Optional[Goal]:
    """Get the next highest-priority active goal globally."""
    from gateway.agent.sovereign_core import get_sovereign_core
    core = get_sovereign_core()
    hierarchy = GoalHierarchy(core)
    return hierarchy.get_next_goal()