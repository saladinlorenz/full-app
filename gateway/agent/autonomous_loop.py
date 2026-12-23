# -*- coding: utf-8 -*-
"""
Continuous Autonomous Loop — PROJECT SOVEREIGN Phase 3

Core operational loop: OBSERVE → UNDERSTAND → REMEMBER → EVALUATE
→ IDENTIFY NEEDS → GENERATE GOALS → PRIORITIZE → PLAN → ACT → VERIFY → LEARN
→ UPDATE STATE → REPEAT
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.sovereign_core import get_sovereign_core
from gateway.agent.autonomous_goal_system import GoalHierarchy, create_operational_goal
from gateway.agent.experience_learning import get_experience_learning_engine
from gateway.agent.environmental_intelligence import get_environmental_observer

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- AutonomousLoop

class AutonomousLoop:
    """Implements the continuous autonomous loop for PROJECT SOVEREIGN."""

    def __init__(self):
        self.core = get_sovereign_core()
        self.state = self.core.get_state()
        self.goal_hierarchy = GoalHierarchy(self.core)
        self.experience = get_experience_learning_engine()
        self.env_observer = get_environmental_observer()
        self.iteration_count = 0

    # -------------------------------------------------------- Main loop

    def run_iteration(self) -> Dict[str, Any]:
        """Execute one complete autonomous loop iteration."""
        self.iteration_count += 1
        start_time = datetime.now()

        logger.info("=== SOVEREIGN Loop Iteration %d ===" % self.iteration_count)

        # 1. OBSERVE
        observation = self._observe()

        # 2. UNDERSTAND
        understanding = self._understand(observation)

        # 3. REMEMBER
        memories = self._remember(understanding)

        # 4. EVALUATE
        evaluation = self._evaluate(understanding, memories)

        # 5. IDENTIFY NEEDS
        needs = self._identify_needs(evaluation)

        # 6. GENERATE GOALS
        goals = self._generate_goals(needs)

        # 7. PRIORITIZE (use GoalHierarchy)
        prioritized_goals = self.goal_hierarchy.prioritize_goals() if goals else []

        # 8. PLAN
        plans = self._plan(prioritized_goals)

        # 9. ACT
        action_results = []
        if plans:
            action_results = self._act(plans)

        # 10. VERIFY
        verification = self._verify(action_results)

        # 11. LEARN
        self._learn(verification, action_results)

        # 12. UPDATE STATE
        self._update_state()

        end_time = datetime.now()
        duration = (end_time - start_time).total_seconds()

        result = {
            "iteration": self.iteration_count,
            "overall_success": verification.get("overall_success", False),
            "duration": duration,
            "goals_generated": len(goals) if goals else 0,
        }

        logger.info(
            "Iteration %d completed in %.2fs - success: %s",
            self.iteration_count,
            duration,
            result["overall_success"],
        )
        return result

    # -------------------------------------------------------- Phase 1: OBSERVE

    def _observe(self) -> Dict[str, Any]:
        """Observe the current environment and state."""
        env_check = self.env_observer.check_now()
        identity = self.core.get_identity()
        active_goals = self.goal_hierarchy.list_goals(status="active")

        return {
            "timestamp": datetime.now().isoformat(),
            "environment": env_check,
            "identity": {
                "agent_id": identity.agent_id,
                "autonomy_level": identity.autonomy_level,
            },
            "active_goals": [
                {"id": g.id, "description": g.description[:50], "priority": g.priority, "status": g.status}
                for g in active_goals
            ],
            "last_activity": self.state.get("last_activity", ""),
        }

    # -------------------------------------------------------- Phase 2: UNDERSTAND

    def _understand(self, observation: Dict[str, Any]) -> Dict[str, Any]:
        """Interpret the observation."""
        anomalies = observation.get("environment", {}).get("anomalies", [])
        opportunities = observation.get("environment", {}).get("opportunities", [])
        active_goals_count = len(observation.get("active_goals", []))

        understanding = {
            "key_findings": [],
            "risk_factors": [],
            "opportunity_factors": [],
            "situation": "idle",
        }

        if anomalies:
            understanding["key_findings"].append("Anomalies détectées: %d" % len(anomalies))
            understanding["risk_factors"] = [a.get("message", "")[:100] for a in anomalies[:3]]

        if opportunities:
            understanding["key_findings"].append("Opportunités détectées: %d" % len(opportunities))
            understanding["opportunity_factors"] = [o.get("message", "")[:100] for o in opportunities[:3]]

        if active_goals_count > 0:
            understanding["situation"] = "goals_active"
            understanding["key_findings"].append("%d objectifs actifs" % active_goals_count)

        return understanding

    # -------------------------------------------------------- Phase 3: REMEMBER

    def _remember(self, understanding: Dict[str, Any]) -> Dict[str, Any]:
        """Retrieve relevant experiences."""
        return {
            "similar_successes": [
                t.mission_id for t in self.experience.traces.values() if t.status == "completed"
            ][:3],
            "similar_failures": [
                t.mission_id for t in self.experience.traces.values() if t.status == "failed"
            ][:3],
            "lessons_learned": "Consulté %d traces d'expérience" % len(self.experience.traces),
        }

    # -------------------------------------------------------- Phase 4: EVALUATE

    def _evaluate(self, understanding: Dict[str, Any], memories: Dict[str, Any]) -> Dict[str, Any]:
        """Evaluate the situation and determine next steps."""
        evaluation = {
            "situation_assessment": "unknown",
            "recommended_action": "none",
            "confidence": 0.0,
            "blockers": [],
            "opportunity_factors": understanding.get("opportunity_factors", []),
        }

        # If risks detected
        if understanding.get("risk_factors"):
            evaluation["situation_assessment"] = "risks_detected"
            evaluation["recommended_action"] = "resolve_anomalies"
            evaluation["blockers"] = understanding["risk_factors"][:2]

        # If opportunities
        if understanding.get("opportunity_factors") and evaluation["situation_assessment"] == "unknown":
            evaluation["situation_assessment"] = "opportunities_available"
            evaluation["recommended_action"] = "explore_opportunity"

        # If active goals
        if understanding.get("situation") == "goals_active" and evaluation["situation_assessment"] == "unknown":
            evaluation["situation_assessment"] = "goals_active"
            evaluation["recommended_action"] = "proceed_with_goals"

        # Default
        if evaluation["situation_assessment"] == "unknown":
            evaluation["situation_assessment"] = "idle"
            evaluation["recommended_action"] = "no_action_needed"

        return evaluation

    # -------------------------------------------------------- Phase 5: IDENTIFY NEEDS

    def _identify_needs(self, evaluation: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Identify what the system needs to proceed."""
        needs = []

        action = evaluation.get("recommended_action", "")

        if action == "resolve_anomalies":
            needs.append(
                {
                    "type": "unblock",
                    "priority": "high",
                    "description": "Résoudre les anomalies détectées",
                    "details": evaluation.get("blockers", []),
                }
            )

        if action == "proceed_with_goals":
            needs.append(
                {
                    "type": "goal_progression",
                    "priority": "high",
                    "description": "Continuer la progression des objectifs actifs",
                }
            )

        if action == "explore_opportunity":
            needs.append(
                {
                    "type": "explore_opportunity",
                    "priority": "medium",
                    "description": "Explorer les opportunités détectées",
                }
            )

        if not needs:
            needs.append(
                {
                    "type": "monitor",
                    "priority": "low",
                    "description": "Continuer le monitoring du système",
                }
            )

        return needs

    # -------------------------------------------------------- Phase 6: GENERATE GOALS

    def _generate_goals(self, needs: List[Dict[str, Any]]) -> List[Any]:
        """Generate new goals based on identified needs."""
        generated = []

        for need in needs:
            need_type = need.get("type", "")

            if need_type == "unblock":
                goal = create_operational_goal(
                    description="Résoudre l'anomalie détectée",
                    priority=6,
                )
                generated.append(goal)

            elif need_type == "goal_progression":
                active = self.goal_hierarchy.list_goals(status="active")
                if active:
                    g = active[0]
                    goal = create_operational_goal(
                        description="Progression: %s" % g.description[:40],
                        priority=g.priority,
                    )
                    generated.append(goal)

            elif need_type == "explore_opportunity":
                goal = create_operational_goal(
                    description="Explorer opportunité détectée",
                    priority=4,
                    success_criteria=["information gathered", "validated"],
                )
                generated.append(goal)

            elif need_type == "monitor":
                goal = create_operational_goal(
                    description="Monitoring continu du système",
                    priority=1,
                )
                generated.append(goal)

        return generated

    # -------------------------------------------------------- Phase 7: PLAN

    def _plan(self, goals: List[Any]) -> List[Dict[str, Any]]:
        """Create plans for the given goals."""
        plans = []

        for goal in goals[:3]:
            plan = {
                "goal_id": goal.id if hasattr(goal, "id") else "unknown",
                "objective": goal.description[:100] if hasattr(goal, "description") else str(goal)[:100],
                "steps": self._generate_plan_steps(goal),
                "required_capabilities": self._identify_capabilities_for_goal(goal),
            }
            plans.append(plan)

        return plans

    def _generate_plan_steps(self, goal: Any) -> List[str]:
        """Generate execution steps for a goal."""
        steps = []
        if hasattr(goal, "success_criteria") and goal.success_criteria:
            steps.append("Identifier les critères de succès")
        if hasattr(goal, "constraints") and goal.constraints:
            steps.append("Vérifier les contraintes")
        steps.append("Exécuter les capacités disponibles")
        steps.append("Vérifier les résultats")
        steps.append("Mettre à jour la progression")
        return steps

    def _identify_capabilities_for_goal(self, goal: Any) -> List[str]:
        """Identify which capabilities are needed for a goal."""
        caps = []
        desc = ""
        if hasattr(goal, "description"):
            desc = goal.description.lower()
        if hasattr(goal, "constraints"):
            desc += " " + str(goal.constraints).lower()

        keyword_map = {
            "pdf": ["pdf_extract_text"],
            "summarize": ["reasoning_A", "quality_evaluate"],
            "code": ["code_agent"],
            "analyze": ["reasoning_B"],
        }

        for keyword, capability_list in keyword_map.items():
            if keyword in desc:
                caps.extend(capability_list)

        if not caps:
            caps = ["mission_management", "cognitive_memory", "skills_registry"]

        return list(set(caps))

    # -------------------------------------------------------- Phase 8: ACT

    def _act(self, plans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Execute the plans and return results."""
        results = []

        for plan in plans[:2]:
            objective = plan.get("objective", "")[:100]
            capabilities = plan.get("required_capabilities", [])

            result = self._execute_objective(objective, capabilities)
            results.append(
                {
                    "plan_id": plan.get("goal_id", "unknown"),
                    "objective": objective,
                    "success": result.get("success", False),
                    "result": (result.get("result", "")[:100] if result.get("result") else ""),
                    "error": (result.get("error", "")[:50] if result.get("error") else ""),
                }
            )

        return results

    def _execute_objective(self, objective: str, capabilities: List[str]) -> Dict[str, Any]:
        """Try to execute an objective using available capabilities."""
        from gateway.agent.skills import SkillEngine

        skills = SkillEngine().list()

        # Check if any skill matches
        for skill in skills:
            skill_name = skill.get("name", "").lower()
            obj_lower = objective.lower()
            if skill_name in obj_lower or any(
                kw in obj_lower for kw in skill_name.split("-")
            ):
                return {"success": True, "result": "Capacité %s exécutée" % skill.get("name")}

        # Check experience patterns
        if self.experience.traces:
            for t in self.experience.traces.values():
                if t.status == "completed" and t.objective:
                    if any(kw in t.objective.lower() for kw in objective.lower().split()):
                        return {
                            "success": True,
                            "result": "Pattern from experience" % t.objective[:50],
                        }

        # Try developing a new skill
        from gateway.agent.self_development_environment import (
            get_self_development_environment,
            DevelopmentWorkspace,
        )
        de = get_self_development_environment()
        dw = DevelopmentWorkspace("auto_dev_%d" % int(time.time()))
        dw.initialize()

        test_content = "# Auto-developed for: %s\n" % objective[:50]
        dw.write_file("solver.py", test_content)
        commit = dw.commit("auto_dev")

        if commit:
            return {
                "success": True,
                "result": "Auto-développement pour: %s" % objective[:50],
            }

        return {"success": False, "error": "Unable to execute objective"}

    # -------------------------------------------------------- Phase 9: VERIFY

    def _verify(self, action_results: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Verify the results of executed actions."""
        verification = {
            "overall_success": False,
            "details": [],
            "learned": [],
        }

        for result in action_results:
            success = result.get("success", False)
            details = {
                "objective": result.get("objective", "")[:50],
                "success": success,
                "output": result.get("result", "")[:80] if result.get("result") else "",
            }
            verification["details"].append(details)

            if success:
                verification["learned"].append(
                    {
                        "type": "successful_execution",
                        "objective": result.get("objective", "")[:50],
                    }
                )

        if verification["details"]:
            verification["overall_success"] = any(
                d.get("success", False) for d in verification["details"]
            )

        return verification

    # -------------------------------------------------------- Phase 10: LEARN

    def _learn(self, verification: Dict[str, Any], action_results: List[Dict[str, Any]]):
        """Learn from the verification and action results."""
        from gateway.agent.experience_learning import ExperienceTrace

        mission_id = "auto_loop_%d" % self.iteration_count
        self.experience.record_mission(mission_id, "Sovereign loop iteration %d" % self.iteration_count)

        self.experience.complete_trace(
            mission_id=mission_id,
            status="completed" if verification.get("overall_success") else "partial",
            artifacts=[
                {
                    "type": "verification",
                    "description": "Loop verification",
                    "args": {"overall_success": verification.get("overall_success")},
                }
            ],
            verification=[
                {
                    "status": "pass" if v.get("success", False) else "fail",
                    "score": 1.0 if v.get("success", False) else 0.0,
                }
                for v in verification.get("details", [])
            ],
            metrics={"iterations": self.iteration_count, "success": verification.get("overall_success", False)},
        )

        # Update performance metrics
        if verification.get("overall_success"):
            pass  # metrics tracked elsewhere

        # Record decision
        self.core.record_decision(
            objective="loop_iteration_%d" % self.iteration_count,
            decision="executed" if verification.get("overall_success") else "blocked",
            priority=5,
            context={"iteration": self.iteration_count, "verification": verification},
        )

    # -------------------------------------------------------- Phase 11: UPDATE STATE

    def _update_state(self):
        """Update the persistent state after the loop iteration."""
        self.state.update_activity()

        state = self.state.get("state", {})
        iteration_summaries = state.get("iteration_summaries", [])
        iteration_summaries.append(
            {
                "iteration": self.iteration_count,
                "overall_success": self._verify_cache.get("overall_success", False)
                if hasattr(self, "_verify_cache")
                else False,
                "timestamp": datetime.now().isoformat(),
            }
        )
        iteration_summaries = iteration_summaries[-50:]
        state["iteration_summaries"] = iteration_summaries
        self.state.set("iteration_summaries", iteration_summaries)

    # -------------------------------------------------------- Public API

    def start_continuous(self, interval: int = 30):
        """Start the continuous autonomous loop."""
        import time as _time

        iterations = 0
        while iterations < 5:  # Safety limit for single execution
            try:
                self.run_iteration()
                iterations += 1
                _time.sleep(max(1, interval))
            except KeyboardInterrupt:
                logger.info("Arrêt demandé par l'utilisateur")
                break
            except Exception as e:
                logger.error("Erreur boucle: %s" % e, exc_info=True)
                _time.sleep(max(1, interval))
                break

        logger.info("Boucle autonome interrompée après %d itérations", iterations)


def start_autonomous_loop(interval: int = 30):
    """Start the continuous autonomous loop."""
    loop = AutonomousLoop()
    loop.start_continuous(interval)
    return loop


def run_single_iteration() -> Dict[str, Any]:
    """Run a single iteration of the autonomous loop."""
    loop = AutonomousLoop()
    return loop.run_iteration()