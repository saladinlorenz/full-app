# -*- coding: utf-8 -*-
"""Team Engine — équipe de spécialistes réelle avec revue et fusion.

L'« équipe » n'est pas une simulation : chaque spécialiste produit un artefact
par un **appel LLM réel** (via le ``ReasoningEngine`` existant), en parallèle
lorsque le mode le permet, puis un réviseur critique et un synthétiseur fusionne.
Les échecs d'un spécialiste sont conservés et signalés dans la synthèse : ils ne
sont jamais remplacés par une réponse inventée.

Persistance : ``team_runs`` et ``team_messages`` dans la base unique de l'agent.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from gateway.agent import store

__all__ = ["TeamEngine", "SPECIALISTS", "SCHEMA"]

SPECIALISTS = {
    "researcher": {
        "label": "chercheur",
        "system": "Tu es chercheur. Tu produis des faits vérifiables, tu distingues "
                  "clairement ce qui est établi, probable ou inconnu. Jamais de source inventée.",
    },
    "planner": {
        "label": "planificateur",
        "system": "Tu es planificateur. Tu proposes une séquence d'étapes réalistes, "
                  "avec dépendances, risques et critères de réussite mesurables.",
    },
    "builder": {
        "label": "constructeur",
        "system": "Tu es constructeur. Tu décris une solution concrète et exécutable, "
                  "avec les entrées, sorties et limites réelles.",
    },
    "critic": {
        "label": "critique",
        "system": "Tu es critique. Tu cherches les failles, hypothèses cachées, coûts "
                  "et modes d'échec. Tu ne réécris pas la solution.",
    },
    "verifier": {
        "label": "vérificateur",
        "system": "Tu es vérificateur. Tu contrôles les affirmations, tu marques "
                  "CONFIRMÉ / NON ÉTAYÉ / FAUX. Tu n'inventes aucune preuve.",
    },
    "synthesizer": {
        "label": "synthétiseur",
        "system": "Tu es synthétiseur. Tu fusionnes les contributions en une réponse "
                  "unique, en nommant les désaccords et les incertitudes restantes.",
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS team_runs (
    id TEXT PRIMARY KEY,
    objective TEXT NOT NULL,
    domain TEXT NOT NULL DEFAULT '',
    specialists TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'running',
    synthesis TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS team_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    team_id TEXT NOT NULL,
    role TEXT NOT NULL,
    specialist TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 1,
    content TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    seconds REAL NOT NULL DEFAULT 0,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_team_messages ON team_messages(team_id, id);
"""

_DOMAIN_WORDS = {
    "recherche": ("recherche", "enquête", "source", "comparer", "analyse", "étude"),
    "code": ("code", "programme", "script", "bug", "api", "python", "fonction"),
    "document": ("pdf", "document", "rapport", "résumé", "rédige", "article"),
    "video": ("vidéo", "video", "montage", "sous-titre", "scène", "narration"),
    "donnees": ("donnée", "donnees", "csv", "tableau", "statistique", "métrique"),
    "produit": ("produit", "offre", "client", "marché", "marketing", "stratégie"),
}


def _now() -> float:
    return time.time()


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").lower()).strip()


class TeamEngine:
    """Spécialistes réels, revue et fusion, avec budget d'appels strict."""

    def __init__(self, reasoning: Any = None, config: Optional[Dict[str, Any]] = None,
                 db_path: Optional[Path | str] = None) -> None:
        self.reasoning = reasoning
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

    # ------------------------------------------------------------- sélection
    def detect_domain(self, objective: str) -> str:
        text = _norm(objective)
        best, score = "general", 0
        for domain, words in _DOMAIN_WORDS.items():
            hits = sum(1 for w in words if w in text)
            if hits > score:
                best, score = domain, hits
        return best

    def plan_team(self, objective: str) -> Dict[str, Any]:
        domain = self.detect_domain(objective)
        base = ["researcher", "critic", "synthesizer"]
        if domain in ("code", "document", "video", "donnees"):
            base.insert(1, "builder")
        if domain in ("recherche", "produit"):
            base.insert(1, "planner")
            base.insert(2, "verifier")
        specialists = []
        for name in base:
            if name not in specialists:
                specialists.append(name)
        return {"domain": domain, "specialists": specialists,
                "parallel": True,
                "calls": len(specialists) + 2,
                "note": "revue + fusion incluent 2 appels supplémentaires"}

    # ------------------------------------------------------------- exécution
    async def run(self, objective: str, *, context: str = "",
                  specialists: Optional[Sequence[str]] = None,
                  parallel: bool = True, max_calls: int = 10,
                  max_seconds: float = 300.0) -> Dict[str, Any]:
        obj = str(objective or "").strip()
        if not obj:
            raise ValueError("objectif vide")
        if self.reasoning is None:
            raise ValueError("aucun moteur de raisonnement fourni")
        plan = self.plan_team(obj)
        names = [n for n in (specialists or plan["specialists"]) if n in SPECIALISTS]
        if not names:
            raise ValueError("aucun spécialiste valide")
        if "synthesizer" not in names:
            names.append("synthesizer")
        budget = max(3, min(int(max_calls or 10), 12))
        t0 = _now()
        team_id = "team-" + hashlib.sha1(f"{obj}{t0}".encode()).hexdigest()[:12]
        status = "running"
        error = ""
        self._start(team_id, obj, plan["domain"], names)

        async def speak(specialist: str, prompt: str, max_tokens: int = 600,
                        temperature: float = 0.2) -> Dict[str, Any]:
            started = _now()
            try:
                result = await self.reasoning._ask(
                    [{"role": "system", "content": SPECIALISTS[specialist]["system"]},
                     {"role": "user", "content": prompt}],
                    max_tokens=max_tokens, temperature=temperature)
            except Exception as exc:  # noqa: BLE001 — un spécialiste en panne n'arrête pas l'équipe
                result = {"ok": False, "text": "", "error": f"{type(exc).__name__}: {exc}",
                          "seconds": round(_now() - started, 2), "model": ""}
            self._message(team_id, "specialist" if specialist != "synthesizer" else "synthesis",
                          specialist, result)
            return result

        workers = [n for n in names if n != "synthesizer"]
        outputs: Dict[str, Dict[str, Any]] = {}
        calls = 0
        try:
            prompt = (f"Objectif : {obj}\n\nContexte :\n{context[:5000]}\n\n"
                      "Produis ta contribution depuis ton rôle, en 250 mots maximum.")
            if parallel and len(workers) > 1:
                results = await asyncio.gather(
                    *[speak(name, prompt) for name in workers[:budget - 2]],
                    return_exceptions=True)
                calls += len(results)
                for name, result in zip(workers[:budget - 2], results):
                    if isinstance(result, Exception):
                        result = {"ok": False, "text": "", "error": str(result),
                                  "seconds": 0.0, "model": ""}
                    outputs[name] = result
            else:
                for name in workers[:budget - 2]:
                    outputs[name] = await speak(name, prompt)
                    calls += 1
                    if _now() - t0 > max_seconds:
                        break
            succeeded = {k: v for k, v in outputs.items() if v.get("ok") and v.get("text")}
            failed = {k: v.get("error") or "échec" for k, v in outputs.items()
                      if not (v.get("ok") and v.get("text"))}
            if not succeeded:
                status, error = "failed", "aucun spécialiste n'a produit de contribution"
                synthesis, confidence = "", 0.0
            else:
                joined = "\n\n".join(
                    f"[{SPECIALISTS[k]['label']}]\n{v['text'][:1500]}"
                    for k, v in succeeded.items())
                missing = (f"\n\nSpécialistes en échec (non remplacés) : "
                           f"{', '.join(f'{k} ({v})' for k, v in failed.items())}"
                           if failed else "")
                review_prompt = (f"Objectif : {obj}\n\nContributions :\n{joined}{missing}\n\n"
                                 "Identifie les désaccords, les affirmations non étayées et "
                                 "les manques. Ne fusionne pas encore.")
                review = await speak("critic", review_prompt, max_tokens=500,
                                     temperature=0.1)
                calls += 1
                review_text = review.get("text", "") if review.get("ok") else ""
                if not review_text:
                    review_text = ("revue indisponible : " +
                                   str(review.get("error") or "réponse vide"))
                synth_prompt = (f"Objectif : {obj}\n\nContributions :\n{joined}\n\n"
                                f"Revue critique :\n{review_text[:2500]}{missing}\n\n"
                                "Fusionne en une réponse unique et honnête. Signale "
                                "explicitement les incertitudes et les points non résolus.")
                final = await speak("synthesizer", synth_prompt, max_tokens=800)
                calls += 1
                synthesis = final.get("text", "") if final.get("ok") else ""
                if not synthesis:
                    status = "partial"
                    error = ("synthèse indisponible : " +
                             str(final.get("error") or "réponse vide"))
                    synthesis = review_text
                    confidence = 0.35
                else:
                    status = "done" if not failed else "partial"
                    confidence = round(max(0.3, 0.75 - 0.08 * len(failed)), 2)
        except Exception as exc:  # noqa: BLE001
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            synthesis, confidence = "", 0.0
        seconds = round(_now() - t0, 2)
        self._finish(team_id, status, synthesis, confidence, calls, seconds, error)
        return {"ok": status in ("done", "partial") and bool(synthesis),
                "team_id": team_id, "objective": obj, "domain": plan["domain"],
                "specialists": [{"name": n, "label": SPECIALISTS[n]["label"],
                                 "ok": bool(outputs.get(n, {}).get("ok")),
                                 "error": outputs.get(n, {}).get("error", "")}
                                for n in workers],
                "synthesis": synthesis, "confidence": confidence, "status": status,
                "calls": calls, "seconds": seconds, "error": error,
                "messages": self.messages(team_id)}

    # ------------------------------------------------------------- persistance
    def _start(self, team_id: str, objective: str, domain: str,
               specialists: Sequence[str]) -> None:
        now = _now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO team_runs(id, objective, domain, specialists, status, "
                "created, updated) VALUES (?,?,?,?,?,?,?)",
                (team_id, objective[:2000], domain, json.dumps(list(specialists)),
                 "running", now, now))
            conn.commit()
        finally:
            conn.close()

    def _message(self, team_id: str, role: str, specialist: str,
                 result: Dict[str, Any]) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO team_messages(team_id, role, specialist, ok, content, "
                "error, seconds, created) VALUES (?,?,?,?,?,?,?,?)",
                (team_id, role, specialist, 1 if result.get("ok") else 0,
                 str(result.get("text") or "")[:8000], str(result.get("error") or "")[:800],
                 float(result.get("seconds") or 0), _now()))
            conn.commit()
        finally:
            conn.close()

    def _finish(self, team_id: str, status: str, synthesis: str, confidence: float,
                calls: int, seconds: float, error: str) -> None:
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE team_runs SET status=?, synthesis=?, confidence=?, calls=?, "
                "seconds=?, error=?, updated=? WHERE id=?",
                (status, synthesis[:20000], float(confidence), int(calls),
                 float(seconds), str(error)[:1000], _now(), team_id))
            conn.commit()
        finally:
            conn.close()

    def get(self, team_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM team_runs WHERE id=?", (team_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        data = dict(row)
        data["specialists"] = json.loads(data.get("specialists") or "[]")
        return data

    def messages(self, team_id: str) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM team_messages WHERE team_id=? ORDER BY id", (team_id,)
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def list(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, objective, domain, status, confidence, calls, seconds, "
                "created FROM team_runs ORDER BY created DESC LIMIT ?",
                (max(1, min(200, int(limit))),)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            total = int(conn.execute("SELECT COUNT(*) AS n FROM team_runs").fetchone()["n"])
            done = int(conn.execute(
                "SELECT COUNT(*) AS n FROM team_runs WHERE status='done'").fetchone()["n"])
            partial = int(conn.execute(
                "SELECT COUNT(*) AS n FROM team_runs WHERE status='partial'").fetchone()["n"])
            failed = int(conn.execute(
                "SELECT COUNT(*) AS n FROM team_runs WHERE status='failed'").fetchone()["n"])
            by_spec = {r["specialist"]: int(r["n"]) for r in conn.execute(
                "SELECT specialist, COUNT(*) AS n FROM team_messages "
                "GROUP BY specialist").fetchall()}
        finally:
            conn.close()
        return {"ok": True, "runs": total, "done": done, "partial": partial,
                "failed": failed, "by_specialist": by_spec,
                "specialists": {k: v["label"] for k, v in SPECIALISTS.items()}}
