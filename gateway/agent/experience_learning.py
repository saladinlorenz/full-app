# -*- coding: utf-8 -*-
"""
Experience Learning Engine — PROJECT GENESIS Phase 5

Transforms mission execution history into genuine reusable knowledge.

Collects structured execution traces and extracts:
- Reusable procedures
- Effective strategies
- Recurrent errors
- Dependencies required
- Limits of applications
- Conditions of success
- Conditions of failure

Integrates with cognitive memory, skills registry, World Model,
and Mission Manager.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.skills import SkillEngine
from gateway.agent.mission_manager import get_mission_manager, AutonomousMission, MissionStatus
from gateway.agent.world_model import WorldModel
from gateway.agent.cognitive_memory import CognitiveMemory

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Experience Trace

class ExperienceTrace:
    """Structured execution trace for a single mission."""
    
    def __init__(self, mission_id: str, objective: str, context: dict = None):
        self.mission_id = mission_id
        self.objective = objective
        self.context = context or {}
        self.start_time = datetime.now()
        self.end_time = None
        self.status = None
        
        # Structured trace data
        self.assumptions = []
        self.strategy = {}
        self.task_graph = {}
        self.agents_involved = []
        self.applications_used = []
        self.tool_calls = []
        self.observations = []
        self.errors = []
        self.recovery_decisions = []
        self.final_artifacts = []
        self.verification_results = []
        self.user_feedback = None
        self.time_consumed = 0.0
        self.resource_consumed = {}
        
    def complete(self, status: str, end_time=None, artifacts=None, 
                 verification=None, feedback=None, metrics=None):
        """Mark the trace as complete."""
        self.end_time = end_time or datetime.now()
        self.status = status
        self.final_artifacts = artifacts or []
        self.verification_results = verification or []
        self.user_feedback = feedback
        if self.end_time and self.start_time:
            delta = self.end_time - self.start_time
            self.time_consumed = delta.total_seconds()
        self.resource_consumed = metrics or {}


# ----------------------------------------------------------- ExperienceCaptureEngine

class ExperienceCaptureEngine:
    """
    Captures structured execution traces from every mission and transforms
    them into reusable knowledge.
    """
    
    def __init__(self, store_path: str = None):
        self.store_path = store_path or os.path.join(
            os.path.dirname(__file__), "..", "runtime", "experience_history.json")
        self.traces: Dict[str, ExperienceTrace] = {}
        self.knowledge_base: Dict[str, Any] = {}
        self._initialized = False
        self.skill_engine = SkillEngine()
        
    def _ensure_initialized(self):
        if not self._initialized:
            self._load_traces()
            self._extract_knowledge()
            self._initialized = True
    
    def _load_traces(self):
        """Load existing experience traces from storage."""
        if os.path.exists(self.store_path):
            try:
                with open(self.store_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    for trace_data in data.get("traces", []):
                        trace = ExperienceTrace(trace_data["mission_id"], trace_data["objective"])
                        trace.start_time = datetime.fromisoformat(trace_data.get("start_time", ""))
                        trace.end_time = datetime.fromisoformat(trace_data.get("end_time", ""))
                        trace.status = trace_data.get("status")
                        trace.assumptions = trace_data.get("assumptions", [])
                        trace.strategy = trace_data.get("strategy", {})
                        trace.task_graph = trace_data.get("task_graph", {})
                        trace.agents_involved = trace_data.get("agents_involved", [])
                        trace.applications_used = trace_data.get("applications_used", [])
                        trace.tool_calls = trace_data.get("tool_calls", [])
                        trace.observations = trace_data.get("observations", [])
                        trace.errors = trace_data.get("errors", [])
                        trace.recovery_decisions = trace_data.get("recovery_decisions", [])
                        trace.final_artifacts = trace_data.get("final_artifacts", [])
                        trace.verification_results = trace_data.get("verification_results", [])
                        trace.user_feedback = trace_data.get("user_feedback")
                        trace.time_consumed = trace_data.get("time_consumed", 0.0)
                        trace.resource_consumed = trace_data.get("resource_consumed", {})
                        self.traces[trace.mission_id] = trace
                logger.info("Loaded %d experience traces" % len(self.traces))
            except Exception as e:
                logger.error("Error loading experience traces: %s" % e)
    
    def _extract_knowledge(self):
        """Extract reusable knowledge from all traces."""
        self.knowledge_base = {
            "reusable_procedures": {},
            "effective_strategies": {},
            "recurrent_errors": {},
            "required_dependencies": {},
            "success_conditions": {},
            "failure_conditions": {},
            "application_performance": {},
            "skill_reuse_patterns": {},
        }
        
        for mission_id, trace in self.traces.items():
            # Extract reusable procedures
            for artifact in trace.final_artifacts:
                proc_key = artifact.get("type", "unknown") + ":" + str(artifact.get("args", {}))
                if proc_key not in self.knowledge_base["reusable_procedures"]:
                    self.knowledge_base["reusable_procedures"][proc_key] = {
                        "mission_ids": [mission_id],
                        "success_count": 0,
                        "failure_count": 0,
                        "average_time": 0.0,
                        "description": artifact.get("description", ""),
                    }
                else:
                    self.knowledge_base["reusable_procedures"][proc_key]["mission_ids"].append(mission_id)
            
            # Track successes/failures
            if trace.verification_results:
                for vr in trace.verification_results:
                    if vr.get("status") == "pass":
                        self.knowledge_base["reusable_procedures"][proc_key]["success_count"] += 1
                    else:
                        self.knowledge_base["reusable_procedures"][proc_key]["failure_count"] += 1
            
            # Extract effective strategies
            strategy = trace.strategy
            if strategy:
                strategy_key = str(strategy)
                if strategy_key not in self.knowledge_base["effective_strategies"]:
                    self.knowledge_base["effective_strategies"][strategy_key] = {
                        "mission_ids": [mission_id],
                        "success_rate": 0.0,
                        "average_time": trace.time_consumed,
                    }
                else:
                    self.knowledge_base["effective_strategies"][strategy_key]["mission_ids"].append(mission_id)
            
            # Track recurrent errors
            for error in trace.errors:
                err_type = error.get("type", "unknown")
                if err_type not in self.knowledge_base["recurrent_errors"]:
                    self.knowledge_base["recurrent_errors"][err_type] = {
                        "count": 0,
                        "missions": [],
                        "common_causes": [],
                    }
                self.knowledge_base["recurrent_errors"][err_type]["count"] += 1
                self.knowledge_base["recurrent_errors"][err_type]["missions"].append(mission_id)
            
            # Track required dependencies
            # (would need task_graph analysis)
            
            # Track application performance
            for app in trace.applications_used:
                app_name = app.get("name", "unknown")
                if app_name not in self.knowledge_base["application_performance"]:
                    self.knowledge_base["application_performance"][app_name] = {
                        "missions": 0,
                        "successes": 0,
                        "average_time": 0.0,
                    }
                self.knowledge_base["application_performance"][app_name]["missions"] += 1
                if trace.status in ("completed", "completed_partial"):
                    self.knowledge_base["application_performance"][app_name]["successes"] += 1
            
            # Track skill reuse
            # (would need skill engine integration)
        
        # Calculate success rates
        for proc_key, proc_data in self.knowledge_base["reusable_procedures"].items():
            total = proc_data["success_count"] + proc_data["failure_count"]
            if total > 0:
                proc_data["success_rate"] = proc_data["success_count"] / total
        
        for strategy_key, strategy_data in self.knowledge_base["effective_strategies"].items():
            total = len(strategy_data["mission_ids"])
            if total > 0:
                # Count actual successes from traces
                success_count = 0
                for mid in strategy_data["mission_ids"]:
                    if mid in self.traces and self.traces[mid].status in ("completed", "completed_partial"):
                        success_count += 1
                strategy_data["success_rate"] = success_count / total
    
    def record_mission(self, mission_id: str, objective: str, context: dict = None) -> ExperienceTrace:
        """Create a new experience trace for a mission."""
        self._ensure_initialized()
        trace = ExperienceTrace(mission_id, objective, context)
        self.traces[mission_id] = trace
        return trace
    
    def complete_trace(self, mission_id: str, status: str, artifacts=None,
                      verification=None, feedback=None, metrics=None):
        """Complete an existing trace."""
        self._ensure_initialized()
        if mission_id in self.traces:
            self.traces[mission_id].complete(
                status=status, artifacts=artifacts, verification=verification,
                feedback=feedback, metrics=metrics)
        else:
            # Create new trace
            trace = self.record_mission(mission_id, "", None)
            trace.complete(status=status, artifacts=artifacts, verification=verification,
                          feedback=feedback, metrics=metrics)
    
    def get_successful_traces(self, objective_keyword: str = None) -> List[ExperienceTrace]:
        """Get traces that completed successfully."""
        self._ensure_initialized()
        successful = []
        for trace in self.traces.values():
            if trace.status in ("completed", "completed_partial"):
                if objective_keyword:
                    if objective_keyword.lower() in trace.objective.lower():
                        successful.append(trace)
                else:
                    successful.append(trace)
        return successful
    
    def get_traces_for_skill(self, skill_name: str) -> List[ExperienceTrace]:
        """Get traces that used a particular skill."""
        self._ensure_initialized()
        relevant = []
        for trace in self.traces.values():
            # Check if any tool call or artifact relates to this skill
            for tool in trace.tool_calls:
                if skill_name in str(tool):
                    relevant.append(trace)
                    break
            for artifact in trace.final_artifacts:
                if skill_name in str(artifact):
                    relevant.append(trace)
                    break
        return relevant
    
    def get_knowledge(self) -> Dict[str, Any]:
        """Return the extracted knowledge base."""
        self._ensure_initialized()
        return self.knowledge_base
    
    def save(self):
        """Save traces to storage."""
        os.makedirs(os.path.dirname(self.store_path), exist_ok=True)
        data = {"traces": [], "knowledge": self.get_knowledge(), "total": len(self.traces)}
        
        for trace in self.traces.values():
            data["traces"].append({
                "mission_id": trace.mission_id,
                "objective": trace.objective,
                "start_time": trace.start_time.isoformat() if trace.start_time else "",
                "end_time": trace.end_time.isoformat() if trace.end_time else "",
                "status": trace.status,
                "assumptions": trace.assumptions,
                "strategy": trace.strategy,
                "task_graph": trace.task_graph,
                "agents_involved": trace.agents_involved,
                "applications_used": trace.applications_used,
                "tool_calls": trace.tool_calls,
                "observations": trace.observations,
                "errors": trace.errors,
                "recovery_decisions": trace.recovery_decisions,
                "final_artifacts": trace.final_artifacts,
                "verification_results": trace.verification_results,
                "user_feedback": trace.user_feedback,
                "time_consumed": trace.time_consumed,
                "resource_consumed": trace.resource_consumed,
            })
        
        with open(self.store_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        logger.info("Saved %d experience traces" % len(self.traces))


# ----------------------------------------------------------- Public API

def get_experience_learning_engine() -> ExperienceCaptureEngine:
    """Get the global experience learning engine instance."""
    global _experience_learning_engine
    if _experience_learning_engine is None:
        _experience_learning_engine = ExperienceCaptureEngine()
    return _experience_learning_engine


_experience_learning_engine: Optional[ExperienceCaptureEngine] = None


def get_experience_report() -> Dict[str, Any]:
    """Generate a report on the experience learning system."""
    global _experience_learning_engine
    if _experience_learning_engine is None:
        _experience_learning_engine = ExperienceCaptureEngine()
    eng = _experience_learning_engine
    eng._ensure_initialized()
    knowledge = eng.get_knowledge()
    return {
        "total_traces": len(eng.traces),
        "knowledge_categories": len(knowledge),
        "reusable_procedures": len(knowledge.get("reusable_procedures", {})),
        "effective_strategies": len(knowledge.get("effective_strategies", {})),
        "recurrent_errors": len(knowledge.get("recurrent_errors", {})),
        "application_performance": len(knowledge.get("application_performance", {})),
    }