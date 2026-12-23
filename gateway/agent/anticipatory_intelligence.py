# -*- coding: utf-8 -*-
"""
Anticipatory Intelligence — PROJECT SOVEREIGN Phase 5

Adds anticipation capability: the agent doesn't just react to events,
it predicts potential problems and opportunities.

Prediction Engine:
- For each prediction, stores: event predicted, information used,
  hypotheses, confidence level, time horizon, potential consequences,
  preventive action.

Scenario Simulation:
- Compare multiple scenarios: optimistic, probable, unfavorable, alternative
- Never present a prediction as certainty
- Regularly evaluate past predictions for reliability
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.sovereign_core import get_sovereign_core
from gateway.agent.world_model import WorldModel
from gateway.agent.experience_learning import get_experience_learning_engine

logger = logging.getLogger(__name__)


# ----------------------------------------------------------- Prediction

class Prediction:
    """Represents a prediction made by the agent."""

    def __init__(
        self,
        prediction_id: str,
        event: str,
        information: List[str],
        hypotheses: List[str],
        confidence: float,
        horizon: timedelta,
        consequences: List[str] = None,
        preventive_action: str = "",
    ):
        self.prediction_id = prediction_id
        self.event = event
        self.information = information
        self.hypotheses = hypotheses
        self.confidence = min(1.0, max(0.0, confidence))  # Clamp to 0-1
        self.horizon = horizon
        self.consequences = consequences or []
        self.preventive_action = preventive_action
        self.created_at = datetime.now()
        self.valid_until = datetime.now() + horizon
        self.validated = None  # "confirmed", "denied", "expired"
        self.actual_outcome = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "prediction_id": self.prediction_id,
            "event": self.event,
            "information": self.information,
            "hypotheses": self.hypotheses,
            "confidence": self.confidence,
            "horizon_hours": self.horizon.total_seconds() / 3600 if self.horizon else None,
            "consequences": self.consequences,
            "preventive_action": self.preventive_action,
            "created_at": self.created_at.isoformat(),
            "valid_until": self.valid_until.isoformat() if self.valid_until else None,
            "validated": self.validated,
            "actual_outcome": self.actual_outcome,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Prediction":
        horizon = timedelta(hours=data.get("horizon_hours")) if data.get("horizon_hours") else None
        prediction = cls(
            prediction_id=data.get("prediction_id", ""),
            event=data.get("event", ""),
            information=data.get("information", []),
            hypotheses=data.get("hypotheses", []),
            confidence=data.get("confidence", 0.5),
            horizon=horizon,
            consequences=data.get("consequences", []),
            preventive_action=data.get("preventive_action", ""),
        )
        prediction.created_at = datetime.fromisoformat(data.get("created_at", prediction.created_at.isoformat()))
        prediction.valid_until = datetime.fromisoformat(data.get("valid_until")) if data.get("valid_until") else None
        prediction.validated = data.get("validated")
        prediction.actual_outcome = data.get("actual_outcome")
        return prediction


# ----------------------------------------------------------- PredictionEngine

class PredictionEngine:
    """
    Engine for making predictions about potential problems and opportunities.

    For each prediction, stores:
    - Event predicted
    - Information used
    - Hypotheses
    - Confidence level
    - Time horizon
    - Potential consequences
    - Preventive action possible
    """

    def __init__(self):
        self.predictions: Dict[str, Prediction] = {}
        self.world_model = WorldModel()
        self.core = get_sovereign_core()
        self.experience = get_experience_learning_engine()
        self._initialized = False
        self._prediction_history_evaluation: List[Dict[str, Any]] = []

    def _ensure_initialized(self):
        if not self._initialized:
            self._initialized = True

    # -------------------------------------------------------- Make Prediction

    def predict(
        self,
        event: str,
        information: List[str] = None,
        hypotheses: List[str] = None,
        confidence: float = 0.5,
        horizon_hours: int = 24,
        consequences: List[str] = None,
        preventive_action: str = "",
    ) -> Prediction:
        """Make a prediction about a potential event."""
        self._ensure_initialized()

        prediction_id = "pred_%d" % int(datetime.now().timestamp())
        horizon = timedelta(hours=horizon_hours)

        prediction = Prediction(
            prediction_id=prediction_id,
            event=event,
            information=information or [],
            hypotheses=hypotheses or [],
            confidence=confidence,
            horizon=horizon,
            consequences=consequences or [],
            preventive_action=preventive_action,
        )

        self.predictions[prediction_id] = prediction

        # Add temporal note to world model
        self.world_model.add_temporal_note(
            entity_id=prediction_id,
            note="Prediction: %s (confidence: %.2f)" % (event, confidence),
            certainty=confidence,
        )

        logger.info("Prediction made: %s (confidence: %.2f, horizon: %d hours)" % (
            event, confidence, horizon_hours))
        return prediction

    # -------------------------------------------------------- Validate Prediction

    def validate_prediction(self, prediction_id: str, actual_outcome: str, outcome_confidence: float = 1.0):
        """Validate a prediction with the actual outcome."""
        prediction = self.predictions.get(prediction_id)
        if not prediction:
            logger.warning("Prediction %s not found" % prediction_id)
            return

        prediction.actual_outcome = actual_outcome
        prediction.validated = "confirmed" if outcome_confidence > 0.5 else "denied"

        # Evaluate reliability
        was_correct = (
            (prediction.event.lower() in actual_outcome.lower())
            if prediction.event and actual_outcome
            else False
        )

        reliability = outcome_confidence if was_correct else (1.0 - outcome_confidence)
        self._evaluate_prediction_reliability(prediction_id, reliability)

        logger.info("Prediction %s validated: %s (reliability: %.2f)" % (
            prediction_id, prediction.validated, reliability))

    def _evaluate_prediction_reliability(self, prediction_id: str, reliability: float):
        """Evaluate and store prediction reliability."""
        self._prediction_history_evaluation.append({
            "prediction_id": prediction_id,
            "reliability": reliability,
            "timestamp": datetime.now().isoformat(),
        })

        # Keep only last 50 evaluations
        if len(self._prediction_history_evaluation) > 50:
            self._prediction_history_evaluation = self._prediction_history_evaluation[-50:]

    # -------------------------------------------------------- Scenario Simulation

    def simulate_scenarios(
        self,
        base_event: str,
        information: List[str] = None,
        scenario_types: List[str] = None,
    ) -> Dict[str, List[Prediction]]:
        """Simulate multiple scenarios for a base event."""
        if scenario_types is None:
            scenario_types = ["optimistic", "probable", "unfavorable", "alternative"]

        scenarios = {}

        for scenario_type in scenario_types:
            # Modify factors based on scenario type
            base_confidence = 0.6  # Base confidence
            modified_info = information or []

            if scenario_type == "optimistic":
                confidence = min(1.0, base_confidence + 0.2)
                modified_info = information + ["favorable conditions"] if information else ["favorable conditions"]
                consequences = ["Positive outcome likely", "Minimal disruption"]
                preventive = "Prepare for best case"
            elif scenario_type == "probable":
                confidence = base_confidence
                modified_info = information or ["normal conditions"]
                consequences = ["Expected outcome", "Some disruption possible"]
                preventive = "Prepare contingency plans"
            elif scenario_type == "unfavorable":
                confidence = max(0.0, base_confidence - 0.2)
                modified_info = information + ["adverse conditions"] if information else ["adverse conditions"]
                consequences = ["Negative outcome possible", "Significant disruption"]
                preventive = "Activate fallback strategies"
            else:  # alternative
                confidence = base_confidence
                modified_info = information + ["novel approach"] if information else ["novel approach"]
                consequences = ["Unpredictable outcome", "Requires new approach"]
                preventive = "Explore unconventional solutions"

            prediction = self.predict(
                event=base_event,
                information=modified_info,
                confidence=confidence,
                consequences=consequences,
                preventive_action=preventive,
            )
            scenarios[scenario_type] = [prediction]

        return scenarios

    # -------------------------------------------------------- Predictive Need Identification

    def identify_predictive_needs(self) -> List[Dict[str, Any]]:
        """Identify situations where predictions would be most valuable."""
        needs = []

        # Check for upcoming deadlines
        active_goals = self._get_active_goals()
        for goal in active_goals:
            deadline = goal.get("deadline") if hasattr(goal, "get") else None
            if deadline:
                from datetime import datetime
                try:
                    dl_date = datetime.fromisoformat(deadline)
                    days_until = (dl_date - datetime.now()).days
                    if 0 < days_until <= 7:  # Within a week
                        needs.append({
                            "type": "deadline_risk",
                            "priority": min(7, 7 - days_until),
                            "description": "Risk de manquer l'elinee %s (dans %d jour(s))" % (goal.get("description", "")[:50], days_until),
                            "suggestion": "Make predictions about resource availability and task completion",
                        })
                except Exception:
                    pass

        # Check for resource dependencies
        needs.append({
            "type": "resource_shortage",
            "priority": "medium",
            "description": "Risque de dépendance ressource non disponible",
            "suggestion": "Make predictions about application availability and capacity",
        })

        # Check for recurring errors from experience
        if self.experience.traces:
            recent_failures = [
                t for t in self.experience.traces.values()
                if t.status == "failed"
            ][-5:]
            if recent_failures:
                needs.append({
                    "type": "recurring_error_pattern",
                    "priority": "high",
                    "description": "Pattern d'erreurs récurrent détecté",
                    "suggestion": "Make predictions about potential failure points and prevent them",
                })

        return needs

    def _get_active_goals(self) -> List[Dict[str, Any]]:
        """Get active goals from the sovereign core."""
        try:
            from gateway.agent.autonomous_goal_system import GoalHierarchy
            hierarchy = GoalHierarchy(self.core)
            return hierarchy.list_goals(status="active")
        except Exception:
            return []

    # -------------------------------------------------------- Public API

    def make_prediction(self, **kwargs) -> Prediction:
        """Make a prediction with keyword arguments."""
        return self.predict(**kwargs)

    def validate_current_prediction(self, actual_outcome: str):
        """Validate the most recent prediction."""
        pred_ids = list(self.predictions.keys())
        if pred_ids:
            self.validate_prediction(pred_ids[-1], actual_outcome)

    def get_scenarios(self, base_event: str) -> Dict[str, List[Prediction]]:
        """Get scenario simulations for a base event."""
        return self.simulate_scenarios(base_event)

    def get_prediction_history_evaluation(self) -> List[Dict[str, Any]]:
        """Get the prediction reliability evaluation history."""
        return self._prediction_history_evaluation

    def get_status(self) -> Dict[str, Any]:
        """Get the prediction engine status."""
        self._ensure_initialized()

        confirmed = sum(1 for p in self.predictions.values() if p.validated == "confirmed")
        denied = sum(1 for p in self.predictions.values() if p.validated == "denied")
        expired = sum(1 for p in self.predictions.values() if p.valid_until and datetime.now() > p.valid_until)

        return {
            "total_predictions": len(self.predictions),
            "confirmed": confirmed,
            "denied": denied,
            "expired": expired,
            "active": len(self.predictions) - confirmed - denied - expired,
            "average_confidence": (
                sum(p.confidence for p in self.predictions.values()) / len(self.predictions)
                if self.predictions else 0.0
            ),
        }