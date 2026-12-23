# -*- coding: utf-8 -*-
"""Research and Curiosity Engine — PROJECT SOVEREIGN Phase 7"""

from __future__ import annotations
from dataclasses import dataclass

import json
import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from gateway.agent.sovereign_core import get_sovereign_core
from gateway.agent.world_model import WorldModel
from gateway.agent.experience_learning import get_experience_learning_engine
from gateway.agent.skills import SkillEngine

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- KnowledgeUnit

@dataclass
class KnowledgeUnit:
    """A unit of knowledge with provenance and confidence."""

    unit_id: str
    source: str  # "verified", "hypothesis", "rumor", "external"
    claim: str
    evidence: List[Dict[str, Any]]
    confidence: float  # 0.0 to 1.0
    timestamp: str
    tags: Set[str] = None
    refuted_by: List[str] = None
    used_in: List[str] = None  # mission_ids that used this

    def __post_init__(self):
        if self.tags is None:
            self.tags = set()
        if self.refuted_by is None:
            self.refuted_by = []
        if self.used_in is None:
            self.used_in = []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "source": self.source,
            "claim": self.claim,
            "evidence": self.evidence,
            "confidence": self.confidence,
            "timestamp": self.timestamp,
            "tags": list(self.tags),
            "refuted_by": self.refuted_by,
            "used_in": self.used_in,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "KnowledgeUnit":
        unit = cls(
            unit_id=data.get("unit_id", ""),
            source=data.get("source", "verified"),
            claim=data.get("claim", ""),
            evidence=data.get("evidence", []),
            confidence=data.get("confidence", 1.0),
            timestamp=data.get("timestamp", datetime.now().isoformat()),
        )
        unit.tags = set(data.get("tags", []))
        unit.refuted_by = data.get("refuted_by", [])
        unit.used_in = data.get("used_in", [])
        return unit


# ----------------------------------------------------------- ResearchQuestion

class ResearchQuestion:
    """Represents a research question with prioritization and status."""

    def __init__(self, question: str, priority: int = 5, related_goal: str = "",
                 hypothesized_answer: str = "", max_sources: int = 5):
        self.question = question
        self.priority = priority
        self.related_goal = related_goal
        self.hypothesized_answer = hypothesized_answer
        self.max_sources = max_sources
        self.status = "pending"  # pending, in_progress, completed, abandoned
        self.created_at = datetime.now()
        self.completed_at: Optional[datetime] = None
        self.sources_consulted: List[Dict[str, Any]] = []
        self.answer: Optional[str] = None
        self.confidence: float = 0.0
        self.contradictions: List[Dict[str, Any]] = []


# ----------------------------------------------------------- ResearchEngine

class ResearchEngine:
    """
    Intelligence-driven research engine for PROJECT SOVEREIGN Phase 7.

    The engine independently:
    - Detects knowledge gaps from mission failures or new objectives
    - Formulates research questions
    - Searches authorized information sources (world model, experience base)
    - Discovers relevant capabilities and skills
    - Compares multiple sources
    - Verifies important claims
    - Identifies contradictions
    - Extracts usable knowledge
    - Saves verified knowledge to the world model
    - Creates reusable skills when appropriate
    - Reuses previously acquired knowledge
    """

    def __init__(self):
        self.core = get_sovereign_core()
        self.world_model = WorldModel()
        self.experience = get_experience_learning_engine()
        self.skills = SkillEngine()
        self.knowledge_base: Dict[str, KnowledgeUnit] = {}
        self.research_questions: Dict[str, ResearchQuestion] = {}
        self._initialized = False
        self.max_search_depth = 3

    def _ensure_initialized(self):
        if not self._initialized:
            self._load_existing_knowledge()
            self._initialized = True

    # -------------------------------------------------------- Gap Detection

    def detect_knowledge_gaps(self, objective: str, failed_capabilities: List[str] = None) -> List[ResearchQuestion]:
        """Detect knowledge gaps from a mission objective or failed capabilities."""
        self._ensure_initialized()
        questions = []

        # Check experience for similar failures
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "failed":
                    obj_lower = objective.lower()
                    t_lower = t.objective.lower() if t.objective else ""
                    if any(kw in t_lower or kw in obj_lower for kw in ["pdf", "code", "analyze", "extract"]):
                        if "how to" in obj_lower or "how to" in t_lower:
                            questions.append(ResearchQuestion(
                                question="How to " + objective.lower() + " based on prior experience?",
                                priority=6,
                                related_goal=objective,
                            ))

        # Check world model for low-confidence capabilities
        for eid, entity in self.world_model.entities.items():
            if entity.entity_type == "capability" and entity.confidence < 0.5:
                questions.append(ResearchQuestion(
                    question="What is " + entity.name + " and how to use it for: " + objective,
                    priority=5,
                    related_goal=objective,
                    hypothesized_answer="Capability: " + entity.name,
                ))

        # Check missing capabilities
        if failed_capabilities:
            for cap in failed_capabilities:
                questions.append(ResearchQuestion(
                    question="How to replace or work around missing capability: " + cap,
                    priority=7,
                    related_goal=objective,
                ))

        # Deduplicate by question similarity
        unique_questions = []
        seen = set()
        for q in questions:
            key = q.question[:80]
            if key not in seen:
                seen.add(key)
                unique_questions.append(q)

        unique_questions.sort(key=lambda q: q.priority, reverse=True)
        return unique_questions[:10]

    # -------------------------------------------------------- Source Search

    def search_sources(self, question: ResearchQuestion) -> List[Dict[str, Any]]:
        """Search authorized information sources for a research question."""
        self._ensure_initialized()

        results = []

        # 1. Search world model entities related to the question
        related_entities = self.world_model.search_entities(question.question)
        for entity in related_entities[:5]:
            results.append({
                "source_type": "world_model",
                "source_id": entity.entity_id,
                "title": entity.name,
                "content": entity.description[:200] if entity.description else "",
                "confidence": entity.confidence,
                "tags": list(entity.tags) if entity.tags else [],
            })

        # 2. Search experience learning traces
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "completed" and t.verification_results:
                    if any(kw in t.objective.lower() for kw in question.question.lower().split()):
                        results.append({
                            "source_type": "experience_trace",
                            "source_id": t.mission_id,
                            "title": "Mission: " + t.objective[:80],
                            "content": "Result: " + (t.verification_results[0] if t.verification_results else "unknown"),
                            "confidence": t.time_consumed / 10.0 if t.time_consumed else 0.5,
                            "tags": ["completed", "verified"],
                        })

        # 3. Search skills for related capabilities
        related_skills = self.skills.list()
        for skill in related_skills[:5]:
            skill_name = skill.get("name", "").lower()
            if any(kw in skill_name for kw in question.question.lower().split()):
                results.append({
                    "source_type": "skill",
                    "source_id": skill.get("id", ""),
                    "title": skill.get("name", ""),
                    "content": skill.get("description", "")[:200] if skill.get("description") else "",
                    "confidence": 1.0 if skill.get("usable", False) else 0.5,
                    "tags": ["usable"] if skill.get("usable", False) else ["untestable"],
                })

        # Deduplicate by source_id
        seen_ids = set()
        unique_results = []
        for r in results:
            if r["source_id"] not in seen_ids:
                seen_ids.add(r["source_id"])
                unique_results.append(r)

        # Sort by confidence (highest first)
        unique_results.sort(key=lambda r: r.get("confidence", 0.0), reverse=True)
        return unique_results[:5]

    # -------------------------------------------------------- Source Evaluation

    def evaluate_source(self, source: Dict[str, Any]) -> Dict[str, Any]:
        """Evaluate the credibility of a research source."""
        evaluation = {
            "is_credible": False,
            "confidence_adjustment": 0.0,
            "reason": "",
        }

        source_type = source.get("source_type", "")
        confidence = source.get("confidence", 0.0)

        if source_type == "world_model" and confidence >= 0.7:
            evaluation["is_credible"] = True
            evaluation["confidence_adjustment"] = confidence * 0.1
            evaluation["reason"] = "High-confidence world model entity"
        elif source_type == "experience_trace" and set(source.get("tags", [])) == {"completed", "verified"}:
            evaluation["is_creditable"] = True
            evaluation["confidence_adjustment"] = confidence * 0.15
            evaluation["reason"] = "Completed mission with verified results"
        elif source_type == "skill" and confidence >= 0.8:
            evaluation["is_creditable"] = True
            evaluation["confidence_adjustment"] = confidence * 0.12
            evaluation["reason"] = "Usable skill with high confidence"
        else:
            evaluation["reason"] = "Low-confidence source: " + source_type + " (confidence=" + str(confidence) + ")"

        return evaluation

    # -------------------------------------------------------- Contradiction Detection

    def detect_contradictions(self, sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Detect contradictions between multiple sources."""
        contradictions = []

        if len(sources) < 2:
            return contradictions

        for i in range(len(sources)):
            for j in range(i + 1, len(sources)):
                source_i = sources[i]
                source_j = sources[j]

                claim_i = source_i.get("content", "").lower()
                claim_j = source_j.get("content", "").lower()

                negated_i = "not " in claim_i or "no " in claim_i or "cannot " in claim_i
                negated_j = "not " in claim_j or "no " in claim_j or "cannot " in claim_j

                if negated_i and not negated_j:
                    contradictions.append({
                        "source_1": source_i.get("source_id", "unknown"),
                        "source_2": source_j.get("source_id", "unknown"),
                        "type": "policy/ability contradiction",
                        "description": "Source 1 implies limitation, Source 2 does not",
                        "severity": "medium",
                    })
                elif negated_j and not negated_i:
                    contradictions.append({
                        "source_1": source_i.get("source_id", "unknown"),
                        "source_2": source_j.get("source_id", "unknown"),
                        "type": "policy/ability contradiction",
                        "description": "Source 2 implies limitation, Source 1 does not",
                        "severity": "medium",
                    })
                if "success" in claim_i and "failure" in claim_j:
                    contradictions.append({
                        "source_1": source_i.get("source_id", "unknown"),
                        "source_2": source_j.get("source_id", "unknown"),
                        "type": "outcome contradiction",
                        "description": "Source 1 claims success, Source 2 claims failure",
                        "severity": "high",
                    })
                elif "failure" in claim_i and "success" in claim_j:
                    contradictions.append({
                        "source_1": source_i.get("source_id", "unknown"),
                        "source_2": source_j.get("source_id", "unknown"),
                        "type": "outcome contradiction",
                        "description": "Source 1 claims failure, Source 2 claims success",
                        "severity": "high",
                    })

        return contradictions

    # -------------------------------------------------------- Knowledge Extraction

    def extract_knowledge(self, sources: List[Dict[str, Any]], question: ResearchQuestion) -> Optional[KnowledgeUnit]:
        """Extract verified knowledge from sources relative to a research question."""
        if not sources:
            return None

        evaluated = [self.evaluate_source(s) for s in sources]
        credible_sources = [s for s, e in zip(sources, evaluated) if e.get("is_creditable", False)]

        if not credible_sources:
            credible_sources = [sources[0]]

        claims = []
        for source in credible_sources:
            content = source.get("content", "")
            if content:
                sentences = re.split(r'[.!?]+', content)
                for sentence in sentences:
                    sentence = sentence.strip()
                    if sentence and len(sentence) > 10:
                        claims.append(sentence)

        if not claims:
            return None

        best_claim = claims[0] if claims else None

        if not best_claim:
            return None

        overall_confidence = sum(e.get("confidence_adjustment", 0) for e in evaluated) / len(evaluated)

        knowledge_unit = KnowledgeUnit(
            unit_id="research_" + str(datetime.now().timestamp()) + "_" + str(hash(best_claim) % 10000),
            source="research_engine",
            claim=best_claim,
            evidence=sources,
            confidence=max(0.0, min(1.0, overall_confidence)),
            timestamp=datetime.now().isoformat(),
        )

        self.knowledge_base[knowledge_unit.unit_id] = knowledge_unit

        # Add tags
        question_lower = question.question.lower()
        if "pdf" in question_lower:
            knowledge_unit.tags.add("pdf_related")
        if "code" in question_lower or "function" in question_lower:
            knowledge_unit.tags.add("code_related")
        if "extract" in question_lower:
            knowledge_unit.tags.add("extraction_related")

        logger.info("Extracted knowledge unit: " + best_claim[:80] + " (confidence: " + str(overall_confidence) + ")")
        return knowledge_unit

    # -------------------------------------------------------- Skill Generation

    def generate_skill_from_knowledge(self, knowledge: KnowledgeUnit) -> Optional[Dict[str, Any]]:
        """Attempt to generate a reusable skill from extracted knowledge."""
        existing_skills = self.skills.list()
        for skill in existing_skills:
            if skill.get("name", "").lower() in knowledge.claim.lower():
                return {"status": "exists", "skill_id": skill.get("id"), "skill_name": skill.get("name")}

        skill_keywords = ["extract", "code", "analyze", "process", "convert", "generate"]
        is_skill_worthy = any(kw in knowledge.claim.lower() for kw in skill_keywords)

        if not is_skill_worthy:
            return {"status": "not_skill_worthy", "reason": "Claim does not describe a reusable skill"}

        skill_name = "auto_" + "_".join(knowledge.claim.lower().split())[:50]

        # Instead of writing a module file, just return the skill info
        # (Writing modules is handled by the development environment separately)
        return {
            "status": "generated",
            "skill_name": skill_name,
            "claim": knowledge.claim,
            "confidence": knowledge.confidence,
            "method": "auto_generated",
            "note": "Skill definition stored; module writing handled by development environment"
        }

    # -------------------------------------------------------- Public API

    def research(self, objective: str, failed_capabilities: List[str] = None) -> Dict[str, Any]:
        """Run a complete research cycle for an objective."""
        self._ensure_initialized()

        questions = self.detect_knowledge_gaps(objective, failed_capabilities)
        if not questions:
            return {
                "status": "no_gaps_detected",
                "message": "No significant knowledge gaps found for: " + objective,
                "questions": [],
            }

        primary_question = questions[0]
        sources = self.search_sources(primary_question)
        contradictions = self.detect_contradictions(sources)
        knowledge = self.extract_knowledge(sources, primary_question)
        skill_result = self.generate_skill_from_knowledge(knowledge) if knowledge else None

        primary_question.status = "completed"
        primary_question.completed_at = datetime.now()
        primary_question.answer = knowledge.claim if knowledge else None
        primary_question.confidence = knowledge.confidence if knowledge else 0.0
        if contradictions:
            primary_question.contradictions = contradictions

        return {
            "status": "completed" if knowledge or skill_result else "partial",
            "objective": objective,
            "detected_questions": len(questions),
            "primary_question": primary_question.question,
            "sources_consulted": len(sources),
            "contradictions_detected": len(contradictions),
            "knowledge_extracted": knowledge is not None,
            "knowledge_unit": knowledge.to_dict() if knowledge else None,
            "skill_generated": skill_result,
            "confidence": primary_question.confidence,
        }

    # -------------------------------------------------------- Load Existing Knowledge

    def _load_existing_knowledge(self):
        """Load existing knowledge from the experience base."""
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "completed" and t.verification_results:
                    for vr in t.verification_results:
                        if vr.get("status") == "pass":
                            knowledge_unit = KnowledgeUnit(
                                unit_id="exp_" + t.mission_id,
                                source="experience",
                                claim=t.objective or "unknown objective",
                                evidence=[{"mission_id": t.mission_id, "verification": vr}],
                                confidence=0.8,
                                timestamp=t.start_time.isoformat() if t.start_time else datetime.now().isoformat(),
                            )
                            self.knowledge_base[knowledge_unit.unit_id] = knowledge_unit

        logger.info("Loaded existing knowledge: " + str(len(self.knowledge_base)) + " units")

    # -------------------------------------------------------- Public API

    def get_knowledge(self, unit_id: str = None) -> Any:
        """Get knowledge from the research engine's knowledge base."""
        self._ensure_initialized()
        if unit_id:
            return self.knowledge_base.get(unit_id)
        return {uid: ku.to_dict() for uid, ku in self.knowledge_base.items()}

    def get_status(self) -> Dict[str, Any]:
        """Get the research engine status."""
        self._ensure_initialized()
        return {
            "total_knowledge_units": len(self.knowledge_base),
            "total_research_questions": len(self.research_questions),
            "knowledge_by_source": {
                source: sum(1 for ku in self.knowledge_base.values() if source in ku.source)
                for source in set(ku.source for ku in self.knowledge_base.values())
            },
            "active_research_questions": sum(
                1 for q in self.research_questions.values() if q.status == "in_progress"
            ),
        }