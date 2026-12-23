# -*- coding: utf-8 -*-
"""
Sovereign Core — PROJECT SOVEREIGN Phase 1

Couche centrale représentant l'identité fonctionnelle et l'état persistant de l'agent.
C'est le "cerveau" qui maintient la continuité à travers les conversations, redémarrages et interruptions.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading

from gateway.agent import module_usage
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- SovereignIdentity

@dataclass
class SovereignIdentity:
    """Identity of the sovereign agent - persistent and immutable."""
    agent_id: str  # Permanent unique identifier
    name: str = "Sovereign"
    version: str = "1.0.0"
    general_mission: str = "Autonomous intelligence and real-world autonomy"
    principles: str = "Continuous operation, learning from experience, measurable improvement"
    known_capabilities: List[str] = None
    known_limits: List[str] = None
    accessible_resources: List[str] = None
    autonomy_level: str = "2"  # Levels 0-5 as per directive 12
    operational_preferences: Dict[str, Any] = None
    evolution_history: List[Dict[str, Any]] = None

    def __post_init__(self):
        if self.known_capabilities is None:
            self.known_capabilities = []
        if self.known_limits is None:
            self.known_limits = []
        if self.accessible_resources is None:
            self.accessible_resources = []
        if self.operational_preferences is None:
            self.operational_preferences = {}
        if self.evolution_history is None:
            self.evolution_history = []

    def to_dict(self) -> Dict[str, Any]:
        """Convert to serializable dict."""
        return {
            "agent_id": self.agent_id,
            "name": self.name,
            "version": self.version,
            "general_mission": self.general_mission,
            "principles": self.principles,
            "known_capabilities": self.known_capabilities,
            "known_limits": self.known_limits,
            "accessible_resources": self.accessible_resources,
            "autonomy_level": self.autonomy_level,
            "operational_preferences": self.operational_preferences,
            "evolution_history": self.evolution_history,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SovereignIdentity":
        """Create from dict (for deserialization)."""
        identity = cls(
            agent_id=data.get("agent_id", "sovereign_001"),
            name=data.get("name", "Sovereign"),
            version=data.get("version", "1.0.0"),
            general_mission=data.get("general_mission", "Autonomous intelligence"),
            principles=data.get("principles", "Continuous operation, learning, improvement"),
        )
        identity.known_capabilities = data.get("known_capabilities", [])
        identity.known_limits = data.get("known_limits", [])
        identity.accessible_resources = data.get("accessible_resources", [])
        identity.autonomy_level = data.get("autonomy_level", "2")
        identity.operational_preferences = data.get("operational_preferences", {})
        identity.evolution_history = data.get("evolution_history", [])
        return identity


# ----------------------------------------------------------- PersistentState

class PersistentState:
    """
    Gère l'état persistant de l'agent à travers les conversations,
    les missions, les redémarrages et les interruptions.
    """

    def __init__(self, storage_path: str = None):
        self.storage_path = storage_path or os.path.join(
            os.path.dirname(__file__), "..", "runtime", "sovereign_state.json")
        self.lock = threading.Lock()
        self._load()

    def _load(self):
        """Load state from storage."""
        try:
            if os.path.exists(self.storage_path):
                with open(self.storage_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self.state = data.get("state", {})
                    self.missions = data.get("missions", {})
                    self.active_goals = data.get("active_goals", [])
                    self.completed_missions = data.get("completed_missions", [])
                    self.decision_history = data.get("decision_history", [])
                    self.resource_state = data.get("resource_state", {})
                    self.last_activity = data.get("last_activity", "")
                logger.info("Loaded sovereign state from %s" % self.storage_path)
            else:
                # Initialize default state
                self.state = {}
                self.missions = {}
                self.active_goals = []
                self.completed_missions = []
                self.decision_history = []
                self.resource_state = {}
                self.last_activity = datetime.now().isoformat()
                self._save()
                logger.info("Initialized new sovereign state")
        except Exception as e:
            logger.error("Error loading sovereign state: %s" % e)
            self.state = {}
            self.missions = {}
            self.active_goals = []
            self.completed_missions = []
            self.decision_history = []
            self.resource_state = {}
            self.last_activity = datetime.now().isoformat()

    def _save(self):
        """Save state to storage."""
        try:
            os.makedirs(os.path.dirname(self.storage_path), exist_ok=True)
            data = {
                "state": self.state,
                "missions": self.missions,
                "active_goals": self.active_goals,
                "completed_missions": self.completed_missions,
                "decision_history": self.decision_history,
                "resource_state": self.resource_state,
                "last_activity": self.last_activity,
            }
            with open(self.storage_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error("Error saving sovereign state: %s" % e)

    def get(self, key: str, default: Any = None) -> Any:
        """Get a state value."""
        with self.lock:
            return self.state.get(key, default)

    def set(self, key: str, value: Any) -> None:
        """Set a state value."""
        with self.lock:
            self.state[key] = value
            self.last_activity = datetime.now().isoformat()
            self._save()

    def update_activity(self):
        """Update the last activity timestamp."""
        with self.lock:
            self.last_activity = datetime.now().isoformat()
            self._save()


# ----------------------------------------------------------- ContinuityEngine

class ContinuityEngine:
    """
    Mécanisme qui restaure le contexte opérationnel après un redémarrage.

    Il reconstruit :
    - Les objectifs actifs.
    - Les missions interrompues.
    - Les priorités.
    - Les engagements.
    - Les échéances.
    - Les blocages.
    - Les décisions précédentes.
    - Les ressources disponibles.
    - Les prochaines actions possibles.
    """

    def __init__(self, sovereign_id: SovereignIdentity, state: PersistentState):
        self.sovereign_id = sovereign_id
        self.state = state
        self.restored_context: Dict[str, Any] = {}

    @module_usage.instrument("sovereign", "restore_context")
    def restore_context(self) -> Dict[str, Any]:
        """Restore the operational context after restart."""
        self.restored_context = {
            "active_goals": self.state.active_goals,
            "active_missions": self._get_active_missions(),
            "priorities": self._restore_priorities(),
            " commitments": self._restore_commitments(),
            "blocked_items": self._identify_blocked(),
            "previous_decisions": self.state.decision_history[-10:],  # Last 10 decisions,
            "available_resources": self._assess_resources(),
            "next_possible_actions": self._compute_next_actions(),
            "last_activity": self.state.get("last_activity", ""),
        }
        logger.info("Context restored for sovereign %s" % self.sovereign_id.agent_id)
        return self.restored_context

    def _get_active_missions(self) -> List[Dict[str, Any]]:
        """Get currently active missions."""
        missions = []
        for mid, m in self.state.missions.items():
            if m.get("status") in ("PLANNED", "RUNNING", "PAUSED", "BLOCKED"):
                missions.append({
                    "mission_id": mid,
                    "objective": m.get("objective", ""),
                    "status": m.get("status", "UNKNOWN"),
                    "priority": m.get("priority", 5),
                    "deadline": m.get("deadline"),
                    "progress": m.get("progress", 0),
                })
        return missions

    def _restore_priorities(self) -> List[Dict[str, Any]]:
        """Restore priorities from decision history."""
        priorities = []
        for decision in self.state.decision_history:
            if decision.get("type") == "priority_set":
                priorities.append({
                    "objective": decision.get("objective", ""),
                    "priority": decision.get("priority", 5),
                    "timestamp": decision.get("timestamp"),
                })
        return priorities

    def _restore_commitments(self) -> List[Dict[str, Any]]:
        """Restore commitments/engagements."""
        commitments = []
        for decision in self.state.decision_history:
            if decision.get("type") in ("commitment", "mission_accept"):
                commitments.append({
                    "objective": decision.get("objective", ""),
                    "commitment": decision.get("commitment", ""),
                    "timestamp": decision.get("timestamp"),
                })
        return commitments

    def _identify_blocked(self) -> List[Dict[str, Any]]:
        """Identify currently blocked items."""
        blocked = []
        for mid, m in self.state.missions.items():
            if m.get("status") == "BLOCKED":
                blocked.append({
                    "mission_id": mid,
                    "objective": m.get("objective", ""),
                    "blockage_reason": m.get("blockage_reason", ""),
                    "since": m.get("since"),
                })
        return blocked

    def _assess_resources(self) -> Dict[str, Any]:
        """Assess available resources."""
        return self.state.resource_state

    def _compute_next_actions(self) -> List[Dict[str, Any]]:
        """Compute the next possible actions."""
        next_actions = []
        
        # Check active goals
        for goal in self.state.active_goals:
            if goal.get("status") == "active":
                next_actions.append({
                    "type": "goal_progression",
                    "objective": goal.get("description", ""),
                    "priority": goal.get("priority", 5),
                })
        
        # Check blocked missions
        for blocked in self._identify_blocked():
            next_actions.append({
                "type": "unblock_mission",
                "mission_id": blocked["mission_id"],
                "objective": blocked["objective"],
            })
        
        return next_actions


# ----------------------------------------------------------- SovereignCore

class SovereignCore:
    """
    Couche centrale de Sovereign - identité fonctionnelle + état persistant + continuité.
    
    C'est le point central qui maintient l'agent conscient de lui-même
    et de son contexte à travers toutes les interruptions.
    """

    def __init__(self, agent_id: str = None, storage_path: str = None):
        # 1. Create persistent identity
        self.identity = SovereignIdentity(
            agent_id=agent_id or "sovereign_%d" % int(datetime.now().timestamp()),
        )
        
        # 2. Initialize persistent state
        self.state = PersistentState(storage_path)
        
        # 3. Initialize continuity engine
        self.continuity = ContinuityEngine(self.identity, self.state)
        
        # 4. Track core capabilities
        self._initialize_core_capabilities()
        
        logger.info("Sovereign Core initialized - Agent ID: %s" % self.identity.agent_id)
        logger.info("Autonomy level: %s" % self.identity.autonomy_level)
        logger.info("General mission: %s" % self.identity.general_mission)

    def _initialize_core_capabilities(self):
        """Initialize the core known capabilities from the integrated system."""
        # Query the capability introspector
        try:
            from gateway.agent.capability_introspector import get_introspector
            introspector = get_introspector()
            report = introspector.introspection_report()
            
            # Extract known capabilities
            operational_caps = report.get("operational_count", 0)
            self.identity.known_capabilities = [
                "mission_management",
                "cognitive_memory",
                "skills_registry",
                "recovery_engine",
                "reasoning_engine",
                "team_engine",
                "initiative_engine",
                "quality_engine",
                "permissions_gate",
                "experience_learning",
            ]
            
            # Add known limits
            self.identity.known_limits = [
                "No autonomous LLM training",
                "No external paid services without authorization",
                "No binary/gguf model loading",
                "Windows platform constraints",
                "12GB RAM limitation",
            ]
            
            # Add accessible resources
            self.identity.accessible_resources = [
                "gateway (:8000)",
                "missions database",
                "skill registry",
                "cognitive memory",
                "world model",
                "experience learning store",
            ]
            
        except Exception as e:
            logger.warning("Could not initialize core capabilities from introspector: %s" % e)
            # Fallback to basic capabilities
            self.identity.known_capabilities = [
                "basic_operations",
                "state_management",
                "goal_tracking",
                "mission_execution",
            ]
            self.identity.known_limits = [
                "Limited capability detection",
            ]

    # -------------------------------------------------------- Public API

    def get_identity(self) -> SovereignIdentity:
        """Get the sovereign agent identity."""
        return self.identity

    def get_state(self) -> PersistentState:
        """Get the persistent state manager."""
        return self.state

    def get_continuity(self) -> ContinuityEngine:
        """Get the continuity engine."""
        return self.continuity

    def record_decision(self, objective: str, decision: str, priority: int = 5,
                       context: Dict[str, Any] = None) -> str:
        """Record a decision in the history."""
        decision_entry = {
            "id": datetime.now().isoformat(),
            "objective": objective,
            "decision": decision,
            "priority": priority,
            "timestamp": datetime.now().isoformat(),
            "context": context or {},
        }
        
        with self.state.lock:
            self.state.decision_history.append(decision_entry)
            self.state.decision_history = self.state.decision_history[-100:]  # Keep last 100
            self.state._save()
        
        logger.info("Decision recorded: %s - %s" % (objective, decision))
        return decision_entry["id"]

    def update_autonomy_level(self, level: str) -> None:
        """Update the autonomy level (0-5 per directive 12)."""
        self.identity.autonomy_level = level
        self.state.set("autonomy_level", level)
        logger.info("Autonomy level updated to %s" % level)

    def add_known_capability(self, capability: str) -> None:
        """Add a newly discovered capability."""
        if capability not in self.identity.known_capabilities:
            self.identity.known_capabilities.append(capability)
            self.state.set("known_capabilities", self.identity.known_capabilities)
            logger.info("New capability added: %s" % capability)

    add_resource = add_known_capability  # Alias

    def get_state_value(self, key: str, default: Any = None) -> Any:
        """Get a state value."""
        return self.state.get(key, default)

    def set_state_value(self, key: str, value: Any) -> None:
        """Set a state value."""
        self.state.set(key, value)

    def get_restore_context(self) -> Dict[str, Any]:
        """Get the restored continuity context."""
        return self.continuity.restore_context()


# ----------------------------------------------------------- Global instance

_sovereign_core: Optional[SovereignCore] = None


def get_sovereign_core(agent_id: str = None) -> SovereignCore:
    """Get the global Sovereign Core instance."""
    global _sovereign_core
    if _sovereign_core is None:
        _sovereign_core = SovereignCore(agent_id=agent_id)
    return _sovereign_core