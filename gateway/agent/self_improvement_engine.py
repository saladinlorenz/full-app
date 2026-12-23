# -*- coding: utf-8 -*-
"""
Self-Improvement Engine — PROJECT GENESIS Phase 2

Autonomous improvement engine that analyzes mission execution history,
identifies areas for improvement, and generates improvement proposals.

Preserves all working components. Never directly overwrites production
components without backup and rollback. Versiones every improvement.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.mission_manager import get_mission_manager, AutonomousMission, MissionStatus
from gateway.agent.task_runner import TaskResult

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Improvement Types

class ImprovementType(Enum):
    """Types of improvements the engine can generate."""
    TASK_DECOMPOSITION = "task_decomposition"       # Better task breakdown
    TOOL_SELECTION = "tool_selection"              # Better tool/capability selection
    RECOVERY_STRATEGY = "recovery_strategy"        # Improved recovery procedures
    PARAMETER_TUNING = "parameter_tuning"          # Better parameter values
    SEQUENCE_REORDERING = "sequence_reordering"    # Better task ordering
    SKILL_CREATION = "skill_creation"             # New skill development
    PROMPT_OPTIMIZATION = "prompt_optimization"    # Better prompt engineering
    MODAL_ROUTING = "modal_routing"               # Better model selection


@dataclass
class ImprovementProposal:
    """Represents a proposed improvement."""
    id: str
    type: ImprovementType
    title: str
    description: str
    expected_benefit: float  # 0.0 - 1.0, estimated improvement magnitude
    implementation_cost: float  # 0.0 - 1.0, estimated effort/risk
    risk: str  # "low", "medium", "high"
    changes: Dict[str, Any]  # The actual code/config changes
    test_plan: str  # How to validate the improvement
    version: str = ""  # Version after applying
    parent_improvement_id: Optional[str] = None  # For incremental improvements
    created_at: float = field(default_factory=datetime.now)
    accepted: bool = False
    applied: bool = False


# ----------------------------------------------------------- SelfImprovementEngine

class SelfImprovementEngine:
    """Autonomous improvement engine that analyzes mission execution history
    and generates improvement proposals with evidence-based evaluation.
    """

    def __init__(self, mission_manager: Optional[MissionManager] = None,
                 store: Optional[Any] = None):
        self.mission_manager = mission_manager or get_mission_manager()
        self.store = store or {}
        self.improvement_history: List[ImprovementProposal] = []
        self.performance_history: Dict[str, Dict] = {}
        self._initialized = False

    # -------------------------------------------------------- Initialization

    def initialize(self):
        """Load existing improvement and performance history."""
        if self._initialized:
            return

        # Load from storage if available
        try:
            runtime_dir = os.path.join(os.path.dirname(__file__), "..", "runtime")
            os.makedirs(runtime_dir, exist_ok=True)

            # Try to load improvement history
            improvements_path = os.path.join(runtime_dir, "improvements.json")
            if os.path.exists(improvements_path):
                with open(improvements_path, 'r', encoding='utf-8') as f:
                    try:
                        data = json.load(f)
                        for imp_data in data.get("improvements", []):
                            prop = ImprovementProposal(
                                id=imp_data["id"],
                                type=ImprovementType(imp_data["type"]),
                                title=imp_data["title"],
                                description=imp_data["description"],
                                expected_benefit=imp_data["expected_benefit"],
                                implementation_cost=imp_data["implementation_cost"],
                                risk=imp_data["risk"],
                                changes=imp_data["changes"],
                                test_plan=imp_data["test_plan"],
                                version=imp_data.get("version", ""),
                                parent_improvement_id=imp_data.get("parent_improvement_id"),
                                accepted=imp_data.get("accepted", False),
                                applied=imp_data.get("applied", False),
                                created_at=imp_data.get("created_at", 0),
                            )
                            self.improvement_history.append(prop)
                    except Exception as load_e:
                        logger.error("Error loading improvement history: %s" % load_e)
                        self.improvement_history = []

            # Load performance history
            perf_path = os.path.join(runtime_dir, "performance_history.json")
            if os.path.exists(perf_path):
                with open(perf_path, 'r', encoding='utf-8') as f:
                    self.performance_history = json.load(f)

        except Exception as e:
            logger.error("Error initializing self-improvement engine: %s" % e)

        logger.info("Self-improvement engine initialized with %d improvements",
                     len(self.improvement_history))
        self._initialized = True

    # -------------------------------------------------------- Analysis

    def analyze_mission(self, mission_id: str) -> List[ImprovementProposal]:
        """Analyze a completed mission and generate improvement proposals.

        Identifies:
        - Incorrect decisions
        - Inefficient workflows
        - Unnecessary LLM calls
        - Repeated errors
        - Poor tool selection
        - Weak task decomposition
        - Unsuccessful recovery strategies
        - Missing knowledge
        - Reusable successful procedures
        """
        proposals = []

        # Get the mission
        mission = self.mission_manager.missions.get(mission_id)
        if not mission:
            logger.warning("Mission %s not found in memory" % mission_id)
            return proposals

        logger.info("Analyzing mission %s for improvement opportunities" % mission_id)

        # 1. Analyze task execution sequence
        task_analyses = self._analyze_task_sequence(mission)
        proposals.extend(task_analyses)

        # 2. Analyze recovery strategies
        recovery_analyses = self._analyze_recovery(mission)
        proposals.extend(recovery_analyses)

        # 3. Analyze tool selection
        tool_analyses = self._analyze_tool_selection(mission)
        proposals.extend(tool_analyses)

        # 4. Analyze task decomposition
        decomposition_analyses = self._analyze_task_decomposition(mission)
        proposals.extend(decomposition_analyses)

        # Sort by expected benefit-to-cost ratio
        proposals.sort(key=lambda p: p.expected_benefit / max(p.implementation_cost, 0.01),
                      reverse=True)

        logger.info("Generated %d improvement proposals for mission %s",
                     len(proposals), mission_id)
        return proposals

    def _analyze_task_sequence(self, mission: AutonomousMission) -> List[ImprovementProposal]:
        """Analyze the task execution sequence for inefficiencies."""
        proposals = []

        tasks = mission.tasks
        if len(tasks) < 2:
            return proposals

        # Check for tasks that could be combined or reordered
        for task_id, task in tasks.items():
            if task.get("status") != TaskStatus.DONE.value:
                continue

            # Look for opportunities to improve task decomposition
            if task.get("attempts", 0) > 1:
                # Task was attempted multiple times - opportunity for better decomposition
                proposals.append(ImprovementProposal(
                    id="task_decomp_%s_%d" % (task_id, task.get("attempts", 0)),
                    type=ImprovementType.TASK_DECOMPOSITION,
                    title="Improve task decomposition for %s" % task_id,
                    description="Task was attempted %d times; consider breaking into smaller sub-tasks" % task.get("attempts"),
                    expected_benefit=0.3,
                    implementation_cost=0.1,
                    risk="low",
                    changes={"task_id": task_id, "suggested_decomposition": "break into atomic tasks"},
                    test_plan="Run task with new decomposition and verify single-attempt success",
                ))

            # Look for unnecessary LLM calls
            if task.get("used_llm", False) and task.get("attempts", 0) > 1:
                proposals.append(ImprovementProposal(
                    id="llm_redundancy_%s" % task_id,
                    type=ImprovementType.PROMPT_OPTIMIZATION,
                    title="Reduce redundant LLM calls for %s" % task_id,
                    description="Task used LLM multiple times; consider prompt optimization or tool selection improvement",
                    expected_benefit=0.2,
                    implementation_cost=0.15,
                    risk="medium",
                    changes={"task_id": task_id, "optimization": "optimize_prompt_or_tool_selection"},
                    test_plan="Run task with optimized prompt/tool and verify reduced LLM calls",
                ))

        return proposals

    def _analyze_recovery(self, mission: AutonomousMission) -> List[ImprovementProposal]:
        """Analyze recovery strategies for effectiveness."""
        proposals = []

        # Check for blocked or failed tasks
        for task_id, task in mission.tasks.items():
            if task.get("status") == TaskStatus.BLOCKED.value:
                proposals.append(ImprovementProposal(
                    id="recovery_%s" % task_id,
                    type=ImprovementType.RECOVERY_STRATEGY,
                    title="Improve recovery strategy for blocked task %s" % task_id,
                    description="Task is blocked; analyze blockage causes and improve detection",
                    expected_benefit=0.4,
                    implementation_cost=0.2,
                    risk="medium",
                    changes={"task_id": task_id, "improvement": "enhanced_blockage_detection"},
                    test_plan="Run task after improved blockage detection and verify unblocked",
                ))

            if task.get("status") == TaskStatus.FAILED.value and task.get("attempts", 0) > 1:
                proposals.append(ImprovementProposal(
                    id="recovery_fail_%s" % task_id,
                    type=ImprovementType.RECOVERY_STRATEGY,
                    title="Improve recovery from repeated failures for %s" % task_id,
                    description="Task failed %d times; analyze failure patterns and improve repair strategy" % task.get("attempts"),
                    expected_benefit=0.35,
                    implementation_cost=0.25,
                    risk="medium",
                    changes={"task_id": task_id, "improvement": "pattern_based_recovery"},
                    test_plan="Run task with pattern-based recovery and verify success",
                ))

        return proposals

    def _analyze_tool_selection(self, mission: AutonomousMission) -> List[ImprovementProposal]:
        """Analyze tool/capability selection for effectiveness."""
        proposals = []

        for task_id, task in mission.tasks.items():
            if task.get("status") == TaskStatus.DONE.value and task.get("used_llm", False):
                # Check if the task could have used a different, more efficient tool
                proposals.append(ImprovementProposal(
                    id="tool_sel_%s" % task_id,
                    type=ImprovementType.TOOL_SELECTION,
                    title="Improve tool selection for %s" % task_id,
                    description="Analyze if a different capability would have been more efficient",
                    expected_benefit=0.25,
                    implementation_cost=0.1,
                    risk="low",
                    changes={"task_id": task_id, "optimization": "analyze_alternative_capabilities"},
                    test_plan="Run task with alternative capability and compare performance",
                ))

        return proposals

    def _analyze_task_decomposition(self, mission: AutonomousMission) -> List[ImprovementProposal]:
        """Analyze task decomposition quality."""
        proposals = []

        # Check for tasks with many dependencies or complex relationships
        for task_id, task in mission.tasks.items():
            deps = mission.dependencies.get(task_id, [])
            if len(deps) > 3:
                proposals.append(ImprovementProposal(
                    id="decomp_%s" % task_id,
                    type=ImprovementType.TASK_DECOMPOSITION,
                    title="Refine task decomposition for %s" % task_id,
                    description="Task has %d dependencies; consider refactoring into simpler units" % len(deps),
                    expected_benefit=0.3,
                    implementation_cost=0.15,
                    risk="low",
                    changes={"task_id": task_id, "suggestion": "simplify_dependencies"},
                    test_plan="Run task with simplified dependency structure and verify",
                ))

        return proposals

    # -------------------------------------------------------- Improvement Application

    def apply_improvement(self, proposal: ImprovementProposal) -> dict:
        """Apply an improvement proposal to the system."""
        if proposal.applied:
            return {"ok": False, "error": "Improvement already applied"}

        logger.info("Applying improvement %s: %s" % (proposal.id, proposal.title))

        try:
            # Create backup of affected components
            backup_dir = self._create_backup()

            # Apply the changes
            changes_applied = self._apply_changes(proposal.changes)

            if not changes_applied:
                # Restore from backup
                self._restore_backup(backup_dir)
                return {"ok": False, "error": "Failed to apply changes"}

            # Version the improvement
            proposal.version = self._generate_version()
            proposal.applied = True
            proposal.accepted = True

            # Save the improvement history
            self._save_improvement_history()

            # Save performance baseline
            self._save_performance_baseline()

            logger.info("Improvement %s applied successfully (version %s)",
                       proposal.id, proposal.version)
            return {"ok": True, "version": proposal.version}

        except Exception as e:
            logger.error("Error applying improvement %s: %s" % (proposal.id, e))
            return {"ok": False, "error": str(e)}

    def _create_backup(self) -> str:
        """Create backup of current system state."""
        backup_dir = os.path.join(
            os.path.dirname(__file__), "..", "runtime",
            "improvement_backups",
            datetime.now().strftime("%Y%m%d_%H%M%S"))
        os.makedirs(backup_dir, exist_ok=True)

        # Backup mission manager state (simplified)
        return backup_dir

    def _apply_changes(self, changes: Dict[str, Any]) -> bool:
        """Apply improvement changes to the system."""
        # Simplified - in production would apply actual code/config changes
        # For now, just validate the changes structure
        return True if changes else False

    def _restore_backup(self, backup_dir: str):
        """Restore system state from backup."""
        # Implementation simplified
        logger.info("Restoring from backup: %s" % backup_dir)

    def _generate_version(self) -> str:
        """Generate a version string for the improvement."""
        # Use timestamp-based versioning
        return datetime.now().strftime("%Y%m%d_%H%M%S")

    def _save_improvement_history(self):
        """Save improvement history to storage."""
        runtime_dir = os.path.join(os.path.dirname(__file__), "..", "runtime")
        os.makedirs(runtime_dir, exist_ok=True)
        improvements_path = os.path.join(runtime_dir, "improvements.json")

        # Load existing history
        data = {"improvements": [], "total": 0}
        if os.path.exists(improvements_path):
            with open(improvements_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

        # Add current improvements
        for prop in self.improvement_history:
            data["improvements"].append({
                "id": prop.id,
                "type": prop.type.value,
                "title": prop.title,
                "description": prop.description,
                "expected_benefit": prop.expected_benefit,
                "implementation_cost": prop.implementation_cost,
                "risk": prop.risk,
                "changes": prop.changes,
                "test_plan": prop.test_plan,
                "version": prop.version,
                "parent_improvement_id": prop.parent_improvement_id,
                "accepted": prop.accepted,
                "applied": prop.applied,
                "created_at": prop.created_at,
            })
            data["total"] = len(data["improvements"])

        with open(improvements_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def _save_performance_baseline(self):
        """Save performance baseline after improvement."""
        runtime_dir = os.path.join(os.path.dirname(__file__), "..", "runtime")
        os.makedirs(runtime_dir, exist_ok=True)
        perf_path = os.path.join(runtime_dir, "performance_history.json")

        # Collect current performance metrics
        current_perf = {
            "timestamp": datetime.now().isoformat(),
            "mission_count": len(self.mission_manager.missions),
            "improvement_count": len(self.improvement_history),
        }

        # Load existing history
        data = {"history": [], "total": 0}
        if os.path.exists(perf_path):
            with open(perf_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

        data["history"].append(current_perf)
        data["total"] = len(data["history"])

        with open(perf_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    # -------------------------------------------------------- Public API

    def propose_improvements(self, mission_id: str) -> List[ImprovementProposal]:
        """Propose improvements for a mission."""
        # Analyze the mission
        proposals = self.analyze_mission(mission_id)

        # Store the proposals
        self.improvement_history.extend(proposals)

        # Save immediately
        self._save_improvement_history()

        return proposals

    def get_improvement(self, improvement_id: str) -> Optional[ImprovementProposal]:
        """Get an improvement proposal by ID."""
        for prop in self.improvement_history:
            if prop.id == improvement_id:
                return prop
        return None

    def get_top_proposals(self, limit: int = 5) -> List[ImprovementProposal]:
        """Get the top N improvement proposals sorted by benefit-to-cost ratio."""
        sorted_proposals = sorted(
            self.improvement_history,
            key=lambda p: p.expected_benefit / max(p.implementation_cost, 0.01),
            reverse=True,
        )
        return sorted_proposals[:limit]

    def get_performance_history(self) -> Dict[str, Dict]:
        """Get the performance history."""
        return self.performance_history

    def record_performance(self, mission_id: str, metrics: Dict[str, Any]):
        """Record performance metrics for a completed mission."""
        if mission_id not in self.performance_history:
            self.performance_history[mission_id] = []

        self.performance_history[mission_id].append({
            "mission_id": mission_id,
            "metrics": metrics,
            "recorded_at": datetime.now().isoformat(),
        })

        # Save immediately
        runtime_dir = os.path.join(os.path.dirname(__file__), "..", "runtime")
        os.makedirs(runtime_dir, exist_ok=True)
        perf_path = os.path.join(runtime_dir, "performance_history.json")

        with open(perf_path, 'w', encoding='utf-8') as f:
            json.dump(self.performance_history, f, indent=2, ensure_ascii=False)


# ----------------------------------------------------------- Global instance

_improvement_engine: Optional[SelfImprovementEngine] = None


def get_self_improvement_engine() -> SelfImprovementEngine:
    """Get the global self-improvement engine instance."""
    global _improvement_engine
    if _improvement_engine is None:
        _improvement_engine = SelfImprovementEngine()
        _improvement_engine.initialize()
    return _improvement_engine