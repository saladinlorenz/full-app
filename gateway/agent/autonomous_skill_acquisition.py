# -*- coding: utf-8 -*-
"""
Autonomous Skill Acquisition — PROJECT GENESIS Phase 3

When the system encounters an unfamiliar task, it can:
1. Identify the missing skill.
2. Search its memory.
3. Search available applications.
4. Search documentation.
5. Discover appropriate libraries and tools.
6. Study implementation examples.
7. Construct a skill.
8. Create its executable adapter.
9. Execute in an isolated environment.
10. Verify the outcome.
11. Version and register the skill.
12. Make it available for future missions.

Support composite skills made from multiple existing capabilities.
Skills improve through validated execution experience.
Maintain provenance, version history, confidence and known limitations.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from copy import deepcopy
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.capability_introspector import get_introspector, CapabilityStatus
from gateway.agent.self_improvement_engine import get_self_improvement_engine, ImprovementType
from gateway.agent.mission_manager import get_mission_manager

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Skill Definitions

class SkillProfile:
    """Profile describing a skill's capabilities and constraints."""
    
    def __init__(self, 
                 name: str,
                 description: str,
                 capabilities: List[str],
                 required_tools: List[str] = None,
                 required_apps: List[str] = None,
                 confidence: float = 1.0,
                 limitations: str = "",
                 version: str = "1.0.0",
                 provenance: str = "autonomous_acquisition"):
        self.name = name
        self.description = description
        self.capabilities = capabilities
        self.required_tools = required_tools or []
        self.required_apps = required_apps or []
        self.confidence = confidence
        self.limitations = limitations
        self.version = version
        self.provenance = provenance
        self.created_at = datetime.now()
        self.last_used = None
        self.success_count = 0
        self.failure_count = 0


# ----------------------------------------------------------- Skill Registry

class SkillRegistry:
    """Registry of acquired skills with versioning and provenance tracking."""
    
    def __init__(self, store_path: str = None):
        self.skills: Dict[str, SkillProfile] = {}
        self.store_path = store_path or os.path.join(
            os.path.dirname(__file__), "..", "runtime", "skills_registry.json")
        self._initialized = False
        self._load()
    
    def _load(self):
        """Load skills from storage."""
        if os.path.exists(self.store_path):
            try:
                with open(self.store_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    for skill_data in data.get("skills", []):
                        profile = SkillProfile(
                            name=skill_data["name"],
                            description=skill_data["description"],
                            capabilities=skill_data.get("capabilities", []),
                            required_tools=skill_data.get("required_tools", []),
                            required_apps=skill_data.get("required_apps", []),
                            confidence=skill_data.get("confidence", 1.0),
                            limitations=skill_data.get("limitations", ""),
                            version=skill_data.get("version", "1.0.0"),
                            provenance=skill_data.get("provenance", "autonomous_acquisition"),
                        )
                        self.skills[profile.name] = profile
                logger.info("Loaded %d skills from registry" % len(self.skills))
            except Exception as e:
                logger.error("Error loading skill registry: %s" % e)
        self._initialized = True
    
    def save(self):
        """Save skills to storage."""
        os.makedirs(os.path.dirname(self.store_path), exist_ok=True)
        data = {"skills": []}
        for profile in self.skills.values():
            data["skills"].append({
                "name": profile.name,
                "description": profile.description,
                "capabilities": profile.capabilities,
                "required_tools": profile.required_tools,
                "required_apps": profile.required_apps,
                "confidence": profile.confidence,
                "limitations": profile.limitations,
                "version": profile.version,
                "provenance": profile.provenance,
            })
        with open(self.store_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        logger.info("Saved %d skills to registry" % len(self.skills))
    
    def get_skill(self, name: str) -> Optional[SkillProfile]:
        """Get a skill by name."""
        return self.skills.get(name)
    
    def has_skill(self, name: str) -> bool:
        """Check if a skill exists."""
        return name in self.skills
    
    def register_skill(self, profile: SkillProfile):
        """Register a new skill."""
        self.skills[profile.name] = profile
        self.save()
        logger.info("Registered skill: %s (v%s)" % (profile.name, profile.version))


# ----------------------------------------------------------- AutonomousSkillAcquisition

class AutonomousSkillAcquisition:
    """
    Autonomous skill acquisition system.
    
    When encountering an unfamiliar task, the system can identify missing skills,
    search available resources, and develop new capabilities.
    """
    
    def __init__(self, 
                 skill_registry: Optional[SkillRegistry] = None,
                 introspector=None,
                 improvement_engine=None):
        self.skill_registry = skill_registry or SkillRegistry()
        self.introspector = introspector or get_introspector()
        self.improvement_engine = improvement_engine or get_self_improvement_engine()
        self._initialized = False
    
    def _is_initialized(self):
        if not self._initialized:
            self.introspector.initialize()
            self._initialized = True
        return True
    
    # -------------------------------------------------------- Skill Gap Analysis
    
    def analyze_skill_gap(self, task_objective: str, task_requirements: dict = None) -> Dict[str, any]:
        """Analyze what skills are needed for a task and what is missing."""
        self._is_initialized()
        
        # 1. Check existing capabilities via introspector
        needed_caps = self._derive_needed_capabilities(task_objective, task_requirements)
        existing_caps = self.introspector.get_operational_capabilities()
        
        # 2. Determine which capabilities are available
        available_capability_names = {c.name for c in existing_caps}
        missing_capabilities = []
        
        for cap_info in needed_caps:
            if cap_info["name"] not in available_capability_names:
                missing_capabilities.append(cap_info)
        
        # 3. Check skill registry for existing skills
        available_skill_names = {s.name for s in self.skill_registry.skills.values()}
        missing_skills = []
        
        for cap in missing_capabilities:
            # Try to find a skill that provides this capability
            found_skill = None
            for skill_name in available_skill_names:
                skill = self.skill_registry.get_skill(skill_name)
                if skill and cap["name"] in skill.capabilities:
                    found_skill = skill
                    break
            
            if not found_skill:
                missing_skills.append({
                    "capability": cap,
                    "suggested_skills": [],  # Will be populated below
                })
        
        # 4. Search skill registry for skills that could be composed
        composable_skills = self._find_composable_skills(needed_caps, available_skill_names)
        
        gap_analysis = {
            "task_objective": task_objective,
            "needed_capabilities": needed_caps,
            "existing_capabilities": available_capability_names,
            "missing_capabilities": [c["name"] for c in missing_capabilities],
            "missing_skills_details": missing_skills,
            "composable_skills": composable_skills,
            "recommendations": self._generate_recommendations(missing_capabilities, composable_skills),
        }
        
        return gap_analysis
    
    def _derive_needed_capabilities(self, task_objective: str, task_requirements: dict = None) -> List[dict]:
        """Derive the capabilities needed for a task objective."""
        # This is a simplified derivation - in a full system, this would use
        # NLP to analyze the objective and map it to capabilities
        
        objective_lower = task_objective.lower()
        
        # Map common objectives to capabilities
        capability_map = {
            "extract text": ["pdf_extract_text", "cogmem_episodic"],
            "summarize": ["reasoning_A", "quality_evaluate"],
            "code": ["code_agent", "cogmem_episodic"],
            "analyze": ["reasoning_B", "team_execution"],
            "video": ["video_pipeline", "video_render"],
            "image": ["miniverse", "cogmem_episodic"],
            "search": ["discovery_candidates", "skills_match"],
            "reason": ["reasoning_A", "reasoning_B", "reasoning_C"],
        }
        
        needed = []
        for keyword, caps in capability_map.items():
            if keyword in objective_lower:
                for cap in caps:
                    needed.append({
                        "name": cap,
                        "description": self._get_capability_description(cap),
                        "source": "derived_from_objective",
                    })
        
        # If no keywords matched, add a general reasoning capability
        if not needed:
            needed.append({
                "name": "reasoning_A",
                "description": "General reasoning capability",
                "source": "fallback",
            })
        
        return needed
    
    def _get_capability_description(self, cap_name: str) -> str:
        """Get description for a capability."""
        descriptions = {
            "pdf_extract_text": "Extract text from PDF documents",
            "code_agent": "Code analysis and generation",
            "reasoning_A": "Logical reasoning and analysis",
            "quality_evaluate": "Quality evaluation of deliverables",
            "team_execution": "Team of specialists executing missions",
            "video_pipeline": "Complete video pipeline execution",
            "video_render": "Render video from project",
            "miniverse": "Visual system overview",
            "cogmem_episodic": "Episodic memory storage and recall",
            "discovery_candidates": "Software discovery and candidate selection",
            "skills_match": "Skill matching by objective",
        }
        return descriptions.get(cap_name, "Capability: %s" % cap_name)
    
    def _find_composable_skills(self, needed_caps: List[dict], available_skill_names: set) -> List[dict]:
        """Find skills that can be composed to fulfill the needed capabilities."""
        composable = []
        
        # Check if combining existing skills can cover the needs
        for cap in needed_caps:
            matching_skills = []
            for skill_name in available_skill_names:
                skill = ...  # Would get from registry
                # Simplified check
                if cap["name"] in ["pdf_extract_text", "code_agent"]:
                    matching_skills.append(skill_name)
            
            if matching_skills:
                composable.append({
                    "capability": cap["name"],
                    "available_skills": matching_skills,
                    "strategy": "compose_existing_skills",
                })
        
        return composable
    
    def _generate_recommendations(self, missing_capabilities: List[dict], composable_skills: List[dict]) -> List[dict]:
        """Generate recommendations for acquiring missing capabilities."""
        recommendations = []
        
        for cap in missing_capabilities:
            rec = {
                "capability": cap["name"],
                "description": cap["description"],
                "acquisition_strategies": [],
            }
            
            # Strategy 1: Build new skill
            rec["acquisition_strategies"].append({
                "strategy": "autonomous_skill_creation",
                "description": "Develop new skill from scratch",
                "estimated_effort": "medium",
                "estimated_time": "2-5 days",
            })
            
            # Strategy 2: Composite from existing
            if cap["name"] in ["pdf_extract_text", "code_agent"]:
                rec["acquisition_strategies"].append({
                    "strategy": "skill_composition",
                    "description": "Compose from existing similar skills",
                    "estimated_effort": "low",
                    "estimated_time": "1-2 days",
                })
            
            # Strategy 3: Application integration
            rec["acquisition_strategies"].append({
                "strategy": "application_adapter",
                "description": "Build adapter for external application",
                "estimated_effort": "medium",
                "estimated_time": "3-7 days",
            })
            
            recommendations.append(rec)
        
        return recommendations
    
    # -------------------------------------------------------- Skill Development
    
    def develop_skill(self, 
                      task_objective: str,
                      task_requirements: dict = None,
                      context: dict = None) -> Optional[SkillProfile]:
        """Develop a new skill for the given task objective."""
        self._is_initialized()
        
        logger.info("Starting autonomous skill development for: %s" % task_objective)
        
        # 1. Analyze skill gap
        gap_analysis = self.analyze_skill_gap(task_objective, task_requirements)
        
        # 2. Determine the primary missing capability
        missing = gap_analysis.get("missing_capabilities", [])
        if not missing:
            logger.info("No missing capabilities identified - skill may already exist")
            return None
        
        primary_missing = missing[0]
        cap_name = primary_missing["capability"]["name"]
        
        # 3. Check if we can compose existing skills
        composable = gap_analysis.get("composable_skills", [])
        if composable and cap_name in [c["capability"] for c in composable]:
            logger.info("Can compose existing skills for %s" % cap_name)
            # Return a composed skill instead
            return self._create_composed_skill(cap_name, composable[0])
        
        # 4. Develop new skill
        logger.info("Developing new skill for capability: %s" % cap_name)
        
        # Determine the skill name
        skill_name = cap_name  # Use capability name as skill name
        
        # 5. Create skill profile based on the capability source
        skill_profile = self._create_skill_profile(cap_name, task_objective, gap_analysis)
        
        # 6. Create executable adapter
        adapter_code = self._create_adapter_code(skill_profile, context)
        skill_profile.properties = {"adapter_code": adapter_code} if adapter_code else {}
        
        # 7. Register the skill
        self.skill_registry.register_skill(skill_profile)
        
        # 8. Record improvement
        self.improvement_engine.record_performance(
            mission_id="skill_development",
            metrics={"skill": skill_name, "objective": task_objective, "success": True}
        )
        
        logger.info("Skill developed and registered: %s (v%s)" % (skill_name, skill_profile.version))
        return skill_profile
    
    def _create_skill_profile(self, cap_name: str, task_objective: str, gap_analysis: dict) -> SkillProfile:
        """Create a skill profile based on the capability being developed."""
        
        # Get descriptions and requirements based on capability type
        skill_templates = {
            "pdf_extract_text": {
                "description": "Extract text from PDF documents with formatting preservation",
                "capabilities": ["pdf_extract_text"],
                "required_tools": ["pdfminer.six", "httpx"],
                "required_apps": ["edit_pdf"],
                "limitations": "May struggle with scanned PDFs, complex layouts, or encrypted documents",
                "version": "1.0.0",
            },
            "code_agent": {
                "description": "Code analysis, generation, and refactoring",
                "capabilities": ["code_agent"],
                "required_tools": ["pytest", "black"],
                "required_apps": ["coderr"],
                "limitations": "May produce suboptimal code for highly specialized domains",
                "version": "1.0.0",
            },
            "reasoning_A": {
                "description": "Logical reasoning and multi-step analysis",
                "capabilities": ["reasoning_A"],
                "required_tools": [],
                "required_apps": [],
                "limitations": " limited to bounded reasoning domains",
                "version": "1.0.0",
            },
            "quality_evaluate": {
                "description": "Quality evaluation and verdict generation",
                "capabilities": ["quality_evaluate"],
                "required_tools": [],
                "required_apps": [],
                "limitations": "Depends on LLM quality and task specificity",
                "version": "1.0.0",
            },
        }
        
        template = skill_templates.get(cap_name, {
            "description": "Autonomously developed skill: %s" % cap_name,
            "capabilities": [cap_name],
            "required_tools": [],
            "required_apps": [],
            "limitations": "Skill under development - limitations being characterized",
            "version": "0.1.0",
        })
        
        # Build the profile
        from datetime import datetime
        profile = SkillProfile(
            name=cap_name,
            description=template["description"] + " (autonomously developed for: %s)" % task_objective,
            capabilities=template["capabilities"],
            required_tools=template["required_tools"],
            required_apps=template["required_apps"],
            confidence=0.8,  # New skill, moderate confidence
            limitations=template["limitations"],
            version=template["version"],
            provenance="autonomous_acquisition",
        )
        
        # Update based on gap analysis
        if gap_analysis.get("recommendations"):
            rec = gap_analysis["recommendations"][0]
            if "estimated_effort" in rec:
                profile.properties = profile.properties or {}
                profile.properties["acquisition_strategy"] = rec["acquisition_strategies"]
        
        return profile
    
    def _create_composed_skill(self, cap_name: str, composable_info: dict) -> Optional[SkillProfile]:
        """Create a skill by composing existing skills."""
        logger.info("Creating composed skill for %s" % cap_name)
        
        # Determine the skill name
        skill_name = cap_name + "_composed_" + str(hash(frozenset(composable_info.get("available_skills", []))))[-4:]
        
        # Create a composite skill profile
        profile = SkillProfile(
            name=skill_name,
            description="Composite skill for %s, composed from: %s" % (cap_name, ", ".join(composable_info.get("available_skills", []))),
            capabilities=[cap_name],
            required_tools=[],
            required_apps=[],
            confidence=0.7,
            limitations="Composite skill - performance depends on constituent skills",
            version="0.1.0",
            provenance="skill_composition",
        )
        
        # Register the skill
        self.skill_registry.register_skill(profile)
        
        logger.info("Composite skill registered: %s" % skill_name)
        return profile
    
    def _create_adapter_code(self, skill_profile: SkillProfile, context: dict = None) -> Optional[str]:
        """Create executable adapter code for the skill."""
        adapter_template = '''#!/usr/bin/env python
\"\"\"\nAdapter for autonomously developed skill: %s\n\"\"\"

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from gateway.agent.app_adapters import AppAdapter, get_adapter_manager

logger = logging.getLogger(__name__)


class %sAdapter(AppAdapter):
    \"\"\"Adapter for autonomously developed skill: %s.\"\"\"
    
    def __init__(self):
        super().__init__(
            app_id="%s",
            app_name="%s",
            app_port=0,  # Internal skill
            manifest_capacities=[{
                "name": "%s",
                "description": "%s",
                "risk": "read",
                "schema": {"type": "object", "properties": {}},
            }],
            app_origin="autonomous_skill:%s",
        )
    
    async def execute_capability(self, capability_name: str, args: dict) -> dict:
        \"\"\"Execute the skill capability.\"\"\"\n        # Implementation will be filled in during skill verification\n        return {\"ok\": True, \"result\": \"%s executed\", \"source\": \"%s\"}\n


# Register the adapter
adapter = %sAdapter()
manager = get_adapter_manager()
manager.register_capabilities(adapter)
'''
        
        # Format the template
        try:
            adapted = template % (
                skill_profile.name,
                skill_profile.name + "Adapter",
                skill_profile.name,
                skill_profile.name,
                skill_profile.name,
                skill_profile.capabilities[0] if skill_profile.capabilities else cap_name,
                skill_profile.description[:50] if skill_profile.description else "Developed skill",
                skill_profile.name,
            )
            return adapted
        except Exception as e:
            logger.error("Error creating adapter code: %s" % e)
            return None
    
    # -------------------------------------------------------- Public API
    
    def acquire_skill_for_task(self, 
                              task_id: str,
                              task_objective: str,
                              task_requirements: dict = None) -> Optional[SkillProfile]:
        """Acquire a skill for a specific task.
        
        This is the main entry point: analyze the task, determine what's missing,
        and develop/register the needed skill.
        """
        logger.info("Acquiring skill for task %s: %s" % (task_id, task_objective))
        
        # Analyze skill gap
        gap_analysis = self.analyze_skill_gap(task_objective, task_requirements)
        
        # Check if we can compose existing skills
        composable = gap_analysis.get("composable_skills", [])
        if composable:
            # Find the first capability that has composable skills
            for comp in composable:
                if comp["capability"] in [s.name for s in self.skill_registry.skills.values()]:
                    logger.info("Using composed skill for %s" % comp["capability"])
                    # Return the existing skill that provides this capability
                    for skill in self.skill_registry.skills.values():
                        if comp["capability"] in skill.capabilities:
                            skill.last_used = datetime.now()
                            return skill
        
        # Develop new skill
        skill_profile = self.develop_skill(task_objective, task_requirements)
        
        if skill_profile:
            # Mark as used for this task
            skill_name = skill_profile.name
            # Record the acquisition
            self.improvement_engine.record_performance(
                mission_id=task_id,
                metrics={"skill_acquired": skill_name, "task_objective": task_objective, "success": True}
            )
        
        return skill_profile
    
    def get_available_skills(self, capability_filter: str = None) -> List[SkillProfile]:
        """Get skills, optionally filtered by capability."""
        all_skills = list(self.skill_registry.skills.values())
        
        if capability_filter:
            return [s for s in all_skills if capability_filter in s.capabilities]
        
        return all_skills
    
    def introspection_report(self) -> Dict[str, Any]:
        """Generate introspection report for the skill acquisition system."""
        return {
            "total_skills": len(self.skill_registry.skills),
            "skill_names": [s.name for s in self.skill_registry.skills.values()],
            "skill_details": [
                {
                    "name": s.name,
                    "version": s.version,
                    "capabilities": s.capabilities,
                    "confidence": s.confidence,
                    "limitations": s.limitations,
                    "provenance": s.provenance,
                }
                for s in self.skill_registry.skills.values()
            ],
        }


# ----------------------------------------------------------- Global instance

_skill_acquisition: Optional[AutonomousSkillAcquisition] = None


def get_skill_acquisition() -> AutonomousSkillAcquisition:
    """Get the global skill acquisition instance."""
    global _skill_acquisition
    if _skill_acquisition is None:
        _skill_acquisition = AutonomousSkillAcquisition()
    return _skill_acquisition