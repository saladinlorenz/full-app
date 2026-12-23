# -*- coding: utf-8 -*-
"""Échelle d'obstacles et casebook — réparer avant de renoncer, sans inventer.

Un échec d'outil n'est pas une fin : c'est un symptôme. Ce module fait trois
choses mesurables, aucune ne dépend d'un LLM :

1. **classer** l'erreur réelle (configuration manquante, service arrêté, droit
   refusé, quota, arguments invalides, conflit de nom, disque, modèle) ;
2. proposer une **échelle** d'étapes ordonnées, chacune pointant vers une
   capacité réelle du registre (aucune action inventée), avec la raison ;
3. conserver le **casebook** en SQLite (`runtime/obstacles.db`, FTS5) : symptôme,
   cause, remède, est-ce que ça a réellement résolu, combien de fois.

Rien n'est réparé automatiquement ici : les étapes sont exécutables, pas
exécutées. Le workflow décide, et une action sensible reste soumise à
approbation humaine.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "runtime" / "obstacles.db"

# ---------------------------------------------------------------- classement

_RULES: List[tuple] = [
    ("config_missing", r"(non configur|not configured|missing[_ ]env|requires_env|"
                       r"clé (api )?(absente|manquante)|no api key|"
                       r"variable d'environnement|NEWSAPI|JINA_API_KEY|BLOG_PROVIDER)"),
    ("permission", r"(401|403|unauthorized|forbidden|autorisation (requise|humaine)|"
                   r"requires_approval|permission|accès refusé|access denied)"),
    ("quota", r"(quota|rate.?limit|429|trop de requêtes|limite atteinte|budget)"),
    ("conflict", r"(existe déjà|already exists|exists|déjà présent|duplicate|écraser)"),
    ("filesystem", r"(no such file|filenotfound|introuvable|cannot find|"
                   r"permission denied \(|chemin|path escape|disque plein|ENOSPC)"),
    ("service_down", r"(connection refused|econnrefused|connexion refusée|timed out|"
                     r"timeout|unreachable|injoignable|502|503|504|"
                     r"service (indisponible|arrêté)|broken pipe|accept failed)"),
    ("bad_args", r"(argument|paramètre|required|invalide|invalid|schéma|schema|"
                 r"unexpected keyword|typeerror|valueerror)"),
    ("model", r"(aucun modèle|no model|model.*(absent|not loaded)|engine_error|"
              r"moteur llm|llama|gguf|out of memory|cuda)"),
    ("render", r"(remotion|chromium|browserrunner|bundling|ffmpeg|renderer)"),
]

# Échelle par catégorie : (étape, capacité réelle, ce qu'on vérifie).
_LADDER: Dict[str, List[Dict[str, str]]] = {
    "config_missing": [
        {"step": "diagnostic", "tool": "setup_status", "why": "lister les composants configurés"},
        {"step": "environnement", "tool": "env_status", "why": "voir quelles variables existent (jamais leur valeur)"},
        {"step": "alternative", "tool": "capability_search", "why": "chercher une capacité qui ne dépend pas de cette clé"},
        {"step": "humain", "tool": "", "why": "demander la configuration précise, une seule fois"},
    ],
    "permission": [
        {"step": "demandes", "tool": "approval_list", "why": "voir une décision déjà rendue"},
        {"step": "alternative", "tool": "capability_search", "why": "trouver une variante en lecture seule"},
        {"step": "humain", "tool": "", "why": "exposer la demande d'approbation telle quelle"},
    ],
    "quota": [
        {"step": "etat", "tool": "capacity_status", "why": "vérifier le quota réel restant"},
        {"step": "alternative", "tool": "capability_search", "why": "route de repli sans quota"},
        {"step": "differe", "tool": "", "why": "dire quand réessayer, ne pas boucler"},
    ],
    "conflict": [
        {"step": "nom_libre", "tool": "", "why": "regénérer un nom d'export unique"},
        {"step": "reprise", "tool": "", "why": "relancer la même action avec le nouveau nom"},
    ],
    "filesystem": [
        {"step": "chemins", "tool": "paths_check", "why": "vérifier que la racine et les évasions sont refusées"},
        {"step": "fichiers", "tool": "code_list_files", "why": "lister ce qui existe vraiment"},
        {"step": "humain", "tool": "", "why": "demander le chemin exact, pas le deviner"},
    ],
    "service_down": [
        {"step": "services", "tool": "services_status", "why": "état réel des services (sondes)"},
        {"step": "superviseur", "tool": "supervisor_status", "why": "relances et incidents en cours"},
        {"step": "attente", "tool": "", "why": "attendre la relance (bornée), puis réessayer UNE fois"},
    ],
    "bad_args": [
        {"step": "schema", "tool": "capability_search", "why": "relire le schéma et les arguments requis"},
        {"step": "humain", "tool": "", "why": "demander la valeur manquante au lieu de la deviner"},
    ],
    "model": [
        {"step": "capacite", "tool": "capacity_status", "why": "modèle chargé, RAM, latence"},
        {"step": "llm", "tool": "freellm_status", "why": "relais disponible"},
        {"step": "attente", "tool": "", "why": "attendre le chargement, ne pas relancer en boucle"},
    ],
    "render": [
        {"step": "relance", "tool": "", "why": "un seul nouvel essai (panne transitoire Chromium)"},
        {"step": "alternative", "tool": "video_make", "why": "repli quality=rapide, signalé comme tel"},
        {"step": "humain", "tool": "", "why": "rapporter l'erreur de rendu telle quelle"},
    ],
    "unknown": [
        {"step": "diagnostic", "tool": "capacity_status", "why": "état général"},
        {"step": "casebook", "tool": "", "why": "chercher un cas identique déjà résolu"},
        {"step": "humain", "tool": "", "why": "rapporter le symptôme sans le maquiller"},
    ],
}


def classify(error_text: str, tool: str = "") -> Dict[str, Any]:
    """Catégorie déterministe de l'erreur, avec la preuve textuelle."""
    text = str(error_text or "")
    low = text.lower()
    for category, pattern in _RULES:
        match = re.search(pattern, low, re.I)
        if match:
            return {"category": category, "matched": match.group(0)[:80],
                    "tool": tool, "error": text[:400]}
    if text.strip():
        return {"category": "unknown", "matched": "", "tool": tool, "error": text[:400]}
    return {"category": "unknown", "matched": "", "tool": tool, "error": ""}


def ladder(category: str) -> List[Dict[str, str]]:
    return [dict(item) for item in _LADDER.get(category or "unknown", _LADDER["unknown"])]


def diagnose(tool: str, error_text: str, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Classement + échelle + cas connus. Aucune action n'est exécutée."""
    info = classify(error_text, tool)
    steps = ladder(info["category"])
    query = " ".join([str(tool or ""), str(info["category"]), str(error_text or "")[:120]])
    known = search(query, limit=3)
    return {"ok": True, "tool": tool, "category": info["category"],
            "matched": info["matched"], "steps": steps,
            "known_cases": known.get("cases") or [],
            "context": context or {},
            "note": "les étapes pointent vers des capacités réelles ; rien n'est exécuté ici"}


# ------------------------------------------------------------------ casebook

def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS cases(
            id INTEGER PRIMARY KEY, ts REAL NOT NULL, tool TEXT, category TEXT,
            symptom TEXT NOT NULL, cause TEXT, remedy TEXT, resolved INTEGER,
            uses INTEGER DEFAULT 0, evidence TEXT);
        CREATE VIRTUAL TABLE IF NOT EXISTS cases_fts USING fts5(
            symptom, cause, remedy, tool, content='cases', content_rowid='id',
            tokenize='unicode61 remove_diacritics 2');
        CREATE TRIGGER IF NOT EXISTS cases_ai AFTER INSERT ON cases BEGIN
            INSERT INTO cases_fts(rowid, symptom, cause, remedy, tool)
            VALUES (new.id, new.symptom, new.cause, new.remedy, new.tool);
        END;
        CREATE TRIGGER IF NOT EXISTS cases_ad AFTER DELETE ON cases BEGIN
            INSERT INTO cases_fts(cases_fts, rowid, symptom, cause, remedy, tool)
            VALUES ('delete', old.id, old.symptom, old.cause, old.remedy, old.tool);
        END;
    """)
    return conn


def record(tool: str, symptom: str, cause: str = "", remedy: str = "",
           resolved: bool = False, category: str = "",
           evidence: Any = None) -> Dict[str, Any]:
    """Enregistre un cas RÉEL. `resolved` n'est vrai que si ça a été constaté."""
    if not str(symptom or "").strip():
        return {"ok": False, "error": "symptom requis"}
    category = category or classify(symptom, tool)["category"]
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO cases(ts, tool, category, symptom, cause, remedy, resolved, evidence) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (time.time(), str(tool or ""), category, str(symptom)[:2000],
             str(cause or "")[:2000], str(remedy or "")[:4000], 1 if resolved else 0,
             json.dumps(evidence, ensure_ascii=False, default=str)[:4000]))
        case_id = int(cur.lastrowid or 0)
    return {"ok": True, "id": case_id, "category": category, "resolved": bool(resolved)}


def search(query: str, limit: int = 5) -> Dict[str, Any]:
    words = [w for w in re.findall(r"[\w\u0600-\u06FF]{3,}", str(query or "").lower())][:10]
    if not words:
        return {"ok": True, "cases": [], "note": "requête vide"}
    match = " OR ".join('"%s"*' % w.replace('"', "") for w in words)
    with _conn() as conn:
        try:
            rows = conn.execute(
                "SELECT c.id, c.ts, c.tool, c.category, c.symptom, c.cause, c.remedy, "
                "c.resolved, c.uses FROM cases_fts JOIN cases c ON c.id = cases_fts.rowid "
                "WHERE cases_fts MATCH ? ORDER BY rank LIMIT ?", (match, max(1, int(limit))))
        except sqlite3.OperationalError as exc:
            return {"ok": False, "error": "fts: " + str(exc)[:160], "cases": []}
        cases = [{"id": r["id"], "tool": r["tool"], "category": r["category"],
                  "symptom": r["symptom"][:300], "cause": (r["cause"] or "")[:200],
                  "remedy": (r["remedy"] or "")[:300], "resolved": bool(r["resolved"]),
                  "uses": int(r["uses"] or 0)} for r in rows]
    return {"ok": True, "query": query, "cases": cases}


def mark_used(case_id: int) -> Dict[str, Any]:
    with _conn() as conn:
        conn.execute("UPDATE cases SET uses = uses + 1 WHERE id = ?", (int(case_id),))
    return {"ok": True, "id": int(case_id)}


def stats() -> Dict[str, Any]:
    with _conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
        resolved = conn.execute("SELECT COUNT(*) FROM cases WHERE resolved=1").fetchone()[0]
        by_cat = dict(conn.execute(
            "SELECT category, COUNT(*) FROM cases GROUP BY category ORDER BY 2 DESC"))
    return {"ok": True, "db": str(DB_PATH), "cases": int(total),
            "resolved": int(resolved), "by_category": by_cat,
            "categories": [name for name, _ in _RULES] + ["unknown"]}
