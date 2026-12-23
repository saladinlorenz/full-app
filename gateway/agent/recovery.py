# -*- coding: utf-8 -*-
"""Recovery Intelligence — diagnostic et récupération à 8 niveaux.

Ce moteur ne remplace pas le réessai du ``TaskRunner`` : il **décide quoi faire**
d'une erreur réelle, dans un ordre progressif, et **capitalise** les réparations
qui ont marché. Il ne présente jamais un échec comme un succès.

Niveaux appliqués par le code :

1. correction des arguments (champ manquant, type, énumération, chemin) ;
2. nouvelle configuration (délai, modèle, endpoint) — proposée, jamais appliquée
   en douce ;
3. autre outil équivalent (alternatives du registre, même catégorie) ;
4. autre application intégrée (même catégorie, provider différent) ;
5. recherche documentaire (appel réel de ``web_search`` si un exécuteur existe) ;
6. nouvelle compétence (gabarit proposé, apprentissage soumis à validation) ;
7. décomposition différente de la mission (sous-objectifs) ;
8. intervention humaine (approbation / clarification) ;

Chaque échec est mémorisé. Une erreur identique répétée sans progrès est signalée
``stop_repeating`` pour éviter la boucle stérile.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from gateway.agent import store

__all__ = ["RecoveryEngine", "LEVELS", "SCHEMA"]

LEVELS = {
    1: "correction des arguments",
    2: "nouvelle configuration",
    3: "autre outil équivalent",
    4: "autre application intégrée",
    5: "recherche documentaire",
    6: "construction d'une compétence",
    7: "décomposition différente",
    8: "intervention humaine",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_cases (
    id TEXT PRIMARY KEY,
    signature TEXT NOT NULL,
    tool TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    level INTEGER NOT NULL DEFAULT 1,
    fix_json TEXT NOT NULL DEFAULT '{}',
    resolved INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 1,
    last_error TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recovery_sig ON recovery_cases(signature, updated DESC);
"""

# (motif, catégorie, temporaire ?, niveau recommandé)
_PATTERNS = [
    (r"timeout|délai|delai|timed out|deadline", "timeout", True, 2),
    (r"connection refused|connexion refus|refusée|refusee|10061", "service_down", True, 2),
    (r"name or service not known|dns|getaddrinfo|nodename", "dns", True, 2),
    (r"\b401\b|unauthorized|clé|api key|api_key|invalid key", "auth", False, 8),
    (r"\b403\b|forbidden|interdit", "forbidden", False, 8),
    (r"\b404\b|not found|introuvable", "not_found", False, 1),
    (r"\b429\b|rate limit|quota|trop de requ", "rate_limit", True, 2),
    (r"\b5\d\d\b|internal server|bad gateway|service unavailable", "server_error", True, 2),
    (r"permission denied|accès refusé|acces refuse|eperm", "permission", False, 8),
    (r"no such file|fichier introuvable|absent|does not exist", "missing_file", False, 1),
    (r"missing|requis|required|obligatoire|manquant", "bad_args", False, 1),
    (r"enum|valeurs? possibles?|expected one of|invalide|invalid value", "bad_args", False, 1),
    (r"aucun résultat|empty|vide|no result", "empty_result", False, 3),
    (r"modèle|model|gguf|contexte|context length", "model", False, 2),
    (r"json|parse|décimal|decimal|format", "bad_format", False, 1),
]


def _now() -> float:
    return time.time()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _loads(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if isinstance(value, str) else (value if value else default)
    except Exception:  # noqa: BLE001
        return default


def _sig(tool: str, category: str) -> str:
    return hashlib.sha1(f"{tool}|{category}".encode("utf-8")).hexdigest()[:20]


class RecoveryEngine:
    """Diagnostic réel + échelle de récupération + mémoire des réparations."""

    def __init__(self, config: Optional[Dict[str, Any]] = None,
                 registry: Any = None,
                 execute_fn: Optional[Callable[[str, dict], Any]] = None,
                 db_path: Optional[Path | str] = None) -> None:
        self.config = config or {}
        self.registry = registry
        self.execute_fn = execute_fn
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

    # ------------------------------------------------------------- diagnostic
    def diagnose(self, tool: str, args: Optional[Dict[str, Any]], error: str) -> Dict[str, Any]:
        text = str(error or "").lower()
        signals: List[Dict[str, Any]] = []
        category = "unknown"
        temporary = False
        level = 7
        for pattern, cat, temp, lvl in _PATTERNS:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                signals.append({"pattern": pattern, "match": m.group(0)[:80]})
                if category == "unknown":
                    category, temporary, level = cat, temp, lvl
        confidence = 0.55 + 0.1 * min(3, len(signals))
        if category == "unknown":
            confidence = 0.35
        args = dict(args or {})
        hints = self._args_hints(tool, args, str(error or ""))
        return {"tool": tool, "category": category, "temporary": temporary,
                "confidence": round(min(0.95, confidence), 2),
                "suggested_level": level, "signals": signals,
                "args_patch": hints.get("patch") or {},
                "args_advice": hints.get("advice") or "",
                "missing_path": bool(hints.get("missing_path")),
                "empty_result": category == "empty_result"}

    @staticmethod
    def _args_hints(tool: str, args: Dict[str, Any], error: str) -> Dict[str, Any]:
        """Corrections déterministes d'arguments à partir du message réel."""
        patch: Dict[str, Any] = {}
        advice: List[str] = []
        missing_path = False
        m = re.search(r"(?:champ|param[eè]tre|argument|field)\s+['\"`]?([a-zA-Z_][\w-]*)",
                      error, re.IGNORECASE)
        if m:
            advice.append(f"paramètre cité par l'erreur : {m.group(1)}")
        for key, value in list(args.items()):
            if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value.strip()):
                stripped = value.strip()
                patch[key] = float(stripped) if "." in stripped else int(stripped)
            elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
                patch[key] = value.strip().lower() == "true"
        file_keys = [k for k in ("path", "file", "fichier", "pdf", "source", "video",
                                 "image", "audio") if isinstance(args.get(k), str)]
        if re.search(r"no such file|introuvable|does not exist|absent", error, re.IGNORECASE):
            from pathlib import Path as _Path
            found = any(_Path(str(args.get(k) or "")).exists() for k in file_keys)
            if file_keys and not found:
                missing_path = True
                advice.append("fichier d'entrée absent : aucun réessai identique utile")
        if tool in ("web_search", "news_search") and not args.get("query"):
            advice.append("query absent : impossible de rechercher sans requête")
        return {"patch": patch, "advice": " ; ".join(advice),
                "missing_path": missing_path}

    # ------------------------------------------------------------- récupération
    def alternatives(self, tool: str, category: str = "") -> List[Dict[str, Any]]:
        """Outils équivalents réellement configurés (niveau 3 puis 4)."""
        if self.registry is None:
            return []
        cap = self.registry.get(tool) if hasattr(self.registry, "get") else None
        cat = category or (getattr(cap, "category", "") if cap else "")
        alternatives = list(getattr(cap, "alternatives", []) or []) if cap else []
        out: List[Dict[str, Any]] = []
        seen = {tool}
        for alt_id in alternatives:
            alt = self.registry.get(alt_id)
            if alt and alt_id not in seen and bool(getattr(alt, "configured", True)):
                out.append({"id": alt.id, "category": alt.category,
                            "provider": getattr(alt, "provider", "") or alt.group,
                            "reason": "alternative déclarée dans le registre",
                            "risk": alt.risk})
                seen.add(alt_id)
        if cat:
            for alt in self.registry.all():
                if alt.id in seen or alt.category != cat:
                    continue
                if not bool(getattr(alt, "configured", True)):
                    continue
                if getattr(alt, "risk", "read") not in ("read", "write_reversible"):
                    continue
                out.append({"id": alt.id, "category": alt.category,
                            "provider": getattr(alt, "provider", "") or alt.group,
                            "reason": "même catégorie, configuration disponible",
                            "risk": alt.risk})
                seen.add(alt.id)
                if len(out) >= 8:
                    break
        return out

    def plan(self, tool: str, args: Optional[Dict[str, Any]], error: str,
             goal: str = "", start_level: int = 1,
             context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Construit la prochaine tentative RÉELLE (niveau explicite)."""
        diagnosis = self.diagnose(tool, args, error)
        if diagnosis.get("missing_path"):
            return {"ok": True, "diagnosis": diagnosis, "level": 1,
                    "level_name": "entrée absente — arrêt sûr",
                    "action": "escalate", "requires_approval": True,
                    "stop_repeating": True,
                    "detail": (diagnosis.get("args_advice") or
                               "fichier d'entrée absent : fournir un chemin existant"),
                    "retry_args": {}, "switch_tool": "",
                    "proposed_steps": [], "history": {"signature": "", "prior_failures": 0,
                                                      "cases": 0}}
        level = max(1, min(8, int(start_level or diagnosis["suggested_level"])))
        args = dict(args or {})
        context = context or {}
        steps: List[Dict[str, Any]] = []
        cursor = level
        actionable = ("retry_args", "retry_delay", "switch_tool", "research",
                      "decompose", "escalate")
        while cursor <= 8:
            step = self._level_action(cursor, tool, args, error, goal, diagnosis, context)
            steps.append(step)
            cursor += 1
            if step.get("action") in actionable:
                break
        chosen = next((s for s in steps if s.get("action") in actionable),
                      steps[-1] if steps else self._level_action(
                          8, tool, args, error, goal, diagnosis, context))
        level_out = int(chosen.get("level") or level)
        signature = _sig(tool, diagnosis["category"])
        history = self.history(signature, limit=10)
        prior_failures = sum(int(h["attempts"] or 1) for h in history
                             if not int(h["resolved"] or 0))
        stop_repeating = (chosen.get("action") == "escalate"
                          and prior_failures >= 2)
        if chosen.get("action") == "retry_args" and not chosen.get("args"):
            stop_repeating = True
        return {"ok": True, "diagnosis": diagnosis, "level": level_out,
                "level_name": LEVELS.get(level_out, "inconnu"),
                "action": chosen.get("action", "escalate"),
                "detail": chosen.get("detail", ""),
                "retry_args": chosen.get("args") or {},
                "switch_tool": chosen.get("tool") or "",
                "proposed_steps": steps,
                "history": {"signature": signature, "prior_failures": prior_failures,
                            "cases": len(history)},
                "stop_repeating": bool(stop_repeating),
                "requires_approval": bool(chosen.get("requires_approval"))}

    def _level_action(self, level: int, tool: str, args: Dict[str, Any], error: str,
                      goal: str, diagnosis: Dict[str, Any],
                      context: Dict[str, Any]) -> Dict[str, Any]:
        cat = diagnosis["category"]
        if level == 1:
            if diagnosis.get("missing_path"):
                return {"level": 1, "action": "no_fix",
                        "detail": "fichier d'entrée absent : un réessai identique est inutile"}
            patch = diagnosis.get("args_patch") or {}
            merged = {**args, **patch}
            if merged != args or cat in ("bad_args", "bad_format"):
                return {"level": 1, "action": "retry_args", "args": merged,
                        "detail": (f"arguments corrigés : {patch or 'types/énumérations'} ; "
                                   f"erreur d'origine : {error[:200]}")}
            return {"level": 1, "action": "no_fix",
                    "detail": "aucune correction d'argument déterministe identifiée"}
        if level == 2:
            changes: Dict[str, Any] = {}
            if cat in ("timeout", "rate_limit", "server_error", "service_down"):
                changes["retry_after_seconds"] = 5 if cat != "rate_limit" else 20
            if cat == "model":
                changes["model_scope"] = "repli local si disponible ; jamais le petit 2B pour planifier"
            if cat == "service_down":
                changes["check"] = "voir /world/status (services_down) avant de relancer"
            if diagnosis.get("temporary") and changes:
                return {"level": 2, "action": "retry_delay", "changes": changes,
                        "args": dict(args),
                        "requires_approval": False,
                        "detail": (f"panne temporaire ({cat}) : réessai après "
                                   f"{changes.get('retry_after_seconds')} s, "
                                   f"mêmes arguments")}
            return {"level": 2, "action": "config_change", "changes": changes,
                    "requires_approval": False,
                    "detail": f"configuration proposée : {changes or 'aucune modification sûre'}"}
        if level == 3:
            alts = self.alternatives(tool, cat)
            same_provider = [a for a in alts if a["provider"] == (
                getattr(self.registry.get(tool), "group", "") if self.registry
                and hasattr(self.registry, "get") and self.registry.get(tool) else "")]
            if alts:
                chosen = (same_provider or alts)[0]
                return {"level": 3, "action": "switch_tool", "tool": chosen["id"],
                        "detail": f"outil équivalent '{chosen['id']}' ({chosen['reason']})"}
            return {"level": 3, "action": "no_fix",
                    "detail": "aucun outil équivalent configuré"}
        if level == 4:
            alts = self.alternatives(tool, cat)
            other_app = [a for a in alts if a["provider"] and a["provider"] != "gateway"]
            for alt in other_app:
                if alt["id"] != tool:
                    return {"level": 4, "action": "switch_tool", "tool": alt["id"],
                            "detail": f"autre application intégrée : {alt['id']} "
                                      f"({alt['provider']})"}
            return {"level": 4, "action": "no_fix",
                    "detail": "aucune autre application intégrée ne couvre cette capacité"}
        if level == 5:
            query = (goal or tool or error)[:200]
            return {"level": 5, "action": "research",
                    "detail": f"recherche documentaire réelle : web_search « {query} »",
                    "call": {"tool": "web_search", "args": {"query": query}}}
        if level == 6:
            return {"level": 6, "action": "propose_skill",
                    "detail": "gabarit de compétence à valider (imports, entrées, "
                              "préconditions, critères) — pas d'auto-promotion",
                    "template": {"name": f"procedure-{tool or 'tache'}",
                                 "preconditions": ["outil disponible et configuré",
                                                   "entrées vérifiées"],
                                 "validation": ["résultat non vide", "fichier existant"]}}
        if level == 7:
            return {"level": 7, "action": "decompose",
                    "detail": "décomposer la mission en sous-objectifs indépendants et "
                              "réessayer la partie en échec",
                    "subgoals": ["isoler la cause exacte", "vérifier une entrée minimale",
                                 "exécuter la plus petite étape reproductible"]}
        return {"level": 8, "action": "escalate", "requires_approval": True,
                "detail": "intervention humaine nécessaire : "
                          + (diagnosis.get("args_advice") or error[:250])}

    # ------------------------------------------------------------- persistance
    def record(self, tool: str, error: str, level: int, fix: Dict[str, Any],
               resolved: bool, category: str = "", attempt: int = 1) -> Dict[str, Any]:
        signature = _sig(tool, category or self.diagnose(tool, {}, error)["category"])
        now = _now()
        conn = self._conn()
        try:
            old = conn.execute("SELECT * FROM recovery_cases WHERE signature=? "
                               "ORDER BY updated DESC LIMIT 1", (signature,)).fetchone()
            if old:
                attempts = int(old["attempts"] or 1) + (0 if resolved else 1)
                conn.execute(
                    "UPDATE recovery_cases SET resolved=?, attempts=?, fix_json=?, "
                    "last_error=?, level=?, updated=? WHERE id=?",
                    (1 if resolved else int(old["resolved"] or 0), attempts, _json(fix),
                     str(error)[:1000], int(level or 1), now, old["id"]))
                case_id = old["id"]
            else:
                case_id = "rec-" + hashlib.sha1(f"{signature}{now}".encode()).hexdigest()[:14]
                conn.execute(
                    "INSERT INTO recovery_cases(id, signature, tool, category, error, level, "
                    "fix_json, resolved, attempts, last_error, created, updated) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (case_id, signature, tool, category or "", str(error)[:1000],
                     int(level or 1), _json(fix), 1 if resolved else 0, attempt,
                     str(error)[:1000], now, now))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "id": case_id, "signature": signature,
                "resolved": bool(resolved)}

    def history(self, signature: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            if signature:
                rows = conn.execute(
                    "SELECT * FROM recovery_cases WHERE signature=? ORDER BY updated DESC "
                    "LIMIT ?", (signature, max(1, min(500, int(limit))))).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM recovery_cases ORDER BY updated DESC LIMIT ?",
                    (max(1, min(500, int(limit))),)).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            item = dict(row)
            item["fix"] = _loads(item.pop("fix_json", "{}"), {})
            out.append(item)
        return out

    def known_fix(self, tool: str, error: str) -> Optional[Dict[str, Any]]:
        """Réutilise une réparation déjà réussie pour une erreur identique."""
        category = self.diagnose(tool, {}, error)["category"]
        for case in self.history(_sig(tool, category), limit=10):
            if int(case.get("resolved") or 0):
                return case
        return None

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            total = int(conn.execute("SELECT COUNT(*) AS n FROM recovery_cases")
                        .fetchone()["n"])
            resolved = int(conn.execute(
                "SELECT COUNT(*) AS n FROM recovery_cases WHERE resolved=1").fetchone()["n"])
            by_cat = {r["category"]: int(r["n"]) for r in conn.execute(
                "SELECT category, COUNT(*) AS n FROM recovery_cases GROUP BY category"
            ).fetchall()}
        finally:
            conn.close()
        return {"ok": True, "cases": total, "resolved": resolved,
                "success_rate": round(resolved / total, 3) if total else 0.0,
                "by_category": by_cat, "levels": LEVELS}
