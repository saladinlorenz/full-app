# -*- coding: utf-8 -*-
"""
World Model — PROJECT SOVEREIGN Phase 4

Intelligent model of the agent's internal and external environment.

The agent maintains a dynamic representation of:
- Internal world: applications, services, models, capabilities, agents,
  files, missions, resources, dependencies, integration state.
- External world: information, companies, markets, products, services,
  events, technological changes, opportunities, entity relationships.

Key capabilities:
- Identify entities and relationships
- Link information sources
- Detect contradictions
- Preserve sources
- Distinguish facts from hypotheses
- Identify obsolete information
- Estimate uncertainty level
- Update knowledge

Temporal representation: what was true yesterday is not automatically true today.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from gateway.agent.sovereign_core import get_sovereign_core
from gateway.agent.capability_introspector import get_introspector
from gateway.agent.skills import SkillEngine

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Entity Types

class EntityType:
    """Types of entities in the world model."""
    APPLICATION = "application"
    SERVICE = "service"
    MODEL = "model"
    CAPABILITY = "capability"
    AGENT = "agent"
    FILE = "file"
    MISSION = "mission"
    RESOURCE = "resource"
    DEPENDENCY = "dependency"
    INTEGRATION = "integration"
    EXTERNAL_INFO = "external_info"


# ----------------------------------------------------------- WorldEntity

@dataclass
class WorldEntity:
    """Represents an entity in the world model."""
    entity_id: str
    entity_type: str
    name: str
    description: str = ""
    properties: Dict[str, Any] = None
    last_verified: str = ""
    source: str = ""
    confidence: float = 1.0  # 0.0 to 1.0
    timestamp: str = ""

    def __post_init__(self):
        if self.properties is None:
            self.properties = {}
        if not self.last_verified:
            self.last_verified = datetime.now().isoformat()
        if not self.timestamp:
            self.timestamp = datetime.now().isoformat()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type": self.entity_type,
            "name": self.name,
            "description": self.description,
            "properties": self.properties,
            "last_verified": self.last_verified,
            "source": self.source,
            "confidence": self.confidence,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorldEntity":
        entity = cls(
            entity_id=data.get("entity_id", ""),
            entity_type=data.get("entity_type", EntityType.EXTERNAL_INFO),
            name=data.get("name", ""),
            description=data.get("description", ""),
            properties=data.get("properties", {}),
            last_verified=data.get("last_verified", ""),
            source=data.get("source", ""),
            confidence=data.get("confidence", 1.0),
        )
        entity.timestamp = data.get("timestamp", entity.timestamp)
        return entity


# ----------------------------------------------------------- WorldModel

class WorldModel:
    """
    The agent's model of its internal and external environment.

    Maintains a dynamic, temporal representation of:
    - Applications and services
    - Models and capabilities
    - Agents and their states
    - Files and missions
    - Resources and dependencies
    - External information and opportunities
    """

    def __init__(self):
        self.entities: Dict[str, WorldEntity] = {}
        self.entity_relationships: Dict[str, Set[str]] = {}  # entity_id -> set of related entity_ids
        self.temporal_notes: Dict[str, List[Dict[str, Any]]] = (  # date -> list of notes
            {}
        )
        self.uncertainty_factors: Dict[str, float] = {}  # entity_id -> uncertainty level
        self._initialized = False
        self.core = get_sovereign_core()

    def _ensure_initialized(self):
        if not self._initialized:
            self._initialize_from_system()
            self._initialized = True

    # -------------------------------------------------------- Initialization

    def _initialize_from_system(self):
        """Initialize the world model from the current system state."""
        try:
            # Initialize from capability introspector
            introspector = get_introspector()
            report = introspector.introspection_report()

            # Record capabilities
            operational = report.get("operational_count", 0)
            total = report.get("total_capabilities", 0)
            self._record_capabilities(operational, total)

            # Record skills
            skills_engine = SkillEngine()
            skills = skills_engine.list()
            for skill in skills:
                self.record_entity(
                    entity_id=skill.get("id", ""),
                    entity_type=EntityType.CAPABILITY,
                    name=skill.get("name", ""),
                    description="Skill: %s" % skill.get("name", ""),
                    confidence=1.0 if skill.get("usable", False) else 0.5,
                )

            logger.info("World model initialized with %d entities" % len(self.entities))

        except Exception as e:
            logger.warning("Could not fully initialize world model: %s" % e)

    # -------------------------------------------------------- Entity Management

    def record_entity(
        self,
        entity_id: str,
        entity_type: str,
        name: str,
        description: str = "",
        properties: Dict[str, Any] = None,
        source: str = "",
        confidence: float = 1.0,
    ) -> WorldEntity:
        """Record an entity in the world model."""
        entity = WorldEntity(
            entity_id=entity_id,
            entity_type=entity_type,
            name=name,
            description=description,
            properties=properties or {},
            source=source,
            confidence=confidence,
        )

        self.entities[entity_id] = entity

        # Initialize relationships set if needed
        if entity_id not in self.entity_relationships:
            self.entity_relationships[entity_id] = set()

        logger.debug("Recorded entity: %s (%s)" % (name, entity_type))
        return entity

    def update_entity(
        self,
        entity_id: str,
        name: str = None,
        description: str = None,
        properties: Dict[str, Any] = None,
        confidence: float = None,
    ) -> Optional[WorldEntity]:
        """Update an existing entity."""
        entity = self.entities.get(entity_id)
        if not entity:
            return None

        if name is not None:
            entity.name = name
        if description is not None:
            entity.description = description
        if properties is not None:
            entity.properties.update(properties)
        if confidence is not None:
            entity.confidence = confidence

        entity.last_verified = datetime.now().isoformat()
        return entity

    def remove_entity(self, entity_id: str) -> bool:
        """Remove an entity from the world model."""
        if entity_id in self.entities:
            del self.entities[entity_id]
            if entity_id in self.entity_relationships:
                del self.entity_relationships[entity_id]
            # Remove references to this entity in other relationships
            for eid, relations in self.entity_relationships.items():
                relations.discard(entity_id)
            return True
        return False

    # -------------------------------------------------------- Temporal Management

    def add_temporal_note(
        self, entity_id: str, note: str, date: str = None, certainty: float = 1.0
    ):
        """Add a temporal note about an entity."""
        if date is None:
            date = datetime.now().isoformat()

        if entity_id not in self.temporal_notes:
            self.temporal_notes[entity_id] = []

        self.temporal_notes[entity_id].append(
            {
                "date": date,
                "note": note,
                "certainty": certainty,
            }
        )

        # Keep only last 20 notes per entity
        if len(self.temporal_notes[entity_id]) > 20:
            self.temporal_notes[entity_id] = self.temporal_notes[entity_id][-20:]

    def get_temporal_notes(self, entity_id: str) -> List[Dict[str, Any]]:
        """Get temporal notes for an entity."""
        return self.temporal_notes.get(entity_id, [])

    # -------------------------------------------------------- Uncertainty

    def set_uncertainty(self, entity_id: str, level: float):
        """Set the uncertainty level for an entity (0.0 to 1.0)."""
        self.uncertainty_factors[entity_id] = max(0.0, min(1.0, level))
        logger.debug("Uncertainty set for %s: %.2f" % (entity_id, level))

    def get_uncertainty(self, entity_id: str) -> float:
        """Get the uncertainty level for an entity."""
        return self.uncertainty_factors.get(entity_id, 0.0)

    # -------------------------------------------------------- Entity Lookup

    def get_entity(self, entity_id: str) -> Optional[WorldEntity]:
        """Get an entity by ID."""
        return self.entities.get(entity_id)

    def get_entities_by_type(self, entity_type: str) -> List[WorldEntity]:
        """Get all entities of a given type."""
        return [e for e in self.entities.values() if e.entity_type == entity_type]

    def search_entities(self, query: str) -> List[WorldEntity]:
        """Search entities by name or description query."""
        results = []
        query_lower = query.lower()
        for entity in self.entities.values():
            if query_lower in entity.name.lower() or query_lower in entity.description.lower():
                results.append(entity)
        return results

    # -------------------------------------------------------- Relationships

    def add_relationship(self, entity_id_1: str, entity_id_2: str, relationship: str):
        """Add a relationship between two entities."""
        if entity_id_1 in self.entities and entity_id_2 in self.entities:
            self.entity_relationships.setdefault(entity_id_1, set()).add(entity_id_2)
            self.entity_relationships.setdefault(entity_id_2, set()).add(entity_id_1)
            logger.debug("Relationship added: %s -%s-> %s" % (
                entity_id_1, relationship, entity_id_2))

    def get_relationships(self, entity_id: str) -> Set[str]:
        """Get all entities related to the given entity."""
        return self.entity_relationships.get(entity_id, set())

    # -------------------------------------------------------- Internal: Record Capabilities

    def _record_capabilities(self, operational: int, total: int):
        """Record capabilities from the introspector."""
        # Record the main capability categories
        cap_entities = [
            EntityType.APPLICATION,
            EntityType.SERVICE,
            EntityType.MODEL,
            EntityType.CAPABILITY,
        ]

        for i, cap_type in enumerate(cap_entities):
            name = "capability_%d" % i
            self.record_entity(
                entity_id=name,
                entity_type=cap_type,
                name=name,
                description="System capability category: %s" % name,
                confidence=(operational / total * 100 / 100) if total > 0 else 0.5,
                source="capability_introspector",
            )

    # -------------------------------------------------------- Public API

    def update(self):
        """Update the world model from the current system state."""
        self._ensure_initialized()

        # Refresh capabilities
        try:
            introspector = get_introspector()
            report = introspector.introspection_report()
            operational = report.get("operational_count", 0)
            total = report.get("total_capabilities", 0)

            # Update confidence based on operational ratio
            if total > 0:
                ratio = operational / total
                for entity in self.entities.values():
                    if entity.entity_type == EntityType.CAPABILITY:
                        entity.confidence = min(1.0, max(0.0, ratio))
        except Exception:
            pass

        # Update skills confidence
        try:
            from gateway.agent.skills import SkillEngine
            skills_engine = SkillEngine()
            skills = skills_engine.list()
            for skill in skills:
                eid = skill.get("id", "")
                if eid in self.entities:
                    self.entities[eid].confidence = 1.0 if skill.get("usable", False) else 0.5
        except Exception:
            pass

    def get_status(self) -> Dict[str, Any]:
        """Get the current world model status."""
        self._ensure_initialized()

        return {
            "total_entities": len(self.entities),
            "entity_types": {
                et: len([e for e in self.entities.values() if e.entity_type == et])
                for et in set(e.entity_type for e in self.entities.values())
            },
            "total_relationships": sum(len(rels) for rels in self.entity_relationships.values()) // 2,
            "average_confidence": (
                sum(e.confidence for e in self.entities.values()) / len(self.entities)
                if self.entities else 0.0
            ),
            "entities": {eid: e.to_dict() for eid, e in list(self.entities.items())[:20]},  # Top 20
        }

    def get_entity_summary(self) -> Dict[str, Any]:
        """Get a summary of the world model."""
        self._ensure_initialized()

        return {
            "entity_count": len(self.entities),
            "categories": {
                et: {
                    "count": len([e for e in self.entities.values() if e.entity_type == et]),
                    "examples": [e.name for e in [e for e in self.entities.values() if e.entity_type == et][:3]],
                }
                for et in set(e.entity_type for e in self.entities.values())
            },
            "total_relationships": len(self.entity_relationships),
            "key_entities": [
                e.to_dict() for e in sorted(self.entities.values(), key=lambda e: e.confidence, reverse=True)[:5]
            ],
        }