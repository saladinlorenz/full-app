# -*- coding: utf-8 -*-
"""Quality Engine — contrôle déterministe et reproductible d'un résultat.

Aucun LLM ici. Le moteur applique une batterie de contrôles sur le résultat
réel : présence, marqueurs d'erreur, existence des fichiers produits, validité
JSON, respect des budgets, cohérence des tâches, sources quand la demande
l'exige, et honnêteté (une « simulation » déclarée n'est pas une réussite).

Le verdict est l'un de : ``pass`` (livrable acceptable), ``review`` (à relire),
``fail`` (inutilisable). Chaque défaut est nommé ; rien n'est masqué.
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

__all__ = ["QualityEngine", "SCHEMA"]

ROOT = Path(__file__).resolve().parent.parent.parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS quality_runs (
    id TEXT PRIMARY KEY,
    request TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    checks_json TEXT NOT NULL DEFAULT '[]',
    defects_json TEXT NOT NULL DEFAULT '[]',
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_quality_created ON quality_runs(created DESC);
"""

_ERROR_RE = re.compile(
    r"^\s*(erreur|error|échec|echec|exception|traceback|failed|impossible)\b", re.I)
_SIMULATION_RE = re.compile(r"\b(simulation|simulé|simule|faux résultat|données fictives)\b",
                            re.I)
_SOURCE_RE = re.compile(r"https?://\S+|\[\d+\]|\(source\s*:", re.I)
_NUM_RE = re.compile(r"\b\d+\b")


def _now() -> float:
    return time.time()


class QualityEngine:
    """Évalue un résultat avec des contrôles déterministes et datés."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 db_path: Optional[Path | str] = None) -> None:
        self.config = config or {}
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        store.init_schema(self.db_path)
        conn = self._conn()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    # ------------------------------------------------------------- contrôles
    def evaluate(self, request: str, *, text: str = "",
                 tasks: Optional[Sequence[Dict[str, Any]]] = None,
                 artifacts: Optional[Sequence[Any]] = None,
                 budget: Optional[Dict[str, Any]] = None,
                 calls: int = 0, seconds: float = 0.0,
                 expected: Optional[Sequence[str]] = None,
                 require_sources: Optional[bool] = None) -> Dict[str, Any]:
        request = str(request or "")
        body = str(text or "")
        tasks = list(tasks or [])
        artifacts = list(artifacts or [])
        checks: List[Dict[str, Any]] = []
        defects: List[Dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str = "", weight: float = 1.0,
                critical: bool = False) -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": detail[:400],
                           "weight": weight, "critical": critical})
            if not ok:
                defects.append({"name": name, "detail": detail[:400],
                                "critical": bool(critical)})

        # 1. présence d'un livrable
        add("non_empty", bool(body.strip()) or bool(tasks) or bool(artifacts),
            "aucun texte, tâche ni artefact produit" if not (body.strip() or tasks or artifacts)
            else f"{len(body)} caractères, {len(tasks)} tâche(s), {len(artifacts)} artefact(s)",
            weight=2.0, critical=True)

        # 2. pas de marqueur d'erreur en tête de réponse
        add("no_error_marker", not _ERROR_RE.search(body[:400]),
            "la réponse commence par un marqueur d'erreur" if _ERROR_RE.search(body[:400])
            else "aucun marqueur d'erreur détecté", weight=2.0, critical=True)

        # 3. pas de simulation présentée comme réussite
        sim = _SIMULATION_RE.search(body)
        add("no_simulation_claim", not sim,
            f"la réponse contient « {sim.group(0)} » — vérifier qu'il ne s'agit pas "
            f"d'un résultat fictif" if sim else "aucune mention de simulation",
            weight=1.5)

        # 4. tâches : statuts et échecs
        failed = [t for t in tasks if str(t.get("status")) == "failed"]
        blocked = [t for t in tasks if str(t.get("status")) in ("blocked", "skipped")]
        ok_tasks = [t for t in tasks if str(t.get("status")) == "ok"]
        if tasks:
            ratio = len(ok_tasks) / len(tasks)
            add("tasks_completed", not failed and not blocked,
                (f"{len(ok_tasks)}/{len(tasks)} tâches ok"
                 + (f", échecs : {[t.get('title') or t.get('tool') for t in failed]}" if failed else "")
                 + (f", bloquées : {[t.get('title') or t.get('tool') for t in blocked]}" if blocked else "")),
                weight=2.0, critical=bool(failed))

        # 5. fichiers réellement présents
        missing = []
        present = []
        for item in artifacts:
            raw = item if isinstance(item, (str, Path)) else (
                item.get("path") or item.get("chemin") or item.get("file") or "")
            raw = str(raw or "").strip()
            if not raw:
                continue
            path = Path(raw)
            if not path.is_absolute():
                path = ROOT / path
            (present if path.is_file() else missing).append(raw)
        if artifacts:
            add("artifacts_exist", not missing,
                (f"{len(present)} fichier(s) présent(s)"
                 + (f", absents : {missing[:5]}" if missing else "")),
                weight=2.0, critical=bool(missing))

        # 6. JSON valide si demandé/déclaré
        if body.strip().startswith(("{", "[")) and body.strip().endswith(("}", "]")):
            try:
                json.loads(body)
                add("json_valid", True, "réponse JSON valide")
            except Exception as exc:  # noqa: BLE001
                add("json_valid", False, f"JSON invalide : {exc}", critical=True)

        # 7. sources quand la demande l'exige
        if require_sources is None:
            require_sources = bool(re.search(r"source|cite|citation|référence|vérifie",
                                             request, re.I))
        if require_sources:
            found = len(_SOURCE_RE.findall(body))
            add("sources_present", found > 0,
                f"{found} marqueur(s) de source" if found else
                "la demande exige des sources mais la réponse n'en cite aucune",
                weight=1.5)

        # 8. respect du budget
        if budget:
            max_calls = int(budget.get("calls") or 0)
            max_seconds = float(budget.get("seconds") or 0)
            if max_calls:
                add("budget_calls", int(calls) <= max_calls,
                    f"{calls} appel(s) / limite {max_calls}", weight=1.0,
                    critical=int(calls) > max_calls)
            if max_seconds:
                add("budget_seconds", float(seconds) <= max_seconds,
                    f"{seconds:.1f} s / limite {max_seconds:.0f} s", weight=0.5)

        # 9. contenu minimal utile
        if body.strip():
            add("content_length", len(body.strip()) >= 20,
                f"{len(body.strip())} caractères utiles", weight=0.5)

        # 10. critères attendus explicitement fournis
        for label in (expected or []):
            hit = str(label).lower() in body.lower()
            add(f"expected:{label}", hit,
                f"critère attendu {'présent' if hit else 'absent'} : {label}", weight=1.0)

        total_weight = sum(c["weight"] for c in checks) or 1.0
        gained = sum(c["weight"] for c in checks if c["ok"])
        score = round(gained / total_weight, 3)
        critical_fail = any(d["critical"] for d in defects)
        if critical_fail or score < 0.45:
            verdict = "fail"
        elif score >= 0.8 and not defects:
            verdict = "pass"
        else:
            verdict = "review"
        result = {
            "ok": verdict != "fail",
            "verdict": verdict,
            "score": score,
            "checks": checks,
            "defects": defects,
            "requires_human": verdict != "pass",
            "note": ("contrôles déterministes : la qualité d'un contenu vivant "
                     "reste à valider par un humain" if verdict == "review" else
                     "aucun défaut détecté" if verdict == "pass" else
                     "défaut critique ou score insuffisant"),
        }
        self._save(request, result)
        return result

    def _save(self, request: str, result: Dict[str, Any]) -> None:
        qid = "ql-" + hashlib.sha1(
            f"{request}{_now()}".encode("utf-8")).hexdigest()[:14]
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO quality_runs(id, request, verdict, score, checks_json, "
                "defects_json, created) VALUES (?,?,?,?,?,?,?)",
                (qid, request[:2000], result["verdict"], float(result["score"]),
                 json.dumps(result["checks"], ensure_ascii=False),
                 json.dumps(result["defects"], ensure_ascii=False), _now()))
            conn.commit()
        finally:
            conn.close()

    # --------------------------------------------------------------- lecture
    def history(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM quality_runs ORDER BY created DESC LIMIT ?",
                (max(1, min(500, int(limit))),)).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["checks"] = json.loads(item.pop("checks_json") or "[]")
            item["defects"] = json.loads(item.pop("defects_json") or "[]")
            out.append(item)
        return out

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            total = int(conn.execute("SELECT COUNT(*) AS n FROM quality_runs")
                        .fetchone()["n"])
            by_verdict = {r["verdict"]: int(r["n"]) for r in conn.execute(
                "SELECT verdict, COUNT(*) AS n FROM quality_runs GROUP BY verdict"
            ).fetchall()}
            avg = conn.execute("SELECT AVG(score) AS s FROM quality_runs").fetchone()["s"]
        finally:
            conn.close()
        return {"ok": True, "runs": total, "by_verdict": by_verdict,
                "average_score": round(float(avg or 0), 3),
                "verdicts": ["pass", "review", "fail"]}
