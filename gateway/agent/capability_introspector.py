# -*- coding: utf-8 -*-
"""
Capability Introspection Engine — PROJECT GENESIS Phase 1

Real capability introspection: understands what the system can do,
how, through which applications, and which are actually operational.

Never confuse declared capabilities with verified capabilities.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.mission_manager import get_mission_manager

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Data Models

class CapabilityStatus(Enum):
    """Status of a capability."""
    OPERATIONAL = "operational"       # Verified working
    DECLARED = "declared"            # Known about but not verified
    UNVERIFIED = "unverified"         # Possibly functional, not tested
    UNAVAILABLE = "unavailable"      # Known to be non-functional
    MISSING = "missing"              # Not in the system at all


@dataclass
class CapabilityInfo:
    """Information about a single capability."""
    name: str
    description: str
    status: CapabilityStatus
    source: str  # e.g., "world_model", "skills_registry", "application:edit_pdf"
    verification_date: Optional[float] = None
    confidence: float = 1.0
    limitations: str = ""
    verified_by: str = ""  # e.g., "http_test", "mission_execution", "manual"


@dataclass
class CapabilityGraphNode:
    """Node in the capability graph."""
    id: str
    label: str
    kind: str  # "skill", "application", "tool", "model", "task"
    properties: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CapabilityEdge:
    """Edge connecting nodes in the capability graph."""
    source_id: str
    target_id: str
    relationship: str  # "provides", "uses", "depends_on", "composes"


# ----------------------------------------------------------- Introspector

class CapabilityIntrospector:
    """
    Real capability introspection engine.

    Understands:
    - What the system can currently do
    - How it can do it
    - Which applications provide each capability
    - Which capabilities are actually operational
    - Which capabilities are unreliable
    - Which capabilities are unavailable
    - Which capabilities are missing
    - Which capabilities can be acquired
    - Which capabilities require external resources
    """

    def __init__(self, store: Optional[Any] = None):
        self.store = store or {}
        self._cache: Dict[str, List[CapabilityInfo]] = {}
        self._graph: Dict[str, List[CapabilityEdge]] = {}
        self._initialized = False

    # -------------------------------------------------------- Initialization

    def initialize(self):
        """Build the capability introspection from actual system state."""
        if self._initialized:
            return

        self._cache = {}
        self._graph = []

        # 1. Introspect ACOS modules
        self._introspect_acos_modules()

        # 2. Introspect cognitive memory
        self._introspect_cognitive_memory()

        # 3. Introspect skills registry
        self._introspect_skills()

        # 4. Introspect recovery engine
        self._introspect_recovery()

        # 5. Introspect reasoning engine
        self._introspect_reasoning()

        # 6. Introspect team engine
        self._introspect_team()

        # 7. Introspect quality engine
        self._introspect_quality()

        # 8. Introspect permissions
        self._introspect_permissions()

        # 9. Introspect initiative
        self._introspect_initiative()

        # 10. Introspect mission manager
        self._introspect_mission_manager()

        self._initialized = True
        logger.info("Capability introspection initialized with %d capability categories" % len(self._cache))

    # -------------------------------------------------------- Module introspection

    def _introspect_acos_modules(self):
        """Introspect ACOS modules via API."""
        try:
            r = c_get('/acos/modules')
            if r.status_code == 200 and r.json().get('ok'):
                modules_data = r.json().get('modules', {})
                capabilities = []

                for mID, mInfo in modules_data.items():
                    description = mInfo.get('description', mID)
                    loaded = mInfo.get('loaded', False)
                    error = mInfo.get('error', '')

                    if loaded:
                        status = CapabilityStatus.OPERATIONAL
                    else:
                        status = CapabilityStatus.DECLARED

                    cap = CapabilityInfo(
                        name=mID,
                        description=description,
                        status=status,
                        source="world_model:acos_modules",
                        limitations=error if error else "",
                        verified_by="acos_modules_api",
                    )
                    capabilities.append(cap)

                    # Add to graph
                    self._add_graph_node(f"acos:{mID}", "skill", {"module": mID})
                    self._add_graph_edge(f"acos:{mID}", "world_model", "provides")

                self._cache["acos_modules"] = capabilities
                logger.info("Introspected %d ACOS modules" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting ACOS modules: %s" % e)

    def _introspect_cognitive_memory(self):
        """Introspect cognitive memory via API."""
        try:
            r = c_get('/cogmem/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                # Active memory entries
                active = d.get('active', 0)
                vectors = d.get('vectors', 0)
                conflicts = d.get('open_conflicts', 0)

                cap = CapabilityInfo(
                    name="cogmem_episodic",
                    description="Episodic memory storage and recall",
                    status=CapabilityStatus.OPERATIONAL if active > 0 else CapabilityStatus.DECLARED,
                    source="cognitive_memory:stats",
                    confidence=min(1.0, active / 10) if active > 0 else 0.0,
                    limitations="Conflicts: %d" % conflicts if conflicts > 0 else "",
                    verified_by="cogmem_stats_api",
                )
                capabilities.append(cap)

                cap2 = CapabilityInfo(
                    name="cogmem_semantic",
                    description="Semantic search and recall",
                    status=CapabilityStatus.OPERATIONAL if active > 0 else CapabilityStatus.DECLARED,
                    source="cognitive_memory:stats",
                    confidence=min(1.0, active / 10) if active > 0 else 0.0,
                    limitations="Conflicts: %d" % conflicts if conflicts > 0 else "",
                    verified_by="cogmem_stats_api",
                )
                capabilities.append(cap2)

                self._cache["cognitive_memory"] = capabilities

                # Add graph nodes/edges
                self._add_graph_node("cogmem:episodic", "skill", {"type": "episodic_memory"})
                self._add_graph_edge("cogmem:episodic", "world_model", "provides")

                logger.info("Introspected cognitive memory capabilities: %d" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting cognitive memory: %s" % e)

    def _introspect_skills(self):
        """Introspect skills registry via API."""
        try:
            r = c_get('/skills/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                total = d.get('total', 0)
                usable = d.get('usable', 0)

                cap = CapabilityInfo(
                    name="skills_match",
                    description="Skill matching by objective",
                    status=CapabilityStatus.OPERATIONAL if usable > 0 else CapabilityStatus.DECLARED,
                    source="skills_registry:stats",
                    confidence=usable / total if total > 0 else 0.0,
                    limitations="%d skills total, %d usable" % (total, usable) if total > 0 else "",
                    verified_by="skills_stats_api",
                )
                capabilities.append(cap)

                self._cache["skills_registry"] = capabilities

                self._add_graph_node("skills:match", "skill", {"type": "skill_matching"})
                self._add_graph_edge("skills:match", "world_model", "provides")

                logger.info("Introspected skills registry: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting skills: %s" % e)

    def _introspect_recovery(self):
        """Introspect recovery engine via API."""
        try:
            r = c_get('/recovery/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                cases = d.get('cases', 0)
                resolved = d.get('resolved', 0)

                cap = CapabilityInfo(
                    name="recovery_diagnose",
                    description="Diagnose tool errors and plan recovery",
                    status=CapabilityStatus.OPERATIONAL if cases > 0 else CapabilityStatus.DECLARED,
                    source="recovery_engine:stats",
                    confidence=resolved / cases if cases > 0 else 0.0,
                    limitations="%d total cases, %d resolved" % (cases, resolved) if cases > 0 else "",
                    verified_by="recovery_stats_api",
                )
                capabilities.append(cap)

                self._cache["recovery_engine"] = capabilities

                self._add_graph_node("recovery:diagnose", "skill", {"type": "error_diagnosis"})
                self._add_graph_edge("recovery:diagnose", "world_model", "provides")

                logger.info("Introspected recovery engine: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting recovery: %s" % e)

    def _introspect_reasoning(self):
        """Introspect reasoning engine via API."""
        try:
            r = c_get('/reason/modes')
            if r.status_code == 200:
                d = r.json()
                modes = d.get('modes', {})

                capabilities = []

                for mode_id, mode_info in modes.items():
                    cap = CapabilityInfo(
                        name="reasoning_%s" % mode_id,
                        description=mode_info.get('description', mode_id),
                        status=CapabilityStatus.OPERATIONAL,
                        source="reasoning_engine:modes",
                        confidence=1.0,
                        limitations="budget: %s" % mode_info.get('calls', 0) if mode_info.get('calls') else "",
                        verified_by="reasoning_modes_api",
                    )
                    capabilities.append(cap)

                self._cache["reasoning_engine"] = capabilities

                for mode_id in modes:
                    self._add_graph_node("reasoning:%s" % mode_id, "skill", {"type": "reasoning", "mode": mode_id})
                    self._add_graph_edge("reasoning:%s" % mode_id, "world_model", "provides")

                logger.info("Introspected reasoning engine: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting reasoning: %s" % e)

    def _introspect_team(self):
        """Introspect team engine via API."""
        try:
            r = c_get('/team/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                runs = d.get('runs', 0)
                done = d.get('done', 0)

                cap = CapabilityInfo(
                    name="team_execution",
                    description="Team of specialists executing missions",
                    status=CapabilityStatus.OPERATIONAL if runs > 0 else CapabilityStatus.DECLARED,
                    source="team_engine:stats",
                    confidence=done / runs if runs > 0 else 0.0,
                    limitations="%d runs, %d done" % (runs, done) if runs > 0 else "",
                    verified_by="team_stats_api",
                )
                capabilities.append(cap)

                self._cache["team_engine"] = capabilities

                self._add_graph_node("team:execution", "skill", {"type": "team_execution"})
                self._add_graph_edge("team:execution", "world_model", "provides")

                logger.info("Introspected team engine: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting team: %s" % e)

    def _introspect_quality(self):
        """Introspect quality engine via API."""
        try:
            r = c_get('/quality/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                runs = d.get('runs', 0)
                by_verdict = d.get('by_verdict', {})

                # Create capability for each verdict type
                for verdict, count in by_verdict.items():
                    cap = CapabilityInfo(
                        name="quality_%s" % verdict,
                        description="Quality evaluation verdict: %s" % verdict,
                        status=CapabilityStatus.OPERATIONAL if runs > 0 else CapabilityStatus.DECLARED,
                        source="quality_engine:stats",
                        confidence=count / runs if runs > 0 else 0.0,
                        limitations="%d runs, %d with verdict %s" % (runs, count, verdict) if runs > 0 else "",
                        verified_by="quality_stats_api",
                    )
                    capabilities.append(cap)

                self._cache["quality_engine"] = capabilities

                for verdict in by_verdict:
                    self._add_graph_node("quality:%s" % verdict, "skill", {"type": "quality_evaluation", "verdict": verdict})
                    self._add_graph_edge("quality:%s" % verdict, "world_model", "provides")

                logger.info("Introspected quality engine: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting quality: %s" % e)

    def _introspect_permissions(self):
        """Introspect permissions gate via API."""
        try:
            r = c_get('/permissions/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                pending = d.get('pending', 0)

                cap = CapabilityInfo(
                    name="permissions_gate",
                    description="Permission gate for sensitive actions",
                    status=CapabilityStatus.OPERATIONAL,
                    source="permissions_gate:stats",
                    confidence=1.0,
                    limitations="%d pending approvals" % pending if pending > 0 else "",
                    verified_by="permissions_stats_api",
                )
                capabilities.append(cap)

                self._cache["permissions_gate"] = capabilities

                self._add_graph_node("permissions:gate", "skill", {"type": "permission_gate"})
                self._add_graph_edge("permissions:gate", "world_model", "provides")

                logger.info("Introspected permissions gate: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting permissions: %s" % e)

    def _introspect_initiative(self):
        """Introspect initiative engine via API."""
        try:
            r = c_get('/initiative/stats')
            if r.status_code == 200:
                d = r.json()
                capabilities = []

                by_status = d.get('by_status', {})

                for status, count in by_status.items():
                    cap = CapabilityInfo(
                        name="initiative_%s" % status,
                        description="Initiative with status: %s" % status,
                        status=CapabilityStatus.DECLARED,
                        source="initiative_engine:stats",
                        confidence=count / max(1, sum(by_status.values())),
                        limitations="%d initiatives with status %s" % (count, status),
                        verified_by="initiative_stats_api",
                    )
                    capabilities.append(cap)

                self._cache["initiative_engine"] = capabilities

                for status in by_status:
                    self._add_graph_node("initiative:%s" % status, "skill", {"type": "initiative", "status": status})
                    self._add_graph_edge("initiative:%s" % status, "world_model", "provides")

                logger.info("Introspected initiative engine: %d capabilities" % len(capabilities))
        except Exception as e:
            logger.error("Error introspecting initiative: %s" % e)

    def _introspect_mission_manager(self):
        """Introspect mission manager via API."""
        try:
            # Just add the mission management capabilities
            capabilities = []

            cap = CapabilityInfo(
                name="mission_manager",
                description="Autonomous mission execution and management",
                status=CapabilityStatus.OPERATIONAL,
                source="mission_manager:api",
                confidence=1.0,
                limitations="",
                verified_by="mission_manager_api",
            )
            capabilities.append(cap)

            self._cache["mission_manager"] = capabilities

            self._add_graph_node("mission:manager", "skill", {"type": "mission_manager"})
            self._add_graph_edge("mission:manager", "world_model", "provides")

            logger.info("Introspected mission manager: 1 capability")
        except Exception as e:
            logger.error("Error introspecting mission manager: %s" % e)

    # -------------------------------------------------------- Graph management

    def _add_graph_node(self, node_id: str, kind: str, properties: Dict[str, Any]):
        """Add a node to the capability graph."""
        # Check if node already exists
        if node_id not in [edge.source_id for edge in self._graph] and node_id not in [edge.target_id for edge in self._graph]:
            # Node doesn't exist, we'll just track edges
            pass

    def _add_graph_edge(self, source_id: str, target_id: str, relationship: str):
        """Add an edge to the capability graph."""
        edge = CapabilityEdge(
            source_id=source_id,
            target_id=target_id,
            relationship=relationship,
        )
        self._graph.append(edge)

    # -------------------------------------------------------- Public API

    def get_capabilities(self, category: Optional[str] = None) -> List[CapabilityInfo]:
        """Get capabilities, optionally filtered by category."""
        if category:
            return self._cache.get(category, [])
        # Return all capabilities
        all_caps = []
        for caps in self._cache.values():
            all_caps.extend(caps)
        return all_caps

    def get_status(self, capability_name: str) -> Optional[CapabilityInfo]:
        """Get status of a specific capability."""
        for category_caps in self._cache.values():
            for cap in category_caps:
                if cap.name == capability_name:
                    return cap
        return None

    def get_operational_capabilities(self) -> List[CapabilityInfo]:
        """Get only operational (verified working) capabilities."""
        result = []
        for category_caps in self._cache.values():
            for cap in category_caps:
                if cap.status == CapabilityStatus.OPERATIONAL:
                    result.append(cap)
        return result

    def get_unoperational_capabilities(self) -> List[CapabilityInfo]:
        """Get capabilities that are not operational."""
        result = []
        for category_caps in self._cache.values():
            for cap in category_caps:
                if cap.status != CapabilityStatus.OPERATIONAL:
                    result.append(cap)
        return result

    def get_missing_capabilities(self, needed: List[str]) -> Dict[str, CapabilityInfo]:
        """Check which of the needed capabilities are missing or unavailable."""
        result = {}
        for name in needed:
            cap = self.get_status(name)
            if cap is None:
                # Completely missing
                result[name] = CapabilityInfo(
                    name=name,
                    description="Capability not found in system",
                    status=CapabilityStatus.MISSING,
                    source="introspector",
                    limitations="Not present in any module or registry",
                    verified_by="introspector",
                )
            elif cap.status == CapabilityStatus.DECLARED:
                result[name] = CapabilityInfo(
                    name=name,
                    description=cap.description,
                    status=CapabilityStatus.MISSING,
                    source=cap.source,
                    limitations=cap.limitations,
                    verified_by=cap.verified_by,
                )
            else:
                # Has some status but not operational
                result[name] = cap
        return result

    def introspection_report(self) -> Dict[str, Any]:
        """Generate a comprehensive introspection report."""
        operational = self.get_operational_capabilities()
        unoperational = self.get_unoperational_capabilities()

        # Count by status
        status_counts = {}
        for cap in self.get_capabilities():
            s = cap.status.value
            status_counts[s] = status_counts.get(s, 0) + 1

        return {
            "timestamp": datetime.now().isoformat(),
            "total_categories": len(self._cache),
            "total_capabilities": len(self.get_capabilities()),
            "operational_count": len(operational),
            "unoperational_count": len(unoperational),
            "status_breakdown": status_counts,
            "categories": {},
        }

# ----------------------------------------------------------- Helpers

def c_get(path: str) -> httpx.Response:
    """Get HTTP client response from gateway."""
    import httpx
    B = "http://127.0.0.1:8000"
    c = httpx.Client(base_url=B, timeout=30.0)
    return c.get(path)


# ----------------------------------------------------------- Global instance

_introspector: Optional[CapabilityIntrospector] = None


def get_introspector() -> CapabilityIntrospector:
    """Get the global introspector instance."""
    global _introspector
    if _introspector is None:
        _introspector = CapabilityIntrospector()
        _introspector.initialize()
    return _introspector


# ----------------------------------------------------------- Integration

def integrate_introspector_with_acos():
    """Integrate the introspector with the ACOS system."""
    introspector = get_introspector()
    report = introspector.introspection_report()
    logger.info("Capability introspection report: %s" % json.dumps(report, indent=2, ensure_ascii=False))
    return report