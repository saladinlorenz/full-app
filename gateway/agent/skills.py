# -*- coding: utf-8 -*-
"""Skill Engine — compétences versionnées, évaluées, isolées et réversibles.

Une compétence n'est **pas** une classe créée : c'est une procédure observée lors
d'une exécution réelle, avec ses entrées, préconditions, outils, critères de
validation, limites et un historique de performances. Elle porte une maturité :

``experimental`` < ``observed`` < ``repeated`` < ``established`` < ``disabled``

Règles appliquées par le code :

* une compétence qui échoue plus qu'elle ne réussit n'est **jamais** fiable ;
* chaque enregistrement crée un **instantané de version** dans ``skill_versions`` ;
* ``revert()`` restaure réellement une version antérieure (et archive l'actuelle) ;
* ``match()`` ne propose que des compétences ``usable`` pour un objectif donné ;
* un échec réel diminue la maturité ; il ne peut pas être masqué.

La table historique ``autonomy_skills`` reste la source de vérité (aucune
duplication de registre) ; ce module ajoute versions, runs et critères.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from gateway.agent import store

__all__ = ["SkillEngine", "SCHEMA", "MATURITIES"]

MATURITIES = ["experimental", "observed", "repeated", "established", "disabled"]
_ORDER = {m: i for i, m in enumerate(MATURITIES)}

SCHEMA = """
CREATE TABLE IF NOT EXISTS skill_versions (
    id TEXT PRIMARY KEY,
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_versions ON skill_versions(skill_id, version DESC);

CREATE TABLE IF NOT EXISTS skill_runs (
    id TEXT PRIMARY KEY,
    skill_id TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    mission_id TEXT NOT NULL DEFAULT '',
    success INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_skill_runs ON skill_runs(skill_id, created DESC);
"""

_EXTRA_COLUMNS = {
    "domain": "TEXT NOT NULL DEFAULT ''",
    "triggers_json": "TEXT NOT NULL DEFAULT '[]'",
    "preconditions_json": "TEXT NOT NULL DEFAULT '[]'",
    "validation_json": "TEXT NOT NULL DEFAULT '[]'",
    "status": "TEXT NOT NULL DEFAULT 'active'",
    "last_used": "REAL NOT NULL DEFAULT 0",
}


def _now() -> float:
    return time.time()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else (value if value is not None else default)
    except Exception:  # noqa: BLE001
        return default


def _slug(text: str, limit: int = 42) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return out[:limit] or "competence"


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").lower()).strip()


class SkillEngine:
    """Registre unique des compétences, avec versions et performances réelles."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        store.init_schema(self.db_path)
        conn = self._conn()
        try:
            conn.executescript(SCHEMA)
            existing = {r["name"] for r in conn.execute(
                "PRAGMA table_info(autonomy_skills)").fetchall()}
            for col, ddl in _EXTRA_COLUMNS.items():
                if col not in existing:
                    try:
                        conn.execute(f"ALTER TABLE autonomy_skills ADD COLUMN {col} {ddl}")
                    except sqlite3.OperationalError:
                        pass
            conn.commit()
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    # --------------------------------------------------------------- lecture
    def _public(self, row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        for key in ("inputs_json", "dependencies_json", "tools_json", "procedure_json",
                    "expected_outputs_json", "evidence_json", "triggers_json",
                    "preconditions_json", "validation_json"):
            if key in data:
                data[key.replace("_json", "")] = _loads(data.pop(key), [])
        success = int(data.get("success_count") or 0)
        failure = int(data.get("failure_count") or 0)
        total = success + failure
        data["reliability"] = round(success / total, 3) if total else 0.0
        data["usable"] = bool(
            data.get("status", "active") == "active"
            and data.get("maturity") in ("repeated", "established")
            and (total == 0 or success > failure))
        return data

    def get(self, skill_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM autonomy_skills WHERE id=? OR name=?",
                               (str(skill_id), str(skill_id))).fetchone()
        finally:
            conn.close()
        return self._public(row) if row else None

    def list(self, maturity: str = "", domain: str = "", status: str = "",
             limit: int = 200) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM autonomy_skills WHERE 1=1"
        args: List[Any] = []
        if maturity:
            sql += " AND maturity=?"
            args.append(maturity)
        if domain:
            sql += " AND domain=?"
            args.append(domain)
        if status:
            sql += " AND status=?"
            args.append(status)
        sql += " ORDER BY updated DESC LIMIT ?"
        args.append(max(1, min(1000, int(limit))))
        conn = self._conn()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
        return [self._public(r) for r in rows]

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            by_maturity = {r["maturity"]: int(r["n"]) for r in conn.execute(
                "SELECT maturity, COUNT(*) AS n FROM autonomy_skills GROUP BY maturity"
            ).fetchall()}
            total = int(conn.execute("SELECT COUNT(*) AS n FROM autonomy_skills")
                        .fetchone()["n"])
            usable = sum(1 for s in self.list(limit=1000) if s["usable"])
            runs = int(conn.execute("SELECT COUNT(*) AS n FROM skill_runs")
                       .fetchone()["n"])
            success = int(conn.execute(
                "SELECT COUNT(*) AS n FROM skill_runs WHERE success=1").fetchone()["n"])
        finally:
            conn.close()
        return {"ok": True, "total": total, "usable": usable, "by_maturity": by_maturity,
                "runs": runs, "run_success": success,
                "run_success_rate": round(success / runs, 3) if runs else 0.0,
                "maturities": MATURITIES}

    # ---------------------------------------------------------- enregistrement
    def _snapshot(self, conn: sqlite3.Connection, skill_id: str, reason: str) -> None:
        row = conn.execute("SELECT * FROM autonomy_skills WHERE id=?",
                           (skill_id,)).fetchone()
        if not row:
            return
        snapshot = dict(row)
        vid = "sv-" + hashlib.sha1(
            f"{skill_id}:{snapshot.get('version')}:{_now()}".encode("utf-8")).hexdigest()[:14]
        conn.execute(
            "INSERT INTO skill_versions(id, skill_id, version, snapshot_json, reason, created) "
            "VALUES (?,?,?,?,?,?)",
            (vid, skill_id, int(snapshot.get("version") or 1), _json(snapshot),
             str(reason)[:300], _now()))

    def learn(self, objective: str, steps: Sequence[dict], artifacts: Sequence[dict],
              evaluation: Optional[dict] = None, *, domain: str = "",
              triggers: Optional[Sequence[str]] = None,
              preconditions: Optional[Sequence[str]] = None,
              validation: Optional[Sequence[str]] = None,
              mission_id: str = "", reason: str = "observation d'une mission réussie"
              ) -> Dict[str, Any]:
        """Enregistre/actualise une compétence à partir d'une exécution RÉELLE."""
        objective = str(objective or "").strip()
        if not objective:
            raise ValueError("objectif vide : aucune compétence ne peut être apprise")
        tools = [str(s.get("tool") or "") for s in (steps or []) if s.get("tool")]
        procedure = [{"tool": s.get("tool"), "args": s.get("args") or {},
                      "status": s.get("status") or "ok"} for s in (steps or [])]
        if not procedure:
            raise ValueError("aucune étape réelle : rien à apprendre")
        evaluation = evaluation or {}
        score = float(evaluation.get("score") or 0.0)
        if score < 0.5:
            raise ValueError(f"évaluation insuffisante ({score}) : pas d'apprentissage")
        digest = hashlib.sha1(_norm(objective).encode("utf-8")).hexdigest()[:8]
        name = f"{_slug(objective, 48)}-{digest}"
        now = _now()
        conn = self._conn()
        try:
            old = conn.execute("SELECT * FROM autonomy_skills WHERE name=?",
                               (name,)).fetchone()
            if old:
                count = int(old["success_count"]) + 1
                maturity = self._maturity_for(count, int(old["failure_count"]))
                evidence = _loads(old["evidence_json"], []) + [{
                    "mission_id": mission_id, "score": score, "ts": now,
                    "artifact_ids": [a.get("id") for a in (artifacts or [])]}]
                conn.execute(
                    "UPDATE autonomy_skills SET success_count=?, maturity=?, evidence_json=?, "
                    "procedure_json=?, tools_json=?, expected_outputs_json=?, description=?, "
                    "limitations=?, updated=?, validation_json=?, triggers_json=? WHERE id=?",
                    (count, maturity, _json(evidence[-20:]), _json(procedure),
                     _json(sorted(set(tools))),
                     _json([a.get("kind") for a in (artifacts or [])]),
                     f"Procédure observée {count} fois (dernier score {score})",
                     self._limits(count, maturity), now,
                     _json(list(validation or [])),
                     _json(list(triggers or [])), old["id"]))
                skill_id = old["id"]
                action = "updated"
            else:
                skill_id = f"skl-{hashlib.sha1((name + str(now)).encode()).hexdigest()[:12]}"
                conn.execute(
                    "INSERT INTO autonomy_skills(id, name, objective, description, inputs_json, "
                    "dependencies_json, tools_json, procedure_json, expected_outputs_json, "
                    "error_handling, limitations, version, maturity, evidence_json, "
                    "success_count, failure_count, created, updated, domain, triggers_json, "
                    "preconditions_json, validation_json, status) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (skill_id, name, objective,
                     f"Procédure issue d'une exécution réelle (score {score})",
                     "[]", "[]", _json(sorted(set(tools))), _json(procedure),
                     _json([a.get("kind") for a in (artifacts or [])]),
                     "vérifier les préconditions ; ne jamais rejouer une action destructive "
                     "sans approbation",
                     self._limits(1, "experimental"), 1, "experimental",
                     _json([{"mission_id": mission_id, "score": score, "ts": now}]),
                     1, 0, now, now, str(domain)[:60], _json(list(triggers or [])),
                     _json(list(preconditions or [])), _json(list(validation or [])),
                     "active"))
                action = "created"
            self._snapshot(conn, skill_id, reason)
            conn.commit()
        finally:
            conn.close()
        return {**self.get(skill_id), "action": action}

    def record(self, run_id: str, objective: str, steps: Sequence[dict],
               artifacts: Sequence[dict], evaluation: Optional[dict] = None) -> Dict[str, Any]:
        """Compatibilité contrôleur autonome : enregistre une mission réussie."""
        evaluation = evaluation or {}
        score = float(evaluation.get("score")
                      or (0.8 if evaluation.get("passed") else 0.0))
        if score < 0.5:
            raise ValueError(f"évaluation {score} insuffisante : compétence non apprise")
        domain = ""
        text = _norm(objective)
        for label, words in (("documents", ("pdf", "document", "rapport", "résumé")),
                             ("video", ("vidéo", "video", "montage", "sous-titre")),
                             ("recherche", ("recherche", "enquête", "source")),
                             ("developpement", ("code", "programme", "script", "test"))):
            if any(w in text for w in words):
                domain = label
                break
        return self.learn(
            objective, steps, artifacts, evaluation, domain=domain,
            triggers=[w for w in re.findall(r"[a-z0-9à-ÿ]{4,}", text)][:12],
            validation=[str(d) for d in (evaluation.get("checks") or [])][:8],
            mission_id=str(run_id),
            reason=f"mission autonome {run_id} évaluée {score}")

    @staticmethod
    def _maturity_for(success: int, failure: int) -> str:
        if failure > success:
            return "experimental"
        if success >= 5:
            return "established"
        if success >= 3:
            return "repeated"
        return "observed"

    @staticmethod
    def _limits(success: int, maturity: str) -> str:
        if maturity == "established":
            return f"procédure validée {success} fois ; vérifier les cas limites"
        return (f"procédure observée {success} fois ; maturité {maturity} — "
                "ne pas utiliser en autonome sans vérification")

    # ------------------------------------------------------------- exécution
    def record_run(self, skill_id: str, *, success: bool, score: float = 0.0,
                   error: str = "", seconds: float = 0.0,
                   mission_id: str = "") -> Dict[str, Any]:
        skill = self.get(skill_id)
        if not skill:
            raise ValueError(f"compétence inconnue : {skill_id}")
        now = _now()
        ok = 1 if success else 0
        sid = skill["id"]
        conn = self._conn()
        try:
            cur = conn.execute(
                "UPDATE autonomy_skills SET success_count=success_count+?, "
                "failure_count=failure_count+?, last_used=?, updated=? WHERE id=?",
                (ok, 0 if success else 1, now, now, sid))
            row = conn.execute("SELECT * FROM autonomy_skills WHERE id=?", (sid,)).fetchone()
            successes = int(row["success_count"] or 0)
            failures = int(row["failure_count"] or 0)
            if success:
                maturity = self._maturity_for(successes, failures)
            else:
                maturity = "experimental"
            status = "active" if failures <= successes else "suspect"
            conn.execute(
                "UPDATE autonomy_skills SET maturity=?, status=?, limitations=?, "
                "version=version+1, updated=? WHERE id=?",
                (maturity, status,
                 ("échecs >= succès : compétence non fiable, révision requise "
                  f"({failures} échec(s)/{successes} succès)")
                 if status == "suspect" else self._limits(successes, maturity),
                 now, sid))
            conn.execute(
                "INSERT INTO skill_runs(id, skill_id, version, mission_id, success, score, "
                "seconds, error, created) VALUES (?,?,?,?,?,?,?,?,?)",
                ("run-" + hashlib.sha1(f"{sid}:{now}".encode()).hexdigest()[:14], sid,
                 int(row["version"] or 1), str(mission_id)[:120], ok, float(score or 0),
                 float(seconds or 0), str(error)[:1000], now))
            self._snapshot(conn, sid, "suite d'exécution : succès" if success
                           else "suite d'exécution : échec")
            conn.commit()
        finally:
            conn.close()
        return self.get(sid) or {"id": sid}

    def runs(self, skill_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM skill_runs WHERE skill_id=? ORDER BY created DESC LIMIT ?",
                (skill_id, max(1, min(500, int(limit))))).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------- versions
    def versions(self, skill_id: str) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, skill_id, version, reason, created FROM skill_versions "
                "WHERE skill_id=? ORDER BY version DESC, created DESC", (skill_id,)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def revert(self, skill_id: str, version: int, reason: str = "réversion manuelle"
               ) -> Dict[str, Any]:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM skill_versions WHERE skill_id=? AND version=? "
                "ORDER BY created DESC LIMIT 1", (skill_id, int(version))).fetchone()
            if not row:
                raise ValueError(f"version {version} introuvable pour {skill_id}")
            snapshot = _loads(row["snapshot_json"], None)
            if not isinstance(snapshot, dict):
                raise ValueError("instantané de version illisible")
            self._snapshot(conn, skill_id, f"avant réversion vers v{version} : {reason}")
            current = conn.execute("SELECT * FROM autonomy_skills WHERE id=?",
                                   (skill_id,)).fetchone()
            allowed = {r["name"] for r in conn.execute(
                "PRAGMA table_info(autonomy_skills)").fetchall()}
            fields = {k: v for k, v in snapshot.items()
                      if k in allowed and k not in ("id", "created")}
            fields["version"] = int(current["version"] or 1) + 1 if current else int(version) + 1
            fields["updated"] = _now()
            keys = list(fields.keys())
            assignments = ", ".join(f"{k}=?" for k in keys)
            conn.execute(f"UPDATE autonomy_skills SET {assignments} WHERE id=?",
                         [fields[k] for k in keys] + [skill_id])
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "skill": self.get(skill_id),
                "note": f"version {version} restaurée ; l'état précédent est archivé"}

    # ------------------------------------------------------------- promotion
    def promote(self, skill_id: str, reason: str = "validation humaine") -> Dict[str, Any]:
        skill = self.get(skill_id)
        if not skill:
            raise ValueError(f"compétence inconnue : {skill_id}")
        conn = self._conn()
        try:
            self._snapshot(conn, skill["id"], f"promotion : {reason}")
            conn.execute(
                "UPDATE autonomy_skills SET maturity='established', status='active', "
                "version=version+1, limitations=?, updated=? WHERE id=?",
                (f"promue manuellement ({reason}) après {skill['success_count']} succès ; "
                 "vérifier les cas limites", _now(), skill["id"]))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "skill": self.get(skill["id"])}

    def disable(self, skill_id: str, reason: str = "désactivation") -> Dict[str, Any]:
        skill = self.get(skill_id)
        if not skill:
            raise ValueError(f"compétence inconnue : {skill_id}")
        conn = self._conn()
        try:
            self._snapshot(conn, skill["id"], f"désactivation : {reason}")
            conn.execute(
                "UPDATE autonomy_skills SET maturity='disabled', status='disabled', "
                "version=version+1, limitations=?, updated=? WHERE id=?",
                (f"désactivée : {reason}", _now(), skill["id"]))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "skill": self.get(skill["id"])}

    # ------------------------------------------------------------- recherche
    def match(self, objective: str, limit: int = 5) -> Dict[str, Any]:
        """Propose des compétences pour un objectif — lexical + trigrammes, explicable."""
        query = _norm(objective)
        if not query:
            raise ValueError("objectif vide")
        tokens = {t for t in re.findall(r"[a-z0-9à-ÿ]{3,}", query)}
        conn = self._conn()
        try:
            rows = conn.execute("SELECT * FROM autonomy_skills").fetchall()
        finally:
            conn.close()
        ranked = []
        for row in rows:
            skill = self._public(row)
            text = _norm(" ".join([
                skill.get("name", ""), skill.get("objective", ""),
                skill.get("description", ""), " ".join(skill.get("triggers") or []),
                " ".join(skill.get("tools") or [])]))
            if not tokens:
                overlap = 0.0
            else:
                overlap = len([t for t in tokens if t in text]) / len(tokens)
            if overlap <= 0:
                continue
            reliability = float(skill.get("reliability") or 0)
            score = (0.65 * overlap + 0.25 * reliability
                     + 0.10 * (1.0 if skill.get("maturity") == "established" else 0.5))
            ranked.append({"id": skill["id"], "name": skill["name"],
                           "maturity": skill["maturity"], "usable": skill["usable"],
                           "reliability": reliability, "overlap": round(overlap, 3),
                           "score": round(score, 3),
                           "procedure": skill.get("procedure") or [],
                           "limitations": skill.get("limitations") or ""})
        ranked.sort(key=lambda r: r["score"], reverse=True)
        usable = [r for r in ranked if r["usable"]]
        return {"objective": objective[:300], "count": len(ranked),
                "candidates": ranked[:max(1, min(50, int(limit)))],
                "usable": usable[:max(1, min(50, int(limit)))],
                "note": "une compétence non 'usable' n'est proposée qu'à titre d'indice, "
                        "jamais comme procédure fiable"}
