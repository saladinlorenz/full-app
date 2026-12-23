# -*- coding: utf-8 -*-
"""Permissions — porte d'autorisation pour les actions sensibles.

Sept familles d'actions exigent une **autorisation humaine explicite** avant
toute exécution :

1. ``irreversible_delete``   suppression irréversible (fichiers, base, compte) ;
2. ``external_publish``      publication externe (réseaux, YouTube, site) ;
3. ``engaging_send``         envoi engageant (e-mail, message, SMS, formulaire) ;
4. ``spending``              dépense (achat, paiement, abonnement, API payante) ;
5. ``production_change``     modification d'un environnement sensible (prod, déploiement) ;
6. ``disclosure``            divulgation de données/secret vers l'extérieur ;
7. ``unapproved_component``  installation/exécution d'un composant non approuvé.

Le classement est **déterministe** (nom d'outil, risque du registre, arguments).
Une demande d'autorisation est **persistée** et attend une décision ; elle n'est
jamais accordée par le code lui-même. ``publish`` reste bloqué par défaut.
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

__all__ = ["PermissionGate", "CATEGORIES", "SCHEMA"]

CATEGORIES = {
    "irreversible_delete": "suppression irréversible de données ou de fichiers",
    "external_publish": "publication vers un service externe",
    "engaging_send": "envoi engageant (e-mail, message, formulaire)",
    "spending": "dépense ou engagement financier",
    "production_change": "modification d'un environnement de production",
    "disclosure": "divulgation de données ou de secrets vers l'extérieur",
    "unapproved_component": "installation ou exécution d'un composant non approuvé",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS permission_requests (
    id TEXT PRIMARY KEY,
    tool TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    risk_level TEXT NOT NULL DEFAULT 'medium',
    args_json TEXT NOT NULL DEFAULT '{}',
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    decision_by TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    decided REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_perm_status ON permission_requests(status, created DESC);
"""

_RULES: List[tuple] = [
    ("irreversible_delete", r"\b(delete|remove|drop|purge|erase|destroy|truncate|rmdir|"
                            r"unlink|supprim|efface)\b", "high"),
    ("external_publish", r"\b(publish|upload|post_|poster|publication|youtube|tiktok|"
                         r"instagram|facebook|linkedin|twitter|tweet|deploy_site)\b", "high"),
    ("engaging_send", r"\b(send|email|mail|sms|message|notify|invite|submit_form|"
                      r"envoyer|envoi|répondre)\b", "high"),
    ("spending", r"\b(pay|purchase|buy|charge|billing|subscription|checkout|stripe|"
                 r"achat|payer|dépense|depense|abonnement)\b", "high"),
    ("production_change", r"\b(deploy|production|prod_|release|migrate|rollback|"
                          r"déploiement|deploiement)\b", "high"),
    ("disclosure", r"\b(export_secret|disclose|share_key|reveal|leak|token|password|"
                   r"credential|secret|divulgu)\b", "high"),
    ("unapproved_component", r"\b(install|pip_install|npm_install|apt|brew|execute|exec|"
                             r"run|spawn|shell|powershell|subprocess|curl_pipe|"
                             r"installer|exécuter)\b", "high"),
]

_DEFAULT_ALLOW = {"read"}
_WRITE_OK = {"write_reversible"}


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "oui", "on",
                                          "publish", "publier")


def _contains_publish_true(node: Any) -> bool:
    """Vrai seulement si une clé publish/publication porte une valeur active."""
    if isinstance(node, dict):
        for key, value in node.items():
            if re.search(r"publish|publication", str(key), re.I):
                if _truthy(value):
                    return True
                continue
            if _contains_publish_true(value):
                return True
    elif isinstance(node, (list, tuple)):
        return any(_contains_publish_true(item) for item in node)
    return False


def _now() -> float:
    return time.time()


class PermissionGate:
    """Classement et autorisation des actions sensibles, avec journal persistant."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 registry: Any = None,
                 db_path: Optional[Path | str] = None) -> None:
        self.config = config or {}
        self.registry = registry
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        store.init_schema(self.db_path)
        conn = self._conn()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()
        policies = (self.config.get("permissions") or {})
        self.always_allow = [str(c) for c in (policies.get("allow_categories") or [])]
        self.auto_deny = [str(c) for c in (policies.get("deny_categories") or [])]
        self.approved_tools = {str(t) for t in (policies.get("approved_tools") or
            ["code_run", "code_agent", "aider_edit", "exec_script", "run_cmd",
             "connector_run", "shell", "python_run"])}

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    # -------------------------------------------------------------- classement
    def classify(self, tool: str, args: Optional[Dict[str, Any]] = None,
                 capability: Any = None) -> Dict[str, Any]:
        tool = str(tool or "")
        args = args or {}
        tool_norm = re.sub(r"[_\-/]+", " ", tool).strip()
        blob = f"{tool_norm} {json.dumps(args, ensure_ascii=False, default=str)[:2000]}".lower()
        categories: List[str] = []
        reasons: List[str] = []
        for category, pattern, level in _RULES:
            m = re.search(pattern, tool_norm, re.I)
            if m:
                categories.append(category)
                reasons.append(f"nom d'outil « {m.group(0)} » → {category}")
        # certaines règles ne s'appliquent qu'aux arguments (ex. publish=true).
        # Un `publish: false` explicite n'est PAS une publication : constaté le
        # 2026-12-03, il bloquait `video_make` (403 external_publish) alors que
        # la vidéo était seulement produite localement.
        if _contains_publish_true(args) and "external_publish" not in categories:
            categories.append("external_publish")
            reasons.append("argument de publication activé")
        risk = str(getattr(capability, "risk", "") or "")
        if not risk and self.registry is not None and hasattr(self.registry, "get"):
            cap = self.registry.get(tool)
            risk = str(getattr(cap, "risk", "") or "")
            capability = capability or cap
        declared_irreversible = bool(risk == "irreversible")
        if declared_irreversible and not categories:
            reasons.append("risque déclaré par le registre : irreversible")
        if "unapproved_component" in categories and tool in self.approved_tools:
            categories.remove("unapproved_component")
            reasons = [r for r in reasons if "unapproved_component" not in r]
            reasons.append("composant déjà approuvé par la configuration")
        if any(lvl == "high" and cat in categories for cat, _, lvl in _RULES):
            risk_level = "high"
        elif categories:
            risk_level = "medium"
        else:
            risk_level = "low"
        return {
            "tool": tool,
            "categories": categories,
            "reasons": reasons,
            "capability_risk": risk or "inconnu",
            "risk_level": risk_level,
            "irreversible": bool(categories),
            "declared_irreversible": declared_irreversible,
            "declared_description": getattr(capability, "description", "") if capability else "",
        }

    def gate(self, tool: str, args: Optional[Dict[str, Any]] = None,
             capability: Any = None, *, dry_run: bool = False) -> Dict[str, Any]:
        """Décide sans exécuter. ``allowed`` vrai ne vaut que pour cette action."""
        info = self.classify(tool, args, capability)
        categories = info["categories"]
        denied = [c for c in categories if c in self.auto_deny]
        allowed_overrides = [c for c in categories if c in self.always_allow]
        needs = [c for c in categories if c not in self.always_allow]
        if denied:
            decision = "denied"
            reason = "politique : catégorie(s) refusée(s) " + ", ".join(denied)
        elif needs:
            decision = "requires_approval"
            reason = ("autorisation humaine requise : " + ", ".join(
                f"{c} ({CATEGORIES.get(c, '')})" for c in needs))
        elif info.get("declared_irreversible"):
            decision = "requires_approval"
            reason = ("autorisation humaine requise : le registre déclare cette "
                      "action irréversible")
        else:
            decision = "allowed"
            reason = ("action en lecture ou réversible sans effet externe"
                      if not categories else
                      "catégorie explicitement autorisée par la politique")
        out = {
            "ok": True,
            "tool": tool,
            "decision": decision,
            "allowed": decision == "allowed",
            "requires_approval": decision == "requires_approval",
            "denied": decision == "denied",
            "risk_level": info["risk_level"],
            "categories": categories,
            "overridden": allowed_overrides,
            "reason": reason,
            "classification": info,
            "dry_run": bool(dry_run),
        }
        if decision == "requires_approval" and not dry_run:
            out["request"] = self.request(tool, categories, info["risk_level"], args, reason)
        elif decision == "denied" and not dry_run:
            out["request"] = self.request(tool, categories, info["risk_level"], args, reason,
                                          status="denied")
        return out

    # -------------------------------------------------------- demande/decision
    def request(self, tool: str, categories: Sequence[str], risk_level: str,
                args: Optional[Dict[str, Any]], reason: str,
                status: str = "pending") -> Dict[str, Any]:
        rid = "perm-" + hashlib.sha1(
            f"{tool}{_now()}".encode("utf-8")).hexdigest()[:14]
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO permission_requests(id, tool, category, risk_level, args_json, "
                "reason, status, created) VALUES (?,?,?,?,?,?,?,?)",
                (rid, str(tool)[:200], ",".join(categories)[:300], str(risk_level)[:20],
                 json.dumps(args or {}, ensure_ascii=False, default=str)[:4000],
                 str(reason)[:1000], status, _now()))
            conn.commit()
        finally:
            conn.close()
        return {"id": rid, "status": status}

    def pending(self, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM permission_requests WHERE status='pending' "
                "ORDER BY created DESC LIMIT ?",
                (max(1, min(500, int(limit))),)).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["args"] = json.loads(item.pop("args_json") or "{}")
            out.append(item)
        return out

    def decide(self, request_id: str, approved: bool, *, by: str = "humain",
               note: str = "") -> Dict[str, Any]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM permission_requests WHERE id=?",
                               (str(request_id),)).fetchone()
            if not row:
                raise ValueError(f"demande inconnue : {request_id}")
            if row["status"] != "pending":
                raise ValueError(f"demande déjà traitée : {row['status']}")
            status = "approved" if approved else "denied"
            conn.execute(
                "UPDATE permission_requests SET status=?, decision_by=?, decision_note=?, "
                "decided=? WHERE id=?",
                (status, str(by)[:120], str(note)[:1000], _now(), str(request_id)))
            conn.commit()
            return {"ok": True, "id": request_id, "status": status,
                    "tool": row["tool"], "categories": str(row["category"]).split(",")}
        finally:
            conn.close()

    def get(self, request_id: str) -> Optional[Dict[str, Any]]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM permission_requests WHERE id=?",
                               (str(request_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        item = dict(row)
        item["args"] = json.loads(item.pop("args_json") or "{}")
        return item

    def history(self, limit: int = 100) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM permission_requests ORDER BY created DESC LIMIT ?",
                (max(1, min(1000, int(limit))),)).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["args"] = json.loads(item.pop("args_json") or "{}")
            out.append(item)
        return out

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            by_status = {r["status"]: int(r["n"]) for r in conn.execute(
                "SELECT status, COUNT(*) AS n FROM permission_requests GROUP BY status"
            ).fetchall()}
            by_cat = {r["category"]: int(r["n"]) for r in conn.execute(
                "SELECT category, COUNT(*) AS n FROM permission_requests GROUP BY category"
            ).fetchall()}
        finally:
            conn.close()
        return {"ok": True, "by_status": by_status, "by_category": by_cat,
                "categories": CATEGORIES,
                "note": "toute action sensible reste bloquée sans décision humaine"}
