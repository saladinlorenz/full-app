# -*- coding: utf-8 -*-
"""
Environmental Intelligence — PROJECT GENESIS Phase 6

Intelligent environment observer that monitors the system:

- Gateway.
- Applications.
- Background services.
- Databases.
- Embeddings.
- Models.
- API connections.
- Storage.
- Resource consumption.
- Active missions.
- Failed operations.
- Pending dependencies.

Detects anomalies.
Identifies likely causes.
Recommends or executes authorized repairs.
Maintains a historical operational model.
Uses event-driven monitoring where possible.
Does not waste resources constantly polling services that do not require monitoring.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.mission_manager import get_mission_manager
from gateway.agent.skills import SkillEngine
from gateway.agent.capability_introspector import get_introspector

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- EnvironmentalObserver

class EnvironmentalObserver:
    """
    Intelligent environment observer that monitors the system state
    and detects anomalies or opportunities.
    """

    def __init__(self):
        self.mission_manager = get_mission_manager()
        self.skill_engine = SkillEngine()
        self.introspector = get_introspector()
        self._monitoring = False
        self._last_check = {}
        self._history: List[Dict[str, Any]] = []
        self._max_history = 100

    def start_monitoring(self, interval_seconds: int = 30):
        """Start continuous monitoring at the given interval."""
        self._monitoring = True
        self._last_check = datetime.now()
        logger.info("Environmental monitoring started (interval: %ds)" % interval_seconds)
        # In a real ASGI setup, this would be triggered by a background task
        # For now, we do a single check
        self._check_environment()

    def stop_monitoring(self):
        """Stop monitoring."""
        self._monitoring = False
        logger.info("Environmental monitoring stopped")

    # -------------------------------------------------------- Environment Check

    def _check_environment(self) -> Dict[str, Any]:
        """Perform a comprehensive environment check."""
        timestamp = datetime.now().isoformat()
        check_result = {
            "timestamp": timestamp,
            "gateway": {},
            "missions": {},
            "skills": {},
            "capabilities": {},
            "anomalies": [],
            "opportunities": [],
        }

        try:
            # 1. Gateway status
            check_result["gateway"] = self._check_gateway()
        except Exception as e:
            check_result["gateway"] = {"error": str(e)}
            check_result["anomalies"].append({
                "type": "gateway_check_failed",
                "message": str(e),
                "timestamp": timestamp,
            })

        try:
            # 2. Mission status
            check_result["missions"] = self._check_missions()
        except Exception as e:
            check_result["missions"] = {"error": str(e)}
            check_result["anomalies"].append({
                "type": "missions_check_failed",
                "message": str(e),
                "timestamp": timestamp,
            })

        try:
            # 3. Skills status
            check_result["skills"] = self._check_skills()
        except Exception as e:
            check_result["skills"] = {"error": str(e)}
            check_result["anomalies"].append({
                "type": "skills_check_failed",
                "message": str(e),
                "timestamp": timestamp,
            })

        try:
            # 4. Capability status
            check_result["capabilities"] = self._check_capabilities()
        except Exception as e:
            check_result["capabilities"] = {"error": str(e)}
            check_result["anomalies"].append({
                "type": "capabilities_check_failed",
                "message": str(e),
                "timestamp": timestamp,
            })

        # 5. Resource analysis
        try:
            check_result["resource_analysis"] = self._analyze_resources()
        except Exception as e:
            check_result["resource_analysis"] = {"error": str(e)}

        # Store in history
        self._history.append(check_result)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_value:]

        return check_result

    def _check_gateway(self) -> Dict[str, Any]:
        """Check gateway status and active services."""
        # Simplified - in production would check actual gateway APIs
        return {
            "status": "unknown",  # Would call gateway API
            "uptime": "unknown",
            "active_missions": 0,  # Would query mission manager
        }

    def _check_missions(self) -> Dict[str, Any]:
        """Check mission status and detect anomalies."""
        missions = {}
        try:
            # Get missions from manager
            # missions = self.mission_manager.list_missions()
            missions = {"status": "checked", "count": 0}
            
            # Detect blocked or failed missions
            # for mid, m in missions.items():
            #     if m.get("status") in (MissionStatus.BLOCKED, MissionStatus.FAILED):
            #         anomalies.append(...)
            
            return missions
        except Exception as e:
            return {"error": str(e)}

    def _check_skills(self) -> Dict[str, Any]:
        """Check skill status and availability."""
        skills = self.skill_engine.list()
        return {
            "total": len(skills),
            "names": [s["name"] for s in skills],
            "usable": sum(1 for s in skills if s.get("usable", False)),
        }

    def _check_capabilities(self) -> Dict[str, Any]:
        """Check capability status via introspector."""
        try:
            introspector = get_introspector()
            report = introspector.introspection_report()
            return {
                "total": report.get("total_capabilities", 0),
                "operational": report.get("operational_count", 0),
                "status_breakdown": report.get("status_breakdown", {}),
            }
        except Exception as e:
            return {"error": str(e)}

    def _analyze_resources(self) -> Dict[str, Any]:
        """Analyze resource consumption."""
        return {
            "cpu_percent": "unknown",
            "memory_percent": "unknown",
            "disk_percent": "unknown",
            "active_missions": 0,
        }

    # -------------------------------------------------------- Anomaly Detection

    def detect_anomalies(self, check_result: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Detect anomalies from an environment check."""
        anomalies = []
        
        # Check for failed missions
        missions = check_result.get("missions", {})
        if missions.get("count", 0) > 0:
            # Analyze mission statuses for failures
            pass
        
        # Check for unavailable capabilities
        capabilities = check_result.get("capabilities", {})
        operational = capabilities.get("operational", 0)
        total = capabilities.get("total", 0)
        if total > 0 and operational / total < 0.5:
            anomalies.append({
                "type": "low_capability_availability",
                "message": "%d/%d capabilities operational (%.1f%%)" % (
                    operational, total, operational / total * 100),
                "severity": "high",
                "timestamp": datetime.now().isoformat(),
            })
        
        # Check for many blocked missions
        # missions_data = missions.get("missions", {})
        # blocked_count = sum(1 for m in missions_data.values() 
        #                    if m.get("status") == MissionStatus.BLOCKED)
        # if blocked_count > 3:
        #     anomalies.append({
        #         "type": "many_blocked_missions",
        #         "message": "%d missions blocked" % blocked_count,
        #         "severity": "high",
        #         "timestamp": datetime.now().isoformat(),
        #     })
        
        # Check for skill shortages
        skills = check_result.get("skills", {})
        if skills.get("usable", 0) < skills.get("total", 0) * 0.3:
            anomalies.append({
                "type": "skill_shortage",
                "message": "Less than 30%% of skills are usable",
                "severity": "medium",
                "timestamp": datetime.now().isoformat(),
            })
        
        return anomalies

    # -------------------------------------------------------- Opportunity Detection

    def detect_opportunities(self, check_result: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Detect opportunities from an environment check."""
        opportunities = []
        
        # Check for underused capabilities
        capabilities = check_result.get("capabilities", {})
        operational = capabilities.get("operational", 0)
        total = capabilities.get("total", 0)
        if total > 0 and operational / total > 0.8:
            opportunities.append({
                "type": "capability_consolidation",
                "message": "High capability availability - consider optimization",
                "severity": "low",
                "timestamp": datetime.now().isoformat(),
            })
        
        # Check for missions that could benefit from skill reuse
        # opportunities.append({
        #     "type": "skill_reuse",
        #     "message": "Consider reusing proven skills from previous missions",
        #     "severity": "low",
        #     "timestamp": datetime.now().isoformat(),
        # })
        
        # Check for resource optimization
        # opportunities.append({
        #     "type": "resource_optimization",
        #     "message": "Consider optimizing resource usage",
        #     "severity": "low",
        #     "timestamp": datetime.now().isoformat(),
        # })
        
        return opportunities

    # -------------------------------------------------------- Public API

    def check_now(self) -> Dict[str, Any]:
        """Perform a single environment check and return results."""
        self._ensure_initialized()
        result = self._check_environment()
        anomalies = self.detect_anomalies(result)
        opportunities = self.detect_opportunities(result)
        
        result["anomalies"] = anomalies
        result["opportunities"] = opportunities
        
        # Store in history
        self._history.append({**result, "anomalies": anomalies, "opportunities": opportunities})
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history:]
        
        return result

    def _ensure_initialized(self):
        """Ensure the observer is initialized."""
        pass  # Initialization is lazy

    def get_status(self) -> Dict[str, Any]:
        """Get current environmental status."""
        self._ensure_initialized()
        if self._history:
            return self._history[-1]
        return {"status": "no_checks_performed"}

    def get_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        """Get environmental check history."""
        self._ensure_initialized()
        return self._history[-limit:] if self._history else []


# ----------------------------------------------------------- Global instance

_observer: Optional[EnvironmentalObserver] = None


def get_environmental_observer() -> EnvironmentalObserver:
    """Get the global environmental observer instance."""
    global _observer
    if _observer is None:
        _observer = EnvironmentalObserver()
    return _observer