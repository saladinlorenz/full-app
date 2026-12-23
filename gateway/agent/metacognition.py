# -*- coding: utf-8 -*-
"""Metacognition — PROJECT SOVEREIGN Phase 6"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.sovereign_core import get_sovereign_core
from gateway.agent.world_model import WorldModel
from gateway.agent.experience_learning import get_experience_learning_engine
from gateway.agent.autonomous_goal_system import GoalHierarchy

logger = logging.getLogger(__name__)


@dataclass
class MetacognitiveEvaluation:
    """Result of a metacognitive evaluation."""
    evaluation_id: str
    timestamp: str
    mission_id: str
    knowledge_certain: List[str]
    knowledge_verified: List[str]
    knowledge_probable: List[str]
    hypotheses: List[str]
    uncertainty_level: float
    identified_gaps: List[str]
    recommended_strategy: str
    confidence_in_strategy: float
    human_intervention_needed: bool
    notes: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "evaluation_id": self.evaluation_id,
            "timestamp": self.timestamp,
            "mission_id": self.mission_id,
            "knowledge_certain": self.knowledge_certain,
            "knowledge_verified": self.knowledge_verified,
            "knowledge_probable": self.knowledge_probable,
            "hypotheses": self.hypotheses,
            "uncertainty_level": self.uncertainty_level,
            "identified_gaps": self.identified_gaps,
            "recommended_strategy": self.recommended_strategy,
            "confidence_in_strategy": self.confidence_in_strategy,
            "human_intervention_needed": self.human_intervention_needed,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MetacognitiveEvaluation":
        evaluation = cls(
            evaluation_id=data.get("evaluation_id", ""),
            timestamp=data.get("timestamp", datetime.now().isoformat()),
            mission_id=data.get("mission_id", ""),
            knowledge_certain=data.get("knowledge_certain", []),
            knowledge_verified=data.get("knowledge_verified", []),
            knowledge_probable=data.get("knowledge_probable", []),
            hypotheses=data.get("hypotheses", []),
            uncertainty_level=data.get("uncertainty_level", 0.5),
            identified_gaps=data.get("identified_gaps", []),
            recommended_strategy=data.get("recommended_strategy", ""),
            confidence_in_strategy=data.get("confidence_in_strategy", 0.5),
            human_intervention_needed=data.get("human_intervention_needed", False),
            notes=data.get("notes", ""),
        )
        return evaluation


class MetacognitionEngine:
    """Engine for the agent's metacognitive capabilities."""

    def __init__(self):
        self.core = get_sovereign_core()
        self.world_model = WorldModel()
        self.experience = get_experience_learning_engine()
        self.evaluation_history: List[MetacognitiveEvaluation] = []
        self._initialized = False

    def _ensure_initialized(self):
        if not self._initialized:
            self._initialized = True

    def evaluate_before_mission(self, mission_id: str, objective: str) -> MetacognitiveEvaluation:
        """Evaluate the agent's state before a complex mission."""
        self._ensure_initialized()
        knowledge_certain = self._identify_certain_knowledge(objective)
        knowledge_verified = self._identify_verified_knowledge(objective)
        knowledge_probable = self._identify_probable_knowledge(objective)
        hypotheses = self._identify_hypotheses(objective)
        uncertainty_level = self._assess_uncertainty(objective, knowledge_certain, knowledge_verified)
        identified_gaps = self._identify_gaps(objective, knowledge_certain, knowledge_verified, knowledge_probable)
        recommended_strategy, confidence = self._recommend_strategy(identified_gaps, knowledge_certain, knowledge_verified)
        human_intervention = self._needs_human_intervention(uncertainty_level, identified_gaps)
        evaluation = MetacognitiveEvaluation(
            evaluation_id="eval_%d" % int(datetime.now().timestamp()),
            timestamp=datetime.now().isoformat(),
            mission_id=mission_id,
            knowledge_certain=knowledge_certain,
            knowledge_verified=knowledge_verified,
            knowledge_probable=knowledge_probable,
            hypotheses=hypotheses,
            uncertainty_level=uncertainty_level,
            identified_gaps=identified_gaps,
            recommended_strategy=recommended_strategy,
            confidence_in_strategy=confidence,
            human_intervention_needed=human_intervention,
            notes="Pre-mission metacognitive evaluation for: %s" % objective[:100],
        )
        self.evaluation_history.append(evaluation)
        if len(self.evaluation_history) > 100:
            self.evaluation_history = self.evaluation_history[-100:]
        logger.info(
            "Pre-mission evaluation %s: uncertainty=%.2f, gaps=%d, strategy=%s",
            evaluation.evaluation_id, uncertainty_level, len(identified_gaps), recommended_strategy,
        )
        return evaluation

    def evaluate_during_mission(self, mission_id: str, plan_status: str, results: Dict[str, Any]) -> Optional[MetacognitiveEvaluation]:
        """Evaluate during a mission if things are going off-track."""
        self._ensure_initialized()
        if plan_status in ("blocked", "failed", "stalled"):
            evaluation = MetacognitiveEvaluation(
                evaluation_id="eval_during_%d" % int(datetime.now().timestamp()),
                timestamp=datetime.now().isoformat(),
                mission_id=mission_id,
                knowledge_certain=[],
                knowledge_verified=[],
                knowledge_probable=[],
                hypotheses=["Current approach may be suboptimal"],
                uncertainty_level=0.8,
                identified_gaps=["Better approach needed", "Alternative method required"],
                recommended_strategy="switch_approach",
                confidence_in_strategy=0.7,
                human_intervention_needed=plan_status == "failed",
                notes="During-mission evaluation: plan %s, switching strategy" % plan_status,
            )
            self.evaluation_history.append(evaluation)
            return evaluation
        return None

    def evaluate_after_mission(self, mission_id: str, success: bool, results: Dict[str, Any]) -> MetacognitiveEvaluation:
        """Comprehensive post-mission metacognitive analysis."""
        self._ensure_initialized()
        effective_decisions = self._analyze_effective_decisions(mission_id, results) if success else []
        ineffective_decisions = self._analyze_ineffective_decisions(mission_id, results) if not success else []
        errors_and_causes = self._identify_errors_and_causes(mission_id, results)
        acquired_skills = self._identify_acquired_skills(mission_id, results)
        improvements = self._identify_possible_improvements(mission_id, results, errors_and_causes)
        knowledge_certain = self._extract_certain_knowledge(results)
        knowledge_verified = self._extract_verified_knowledge(results)
        knowledge_probable = self._extract_probable_knowledge(results)
        hypotheses = self._extract_hypotheses(mission_id, results)
        uncertainty_level = self._assess_overall_uncertainty(success, results, errors_and_causes)
        recommended_strategy, confidence = self._recommend_future_strategy(success, errors_and_causes, acquired_skills)
        human_intervention = self._would_human_intervention_help(success, errors_and_causes, uncertainty_level)
        evaluation = MetacognitiveEvaluation(
            evaluation_id="eval_after_%d" % int(datetime.now().timestamp()),
            timestamp=datetime.now().isoformat(),
            mission_id=mission_id,
            knowledge_certain=knowledge_certain,
            knowledge_verified=knowledge_verified,
            knowledge_probable=knowledge_probable,
            hypotheses=hypotheses,
            uncertainty_level=uncertainty_level,
            identified_gaps=improvements.get("key_gaps", []),
            recommended_strategy=recommended_strategy,
            confidence_in_strategy=confidence,
            human_intervention_needed=human_intervention,
            notes="Post-mission evaluation: %s success, %d errors analyzed, %d improvements identified" % (
                "" if success else "not ", len(errors_and_causes), len(improvements.get("key_gaps", []))
            ),
        )
        self.evaluation_history.append(evaluation)
        logger.info(
            "Post-mission evaluation %s: uncertainty=%.2f, %d errors, %d improvements",
            evaluation.evaluation_id, uncertainty_level, len(errors_and_causes), len(improvements.get("key_gaps", [])),
        )
        return evaluation

    def _identify_certain_knowledge(self, objective: str) -> List[str]:
        certain = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "completed" and t.objective:
                    if objective.lower() in t.objective.lower():
                        certain.append("Pattern exists: %s" % t.objective[:50])
        for eid, entity in self.world_model.entities.items():
            if entity.confidence >= 0.9:
                certain.append("Entity %s: %s" % (eid, entity.name))
        return certain

    def _identify_verified_knowledge(self, objective: str) -> List[str]:
        verified = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "completed" and t.verification_results:
                    for vr in t.verification_results:
                        if vr.get("status") == "pass":
                            verified.append("Verified in: %s" % t.mission_id)
        return verified

    def _identify_probable_knowledge(self, objective: str) -> List[str]:
        probable = []
        for eid, entity in self.world_model.entities.items():
            if 0.5 <= entity.confidence < 0.9:
                probable.append("Probable: %s (confidence: %.2f)" % (entity.name, entity.confidence))
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "completed_partial":
                    probable.append("Partial success in: %s" % t.mission_id)
        return probable

    def _identify_hypotheses(self, objective: str) -> List[str]:
        hypotheses = [
            "The available capabilities are sufficient for this objective",
            "The described approach will achieve the desired outcome",
            "No unexpected dependencies will block completion",
        ]
        obj_lower = objective.lower()
        if "pdf" in obj_lower or "document" in obj_lower:
            hypotheses.append("PDF/text extraction capabilities are adequate")
        if "code" in obj_lower or "function" in obj_lower:
            hypotheses.append("The required programming language features are available")
        return hypotheses

    def _assess_uncertainty(
        self, objective: str, knowledge_certain: List[str], knowledge_verified: List[str]
    ) -> float:
        base_uncertainty = 0.3
        if knowledge_certain:
            base_uncertainty -= 0.2
        if knowledge_verified:
            base_uncertainty -= 0.1
        identified_gaps = self._identify_gaps(objective, knowledge_certain, knowledge_verified, [])
        if identified_gaps:
            base_uncertainty += 0.3 * len(identified_gaps) / max(1, len(identified_gaps) + 1)
        return max(0.0, min(1.0, base_uncertainty))

    def _identify_gaps(
        self,
        objective: str,
        knowledge_certain: List[str],
        knowledge_verified: List[str],
        knowledge_probable: List[str],
    ) -> List[str]:
        gaps = []
        if not knowledge_certain:
            gaps.append("No certain knowledge about how to accomplish this objective")
        if not knowledge_verified:
            gaps.append("No verified procedures for this type of task")
        if not knowledge_probable:
            gaps.append("No probable patterns or precedents found")
        if not any("sufficient" in h.lower() for h in self._identify_hypotheses(objective)):
            gaps.append("No confirmed hypotheses about approach viability")
        for eid, entity in self.world_model.entities.items():
            if entity.confidence < 0.3:
                gaps.append("Critical capability %s has low confidence (%.2f)" % (entity.name, entity.confidence))
        return gaps

    def _recommend_strategy(
        self, identified_gaps: List[str], knowledge_certain: List[str], knowledge_verified: List[str]
    ) -> Tuple[str, float]:
        if not identified_gaps:
            return "proceed_with_current_approach", 1.0
        if len(identified_gaps) > 3 and any("certain" in g.lower() or "verified" in g.lower() for g in identified_gaps):
            return "research_first", 0.6
        if knowledge_verified and not knowledge_certain:
            return "capability_based", 0.7
        return "skill_development", 0.5

    def _needs_human_intervention(self, uncertainty_level: float, identified_gaps: List[str]) -> bool:
        high_uncertainty = uncertainty_level > 0.7
        critical_gaps = any("critical" in g.lower() or "no certain" in g.lower() for g in identified_gaps)
        return high_uncertainty or critical_gaps

    def _analyze_effective_decisions(self, mission_id: str, results: Dict[str, Any]) -> List[str]:
        decisions = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.mission_id == mission_id and t.status == "completed":
                    if t.verification_results:
                        for vr in t.verification_results:
                            if vr.get("status") == "pass":
                                decisions.append("Decision during: %s led to success" % t.objective[:50])
        return decisions

    def _analyze_ineffective_decisions(self, mission_id: str, results: Dict[str, Any]) -> List[str]:
        decisions = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.mission_id == mission_id and t.status in ("failed", "partial"):
                    if t.errors:
                        for e in t.errors[:3]:
                            decisions.append("Error: %s during: %s" % (e.get("message", "")[:50], t.objective[:50]))
        return decisions

    def _identify_errors_and_causes(self, mission_id: str, results: Dict[str, Any]) -> List[Dict[str, Any]]:
        errors = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.mission_id == mission_id:
                    for e in t.errors:
                        errors.append({
                            "error_id": e.get("type", "unknown"),
                            "message": e.get("message", "")[:100],
                            "cause": e.get("cause", "unknown")[:100],
                            "timestamp": t.start_time.isoformat() if t.start_time else "",
                        })
        return errors

    def _identify_acquired_skills(self, mission_id: str, results: Dict[str, Any]) -> List[str]:
        skills = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.mission_id == mission_id:
                    for tool in t.tool_calls:
                        if "skill" in str(tool).lower():
                            skills.append(str(tool)[:50])
                    for a in t.final_artifacts:
                        if "skill" in str(a).lower():
                            skills.append(str(a)[:50])
        for eid, entity in self.world_model.entities.items():
            if "auto_" in entity.name.lower():
                skills.append(entity.name)
        return list(set(skills))

    def _identify_possible_improvements(
        self, mission_id: str, results: Dict[str, Any], errors_and_causes: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        key_gaps = []
        improvements = {"key_gaps": key_gaps, "suggested_tools": [], "procedural_changes": []}
        for error in errors_and_causes:
            key_gaps.append("Address: %s" % error.get("message", "")[:50])
        if results.get("success", False):
            improvements["suggested_tools"] = ["Keep successful approach"]
        else:
            improvements["suggested_tools"] = ["Explore alternative methods"]
        for error in errors_and_causes[:3]:
            improvements["procedural_changes"].append(
                "Revise step: %s due to: %s" % (error.get("cause", "")[:30], error.get("message", "")[:30])
            )
        return improvements

    def _extract_certain_knowledge(self, results: Dict[str, Any]) -> List[str]:
        return [k for k, v in results.items() if v is True]

    def _extract_verified_knowledge(self, results: Dict[str, Any]) -> List[str]:
        return [k for k, v in results.items() if isinstance(v, (int, float)) and v > 0.5]

    def _extract_probable_knowledge(self, results: Dict[str, Any]) -> List[str]:
        return [k for k, v in results.items() if isinstance(v, str) and len(v) > 10]

    def _extract_hypotheses(self, mission_id: str, results: Dict[str, Any]) -> List[str]:
        hypotheses = []
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.mission_id == mission_id:
                    for h in getattr(t, "hypotheses", []):
                        hypotheses.append("%s: outcome=%s" % (h, results.get("success", False)))
        return hypotheses

    def _assess_overall_uncertainty(
        self, success: bool, results: Dict[str, Any], errors_and_causes: List[Dict[str, Any]]
    ) -> float:
        base = 0.5
        if success:
            base -= 0.3
        else:
            base += 0.3
        base += len(errors_and_causes) * 0.1
        return max(0.0, min(1.0, base))

    def _recommend_future_strategy(
        self, success: bool, errors_and_causes: List[Dict[str, Any]], acquired_skills: List[str]
    ) -> Tuple[str, float]:
        if success and not errors_and_causes:
            return "reuse_successful_approach", 1.0
        elif success and errors_and_causes:
            return "optimize_successful_approach", 0.8
        elif not success and acquired_skills:
            return "apply_new_skills", 0.7
        else:
            return "research_and_develop", 0.5

    def _would_human_intervention_help(
        self, success: bool, errors_and_causes: List[Dict[str, Any]], uncertainty_level: float
    ) -> bool:
        critical_errors = sum(1 for e in errors_and_causes if "critical" in e.get("message", "").lower())
        return critical_errors > 0 or uncertainty_level > 0.8 or not success

    # -------------------------------------------------------- Public API

    def evaluate_mission(
        self, mission_id: str, objective: str, success: bool, results: Dict[str, Any]
    ) -> MetacognitiveEvaluation:
        """Run full metacognitive evaluation cycle for a mission."""
        # Pre-mission evaluation
        pre_eval = self.evaluate_before_mission(mission_id, objective)
        # During-mission evaluation (if needed)
        during_eval = self.evaluate_during_mission(mission_id, results.get("plan_status", "unknown"), results)
        # Post-mission evaluation
        post_eval = self.evaluate_after_mission(mission_id, success, results)
        # Return the most comprehensive evaluation
        return post_eval

    def get_evaluation_history(self) -> List[Dict[str, Any]]:
        """Get the metacognitive evaluation history."""
        return [e.to_dict() for e in self.evaluation_history]

    def get_status(self) -> Dict[str, Any]:
        """Get the metacognition engine status."""
        self._ensure_initialized()
        return {
            "total_evaluations": len(self.evaluation_history),
            "average_uncertainty": (
                sum(e.uncertainty_level for e in self.evaluation_history) / len(self.evaluation_history)
                if self.evaluation_history else 0.0
            ),
            "evals by type": {
                "pre-mission": sum(1 for e in self.evaluation_history if e.mission_id.startswith("eval_pre")),
                "post-mission": sum(1 for e in self.evaluation_history if e.mission_id.startswith("eval_after")),
            },
        }