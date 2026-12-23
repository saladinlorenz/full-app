# -*- coding: utf-8 -*-
"""Initiative Engine — propositions d'action fondées sur l'état réel.

L'agent ne se contente pas d'attendre : il **observe** le world model, la
mémoire cognitive, les permissions, la récupération, les compétences et la
qualité, puis propose des actions concrètes. Chaque proposition :

* provient d'une **règle explicite** et cite sa source ;
* est **idempotente** (clé stable : pas de doublons à chaque tick) ;
* porte un risque et, si nécessaire, ``needs_approval`` ;
* n'est **jamais exécutée** par ce module : accepter = marquer pour traitement.

Le tick est borné (nombre d'items, sources en panne ignorées) : aucune boucle
infinie, aucune proposition inventée sans fait source.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from gateway.agent import store

__all__ = ["InitiativeEngine", "SCHEMA", "RULES"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS initiative_items (
    id TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    action_json TEXT NOT NULL DEFAULT '{}',
    risk TEXT NOT NULL DEFAULT 'low',
    needs_approval INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 50,
    status TEXT NOT NULL DEFAULT 'open',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_initiative_status ON initiative_items(status, priority DESC);
CREATE INDEX IF NOT EXISTS idx_initiative_key ON initiative_items(key, status);
"""

RULES = [
    "service_down", "pending_approval", "memory_conflict", "stalled_mission",
    "repeated_error", "integration_candidate", "quality_defect", "suspect_skill",
    "due_commitment", "model_unavailable",
]


def _now() -> float:
    return time.time()


def _key(*parts: str) -> str:
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:24]


class InitiativeEngine:
    """Génère, déduplique et suit des propositions d'action motivées."""

    def __init__(self, world: Any = None, memory: Any = None, permissions: Any = None,
                 recovery: Any = None, skills: Any = None, quality: Any = None,
                 config: Optional[Dict[str, Any]] = None,
                 db_path: Optional[Path | str] = None) -> None:
        self.world = world
        self.memory = memory
        self.permissions = permissions
        self.recovery = recovery
        self.skills = skills
        self.quality = quality
        self.config = config or {}
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        store.init_schema(self.db_path)
        conn = self._conn()
        try:
            self._migrate(conn)
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()
        cfg = (self.config.get("initiative") or {})
        self.max_items = int(cfg.get("max_items") or 40)
        self.ttl_seconds = float(cfg.get("ttl_seconds") or 7 * 86400)

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Retire l'ancienne contrainte UNIQUE(key, status) si elle existe."""
        try:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='initiative_items'"
            ).fetchone()
        except sqlite3.OperationalError:
            return
        if not row or "UNIQUE(key, status)" not in str(row["sql"] or ""):
            return
        conn.execute("ALTER TABLE initiative_items RENAME TO initiative_items_old")
        conn.executescript(SCHEMA)
        cols = ("id, key, source, kind, title, detail, action_json, risk, "
                "needs_approval, priority, status, created, updated")
        conn.execute(f"INSERT INTO initiative_items({cols}) SELECT {cols} "
                     f"FROM initiative_items_old")
        conn.execute("DROP TABLE initiative_items_old")
        conn.commit()

    # ------------------------------------------------------------- propositions
    def _proposals(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        errors: List[str] = []

        def propose(source: str, kind: str, title: str, detail: str,
                    action: Dict[str, Any], *, risk: str = "low",
                    needs_approval: bool = False, priority: int = 50,
                    key_parts: Optional[List[str]] = None) -> None:
            out.append({
                "key": _key(source, kind, *(key_parts or [title])),
                "source": source, "kind": kind, "title": title[:300],
                "detail": detail[:1500], "action": action, "risk": risk,
                "needs_approval": needs_approval, "priority": priority,
            })

        # 1. services indisponibles
        if self.world is not None:
            try:
                status = self.world.status()
                for name in status.get("services_down") or []:
                    propose("world_model", "service_down",
                            f"Service indisponible : {name}",
                            "La sonde réelle a échoué pour ce service ; vérifier avant "
                            "de relancer une tâche qui en dépend.",
                            {"suggested": "diagnose", "service": name,
                             "route": "/world/status"},
                            risk="low", priority=85, key_parts=[name])
                for cap in status.get("capabilities_disabled_sample") or []:
                    propose("world_model", "model_unavailable",
                            f"Capacité non configurée : {cap}",
                            "Cette capacité semble déclarée mais non configurée ; "
                            "vérifier la variable d'environnement ou la clé requise.",
                            {"suggested": "configure", "capability": cap},
                            risk="low", priority=40, key_parts=[cap])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"world: {exc}")

        # 2. autorisations en attente
        if self.permissions is not None:
            try:
                pending = self.permissions.pending(limit=20)
                for item in pending:
                    propose("permissions", "pending_approval",
                            f"Autorisation en attente : {item['tool']}",
                            f"Catégories : {item.get('category')} — "
                            f"{item.get('reason', '')}",
                            {"suggested": "review_approval",
                             "request_id": item["id"], "tool": item["tool"]},
                            risk=str(item.get("risk_level") or "high"),
                            needs_approval=True, priority=95,
                            key_parts=[item["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"permissions: {exc}")

        # 3. conflits de mémoire ouverts
        if self.memory is not None:
            try:
                for conflict in self.memory.contradictions()[:10]:
                    propose("cognitive_memory", "memory_conflict",
                            "Contradiction à arbitrer",
                            f"« {conflict.get('reason', '')} » (couche "
                            f"{conflict.get('layer')})",
                            {"suggested": "resolve_conflict",
                             "conflict_id": conflict["id"],
                             "route": "/cogmem/conflicts/{id}/resolve"},
                            risk="low", priority=70, key_parts=[conflict["id"]])
                # engagements échus ou proches
                conn = self._conn()
                try:
                    rows = conn.execute(
                        "SELECT id, text, due FROM cog_memory WHERE layer='prospective' "
                        "AND status='active' AND due > 0 AND due < ? ORDER BY due LIMIT 10",
                        (_now() + 86400,)).fetchall()
                finally:
                    conn.close()
                for row in rows:
                    propose("cognitive_memory", "due_commitment",
                            "Engagement arrivé à échéance",
                            row["text"][:300],
                            {"suggested": "fulfill", "memory_id": row["id"],
                             "due": row["due"]},
                            risk="low", priority=75, key_parts=[row["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"memory: {exc}")

        # 4. missions bloquées
        if self.world is not None:
            try:
                blocked = self.world.find(kind="mission", status="blocked", limit=10)
                for item in blocked:
                    data = item.get("data") or {}
                    propose("world_model", "stalled_mission",
                            f"Mission bloquée : {item['name']}",
                            (item.get("summary") or "")[:300],
                            {"suggested": "inspect_mission",
                             "mission_id": item["name"],
                             "route": "/autonomy/runs/" + str(item["name"])},
                            risk="low", priority=65, key_parts=[item["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"missions: {exc}")

        # 5. erreurs récurrentes
        if self.recovery is not None:
            try:
                for case in self.recovery.history(limit=20):
                    if int(case.get("resolved") or 0) or int(case.get("attempts") or 1) < 2:
                        continue
                    propose("recovery", "repeated_error",
                            f"Erreur répétée : {case.get('tool') or 'outil'}",
                            f"{case.get('category')} — {case.get('last_error', '')[:300]}",
                            {"suggested": "review_recovery", "case_id": case["id"],
                             "signature": case.get("signature")},
                            risk="low", priority=60, key_parts=[case["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"recovery: {exc}")

        # 6. candidats d'intégration pertinents
        if self.world is not None:
            try:
                for item in self.world.find(kind="integration_candidate", limit=20):
                    data = item.get("data") or {}
                    score = float((data.get("score") or {}).get("score") or 0)
                    if score < 0.45:
                        continue
                    propose("discovery", "integration_candidate",
                            f"Candidat d'intégration : {item['name']}",
                            (item.get("summary") or "")[:300] +
                            " — aucun code exécuté ; activation = décision humaine.",
                            {"suggested": "prepare_adapter", "candidate_id": item["id"],
                             "route": f"/discovery/{item['id']}/prepare"},
                            risk="medium", needs_approval=True, priority=45,
                            key_parts=[item["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"discovery: {exc}")

        # 7. défauts de qualité récents
        if self.quality is not None:
            try:
                for run in self.quality.history(limit=15):
                    if run.get("verdict") != "fail":
                        continue
                    defects = [d.get("name") for d in (run.get("defects") or [])]
                    propose("quality", "quality_defect",
                            "Résultat rejeté par le contrôle qualité",
                            f"Défauts : {', '.join(defects[:5])} — demande : "
                            f"{(run.get('request') or '')[:200]}",
                            {"suggested": "review_quality", "quality_id": run["id"]},
                            risk="low", priority=55, key_parts=[run["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"quality: {exc}")

        # 8. compétences suspectes
        if self.skills is not None:
            try:
                for skill in self.skills.list(status="suspect", limit=10):
                    propose("skills", "suspect_skill",
                            f"Compétence non fiable : {skill['name']}",
                            f"{skill.get('failure_count')} échec(s) / "
                            f"{skill.get('success_count')} succès — révision requise.",
                            {"suggested": "revise_skill", "skill_id": skill["id"],
                             "route": "/skills/{id}/revert"},
                            risk="low", priority=60, key_parts=[skill["id"]])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"skills: {exc}")
        return out

    # ------------------------------------------------------------------ tick
    def tick(self) -> Dict[str, Any]:
        now = _now()
        proposals = self._proposals()
        created = 0
        updated = 0
        conn = self._conn()
        try:
            for prop in proposals[:self.max_items]:
                row = conn.execute(
                    "SELECT * FROM initiative_items WHERE key=? AND status='open'",
                    (prop["key"],)).fetchone()
                payload = json.dumps(prop["action"], ensure_ascii=False)
                if row:
                    conn.execute(
                        "UPDATE initiative_items SET title=?, detail=?, action_json=?, "
                        "risk=?, needs_approval=?, priority=?, updated=? WHERE id=?",
                        (prop["title"], prop["detail"], payload, prop["risk"],
                         1 if prop["needs_approval"] else 0, int(prop["priority"]),
                         now, row["id"]))
                    updated += 1
                    continue
                iid = "ini-" + _key(prop["key"], f"{now:.6f}", str(created))
                conn.execute(
                    "INSERT INTO initiative_items(id, key, source, kind, title, detail, "
                    "action_json, risk, needs_approval, priority, status, created, updated) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (iid, prop["key"], prop["source"], prop["kind"], prop["title"],
                     prop["detail"], payload, prop["risk"],
                     1 if prop["needs_approval"] else 0, int(prop["priority"]),
                     "open", now, now))
                created += 1
            # expiration des propositions anciennes jamais traitées
            expired = conn.execute(
                "UPDATE initiative_items SET status='expired', updated=? "
                "WHERE status='open' AND created < ?", (now, now - self.ttl_seconds))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "observed": len(proposals), "created": created,
                "updated": updated, "expired": int(expired.rowcount or 0),
                "open": len(self.list(status="open", limit=self.max_items)),
                "rules": RULES}

    # ------------------------------------------------------------------ suivi
    def list(self, status: str = "open", limit: int = 50) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM initiative_items"
        args: List[Any] = []
        if status:
            sql += " WHERE status=?"
            args.append(status)
        sql += " ORDER BY priority DESC, updated DESC LIMIT ?"
        args.append(max(1, min(500, int(limit))))
        conn = self._conn()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["action"] = json.loads(item.pop("action_json") or "{}")
            item["needs_approval"] = bool(item["needs_approval"])
            out.append(item)
        return out

    def get(self, item_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM initiative_items WHERE id=?",
                               (str(item_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        item = dict(row)
        item["action"] = json.loads(item.pop("action_json") or "{}")
        item["needs_approval"] = bool(item["needs_approval"])
        return item

    def resolve(self, item_id: str, status: str = "accepted",
                note: str = "") -> Dict[str, Any]:
        if status not in ("accepted", "dismissed"):
            raise ValueError("statut attendu : accepted | dismissed")
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM initiative_items WHERE id=?",
                               (str(item_id),)).fetchone()
            if not row:
                raise ValueError(f"proposition inconnue : {item_id}")
            if row["status"] != "open":
                raise ValueError(f"proposition déjà traitée : {row['status']}")
            conn.execute(
                "UPDATE initiative_items SET status=?, detail=TRIM(detail || ?), "
                "updated=? WHERE id=?",
                (status, ("\n[décision] " + note[:500]) if note else "", _now(),
                 str(item_id)))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "id": item_id, "status": status,
                "note": "accepter marque la proposition ; l'exécution reste explicite"}

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            by_status = {r["status"]: int(r["n"]) for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM initiative_items GROUP BY status"
            ).fetchall()}
            by_kind = {r["kind"]: int(r["n"]) for r in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM initiative_items WHERE status='open' "
                "GROUP BY kind").fetchall()}
        finally:
            conn.close()
        return {"ok": True, "by_status": by_status, "open_by_kind": by_kind,
                "rules": RULES, "max_items": self.max_items,
                "ttl_seconds": self.ttl_seconds}
