"""Moteur de missions durables (étape 3).

Une mission est une **donnée** (objectif, contraintes, interdits, autonomie,
plafonds, horaire) — jamais du code métier. `agent.db` est la vérité ; le
dossier `shared/missions/<id>/` est un **miroir généré**.

Règles appliquées par le code :
  * OBJECTIF.md n'est modifiable que via `update_objective()` (nouvelle version
    horodatée, ancienne archivée) ; toute autre modification manuelle est
    détectée par hash et bloque la mission au prochain cycle ;
  * un miroir modifié à la main n'est **jamais écrasé en silence** : la
    modification est signalée et l'écriture est refusée ;
  * une expérience ne peut être conclue avant la fin de sa durée sans
    `override=True` **et** un motif non vide ;
  * le nombre d'expériences ouvertes simultanément est plafonné ;
  * un fait ou une métrique sans source est refusé.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from gateway.agent import store
from gateway.agent.memory import MemoryService

DEFAULT_BUDGETS = {"max_steps": 40, "max_tokens": 200_000, "max_seconds": 3600,
                   "max_external_calls": 60}
DEFAULT_SCHEDULE = {"time_of_day": "09:00", "weekdays": [1, 2, 3, 4, 5]}

OBJECTIVE_FILE = "OBJECTIF.md"
MIRROR_FILES = ("STRATEGIE.md", "BACKLOG.md", "EXPERIENCES.md", "APPRIS.md",
                "METRIQUES.csv", "APPROBATIONS.md", "BESOINS.md", "RAPPORT.md")


def _now_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _slug(text: str, limit: int = 28) -> str:
    value = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return (value or "mission")[:limit]


def _sha256(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _loads(raw: Any, default: Any) -> Any:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return value if value is not None else default
    except Exception:
        return default


class MissionService:
    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        shared_root: Optional[Path | str] = None,
        memory: Optional[MemoryService] = None,
        now_fn: Callable[[], float] = time.time,
        plan_horizon_days: int = 3,
        max_open_experiments: int = 2,
        max_task_attempts: int = 3,
    ) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        self.shared_root = Path(shared_root) if shared_root else Path("shared")
        self.now = now_fn
        self.memory = memory or MemoryService(db_path=self.db_path, now_fn=now_fn)
        self.plan_horizon_days = max(1, int(plan_horizon_days))
        self.max_open_experiments = max(1, int(max_open_experiments))
        self.max_task_attempts = max(1, int(max_task_attempts))
        store.init_schema(self.db_path)
        self._ensure_columns()

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    def _ensure_columns(self) -> None:
        conn = self._conn()
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(missions)").fetchall()}
            if "objective_version" not in cols:
                conn.execute("ALTER TABLE missions ADD COLUMN objective_version INTEGER NOT NULL DEFAULT 1")
            if "commercial" not in {r[1] for r in conn.execute("PRAGMA table_info(missions)").fetchall()}:
                conn.execute("ALTER TABLE missions ADD COLUMN commercial INTEGER NOT NULL DEFAULT 0")
            if "env" not in {r[1] for r in conn.execute("PRAGMA table_info(missions)").fetchall()}:
                conn.execute("ALTER TABLE missions ADD COLUMN env TEXT NOT NULL DEFAULT 'prod'")
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ missions

    def create_mission(
        self,
        objective: str,
        name: str = "",
        constraints: str = "",
        forbidden: str = "",
        autonomy: str = "semi",
        budgets: Optional[dict] = None,
        schedule: Optional[dict] = None,
        mission_id: str = "",
        commercial: bool = False,
        env: str = "prod",
    ) -> dict:
        objective = str(objective or "").strip()
        if not objective:
            raise ValueError("objectif obligatoire")
        autonomy = {"manual": "manuel", "auto": "auto"}.get(str(autonomy).lower(),
                                                            str(autonomy).lower())
        if autonomy not in ("manuel", "semi", "auto"):
            raise ValueError("autonomie invalide : manuel | semi | auto")
        now = self.now()
        mid = str(mission_id or f"m-{datetime.fromtimestamp(now).strftime('%Y%m%d-%H%M%S')}-{_slug(objective)}")
        mid = re.sub(r"[^a-zA-Z0-9_.-]", "-", mid)[:80]
        mdir = self.shared_root / "missions" / mid
        if (mdir / OBJECTIVE_FILE).exists():
            raise ValueError(f"mission déjà existante : {mid}")
        mdir.mkdir(parents=True, exist_ok=True)
        (mdir / "JOURNAL").mkdir(exist_ok=True)
        full_budgets = dict(DEFAULT_BUDGETS)
        full_budgets.update({k: v for k, v in (budgets or {}).items() if v is not None})
        full_schedule = dict(DEFAULT_SCHEDULE)
        full_schedule.update({k: v for k, v in (schedule or {}).items() if v is not None})
        objective_text = self._objective_markdown(mid, objective, constraints, forbidden,
                                                  autonomy, full_budgets, full_schedule, now, 1)
        (mdir / OBJECTIVE_FILE).write_text(objective_text, encoding="utf-8")
        digest = _sha256(objective_text)
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO missions(id, name, objective, constraints, forbidden, autonomy, "
                "budgets_json, schedule_json, status, objective_hash, objective_version, dir, "
                "created, updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, str(name or mid), objective, str(constraints), str(forbidden), autonomy,
                 json.dumps(full_budgets, ensure_ascii=False),
                 json.dumps(full_schedule, ensure_ascii=False), "active", digest, 1,
                 str(mdir), now, now))
            conn.execute("UPDATE missions SET commercial=? WHERE id=?",
                         (1 if bool(commercial) else 0, mid))
            conn.execute("UPDATE missions SET env=? WHERE id=?",
                         ("proof" if str(env).lower() == "proof" else "prod", mid))
            conn.execute("INSERT INTO mirror_files(mission_id, name, hash, updated) VALUES (?,?,?,?)",
                         (mid, OBJECTIVE_FILE, digest, now))
            conn.commit()
        finally:
            conn.close()
        self.memory.record_episode(mid, "mission", "mission_create", {"objective": objective,
                                                                      "autonomy": autonomy},
                                   "mission créée", source="interface")
        self.append_journal(mid, f"Mission créée — objectif : {objective}")
        self.sync_mirrors(mid)
        return self.get_mission(mid) or {}

    def _objective_markdown(self, mid: str, objective: str, constraints: str, forbidden: str,
                            autonomy: str, budgets: dict, schedule: dict, ts: float,
                            version: int) -> str:
        return (
            "# OBJECTIF.md — version immuable (gérée par l'API/interface)\n\n"
            f"- Mission : `{mid}`\n"
            f"- Version : {version}\n"
            f"- Créée : {_now_iso(ts)}\n"
            f"- Autonomie : {autonomy}\n"
            f"- Horaire : {json.dumps(schedule, ensure_ascii=False)}\n"
            f"- Plafonds/jour : {json.dumps(budgets, ensure_ascii=False)}\n\n"
            "## Objectif\n\n"
            f"{objective.strip()}\n\n"
            "## Contraintes\n\n"
            f"{constraints.strip() or '(aucune)'}\n\n"
            "## Interdits\n\n"
            f"{forbidden.strip() or '(aucun)'}\n\n"
            "> Ce fichier n'est modifiable que via l'interface/API (nouvelle version\n"
            "> horodatée, ancienne conservée). Toute modification manuelle est détectée\n"
            "> par hash et bloque la mission.\n"
        )

    def get_mission(self, mission_id: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM missions WHERE id=?", (str(mission_id),)).fetchone()
            return self._mission_row(row) if row else None
        finally:
            conn.close()

    def list_missions(self, status: str = "") -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM missions WHERE (? = '' OR status = ?) ORDER BY updated DESC",
                (status, status)).fetchall()
            return [self._mission_row(r) for r in rows]
        finally:
            conn.close()

    def _mission_row(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "name": row["name"], "objective": row["objective"],
            "constraints": row["constraints"], "forbidden": row["forbidden"],
            "autonomy": row["autonomy"],
            "budgets": _loads(row["budgets_json"], {}),
            "schedule": _loads(row["schedule_json"], {}),
            "status": row["status"], "objective_hash": row["objective_hash"],
            "objective_version": row["objective_version"],
            "commercial": bool(row["commercial"]) if "commercial" in row.keys() else False,
            "dir": row["dir"],
            "created": row["created"], "updated": row["updated"],
        }

    def set_status(self, mission_id: str, status: str) -> dict:
        if status not in ("active", "paused", "stopped", "blocked", "done"):
            raise ValueError("statut de mission invalide")
        conn = self._conn()
        try:
            conn.execute("UPDATE missions SET status=?, updated=? WHERE id=?",
                         (status, self.now(), str(mission_id)))
            conn.commit()
        finally:
            conn.close()
        self.append_journal(mission_id, f"Statut → {status}")
        return self.get_mission(mission_id) or {}

    def set_commercial(self, mission_id: str, commercial: bool) -> dict:
        """Marque (ou démarque) une mission comme commerciale.

        Le drapeau est lu par capacity.route_allowed() (licences des paliers
        gratuits) et par le scheduler/la boucle chat pour router les appels.
        """
        if not self.get_mission(mission_id):
            raise ValueError("mission inconnue")
        flag = bool(commercial)
        conn = self._conn()
        try:
            conn.execute("UPDATE missions SET commercial=?, updated=? WHERE id=?",
                         (1 if flag else 0, self.now(), str(mission_id)))
            conn.commit()
        finally:
            conn.close()
        self.append_journal(mission_id,
                            f"Licence commerciale : {'activée' if flag else 'désactivée'}")
        return self.get_mission(mission_id) or {}

    def update_objective(self, mission_id: str, new_objective: str, reason: str = "") -> dict:
        """Nouvelle version horodatée ; l'ancienne est archivée dans JOURNAL/."""
        mission = self.get_mission(mission_id)
        if not mission:
            raise ValueError("mission inconnue")
        new_objective = str(new_objective or "").strip()
        if not new_objective:
            raise ValueError("nouvel objectif vide")
        mdir = Path(mission["dir"])
        obj_path = mdir / OBJECTIVE_FILE
        old_text = obj_path.read_text(encoding="utf-8") if obj_path.is_file() else ""
        version = int(mission.get("objective_version") or 1)
        stamp = datetime.fromtimestamp(self.now()).strftime("%Y%m%d-%H%M%S")
        archive = mdir / "JOURNAL" / f"OBJECTIF-v{version}-{stamp}.md"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(old_text, encoding="utf-8")
        new_text = self._objective_markdown(
            mission_id, new_objective, mission["constraints"], mission["forbidden"],
            mission["autonomy"], mission["budgets"], mission["schedule"],
            self.now(), version + 1)
        obj_path.write_text(new_text, encoding="utf-8")
        digest = _sha256(new_text)
        conn = self._conn()
        try:
            conn.execute("UPDATE missions SET objective=?, objective_hash=?, "
                         "objective_version=?, updated=? WHERE id=?",
                         (new_objective, digest, version + 1, self.now(), mission_id))
            conn.execute("UPDATE mirror_files SET hash=?, updated=? WHERE mission_id=? AND name=?",
                         (digest, self.now(), mission_id, OBJECTIVE_FILE))
            conn.commit()
        finally:
            conn.close()
        self.append_journal(mission_id, f"OBJECTIF v{version + 1} : {reason or 'mise à jour'}")
        self.sync_mirrors(mission_id)
        return self.get_mission(mission_id) or {}

    def verify_objective(self, mission_id: str) -> dict:
        """Vérifie le hash d'OBJECTIF.md ; bloque la mission s'il a changé."""
        mission = self.get_mission(mission_id)
        if not mission:
            return {"ok": False, "error": "mission inconnue"}
        path = Path(mission["dir"]) / OBJECTIVE_FILE
        if not path.is_file():
            self._block_for_objective(mission_id, "OBJECTIF.md manquant")
            return {"ok": False, "error": "OBJECTIF.md manquant"}
        text = path.read_text(encoding="utf-8")
        digest = _sha256(text)
        if digest != mission["objective_hash"]:
            self._block_for_objective(
                mission_id, "OBJECTIF.md modifié hors API (hash différent de la version enregistrée)")
            return {"ok": False, "error": "OBJECTIF.md modifié manuellement"}
        return {"ok": True, "hash": digest}

    def _block_for_objective(self, mission_id: str, detail: str) -> None:
        conn = self._conn()
        try:
            conn.execute("UPDATE missions SET status='blocked', updated=? WHERE id=?",
                         (self.now(), mission_id))
            conn.execute("INSERT INTO mirror_warnings(mission_id, name, detected, detail) "
                         "VALUES (?,?,?,?)", (mission_id, OBJECTIVE_FILE, self.now(), detail))
            conn.commit()
        finally:
            conn.close()
        self.append_journal(mission_id, f"ALERTE : {detail} — mission bloquée")

    # ------------------------------------------------------------------ miroirs

    def _mirror_write(self, mission_id: str, name: str, content: str, force: bool = False) -> bool:
        mission = self.get_mission(mission_id)
        if not mission:
            return False
        path = Path(mission["dir"]) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        current_hash = _sha256(path.read_text(encoding="utf-8")) if path.is_file() else ""
        conn = self._conn()
        try:
            row = conn.execute("SELECT hash FROM mirror_files WHERE mission_id=? AND name=?",
                               (mission_id, name)).fetchone()
            stored_hash = row["hash"] if row else ""
            if path.is_file() and stored_hash and current_hash != stored_hash and not force:
                conn.execute("INSERT INTO mirror_warnings(mission_id, name, detected, detail) "
                             "VALUES (?,?,?,?)",
                             (mission_id, name, self.now(),
                              "miroir modifié à la main : écriture refusée pour ne pas l'écraser"))
                conn.commit()
                return False
            path.write_text(content, encoding="utf-8")
            digest = _sha256(content)
            conn.execute(
                "INSERT INTO mirror_files(mission_id, name, hash, updated) VALUES (?,?,?,?) "
                "ON CONFLICT(mission_id, name) DO UPDATE SET hash=excluded.hash, "
                "updated=excluded.updated", (mission_id, name, digest, self.now()))
            conn.commit()
            return True
        finally:
            conn.close()

    def sync_mirrors(self, mission_id: str) -> dict:
        mission = self.get_mission(mission_id)
        if not mission:
            return {"written": [], "warnings": []}
        tasks = self.list_tasks(mission_id)
        experiments = self.list_experiments(mission_id)
        metrics = self.list_metrics(mission_id, limit=100)
        approvals = self.list_approvals(mission_id)
        needs = self.list_needs(mission_id)
        facts = [f for f in self.memory.recent(mission_id=mission_id, limit=50)
                 if f.get("type") == "fact"]
        plan = self.plan_get(mission_id, _day(self.now()))
        last_report = self.latest_cycle(mission_id)

        strategie = (
            f"# STRATEGIE.md — {mission['name']}\n\n"
            f"Objectif (v{mission['objective_version']}) : {mission['objective']}\n\n"
            f"Contraintes : {mission['constraints'] or '(aucune)'}\n\n"
            f"Interdits : {mission['forbidden'] or '(aucun)'}\n\n"
            f"Autonomie : {mission['autonomy']}\n\n"
            f"Plan du jour :\n" + ("\n".join(f"- {i}" for i in plan.get("items", [])) or "(vide)")
        )
        backlog = "# BACKLOG.md\n\n" + ("\n".join(
            f"- [{t['status']}] {t['title']} (priorité {t['priority']}, critère `{t['success_criteria']}`)"
            for t in tasks) or "(aucune tâche)")
        exp_txt = "# EXPERIENCES.md\n\n" + ("\n\n".join(
            f"## {e['id']} — {e['hypothesis']}\n"
            f"- Action : {e['action']}\n- Métrique : {e['metric']}\n"
            f"- Début : {_now_iso(e['start_ts'])} ; fin prévue : {_now_iso(e['end_ts'])}\n"
            f"- Critère d'arrêt : {e['stop_criteria'] or '(non défini)'}\n"
            f"- Statut : {e['status']} ; décision : {e['decision'] or '(en attente)'}"
            for e in experiments) or "(aucune expérience)")
        appris = "# APPRIS.md — faits sourcés\n\n" + ("\n".join(
            f"- {f['text']} — source : {f['source']} (confiance {f['confidence']})"
            for f in facts) or "(aucun fait)")
        metrics_csv = "ts,name,value,unit,source\n" + "\n".join(
            f"{m['ts']},{m['name']},{m['value']},{m['unit']},{m['source']}" for m in metrics)
        appr = "# APPROBATIONS.md\n\n" + ("\n".join(
            f"- [{a['status']}] {a['action']} (risque {a['risk']}) — {a['reason'] or ''}"
            for a in approvals) or "(aucune)")
        needs_txt = "# BESOINS.md\n\n" + ("\n".join(
            f"- [{n['status']}] {n['text']}" for n in needs) or "(aucun besoin)")
        rapport = "# RAPPORT.md\n\n" + (last_report.get("report") if last_report else "(aucun cycle)")

        warnings: list[str] = []
        for name, content in (
            ("STRATEGIE.md", strategie), ("BACKLOG.md", backlog),
            ("EXPERIENCES.md", exp_txt), ("APPRIS.md", appris),
            ("METRIQUES.csv", metrics_csv), ("APPROBATIONS.md", appr),
            ("BESOINS.md", needs_txt), ("RAPPORT.md", rapport),
        ):
            if not self._mirror_write(mission_id, name, content):
                warnings.append(name)
        if warnings:
            self.append_journal(mission_id, "Miroirs non écrasés (modifiés à la main) : "
                                + ", ".join(warnings))
        return {"written": [n for n in MIRROR_FILES if n not in warnings], "warnings": warnings}

    def get_warnings(self, mission_id: str, unresolved_only: bool = True) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM mirror_warnings WHERE mission_id=? "
                "AND (? = 0 OR resolved = 0) ORDER BY detected DESC",
                (str(mission_id), 1 if unresolved_only else 0)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def resolve_warning(self, warning_id: int) -> None:
        conn = self._conn()
        try:
            conn.execute("UPDATE mirror_warnings SET resolved=1 WHERE id=?", (int(warning_id),))
            conn.commit()
        finally:
            conn.close()

    def append_journal(self, mission_id: str, text: str) -> None:
        mission = self.get_mission(mission_id)
        if not mission:
            return
        day = _day(self.now())
        path = Path(mission["dir"]) / "JOURNAL" / f"{day}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(self.now()).strftime("%H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"- {stamp} {text}\n")

    # ------------------------------------------------------------------ plan

    def plan_update(self, mission_id: str, day: str = "", items: Optional[list] = None,
                    horizon_days: Optional[int] = None) -> dict:
        if not self.get_mission(mission_id):
            raise ValueError("mission inconnue")
        day = str(day or _day(self.now()))
        items = items or []
        horizon = max(1, int(horizon_days or self.plan_horizon_days))
        now = self.now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO plans(mission_id, day, horizon_days, items_json, created, updated) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(mission_id, day) DO UPDATE SET "
                "horizon_days=excluded.horizon_days, items_json=excluded.items_json, "
                "updated=excluded.updated",
                (mission_id, day, horizon, json.dumps(items, ensure_ascii=False), now, now))
            conn.commit()
        finally:
            conn.close()
        self.sync_mirrors(mission_id)
        return {"mission_id": mission_id, "day": day, "horizon_days": horizon, "items": items}

    def plan_get(self, mission_id: str, day: str = "") -> dict:
        day = str(day or _day(self.now()))
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM plans WHERE mission_id=? AND day=?",
                               (mission_id, day)).fetchone()
            if not row:
                return {"mission_id": mission_id, "day": day, "items": [], "horizon_days": self.plan_horizon_days}
            return {"mission_id": mission_id, "day": day,
                    "items": _loads(row["items_json"], []),
                    "horizon_days": row["horizon_days"], "updated": row["updated"]}
        finally:
            conn.close()

    def build_plan(self, mission_id: str, day: str = "") -> dict:
        """Plan glissant déterministe : tâches prêtes, ordonnées par priorité."""
        day = str(day or _day(self.now()))
        tasks = self.list_tasks(mission_id)
        done = {t["id"] for t in tasks if t["status"] == "done"}
        ready = []
        for t in tasks:
            if t["status"] != "todo":
                continue
            if t["due_day"] and t["due_day"] > day:
                continue
            if all(d in done for d in t["depends_on"]):
                ready.append(t)
        ready.sort(key=lambda t: (-int(t["priority"] or 0), t["created"]))
        items = [{"task_id": t["id"], "title": t["title"]} for t in ready]
        return self.plan_update(mission_id, day, items, self.plan_horizon_days)

    # ------------------------------------------------------------------ tâches

    def create_task(self, mission_id: str, title: str, description: str = "",
                    tool: str = "", args: Optional[dict] = None, prompt: str = "",
                    depends_on: Optional[list] = None, success_criteria: str = "result_ok",
                    priority: int = 0, due_day: str = "") -> dict:
        if not self.get_mission(mission_id):
            raise ValueError("mission inconnue")
        title = str(title or "").strip()
        if not title:
            raise ValueError("titre de tâche obligatoire")
        tid = f"t-{uuid.uuid4().hex[:10]}"
        now = self.now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO tasks(id, mission_id, title, description, tool, args_json, prompt, "
                "depends_on, status, success_criteria, priority, due_day, created, updated) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, mission_id, title, str(description), str(tool),
                 json.dumps(args or {}, ensure_ascii=False), str(prompt),
                 json.dumps(depends_on or [], ensure_ascii=False), "todo",
                 str(success_criteria or "result_ok"), int(priority), str(due_day), now, now))
            conn.commit()
        finally:
            conn.close()
        self.memory.record_episode(mission_id, "task", "task_create", {"title": title},
                                   "tâche créée", source="interface")
        self.sync_mirrors(mission_id)
        return self.get_task(tid) or {}

    def get_task(self, task_id: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (str(task_id),)).fetchone()
            return self._task_row(row) if row else None
        finally:
            conn.close()

    def list_tasks(self, mission_id: str, status: str = "") -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE mission_id=? AND (? = '' OR status = ?) "
                "ORDER BY priority DESC, created ASC",
                (mission_id, status, status)).fetchall()
            return [self._task_row(r) for r in rows]
        finally:
            conn.close()

    def _task_row(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "mission_id": row["mission_id"], "title": row["title"],
            "description": row["description"], "tool": row["tool"],
            "args": _loads(row["args_json"], {}), "prompt": row["prompt"],
            "depends_on": _loads(row["depends_on"], []), "status": row["status"],
            "success_criteria": row["success_criteria"], "attempts": row["attempts"],
            "result": row["result"], "blocked_reason": row["blocked_reason"],
            "priority": row["priority"], "due_day": row["due_day"],
            "created": row["created"], "updated": row["updated"],
        }

    def update_task(self, task_id: str, status: Optional[str] = None,
                    result: Optional[str] = None, blocked_reason: Optional[str] = None,
                    attempts: Optional[int] = None) -> dict:
        task = self.get_task(task_id)
        if not task:
            raise ValueError("tâche inconnue")
        if status is not None and status not in (
                "todo", "doing", "done", "blocked", "failed", "cancelled"):
            raise ValueError("statut de tâche invalide")
        sets = ["updated=?"]
        params: list[Any] = [self.now()]
        for column, value in (("status", status), ("result", result),
                              ("blocked_reason", blocked_reason), ("attempts", attempts)):
            if value is not None:
                sets.append(f"{column}=?")
                params.append(value)
        params.append(task_id)
        conn = self._conn()
        try:
            conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", params)
            conn.commit()
        finally:
            conn.close()
        self.sync_mirrors(task["mission_id"])
        return self.get_task(task_id) or {}

    def mark_task_error(self, task_id: str, error: str) -> dict:
        task = self.get_task(task_id)
        if not task:
            raise ValueError("tâche inconnue")
        attempts = int(task["attempts"] or 0) + 1
        if attempts >= self.max_task_attempts:
            return self.update_task(task_id, status="blocked", attempts=attempts,
                                    blocked_reason=str(error)[:500])
        return self.update_task(task_id, status="todo", attempts=attempts,
                                blocked_reason=str(error)[:500])

    def next_task(self, mission_id: str, day: str = "") -> Optional[dict]:
        day = str(day or _day(self.now()))
        tasks = self.list_tasks(mission_id)
        done = {t["id"] for t in tasks if t["status"] == "done"}
        for task in tasks:
            if task["status"] != "todo":
                continue
            if task["due_day"] and task["due_day"] > day:
                continue
            if all(d in done for d in task["depends_on"]):
                return task
        return None

    def verify_criterion(self, criterion: str, result: str = "",
                         mission_id: str = "") -> dict:
        """Vérifie un critère de réussite vérifiable (pas une promesse du LLM)."""
        spec = str(criterion or "result_ok").strip()
        if spec in ("", "none"):
            return {"ok": True, "reason": "aucun critère"}
        if spec == "result_ok":
            ok = bool(str(result or "").strip()) and not str(result).startswith("Erreur")
            return {"ok": ok, "reason": "résultat non vide sans erreur" if ok else "résultat vide ou en erreur"}
        if spec == "manual":
            return {"ok": False, "reason": "validation humaine requise"}
        if spec.startswith("file_exists:"):
            raw = spec.split(":", 1)[1].strip()
            path = Path(raw) if Path(raw).is_absolute() else (self.shared_root / raw.replace("shared/", "", 1))
            ok = path.is_file()
            return {"ok": ok, "reason": f"fichier {'présent' if ok else 'absent'} : {path.as_posix()}"}
        if spec.startswith(("metric>=:", "metric<=:", "metric==:")):
            op, rest = spec.split(":", 1)
            name, _, target = rest.partition(":")
            target_f = float(target or 0)
            metrics = self.list_metrics(mission_id, name=name, limit=1)
            if not metrics:
                return {"ok": False, "reason": f"aucune métrique '{name}' sourcée"}
            value = float(metrics[0]["value"])
            ok = ((op == "metric>=" and value >= target_f) or
                  (op == "metric<=" and value <= target_f) or
                  (op == "metric==" and abs(value - target_f) < 1e-9))
            return {"ok": ok, "reason": f"{name}={value} (attendu {op} {target_f})"}
        if spec.startswith("http_status:"):
            rest = spec.split(":", 1)[1]
            url, _, code = rest.rpartition(":")
            expected = int(code or 200)
            try:
                req = urllib.request.Request(url.strip(), method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    actual = resp.status
            except urllib.error.HTTPError as exc:
                actual = exc.code
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "reason": f"HTTP injoignable : {type(exc).__name__}"}
            return {"ok": actual == expected, "reason": f"HTTP {actual} (attendu {expected})"}
        return {"ok": False, "reason": f"critère inconnu : {spec}"}

    # ------------------------------------------------------------------ expériences

    def open_experiment(self, mission_id: str, hypothesis: str, action: str, metric: str,
                        observation_days: float = 1.0, stop_criteria: str = "") -> dict:
        if not self.get_mission(mission_id):
            raise ValueError("mission inconnue")
        open_count = len([e for e in self.list_experiments(mission_id) if e["status"] == "open"])
        if open_count >= self.max_open_experiments:
            raise ValueError(
                f"maximum d'expériences ouvertes atteint ({self.max_open_experiments}) : "
                "concluez-en une avant d'en ouvrir une nouvelle")
        now = self.now()
        days = max(0.0, float(observation_days))
        eid = f"e-{uuid.uuid4().hex[:10]}"
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO experiments(id, mission_id, hypothesis, action, metric, "
                "observation_days, start_ts, end_ts, stop_criteria, status, created, updated) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, mission_id, str(hypothesis), str(action), str(metric), days,
                 now, now + days * 86400.0, str(stop_criteria), "open", now, now))
            conn.commit()
        finally:
            conn.close()
        self.memory.record_episode(mission_id, "experiment", "experiment_open",
                                   {"hypothesis": hypothesis, "metric": metric},
                                   "expérience ouverte", source="interface")
        self.sync_mirrors(mission_id)
        return self.get_experiment(eid) or {}

    def get_experiment(self, exp_id: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM experiments WHERE id=?", (str(exp_id),)).fetchone()
            return self._experiment_row(row) if row else None
        finally:
            conn.close()

    def list_experiments(self, mission_id: str, status: str = "") -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM experiments WHERE mission_id=? AND (? = '' OR status = ?) "
                "ORDER BY created DESC", (mission_id, status, status)).fetchall()
            return [self._experiment_row(r) for r in rows]
        finally:
            conn.close()

    def _experiment_row(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"], "mission_id": row["mission_id"], "hypothesis": row["hypothesis"],
            "action": row["action"], "metric": row["metric"],
            "observation_days": row["observation_days"], "start_ts": row["start_ts"],
            "end_ts": row["end_ts"], "stop_criteria": row["stop_criteria"],
            "status": row["status"], "decision": row["decision"],
            "records": _loads(row["records_json"], []), "created": row["created"],
        }

    def record_experiment(self, exp_id: str, value: float, source: str,
                          note: str = "") -> dict:
        exp = self.get_experiment(exp_id)
        if not exp:
            raise ValueError("expérience inconnue")
        if not str(source or "").strip():
            raise ValueError("source obligatoire pour enregistrer une mesure d'expérience")
        if exp["status"] != "open":
            raise ValueError("expérience déjà conclue")
        records = list(exp.get("records") or [])
        records.append({"ts": self.now(), "value": float(value),
                        "source": str(source), "note": str(note)})
        conn = self._conn()
        try:
            conn.execute("UPDATE experiments SET records_json=?, updated=? WHERE id=?",
                         (json.dumps(records, ensure_ascii=False), self.now(), exp_id))
            conn.commit()
        finally:
            conn.close()
        self.add_metric(exp["mission_id"], exp["metric"], float(value), source=source,
                        source_ref=f"experiment:{exp_id}", ts=self.now())
        self.sync_mirrors(exp["mission_id"])
        return self.get_experiment(exp_id) or {}

    def conclude_experiment(self, exp_id: str, decision: str, note: str = "",
                            override: bool = False, override_reason: str = "") -> dict:
        exp = self.get_experiment(exp_id)
        if not exp:
            raise ValueError("expérience inconnue")
        if exp["status"] != "open":
            raise ValueError("expérience déjà conclue")
        if self.now() < float(exp["end_ts"]):
            if not (override and str(override_reason or "").strip()):
                remaining = (float(exp["end_ts"]) - self.now()) / 86400.0
                raise ValueError(
                    f"conclusion refusée : durée d'observation non terminée "
                    f"({remaining:.2f} jour(s) restant(s)). Utilisez une dérogation explicite.")
        full_decision = str(decision).strip()
        if override and override_reason:
            full_decision += f" [dérogation : {override_reason}]"
        if note:
            full_decision += f" — {note}"
        conn = self._conn()
        try:
            conn.execute("UPDATE experiments SET status='concluded', decision=?, updated=? "
                         "WHERE id=?", (full_decision, self.now(), exp_id))
            conn.commit()
        finally:
            conn.close()
        self.memory.record_episode(exp["mission_id"], "experiment", "experiment_conclude",
                                   {"experiment": exp_id, "decision": full_decision},
                                   "expérience conclue", source="interface")
        self.sync_mirrors(exp["mission_id"])
        return self.get_experiment(exp_id) or {}

    # ------------------------------------------------------------------ métriques

    def add_metric(self, mission_id: str, name: str, value: float, unit: str = "",
                   source: str = "", source_ref: str = "", ts: Optional[float] = None) -> int:
        if not str(source or "").strip():
            raise ValueError("source obligatoire : une métrique sans source est refusée")
        if not str(name or "").strip():
            raise ValueError("nom de métrique obligatoire")
        conn = self._conn()
        try:
            cur = conn.execute(
                "INSERT INTO metrics(mission_id, name, value, unit, ts, source, source_ref) "
                "VALUES (?,?,?,?,?,?,?)",
                (mission_id, str(name), float(value), str(unit), float(ts or self.now()),
                 str(source), str(source_ref)))
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def list_metrics(self, mission_id: str, name: str = "", limit: int = 100) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM metrics WHERE mission_id=? AND (? = '' OR name=?) "
                "ORDER BY ts DESC LIMIT ?", (mission_id, name, name, int(limit))).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def import_metrics_file(self, path: Path | str, mission_id: str,
                            source_default: str = "") -> dict:
        """Importe CSV/JSON ; chaque ligne doit avoir une source non vide."""
        file = Path(path)
        if not file.is_file():
            raise ValueError(f"fichier introuvable : {file}")
        rows: list[dict] = []
        if file.suffix.lower() == ".json":
            data = json.loads(file.read_text(encoding="utf-8"))
            rows = data if isinstance(data, list) else [data]
        else:
            with file.open(encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
        imported, refused = 0, []
        for i, row in enumerate(rows, 1):
            try:
                source = str(row.get("source") or source_default or "").strip()
                if not source:
                    refused.append(f"ligne {i}: source absente")
                    continue
                name = str(row.get("name") or row.get("metric") or "").strip()
                value = float(row.get("value") if row.get("value") not in (None, "") else row.get("valeur"))
                ts = row.get("ts")
                ts_f = float(ts) if ts not in (None, "") else self.now()
                self.add_metric(mission_id, name, value, str(row.get("unit") or ""),
                                source=source, source_ref=f"import:{file.name}", ts=ts_f)
                imported += 1
            except Exception as exc:  # noqa: BLE001
                refused.append(f"ligne {i}: {exc}")
        return {"imported": imported, "refused": refused}

    # ------------------------------------------------------------------ besoins / approbations

    def register_need(self, mission_id: str, text: str) -> dict:
        text = str(text or "").strip()
        if not text:
            raise ValueError("besoin vide")
        nid = f"n-{uuid.uuid4().hex[:10]}"
        conn = self._conn()
        try:
            conn.execute("INSERT INTO needs(id, mission_id, text, status, created, updated) "
                         "VALUES (?,?,?,?,?,?)",
                         (nid, mission_id, text, "open", self.now(), self.now()))
            conn.commit()
        finally:
            conn.close()
        self.sync_mirrors(mission_id)
        return {"id": nid, "mission_id": mission_id, "text": text, "status": "open"}

    def list_needs(self, mission_id: str) -> list[dict]:
        conn = self._conn()
        try:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM needs WHERE mission_id=? ORDER BY created DESC",
                (mission_id,)).fetchall()]
        finally:
            conn.close()

    def list_approvals(self, mission_id: str = "") -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM approvals WHERE (? = '' OR mission_id = ?) "
                "ORDER BY created DESC", (mission_id, mission_id)).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                item["payload"] = _loads(item.pop("payload_json", "{}"), {})
                out.append(item)
            return out
        finally:
            conn.close()

    # ------------------------------------------------------------------ budgets / rapports

    def usage(self, mission_id: str, day: str = "") -> dict:
        day = str(day or _day(self.now()))
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM daily_usage WHERE mission_id=? AND day=?",
                               (mission_id, day)).fetchone()
            return dict(row) if row else {"mission_id": mission_id, "day": day, "steps": 0,
                                          "tokens": 0, "seconds": 0.0, "external_calls": 0}
        finally:
            conn.close()

    def add_usage(self, mission_id: str, day: str = "", steps: int = 0, tokens: int = 0,
                  seconds: float = 0.0, external_calls: int = 0) -> dict:
        day = str(day or _day(self.now()))
        now = self.now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO daily_usage(mission_id, day, steps, tokens, seconds, "
                "external_calls, updated) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(mission_id, day) DO UPDATE SET steps=steps+excluded.steps, "
                "tokens=tokens+excluded.tokens, seconds=seconds+excluded.seconds, "
                "external_calls=external_calls+excluded.external_calls, updated=excluded.updated",
                (mission_id, day, int(steps), int(tokens), float(seconds),
                 int(external_calls), now))
            conn.commit()
        finally:
            conn.close()
        return self.usage(mission_id, day)

    def budget_ok(self, mission_id: str, day: str = "") -> dict:
        mission = self.get_mission(mission_id)
        if not mission:
            return {"ok": False, "reason": "mission inconnue"}
        budgets = mission["budgets"]
        used = self.usage(mission_id, day)
        checks = {
            "steps": (used["steps"], budgets.get("max_steps")),
            "tokens": (used["tokens"], budgets.get("max_tokens")),
            "seconds": (used["seconds"], budgets.get("max_seconds")),
            "external_calls": (used["external_calls"], budgets.get("max_external_calls")),
        }
        for key, (value, limit) in checks.items():
            if limit is not None and float(value) >= float(limit):
                return {"ok": False, "reason": f"plafond dépassé : {key} ({value}/{limit})",
                        "usage": used, "budgets": budgets}
        return {"ok": True, "usage": used, "budgets": budgets}

    def latest_cycle(self, mission_id: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM cycle_runs WHERE mission_id=? ORDER BY started DESC LIMIT 1",
                (mission_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_cycles(self, mission_id: str, limit: int = 20) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM cycle_runs WHERE mission_id=? ORDER BY started DESC LIMIT ?",
                (mission_id, int(limit))).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def save_report(self, mission_id: str, day: str, report: str,
                    status: str = "done", cycle_id: str = "") -> dict:
        mission = self.get_mission(mission_id)
        if not mission:
            raise ValueError("mission inconnue")
        report = str(report).strip()
        self._mirror_write(mission_id, "RAPPORT.md",
                           f"# RAPPORT.md — {day}\n\n{report}\n", force=True)
        if cycle_id:
            conn = self._conn()
            try:
                conn.execute("UPDATE cycle_runs SET report=?, status=?, finished=? WHERE id=?",
                             (report, status, self.now(), cycle_id))
                conn.commit()
            finally:
                conn.close()
        self.append_journal(mission_id, f"Rapport du {day} : {status}")
        return {"mission_id": mission_id, "day": day, "report": report, "status": status}

    # ------------------------------------------------------------------ statut

    def status(self, mission_id: str) -> dict:
        mission = self.get_mission(mission_id)
        if not mission:
            return {"error": "mission inconnue"}
        tasks = self.list_tasks(mission_id)
        counts = {s: sum(1 for t in tasks if t["status"] == s)
                  for s in ("todo", "doing", "done", "blocked", "failed", "cancelled")}
        experiments = self.list_experiments(mission_id)
        approvals = self.list_approvals(mission_id)
        needs = self.list_needs(mission_id)
        return {
            "mission": mission,
            "tasks": {"counts": counts, "total": len(tasks),
                      "next": self.next_task(mission_id)},
            "experiments": {"open": sum(1 for e in experiments if e["status"] == "open"),
                            "total": len(experiments)},
            "approvals_pending": sum(1 for a in approvals if a["status"] == "pending"),
            "needs_open": sum(1 for n in needs if n["status"] == "open"),
            "usage": self.usage(mission_id),
            "budget": self.budget_ok(mission_id),
            "warnings": self.get_warnings(mission_id),
            "last_cycle": self.latest_cycle(mission_id),
            "plan": self.plan_get(mission_id),
        }
