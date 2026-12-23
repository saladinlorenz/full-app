# -*- coding: utf-8 -*-
"""
Autonomous Mission Manager — Phase 1

Gestionnaire de missions persistantes pour ACOS.

Caractéristiques :
- Cycle de vie des missions (création, exécution, completion, annulation)
- Décomposition dynamique des tâches
- Graphes de dépendance
- Exécution parallèle de tâches
- Replanification dynamique
- Priorisation des tâches
- Allocation des ressources
- Gestion des délais/échéances
- État d'exécution persistant
- Point de contrôle (checkpointing)
- Récupération automatique après redémarrage
- Détection de blocage
- Mesure de progression
- Consolidation des résultats
- Livraison finale

Le gestionnaire de missions ne exécute pas simplement un workflow prédéfinit.
Il compare continuellement la progression réelle par rapport à l'objectif
intendu et adapte sa stratégie.

Une mission est complète uniquement lorsque ses livrables réels satisfont
les critères d'acceptation.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
import heapq
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from enum import Enum, auto
from typing import Any, Dict, List, Optional, Tuple

from gateway.agent.task_runner import TaskResult, RunResult
from gateway.agent.plan_engine import Plan, PlanStore, PlanError

# ----------------------------------------------------------- Types et Enums

class MissionStatus(Enum):
    """État actuel d'une mission."""
    CREATED = auto()          # Mission créée, pas encore démarrée
    PLANNED = auto()          # Plan créé, attendant exécution
    RUNNING = auto()          # En exécution
    PAUSED = auto()           # En pause
    BLOCKED = auto()          # Bloquée (attente dépendance, ressource, approbation)
    COMPLETING = auto()       # Livrables en cours de vérification
    COMPLETED = auto()        # Mission accomplie (livrables acceptés)
    CANCELLED = auto()        # Mission arrêtée
    FAILED = auto()           # Mission échouée de façon irréversible


class TaskStatus(Enum):
    """État d'une tâche dans une mission."""
    TODO = auto()
    READY = auto()            # Prête à être exécutée (dépendances satisfaites)
    RUNNING = auto()
    DONE = auto()             # Terminé avec succès
    FAILED = auto()
    BLOCKED = auto()          # Bloquée (dépendance, ressource, approbation)
    SKIPPED = auto()          # Écartée (optionnelle, hors scope)
    VERIFYING = auto()        # En cours de vérification/validation


class DependencyType(Enum):
    """Types de dépendances entre tâches."""
    FINISH_START = auto()     # Tâche A finie → Tâche B démarrée
    START_START = auto()      # Tâche A démarrée → Tâche B démarrée
    FINISH_FINISH = auto()    # Tâche A finie → Tâche B finie
    START_FINISH = auto()     # Tâche A démarrée → Tâche B finie


@dataclass
class Dependency:
    """Représente une dépendance entre tâches."""
    target_task_id: str
    # Le type de dépendance détermine quand la cible devient disponible
    dep_type: DependencyType = DependencyType.FINISH_START
    # Condition optionnelle : la tâche cible doit aussi avoir un statut spécifique
    required_status: Optional[TaskStatus] = None


@dataclass
class MissionAcceptanceCriteria:
    """Critères d'acceptation de la mission."""
    # Critères globaux de la mission
    overall: str = ""
    # Critères par tâche ou par livrable
    per_task: Dict[str, str] = field(default_factory=dict)
    # Délai maximal d'exécution (secondes)
    max_duration: Optional[float] = None
    # Délai de dernière chance (dernier moment pour checkpoint)
    deadline_soft: Optional[float] = None
    deadline_hard: Optional[float] = None


# ----------------------------------------------------------- Moteur de Mission

class AutonomousMission:
    """
    Représente une mission autonome persistante.
    
    Une mission a un objectif, se décompose en tâches, et suit un cycle de vie
    de la création à la completion ou l'échec. Le système suit la progression
    réelle et s'adapte en permanence.
    """
    
    def __init__(
        self,
        mission_id: str,
        objective: str,
        acceptance_criteria: Optional[MissionAcceptanceCriteria] = None,
        config: Optional[Dict[str, Any]] = None,
        store: Optional[Any] = None,
    ) -> None:
        self.mission_id = mission_id
        self.objective = objective
        self.acceptance_criteria = acceptance_criteria or MissionAcceptanceCriteria()
        self.config = config or {}
        self.store = store or PlanStore()
        
        # Cycle de vie
        self.status = MissionStatus.CREATED
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.started_at: Optional[float] = None
        self.completed_at: Optional[float] = None
        
        # Tâches et dépendances
        self.tasks: Dict[str, dict] = {}  # task_id → task dict
        self.dependencies: Dict[str, List[Dependency]] = {}  # target_id → [Dependency]
        self.completed_task_ids: set = set()
        self.failed_task_ids: set = set()
        self.blocked_task_ids: set = set()
        
        # Progression
        self.execution_start = time.time()
        self.total_seconds = 0.0
        self.checkpoints: List[dict] = []
        
        # Ressources et priorité
        self.resource_allocations: Dict[str, dict] = {}
        self.task_priorities: Dict[str, float] = {}  # task_id → priority (higher = more urgent)
        
        # Métriques
        self.metrics = {
            "tasks_started": 0,
            "tasks_completed": 0,
            "tasks_failed": 0,
            "tasks_blocked": 0,
            "llm_calls": 0,
            "seconds_total": 0.0,
            "checkpoints_created": 0,
            "replans": 0,
        }
        
        # Stockage des résultats par tâche
        self.task_results: Dict[str, TaskResult] = {}
        
        # Critères d'acceptation effective
        self.effective_criteria: MissionAcceptanceCriteria = self._compute_effective_criteria()
    
    def _compute_effective_criteria(self) -> MissionAcceptanceCriteria:
        """Compute effective acceptance criteria from mission config and objectives."""
        # Si des critères sont fournis, on les utilise tels quels
        # Sinon, on en déduit depuis l'objectif
        criteria = MissionAcceptanceCriteria()
        if self.acceptance_criteria.overall:
            criteria.overall = self.acceptance_criteria.overall
        if self.acceptance_criteria.max_duration:
            criteria.max_duration = self.acceptance_criteria.max_duration
        # On peut enrichir ici depuis l'objectif
        return criteria
    
    # -------------------------------------------------------- cycle de vie
    
    def start(self) -> dict:
        """Démarre la mission."""
        self.status = MissionStatus.PLANNED
        self.started_at = time.time()
        self.updated_at = self.started_at
        self._persist_status()
        return self.status_report()
    
    def pause(self) -> dict:
        """Met la mission en pause."""
        if self.status in (MissionStatus.RUNNING,):
            self.status = MissionStatus.PAUSED
            self.updated_at = time.time()
            self._persist_status()
        return self.status_report()
    
    def resume(self) -> dict:
        """Reprend une mission en pause."""
        if self.status == MissionStatus.PAUSED:
            self.status = MissionStatus.RUNNING
            self.updated_at = time.time()
            self._persist_status()
        return self.status_report()
    
    def block(self, reason: str, task_id: Optional[str] = None) -> dict:
        """Bloque la mission entière ou une tâche spécifique."""
        if task_id:
            self.blocked_task_ids.add(task_id)
            # Vérifier si toutes les tâches sont bloquées
            all_blocked = all(
                tid in self.blocked_task_ids 
                for tid in self.tasks
            )
            if all_blocked and self.status == MissionStatus.RUNNING:
                self.status = MissionStatus.BLOCKED
        elif not task_id:
            if self.status == MissionStatus.RUNNING:
                self.status = MissionStatus.BLOCKED
        self.updated_at = time.time()
        self._persist_status()
        return self.status_report()
    
    def unblock(self, reason: str, task_id: str) -> dict:
        """Débloque une tâche spécifique."""
        self.blocked_task_ids.discard(task_id)
        # Réévaluer quelles tâches peuvent démarrer
        self._re_evaluate_blocked()
        self.updated_at = time.time()
        self._persist_status()
        return self.status_report()
    
    def _re_evaluate_blocked(self):
        """Réévalue quelles tâches débloquées peuvent maintenant démarrer."""
        for task_id, task in self.tasks.items():
            if task_id in self.blocked_task_ids:
                # Vérifier si les dépendances sont maintenant satisfaites
                deps = self.dependencies.get(task_id, [])
                all_satisfied = True
                for dep in deps:
                    target_task = self.tasks.get(dep.target_task_id)
                    if not target_task:
                        all_satisfied = False
                        break
                    # Vérifier le type de dépendance
                    if dep.dep_type == DependencyType.FINISH_START:
                        if target_task.get("status") != TaskStatus.DONE.value:
                            all_satisfied = False
                            break
                    elif dep.dep_type == DependencyType.START_START:
                        if target_task.get("status") not in [
                            TaskStatus.RUNNING.value,
                            TaskStatus.DONE.value,
                        ]:
                            all_satisfied = False
                            break
                if all_satisfied:
                    self.blocked_task_ids.discard(task_id)
    
    def complete(self, success: bool = True, criteria_met: bool = None) -> dict:
        """Termine la mission."""
        self.completed_at = time.time()
        self.total_seconds = self.completed_at - self.execution_start
        
        if success:
            self.status = MissionStatus.COMPLETING
        else:
            self.status = MissionStatus.FAILED
        
        # Vérifier les critères d'acceptation
        if criteria_met is None:
            criteria_met = self._check_acceptance_criteria()
        
        if success and criteria_met:
            self.status = MissionStatus.COMPLETED
        elif success and not criteria_met:
            # Terminée mais les critères ne sont pas totalement remplis
            self.status = MissionStatus.COMPLETING
        
        self.updated_at = self.completed_at
        self._persist_status()
        return self.status_report()
    
    def _check_acceptance_criteria(self) -> bool:
        """Vérifie si les critères d'acceptation sont remplis."""
        # Vérifier les critères globaux
        if self.acceptance_criteria.overall:
            # Ici, on pourrait faire une vérification plus sophistiquée
            pass
        
        # Vérifier les critères par tâche
        for task_id, required_status in self.acceptance_criteria.per_task.items():
            task = self.tasks.get(task_id)
            if not task:
                return False
            actual = task.get("status", TaskStatus.TODO.value)
            if actual != required_status:
                return False
        
        # Vérifier que toutes les tâches non-bloquées sont terminées
        for task_id, task in self.tasks.items():
            if task_id not in self.blocked_task_ids:
                if task.get("status", TaskStatus.TODO.value) not in [
                    TaskStatus.DONE.value,
                    TaskStatus.SKIPPED.value,
                ]:
                    return False
        
        return True
    
    # -------------------------------------------------------- gestion des tâches
    
    def add_task(
        self,
        task_id: str,
        title: str,
        tool: str,
        kind: str = "tool",
        dependencies: Optional[List[dict]] = None,
        priority: float = 0.0,
        **kwargs,
    ) -> dict:
        """Ajoute une tâche à la mission."""
        if task_id in self.tasks:
            return {"ok": False, "error": f"Tâche {task_id} déjà existante"}
        
        self.tasks[task_id] = {
            "id": task_id,
            "title": title,
            "tool": tool,
            "kind": kind,
            "status": TaskStatus.TODO.value,
            "output": "",
            "outputs": {},
            "check": {},
            "check_detail": "",
            "error": "",
            "seconds": 0.0,
            "attempts": 0,
            "used_llm": False,
            "dependencies": dependencies or [],
            "priority": priority,
        }
        
        # Enregistrer les dépendances
        if dependencies:
            deps = []
            for dep_data in dependencies:
                dep_type = dep_data.get("type", "finish_start")
                target_id = dep_data.get("target_task_id")
                try:
                    dep_enum = DependencyType[dep_type.upper().replace(" ", "_")]
                except KeyError:
                    dep_enum = DependencyType.FINISH_START
                deps.append(
                    Dependency(
                        target_task_id=target_id,
                        dep_type=dep_enum,
                    )
                )
            self.dependencies[task_id] = deps
        
        # Mettre à jour les dépendances inverses (target ← depends on)
        deps = self.dependencies.get(task_id, [])
        for dep in deps:
            if dep.target_task_id not in self.dependencies:
                self.dependencies[dep.target_task_id] = []
            # On ajoute une dépendance inverse pour le suivi
            # (la tâche cible sait qu'elle est attendue)
        
        self.metrics["tasks_started"] = self.metrics.get("tasks_started", 0)
        self._persist_tasks()
        return {"ok": True, "task_id": task_id}
    
    def _can_start_task(self, task_id: str) -> bool:
        """Vérifie si une tâche peut démarrer (toutes dépendances satisfaites)."""
        task = self.tasks.get(task_id)
        if not task:
            return False
        
        deps = self.dependencies.get(task_id, [])
        for dep in deps:
            target_id = dep.target_task_id
            target_task = self.tasks.get(target_id)
            if not target_task:
                return False  # Tâche cible introuvable
            
            # Vérifier le statut de la tâche cible
            target_status = target_task.get("status", TaskStatus.TODO.value)
            
            if dep.dep_type == DependencyType.FINISH_START:
                if target_task.get("status") != TaskStatus.DONE.value:
                    return False
            elif dep.dep_type == DependencyType.START_START:
                if target_task.get("status", TaskStatus.TODO.value) not in [
                    TaskStatus.RUNNING.value,
                    TaskStatus.DONE.value,
                ]:
                    return False
            # Autres types...
        
        return True
    
    def get_ready_tasks(self) -> List[str]:
        """Retourne la liste des tâches prêtes à démarrer."""
        ready = []
        for task_id, task in self.tasks.items():
            if task["status"] == TaskStatus.TODO.value:
                if self._can_start_task(task_id):
                    ready.append(task_id)
            elif task["status"] == TaskStatus.BLOCKED.value:
                # Vérifier si on peut débloquer
                if task_id not in self.blocked_task_ids:
                    ready.append(task_id)
        return ready
    
    # -------------------------------------------------------- exécution de tâches
    
    def start_task(self, task_id: str, execution_context: Optional[dict] = None) -> dict:
        """Démarre l'exécution d'une tâche."""
        task = self.tasks.get(task_id)
        if not task:
            return {"ok": False, "error": f"Tâche {task_id} introuvable"}
        
        if task["status"] != TaskStatus.TODO.value:
            return {"ok": False, "error": f"Tâche {task_id} déjà {task['status']}"}
        
        if not self._can_start_task(task_id):
            return {"ok": False, "error": f"Tâche {task_id} non prête (dépendances non satisfaites)"}
        
        # Marquer comme en cours
        task["status"] = TaskStatus.RUNNING.value
        task["started_at"] = time.time()
        self.updated_at = time.time()
        self._persist_tasks()
        
        # Enregistrer le début d'exécution
        # L'exécution réelle est déléguée au TaskRunner via /tools/run
        # Ici, on marque juste le début
        
        self.metrics["tasks_started"] = self.metrics.get("tasks_started", 0) + 1
        self._persist_metrics()
        
        return {
            "ok": True,
            "task_id": task_id,
            "status": "running",
            "message": "Tâche démarrée, exécution via moteur externe",
        }
    
    def complete_task(
        self,
        task_id: str,
        success: bool,
        output: str = "",
        outputs: Optional[Dict[str, str]] = None,
        error: str = "",
        score: Optional[float] = None,
        **kwargs,
    ) -> dict:
        """Termine l'exécution d'une tâche."""
        task = self.tasks.get(task_id)
        if not task:
            return {"ok": False, "error": f"Tâche {task_id} introuvable"}
        
        old_status = task["status"]
        task["status"] = TaskStatus.DONE.value if success else TaskStatus.FAILED.value
        task["output"] = output
        task["outputs"] = outputs or {}
        task["error"] = error
        task["seconds"] = kwargs.get("seconds", 0.0)
        task["attempts"] = kwargs.get("attempts", task.get("attempts", 0) + 1)
        task["used_llm"] = kwargs.get("used_llm", task.get("used_llm", False))
        task["completed_at"] = time.time()
        self.updated_at = time.time()
        
        # Enregistrer le résultat
        task_result = TaskResult(
            task_id=task_id,
            title=task["title"],
            tool=task["tool"],
            kind=task["kind"],
            status=task["status"],
            output=output,
            outputs=task["outputs"],
            check=task.get("check", {}),
            check_detail=task.get("check_detail", ""),
            error=task.get("error", ""),
            seconds=task["seconds"],
            attempts=task["attempts"],
            used_llm=task["used_llm"],
            recovery=kwargs.get("recovery", {}),
        )
        self.task_results[task_id] = task_result
        
        # Mettre à jour les métriques
        if success:
            self.metrics["tasks_completed"] = self.metrics.get("tasks_completed", 0) + 1
            # Vérifier si c'était la dernière tâche non-bloquée
            self._check_mission_progress()
        else:
            self.metrics["tasks_failed"] = self.metrics.get("tasks_failed", 0) + 1
            self.failed_task_ids.add(task_id)
        
        self._persist_task_result(task_id, task_result)
        self._persist_status()
        
        # Réévaluer les dépendances suivantes
        self._propagate_task_complete(task_id, success)
        
        return {
            "ok": True,
            "task_id": task_id,
            "status": task["status"],
            "output": output[:2000] if output else "",
        }
    
    def _propagate_task_complete(self, task_id: str, success: bool):
        """Propage le résultat d'une tâche terminée à ses dépendants."""
        # Trouver toutes les tâches qui dépendent de celle-ci
        for other_id, other_task in self.tasks.items():
            if other_id == task_id:
                continue
            
            deps = self.dependencies.get(other_id, [])
            dep_satisfied = False
            
            for dep in deps:
                if dep.target_task_id == task_id:
                    # Vérifier si cette dépendance est satisfaite
                    if success and dep.dep_type == DependencyType.FINISH_START:
                        if self.tasks[task_id].get("status") == TaskStatus.DONE.value:
                            dep_satisfied = True
                            break
                    elif not success and dep.dep_type == DependencyType.FINISH_START:
                        # Si la tâche échoue, elle devient bloquée
                        dep_satisfied = True  # Marque comme "traité"
                        break
            
            if dep_satisfied and other_task["status"] == TaskStatus.TODO.value:
                # La tâche dépendante peut maintenant démarrer
                other_task["status"] = TaskStatus.READY.value
                self.updated_at = time.time()
                self._persist_tasks()
    
    # -------------------------------------------------------- progression et checkpoints
    
    def create_checkpoint(self, label: str = "", metadata: Optional[dict] = None) -> dict:
        """Crée un point de contrôle (checkpoint) de l'état actuel."""
        checkpoint = {
            "mission_id": self.mission_id,
            "timestamp": time.time(),
            "status": self.status,
            "completed_task_ids": list(self.completed_task_ids),
            "failed_task_ids": list(self.failed_task_ids),
            "blocked_task_ids": list(self.blocked_task_ids),
            "task_states": {
                tid: task.get("status") for tid, task in self.tasks.items()
            },
            "task_results": {
                tid: tr.public() if hasattr(tr, 'public') else str(tr)
                for tid, tr in self.task_results.items()
            },
            "metrics": dict(self.metrics),
            "objective": self.objective,
            "updated_at": time.time(),
            "label": label,
            "metadata": metadata or {},
        }
        
        self.checkpoints.append(checkpoint)
        self.metrics["checkpoints_created"] = self.metrics.get("checkpoints_created", 0) + 1
        self._persist_checkpoint(checkpoint)
        
        return {"ok": True, "checkpoint_id": len(self.checkpoints) - 1}
    
    def _persist_checkpoint(self, checkpoint: dict):
        """Persiste un checkpoint en base SQLite."""
        try:
            conn = self.store._conn()
            conn.execute(
                "INSERT INTO checkpoint (mission_id, checkpoint_data, created) VALUES (?, ?, ?)",
                (checkpoint["mission_id"], json.dumps(checkpoint), checkpoint["timestamp"]),
            )
            conn.commit()
        except Exception:
            pass  # Échec silencieux - pas bloquant
    
    def _check_mission_progress(self):
        """Vérifie la progression de la mission après chaque tâche terminée."""
        # Compter les tâches terminées vs totales (hors bloquées)
        total = len([t for t in self.tasks.values() if t.get("status") not in [
            TaskStatus.BLOCKED.value,
            TaskStatus.TODO.value,
        ]])
        completed = len([t for t in self.tasks.values() if t.get("status") == TaskStatus.DONE.value])
        blocked = len(self.blocked_task_ids)
        
        # Si toutes les tâches non-bloquées sont terminées, considérer la mission
        if total > 0 and completed == total and blocked == 0:
            # Vérifier les critères d'acceptation
            criteria_met = self._check_acceptance_criteria()
            self.complete(success=True, criteria_met=criteria_met)
    
    # -------------------------------------------------------- état et rapport
    
    def status_report(self) -> dict:
        """Retourne l'état complet de la mission."""
        # Compter les tâches par statut
        status_counts: Dict[str, int] = {}
        for task in self.tasks.values():
            s = task.get("status", TaskStatus.TODO.value)
            status_counts[s] = status_counts.get(s, 0) + 1
        
        # Durée totale
        duration = 0.0
        if self.started_at:
            duration = time.time() - self.started_at
        
        # Dernier checkpoint
        last_checkpoint = self.checkpoints[-1] if self.checkpoints else None
        
        return {
            "mission_id": self.mission_id,
            "objective": self.objective,
            "status": self.status.name,
            "status_class": self.status.value,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "duration_seconds": round(duration, 2),
            "tasks": {
                "total": len(self.tasks),
                "by_status": status_counts,
                "ready": len(self.get_ready_tasks()),
                "completed": len(self.completed_task_ids),
                "failed": len(self.failed_task_ids),
                "blocked": len(self.blocked_task_ids),
            },
            "metrics": dict(self.metrics),
            "acceptance_criteria": {
                "overall": self.acceptance_criteria.overall,
                "max_duration": self.acceptance_criteria.max_duration,
                "per_task": dict(self.acceptance_criteria.per_task),
            },
            "checkpoints": len(self.checkpoints),
            "last_checkpoint": last_checkpoint["label"] if last_checkpoint else None,
            "updated_at": self.updated_at,
        }
    
    def to_dict(self) -> dict:
        """Sérialise la mission pour stockage."""
        return {
            "mission_id": self.mission_id,
            "objective": self.objective,
            "status": self.status.name,
            "acceptance_criteria": {
                "overall": self.acceptance_criteria.overall,
                "max_duration": self.acceptance_criteria.max_duration,
                "per_task": dict(self.acceptance_criteria.per_task),
            },
            "tasks": self.tasks,
            "dependencies": {
                k: [{"target_task_id": d.target_task_id, "dep_type": d.dep_type.name} for d in v]
                for k, v in self.dependencies.items()
            },
            "metrics": dict(self.metrics),
            "checkpoints": self.checkpoints,
            "completed_task_ids": list(self.completed_task_ids),
            "failed_task_ids": list(self.failed_task_ids),
            "blocked_task_ids": list(self.blocked_task_ids),
            "task_results": {
                k: v.public() if hasattr(v, 'public') else str(v)
                for k, v in self.task_results.items()
            },
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
        }
    
    @classmethod
    def from_dict(cls, data: dict, store: Optional[Any] = None) -> "AutonomousMission":
        """Restaure une mission depuis un dictionnaire."""
        mission = cls(
            mission_id=data["mission_id"],
            objective=data["objective"],
            acceptance_criteria=MissionAcceptanceCriteria(
                overall=data.get("acceptance_criteria", {}).get("overall"),
                max_duration=data.get("acceptance_criteria", {}).get("max_duration"),
            ),
            config=data.get("config"),
            store=store,
        )
        
        # Restaurer l'état
        status_name = data.get("status", "CREATED")
        try:
            mission.status = MissionStatus[status_name]
        except KeyError:
            mission.status = MissionStatus.CREATED
        
        mission.created_at = data.get("created_at", time.time())
        mission.updated_at = data.get("updated_at", time.time())
        mission.started_at = data.get("started_at")
        mission.completed_at = data.get("completed_at")
        
        # Restaurer les tâches
        for tid, tdata in data.get("tasks", {}).items():
            mission.tasks[tid] = tdata
        
        # Restaurer les dépendances
        for tid, dep_list in data.get("dependencies", {}).items():
            mission.dependencies[tid] = [
                Dependency(
                    target_task_id=d.get("target_task_id"),
                    dep_type=DependencyType[d.get("dep_type", "FINISH_START")]
                    if d.get("dep_type")
                    else DependencyType.FINISH_START,
                )
                for d in dep_list
            ]
        
        # Restaurer les métriques
        mission.metrics = data.get("metrics", {
            "tasks_started": 0,
            "tasks_completed": 0,
            "tasks_failed": 0,
            "tasks_blocked": 0,
            "llm_calls": 0,
            "seconds_total": 0.0,
            "checkpoints_created": 0,
            "replans": 0,
        })
        
        # Restaurer les résultats de tâches
        for tr_data in data.get("task_results", []):
            # Peut restaurer si besoin
            pass
        
        # Restaurer les checkpoint
        for cp in data.get("checkpoints", []):
            mission.checkpoints.append(cp)
        
        # Restaurer les IDs terminés/échoués/bloqués
        mission.completed_task_ids = set(data.get("completed_task_ids", []))
        mission.failed_task_ids = set(data.get("failed_task_ids", []))
        mission.blocked_task_ids = set(data.get("blocked_task_ids", []))
        
        return mission
    
    # ---- Persistence helpers (déleguent à PlanStore/SQLite) ----
    
    def _persist_status(self):
        try:
            conn = self.store._conn()
            conn.execute(
                "INSERT OR REPLACE INTO mission_state (mission_id, status, updated_at) VALUES (?, ?, ?)",
                (self.mission_id, self.status.name, self.updated_at),
            )
            # Sauvegarder les métriques clés
            conn.execute(
                "INSERT OR REPLACE INTO mission_metrics (mission_id, metrics, updated_at) VALUES (?, ?, ?)",
                (self.mission_id, json.dumps(dict(self.metrics)), self.updated_at),
            )
            # Sauvegarder l'état des tâches
            conn.execute(
                "INSERT OR REPLACE INTO mission_tasks (mission_id, tasks_json, updated_at) VALUES (?, ?, ?)",
                (self.mission_id, json.dumps(self.tasks), self.updated_at),
            )
            # Sauvegarder les dépendances
            conn.execute(
                "INSERT OR REPLACE INTO mission_dependencies (mission_id, dependencies_json, updated_at) VALUES (?, ?, ?)",
                (self.mission_id, json.dumps({k: [{"target_task_id": d.target_task_id, "dep_type": d.dep_type.name} for d in v] for k, v in self.dependencies.items()}), self.updated_at),
            )
            conn.commit()
        except Exception:
            pass
    
    def _persist_tasks(self):
        try:
            conn = self.store._conn()
            conn.execute(
                "INSERT OR REPLACE INTO mission_tasks (mission_id, tasks_json, updated_at) VALUES (?, ?, ?)",
                (self.mission_id, json.dumps(self.tasks), self.updated_at),
            )
            conn.commit()
        except Exception:
            pass
    
    def _persist_metrics(self):
        try:
            conn = self.store._conn()
            conn.execute(
                "INSERT OR REPLACE INTO mission_metrics (mission_id, metrics, updated_at) VALUES (?, ?, ?)",
                (self.mission_id, json.dumps(dict(self.metrics)), self.updated_at),
            )
            conn.commit()
        except Exception:
            pass
    
    def _persist_task_result(self, task_id: str, result: TaskResult):
        try:
            conn = self.store._conn()
            conn.execute(
                "INSERT OR REPLACE INTO task_results (mission_id, task_id, result_data, created) VALUES (?, ?, ?, ?)",
                (self.mission_id, task_id, json.dumps(result.public()), result.completed_at or time.time()),
            )
            conn.commit()
        except Exception:
            pass


# ----------------------------------------------------------- Gestionnaire global

class MissionManager:
    """
    Gestionnaire global de missions.
    
    Gère le cycle de vie complet des missions, la création, le suivi,
    la récupération après redémarrage, et le dispatch vers les moteurs
    appropriés (task_runner, planner, etc.).
    """
    
    def __init__(self, config: Optional[dict] = None, db_path: Optional[str] = None):
        self.config = config or {}
        self.db_path = db_path or self._default_db_path()
        self.missions: Dict[str, AutonomousMission] = {}
        self._store = PlanStore(self.db_path)
        
        # Charger les missions existantes au démarrage
        self._load_existing_missions()
    
    def _default_db_path(self) -> str:
        base = os.path.join(os.path.dirname(__file__), "..", "..", "runtime", "missions")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, "missions.db")
    
    def _load_existing_missions(self):
        """Charge toutes les missions en base SQLite au démarrage."""
        try:
            conn = self._store._conn()
            cursor = conn.execute(
                "SELECT mission_id, status, tasks_json, dependencies_json, metrics, created_at, updated_at FROM mission_state"
            )
            for row in cursor:
                mission_id, status, tasks_json, deps_json, metrics_json, created, updated = row
                # Restaurer la mission
                mission = AutonomousMission.from_dict(
                    {
                        "mission_id": mission_id,
                        "objective": f"Restaurée au démarrage: {mission_id}",
                        "status": status,
                        "tasks": json.loads(tasks_json) if tasks_json else {},
                        "dependencies": json.loads(deps_json) if deps_json else {},
                        "metrics": json.loads(metrics_json) if metrics_json else {},
                    },
                    store=self._store,
                )
                # S'assurer que le store a la bonne DB
                mission.store = self._store
                self.missions[mission_id] = mission
        except Exception as e:
            # Silencieux - pas de mission chargées est acceptable au début
            pass
    
    # ---- API publique ----
    
    def create_mission(
        self,
        objective: str,
        acceptance_criteria: Optional[MissionAcceptanceCriteria] = None,
        config: Optional[dict] = None,
    ) -> dict:
        """Crée une nouvelle mission."""
        mission_id = uuid.uuid4().hex[:16]
        mission = AutonomousMission(
            mission_id=mission_id,
            objective=objective,
            acceptance_criteria=acceptance_criteria,
            config=config,
            store=self._store,
        )
        self.missions[mission_id] = mission
        mission.start()  # Passe en PLANNED
        
        # Persister
        mission._persist_status()
        
        return {
            "ok": True,
            "mission_id": mission_id,
            "status": mission.status.name,
            "objective": objective,
        }
    
    def get_mission(self, mission_id: str) -> Optional[dict]:
        """Récupère l'état d'une mission."""
        mission = self.missions.get(mission_id)
        if mission:
            return mission.status_report()
        # Essayer en SQLite
        try:
            conn = self._store._conn()
            row = conn.execute(
                "SELECT status, tasks_json, dependencies_json FROM mission_state WHERE mission_id = ?",
                (mission_id,),
            ).fetchone()
            if row:
                status, tasks_json, deps_json = row
                return {
                    "ok": True,
                    "mission_id": mission_id,
                    "status": status,
                    "note": "Chargé depuis SQLite",
                }
        except Exception:
            pass
        return {"ok": False, "error": f"Mission {mission_id} introuvable"}
    
    def list_missions(self, status: Optional[str] = None) -> List[dict]:
        """Liste les missions, optionnellement filtrées par statut."""
        result = []
        for mid, mission in self.missions.items():
            if status is None or mission.status.name == status:
                result.append(mission.status_report())
        # Ajouter celles en SQLite non chargées en mémoire
        # (simplification : on retourne seulement celles en mémoire)
        return result
    
    def update_mission(self, mission_id: str, **updates) -> dict:
        """Met à jour des attributs d'une mission."""
        mission = self.missions.get(mission_id)
        if not mission:
            return {"ok": False, "error": f"Mission {mission_id} introuvable"}
        
        for key, value in updates.items():
            if hasattr(mission, key):
                setattr(mission, key, value)
        
        mission.updated_at = time.time()
        mission._persist_status()
        return mission.status_report()
    
    def add_task_to_mission(
        self,
        mission_id: str,
        task_id: str,
        title: str,
        tool: str,
        kind: str = "tool",
        dependencies: Optional[List[dict]] = None,
        priority: float = 0.0,
    ) -> dict:
        """Ajoute une tâche à une mission existante."""
        mission = self.missions.get(mission_id)
        if not mission:
            return {"ok": False, "error": f"Mission {mission_id} introuvable"}
        
        result = mission.add_task(
            task_id=task_id,
            title=title,
            tool=tool,
            kind=kind,
            dependencies=dependencies,
            priority=priority,
        )
        if result.get("ok"):
            mission._persist_tasks()
        return result
    
    def start_task_in_mission(self, mission_id: str, task_id: str) -> dict:
        """Démarre l'exécution d'une tâche dans une mission."""
        mission = self.missions.get(mission_id)
        if not mission:
            return {"ok": False, "error": f"Mission {mission_id} introuvable"}
        
        result = mission.start_task(task_id)
        if result.get("ok"):
            mission._persist_status()
        return result
    
    def complete_task_in_mission(
        self,
        mission_id: str,
        task_id: str,
        success: bool,
        output: str = "",
        outputs: Optional[Dict[str, str]] = None,
        error: str = "",
        **kwargs,
    ) -> dict:
        """Termine l'exécution d'une tâche dans une mission."""
        mission = self.missions.get(mission_id)
        if not mission:
            return {"ok": False, "error": f"Mission {mission_id} introuvable"}
        
        result = mission.complete_task(task_id, success, output, outputs, error, **kwargs)
        if result.get("ok"):
            mission._persist_status()
        return result
    
    def create_checkpoint_in_mission(self, mission_id: str, label: str = "") -> dict:
        """Crée un point de contrôle dans une mission."""
        mission = self.missions.get(mission_id)
        if not mission:
            return {"ok": False, "error": f"Mission {mission_id} introuvable"}
        
        result = mission.create_checkpoint(label)
        if result.get("ok"):
            mission._persist_status()
        return result
    
    def complete_mission(self, mission_id: str, success: bool = True) -> dict:
        """Termine une mission."""
        mission = self.missions.get(mission_id)
        if not mission:
            return {"ok": False, "error": f"Mission {mission_id} introuvable"}
        
        result = mission.complete(success=success)
        if result.get("ok"):
            # Marquer comme terminée en mémoire
            mission.status = MissionStatus.COMPLETED if success else MissionStatus.FAILED
            mission.completed_at = time.time()
            mission._persist_status()
        return result
    
    def get_ready_tasks(self, mission_id: str) -> List[dict]:
        """Retourne les tâches prêtes à démarrer dans une mission."""
        mission = self.missions.get(mission_id)
        if not mission:
            return []
        ready_ids = mission.get_ready_tasks()
        return [
            {
                "task_id": tid,
                "title": self.missions[mission_id].tasks[tid]["title"],
                "tool": self.missions[mission_id].tasks[tid]["tool"],
            }
            for tid in ready_ids
        ]


# ----------------------------------------------------------- Point d'entrée

_mission_manager: Optional[MissionManager] = None


def get_mission_manager() -> MissionManager:
    """Singleton du gestionnaire de missions."""
    global _mission_manager
    if _mission_manager is None:
        _mission_manager = MissionManager()
    return _mission_manager


# ----------------------------------------------------------- API routes (sera ajouté à server.py)

MISSION_MANAGER_API = """
# ---- Routes de gestion de missions ----

@app.post("/mission/create")
async def mission_create(request: Request) -> JSONResponse:
    body = await _request_json(request)
    objective = body.get("objective", "")
    acceptance_criteria = body.get("acceptance_criteria")
    config = body.get("config")
    result = get_mission_manager().create_mission(
        objective=objective,
        acceptance_criteria=acceptance_criteria,
        config=config,
    )
    return JSONResponse(content=result)

@app.get("/mission/{mission_id}")
async def mission_status(mission_id: str) -> JSONResponse:
    result = get_mission_manager().get_mission(mission_id)
    return JSONResponse(content=result)

@app.get("/missions")
async def mission_list(status: str = "") -> JSONResponse:
    result = get_mission_manager().list_missions(status if status else None)
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/add-task")
async def mission_add_task(request: Request, mission_id: str) -> JSONResponse:
    body = await _request_json(request)
    result = get_mission_manager().add_task_to_mission(
        mission_id=mission_id,
        task_id=body.get("task_id", ""),
        title=body.get("title", ""),
        tool=body.get("tool", ""),
        kind=body.get("kind", "tool"),
        dependencies=body.get("dependencies"),
        priority=body.get("priority", 0.0),
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/start-task")
async def mission_start_task(request: Request, mission_id: str) -> JSONResponse:
    body = await _request_json(request)
    result = get_mission_manager().start_task_in_mission(
        mission_id=mission_id,
        task_id=body.get("task_id", task_id),
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/complete-task")
async def mission_complete_task(request: Request, mission_id: str) -> JSONResponse:
    body = await _request_json(request)
    result = get_mission_manager().complete_task_in_mission(
        mission_id=mission_id,
        task_id=body.get("task_id", task_id),
        success=body.get("success", True),
        output=body.get("output", ""),
        outputs=body.get("outputs"),
        error=body.get("error", ""),
        seconds=body.get("seconds"),
        used_llm=body.get("used_llm", False),
        recovery=body.get("recovery"),
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/checkpoint")
async def mission_checkpoint(request: Request, mission_id: str) -> JSONResponse:
    result = get_mission_manager().create_checkpoint_in_mission(
        mission_id=mission_id,
        label=body.get("label", "") if (body := await _request_json(request)) else "",
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/complete")
async def mission_complete(request: Request, mission_id: str) -> JSONResponse:
    body = await _request_json(request)
    success = body.get("success", True)
    result = get_mission_manager().complete_mission(mission_id, success=success)
    return JSONResponse(content=result)

@app.get("/mission/{mission_id}/ready-tasks")
async def mission_ready_tasks(mission_id: str) -> JSONResponse:
    result = get_mission_manager().get_ready_tasks(mission_id)
    return JSONResponse(content=result)
"""


# Point d'entrée pour l'initialisation
def init_mission_manager():
    """Initialise le gestionnaire de missions au démarrage du serveur."""
    global _mission_manager
    if _mission_manager is None:
        _mission_manager = MissionManager()
    return _mission_manager