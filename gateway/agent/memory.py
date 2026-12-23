"""Mémoire à plusieurs niveaux de l'agent de longue durée.

Une seule façade (`MemoryService`) qui s'appuie sur SQLite (`agent.db`) :
  * travail      : état de session / point de reprise (après chaque outil) ;
  * épisodique   : journal append-only de toutes les actions ;
  * long terme   : faits sourcés, dédoublonnés, avec confiance et étiquettes ;
  * procédurale  : recettes d'outils rejouables ;
  * recherche    : FTS5 `unicode61 remove_diacritics 2` + normalisation arabe ;
  * compactage   : état court relu depuis la base, pas depuis le contexte.

Règles appliquées PAR LE CODE :
  * aucun fait sans `source` non vide (ValueError) ;
  * un fait identique avec la même source est dédoublonné ; deux sources
    différentes cohabitent (les conflits sont conservés) ;
  * les secrets sont masqués avant toute écriture (mémoire, journaux, FTS).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from gateway.agent import store

# --------------------------------------------------------------------------- #
# Secrets : rien de sensible n'est écrit en clair dans la mémoire.
# --------------------------------------------------------------------------- #

_SECRET_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}"), "***"),
    (re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._\-]{8,}"), r"\1\2***"),
    (re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
        r"token|secret|mot de passe|password|passwd|pwd|pin)(\s*[=:]\s*)([^\s\"']{4,})"),
        r"\1\2***"),
    (re.compile(r"(?i)(--?(?:password|token|api-key|secret))(\s+)(\S{4,})"), r"\1\2***"),
    (re.compile(r"(?i)(ssh-(?:rsa|ed25519)\s+)[A-Za-z0-9+/=]{20,}"), r"\1***"),
]


def redact(text: str) -> str:
    value = str(text or "")
    for pattern, replacement in _SECRET_RULES:
        value = pattern.sub(replacement, value)
    try:
        from gateway.agent import vault as _vault
        value = _vault.mask_text(value)
    except Exception:
        pass
    return value


# --------------------------------------------------------------------------- #
# Normalisation (français, anglais, arabe)
# --------------------------------------------------------------------------- #

_ARABIC_MAP = {
    # variantes de alif -> alif
    "\u0622": "\u0627", "\u0623": "\u0627", "\u0625": "\u0627", "\u0671": "\u0627",
    # ya / alif maqsura -> ya
    "\u0649": "\u064a",
    # ta marbuta -> ha (forme la plus tolérante à la recherche)
    "\u0629": "\u0647",
    # hamza sur waw/ya
    "\u0624": "\u0648", "\u0626": "\u064a",
    # tatweel
    "\u0640": "",
}
_ARABIC_DIACRITICS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def normalize(text: str) -> str:
    """Normalise pour l'indexation ET la requête (même fonction)."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = value.translate(_ARABIC_DIGITS)
    for src, dst in _ARABIC_MAP.items():
        value = value.replace(src, dst)
    value = _ARABIC_DIACRITICS.sub("", value)
    # Latin : minuscules + suppression des accents.
    value = value.lower()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    # Tout ce qui n'est ni lettre ni chiffre devient un espace.
    value = "".join(ch if (ch.isalnum() or ch.isspace()) else " " for ch in value)
    return " ".join(value.split())


def _tokens(text: str) -> list[str]:
    return [t for t in normalize(text).split() if len(t) >= 2]


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


class MemoryService:
    """Façade unique ; toutes les méthodes sont sûres à appeler sans LLM."""

    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        backup_dir: Optional[Path | str] = None,
        now_fn: Callable[[], float] = time.time,
        backup_keep: int = 7,
        fts_enabled: Optional[bool] = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        default_backup = Path(os.getenv("AGENT_BACKUP_DIR", str(self.db_path.parent / "backups")))
        self.backup_dir = Path(backup_dir) if backup_dir else default_backup
        self.now = now_fn
        self.backup_keep = max(1, int(backup_keep))
        self.fts_enabled = store.init_schema(self.db_path) if fts_enabled is None else fts_enabled
        if fts_enabled is not None:
            store.init_schema(self.db_path)
        self._ensure_columns()
        self._ensure_user_profile_table()

    def _ensure_columns(self) -> None:
        conn = self._conn()
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(memory_facts)").fetchall()}
            if "source_date" not in cols:
                conn.execute("ALTER TABLE memory_facts ADD COLUMN source_date TEXT NOT NULL DEFAULT ''")
                conn.commit()
        finally:
            conn.close()

    def _ensure_user_profile_table(self) -> None:
        """S'assurer que la table user_profiles existe (called during init)."""
        conn = self._conn()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_profiles (
                    user_id TEXT PRIMARY KEY,
                    preferred_voice TEXT,
                    preferred_format TEXT,
                    auto_publish INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL,
                    updated REAL NOT NULL
                )
            """)
            conn.commit()
        finally:
            conn.close()

    def write_user_profile(
        self,
        user_id: str,
        preferred_voice: Optional[str] = None,
        preferred_format: Optional[str] = None,
        auto_publish: Optional[bool] = None,
    ) -> dict:
        """Écrire ou mettre à jour les préférences utilisateur."""
        now = self.now()
        conn = self._conn()
        try:
            # Vérifier si un profil existe déjà
            existing = conn.execute(
                "SELECT * FROM user_profiles WHERE user_id=?", (str(user_id),)).fetchone()
            if existing:
                # Mise à jour partielle : seuls les champs fournis sont mis à jour
                updates = []
                params = []
                if preferred_voice is not None:
                    updates.append("preferred_voice=?")
                    params.append(preferred_voice)
                if preferred_format is not None:
                    updates.append("preferred_format=?")
                    params.append(preferred_format)
                if auto_publish is not None:
                    updates.append("auto_publish=?")
                    params.append(1 if auto_publish else 0)
                updates.append("updated=?")
                params.append(now)
                params.append(str(user_id))
                conn.execute(
                    f"UPDATE user_profiles SET {', '.join(updates)} WHERE user_id=?",
                    params)
            else:
                # Création nouvelle
                conn.execute(
                    "INSERT INTO user_profiles(user_id, preferred_voice, preferred_format, auto_publish, created, updated) "
                    "VALUES (?,?,?,?,?,?)",
                    (str(user_id), preferred_voice, preferred_format, 1 if auto_publish else 0, now, now))
            conn.commit()
            return self.get_user_profile(user_id)
        finally:
            conn.close()

    def get_user_profile(self, user_id: str) -> dict:
        """Récupérer les préférences utilisateur."""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM user_profiles WHERE user_id=?", (str(user_id),)).fetchone()
            if not row:
                # Retourner des défauts
                return {
                    "user_id": str(user_id),
                    "preferred_voice": None,
                    "preferred_format": None,
                    "auto_publish": 0,
                    "created": 0,
                    "updated": 0,
                }
            return {
                "user_id": row["user_id"],
                "preferred_voice": row["preferred_voice"],
                "preferred_format": row["preferred_format"],
                "auto_publish": bool(row["auto_publish"]),
                "created": row["created"],
                "updated": row["updated"],
            }
        finally:
            conn.close()

    # ------------------------------------------------------------- connexion

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    # ------------------------------------------------------------- long terme

    def write_fact(
        self,
        text: str,
        source: str,
        mission_id: str = "",
        source_url: str = "",
        source_date: str = "",
        confidence: float = 0.5,
        tags: Optional[Iterable[str] | str] = None,
        verified: bool = False,
    ) -> dict:
        """Écrit un fait sourcé. Refuse sans source (règle appliquée par le code)."""
        clean_text = redact(str(text or "").strip())
        clean_source = redact(str(source or "").strip())
        if not clean_text:
            raise ValueError("fait vide : texte requis")
        if not clean_source:
            raise ValueError("source obligatoire : un fait sans source est refuse")
        norm = normalize(clean_text)
        if not norm:
            raise ValueError("fait inutilisable après normalisation")
        if isinstance(tags, str):
            tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        else:
            tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
        try:
            conf = min(1.0, max(0.0, float(confidence)))
        except (TypeError, ValueError):
            conf = 0.5
        digest = hashlib.sha256((norm + "\x1f" + clean_source).encode("utf-8")).hexdigest()
        now = self.now()
        conn = self._conn()
        try:
            existing = conn.execute(
                "SELECT id FROM memory_facts WHERE hash=?", (digest,)).fetchone()
            if existing:
                # Même texte + même source : on renforce la confiance, on ne duplique pas.
                conn.execute("UPDATE memory_facts SET confidence=MAX(confidence, ?), "
                             "verified=MAX(verified, ?) WHERE id=?",
                             (conf, 1 if verified else 0, existing["id"]))
                conn.commit()
                return {"id": int(existing["id"]), "deduplicated": True}
            cur = conn.execute(
                "INSERT INTO memory_facts(mission_id, text, norm_text, source, source_url, "
                "source_date, confidence, tags, verified, created, hash) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (str(mission_id), clean_text, norm, clean_source, redact(source_url),
                 redact(source_date), conf, ",".join(tag_list), 1 if verified else 0,
                 now, digest))
            fact_id = int(cur.lastrowid)
            self._fts_add(conn, norm + " " + normalize(" ".join(tag_list)),
                          str(mission_id), "fact", str(fact_id))
            conn.commit()
            return {"id": fact_id, "deduplicated": False}
        finally:
            conn.close()

    def search(self, query: str, mission_id: Optional[str] = None, limit: int = 8) -> list[dict]:
        """Recherche plein texte (FTS5) avec repli LIKE ; renvoie les sources."""
        q = str(query or "").strip()
        limit = max(1, min(int(limit or 8), 50))
        if not q:
            return self.recent(mission_id=mission_id, limit=limit)
        norm_tokens = _tokens(q)
        conn = self._conn()
        try:
            results: list[dict] = []
            if self.fts_enabled and norm_tokens:
                match = " OR ".join(f"{t}*" for t in norm_tokens)
                try:
                    rows = conn.execute(
                        "SELECT ref_type, ref_id, bm25(memory_fts) AS score "
                        "FROM memory_fts WHERE memory_fts MATCH ? ORDER BY score LIMIT ?",
                        (match, limit * 4)).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                for row in rows:
                    item = self._load_ref(conn, str(row["ref_type"]), str(row["ref_id"]))
                    if item and (not mission_id or item.get("mission_id") in ("", mission_id)):
                        item["score"] = round(float(row["score"]), 4)
                        results.append(item)
            if len(results) < limit:
                like = "%" + " ".join(norm_tokens or [normalize(q)]) + "%"
                rows = conn.execute(
                    "SELECT * FROM memory_facts WHERE norm_text LIKE ? "
                    "AND (? = '' OR mission_id = ? OR mission_id = '') "
                    "ORDER BY created DESC LIMIT ?",
                    (like, str(mission_id or ""), str(mission_id or ""), limit)).fetchall()
                for row in rows:
                    if not any(r["type"] == "fact" and r["id"] == row["id"] for r in results):
                        results.append(self._fact_row(row))
            # Dédoublonne en gardant l'ordre de pertinence.
            seen: set[tuple] = set()
            unique: list[dict] = []
            for item in results:
                key = (item.get("type"), item.get("id"))
                if key not in seen:
                    seen.add(key)
                    unique.append(item)
            return unique[:limit]
        finally:
            conn.close()

    def recent(self, mission_id: Optional[str] = None, limit: int = 20,
               kind: Optional[str] = None) -> list[dict]:
        limit = max(1, min(int(limit or 20), 200))
        conn = self._conn()
        try:
            facts = conn.execute(
                "SELECT * FROM memory_facts WHERE (? = '' OR mission_id = ? OR mission_id = '') "
                "ORDER BY created DESC LIMIT ?",
                (str(mission_id or ""), str(mission_id or ""), limit)).fetchall()
            sql = ("SELECT * FROM memory_episodic WHERE (? = '' OR mission_id = ? OR mission_id = '') ")
            params: list[Any] = [str(mission_id or ""), str(mission_id or "")]
            if kind:
                sql += "AND kind = ? "
                params.append(kind)
            sql += "ORDER BY ts DESC LIMIT ?"
            params.append(limit)
            episodes = conn.execute(sql, params).fetchall()
            items = [self._fact_row(r) for r in facts]
            items += [self._episode_row(r) for r in episodes]
            items.sort(key=lambda i: float(i.get("created") or i.get("ts") or 0), reverse=True)
            return items[:limit]
        finally:
            conn.close()

    # ------------------------------------------------------------- épisodique

    def record_episode(
        self,
        mission_id: str,
        kind: str,
        tool: str = "",
        args: Optional[dict] = None,
        result: str = "",
        duration: float = 0.0,
        cost: float = 0.0,
        source: str = "",
    ) -> int:
        now = self.now()
        clean_result = redact(str(result or ""))
        clean_args = redact(json.dumps(args or {}, ensure_ascii=False))
        conn = self._conn()
        try:
            cur = conn.execute(
                "INSERT INTO memory_episodic(mission_id, ts, kind, tool, args, result, "
                "duration, cost, source) VALUES (?,?,?,?,?,?,?,?,?)",
                (str(mission_id), now, str(kind), str(tool), clean_args,
                 clean_result[:8000], float(duration), float(cost), redact(source)))
            eid = int(cur.lastrowid)
            self._fts_add(conn, normalize(f"{tool} {clean_result}"),
                          str(mission_id), "episodic", str(eid))
            conn.commit()
            return eid
        finally:
            conn.close()

    # ------------------------------------------------------------- travail

    def checkpoint(self, scope: str, state: dict) -> None:
        payload = redact(json.dumps(state or {}, ensure_ascii=False))
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO memory_working(scope, state_json, updated) VALUES (?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET state_json=excluded.state_json, "
                "updated=excluded.updated",
                (str(scope), payload, self.now()))
            conn.commit()
        finally:
            conn.close()

    def get_working(self, scope: str) -> dict:
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT state_json, updated FROM memory_working WHERE scope=?",
                (str(scope),)).fetchone()
            if not row:
                return {}
            data = json.loads(row["state_json"] or "{}")
            data["_updated"] = row["updated"]
            return data
        finally:
            conn.close()

    def compact(self, scope: str, max_lines: int = 25) -> str:
        """État court à relire au lieu de l'historique complet du contexte."""
        state = self.get_working(scope)
        lines: list[str] = ["ÉTAT COMPACTÉ (relu depuis agent.db)"]
        objective = state.get("objective") or state.get("goal")
        if objective:
            lines.append(f"Objectif : {objective}")
        if state.get("plan"):
            lines.append(f"Plan : {state['plan']}")
        tasks = state.get("tasks") or []
        if isinstance(tasks, list) and tasks:
            done = [t for t in tasks if isinstance(t, dict) and t.get("status") == "done"]
            doing = [t for t in tasks if isinstance(t, dict) and t.get("status") in ("doing", "todo")]
            lines.append(f"Tâches : {len(done)} faites, {len(doing)} restantes")
            for t in doing[:5]:
                lines.append(f"- à faire : {t.get('title') or t.get('text') or t}")
        if state.get("decisions"):
            lines.append("Décisions : " + "; ".join(map(str, state["decisions"][-5:])))
        if state.get("files"):
            lines.append("Fichiers : " + ", ".join(map(str, state["files"][-5:])))
        facts = self.recent(mission_id=scope, limit=6)
        if facts:
            lines.append("Mémoire récente :")
            for f in facts[:5]:
                lines.append(f"- {str(f.get('text') or f.get('tool') or '')[:160]}")
        return "\n".join(lines[:max_lines])

    # ------------------------------------------------------------- consolidation

    def consolidate(self, mission_id: str = "", older_than_days: float = 7.0) -> list[dict]:
        """Condense les vieux journaux en leçons courtes, sans perdre la source."""
        cutoff = self.now() - max(0.0, float(older_than_days)) * 86400.0
        conn = self._conn()
        created: list[dict] = []
        try:
            rows = conn.execute(
                "SELECT mission_id, tool, COUNT(*) AS n, "
                "SUM(CASE WHEN result LIKE 'Erreur%' THEN 0 ELSE 1 END) AS ok, "
                "AVG(duration) AS avg_dur, MIN(ts) AS first_ts, MAX(ts) AS last_ts "
                "FROM memory_episodic WHERE consolidated=0 AND ts < ? "
                "AND (? = '' OR mission_id = ?) "
                "GROUP BY mission_id, tool HAVING COUNT(*) >= 2",
                (cutoff, str(mission_id or ""), str(mission_id or ""))).fetchall()
            for row in rows:
                mid = str(row["mission_id"] or "")
                tool = str(row["tool"] or "outil")
                text = (f"Leçon consolidée : {row['n']} appels à {tool} entre "
                        f"{_date(row['first_ts'])} et {_date(row['last_ts'])}, "
                        f"{row['ok']} succès, durée moyenne {round(float(row['avg_dur'] or 0), 1)} s.")
                try:
                    fact = self.write_fact(
                        text, source=f"journal-episodique:{_date(row['first_ts'])}..{_date(row['last_ts'])}",
                        mission_id=mid, confidence=0.6, tags=["lecon", tool], verified=True)
                    created.append({"text": text, "fact": fact})
                except ValueError:
                    continue
            conn.execute(
                "UPDATE memory_episodic SET consolidated=1 WHERE consolidated=0 AND ts < ? "
                "AND (? = '' OR mission_id = ?)",
                (cutoff, str(mission_id or ""), str(mission_id or "")))
            conn.commit()
            return created
        finally:
            conn.close()

    # ------------------------------------------------------------- procédural

    def save_playbook(self, name: str, steps: list[dict], description: str = "",
                      allowed_tools: Optional[set[str]] = None) -> dict:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("nom de recette requis")
        if not isinstance(steps, list) or not steps:
            raise ValueError("une recette doit contenir au moins une étape")
        normalized: list[dict] = []
        for i, step in enumerate(steps, 1):
            if not isinstance(step, dict) or not step.get("tool"):
                raise ValueError(f"étape {i} invalide : 'tool' requis")
            tool = str(step["tool"]).strip()
            if allowed_tools is not None and tool not in allowed_tools:
                raise ValueError(f"étape {i} : outil inconnu '{tool}'")
            args = step.get("args") if isinstance(step.get("args"), dict) else {}
            normalized.append({"tool": tool, "args": args})
        now = self.now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO playbooks(name, steps_json, description, created, updated) "
                "VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "steps_json=excluded.steps_json, description=excluded.description, "
                "updated=excluded.updated",
                (clean_name, json.dumps(normalized, ensure_ascii=False),
                 redact(description), now, now))
            conn.commit()
            return {"name": clean_name, "steps": len(normalized)}
        finally:
            conn.close()

    def get_playbook(self, name: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM playbooks WHERE name=?", (str(name),)).fetchone()
            if not row:
                return None
            return {"name": row["name"], "steps": json.loads(row["steps_json"] or "[]"),
                    "description": row["description"], "success_count": row["success_count"]}
        finally:
            conn.close()

    def playbook_success(self, name: str) -> None:
        conn = self._conn()
        try:
            conn.execute("UPDATE playbooks SET success_count=success_count+1, updated=? "
                         "WHERE name=?", (self.now(), str(name)))
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------- intégrité

    def integrity_check(self) -> tuple[bool, str]:
        return store.quick_check(self.db_path)

    # ------------------------------------------------------------- runs d'agent

    def save_agent_run(self, run: dict) -> None:
        """Upsert d'un run d'orchestrateur (survit au redémarrage de la gateway)."""
        run_id = str((run or {}).get("run_id") or "").strip()
        if not run_id:
            return
        tasks = (run or {}).get("tasks") or []
        payload = redact(json.dumps(tasks, ensure_ascii=False))
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO agent_runs(run_id, goal, mode, state, tasks_json, "
                "current_task, iteration, output, last_error, started_at, updated_at, "
                "finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(run_id) DO UPDATE SET goal=excluded.goal, mode=excluded.mode, "
                "state=excluded.state, tasks_json=excluded.tasks_json, "
                "current_task=excluded.current_task, iteration=excluded.iteration, "
                "output=excluded.output, last_error=excluded.last_error, "
                "started_at=excluded.started_at, updated_at=excluded.updated_at, "
                "finished_at=excluded.finished_at",
                (run_id, redact(str(run.get("goal") or ""))[:4000],
                 str(run.get("mode") or "semi"), str(run.get("state") or "idle"),
                 payload[:200000], int(run.get("current_task") or -1),
                 int(run.get("iteration") or 0), redact(str(run.get("output") or ""))[-8000:],
                 redact(str(run.get("last_error") or ""))[:2000],
                 float(run.get("started_at") or 0), self.now(),
                 float(run.get("finished_at") or 0)))
            conn.commit()
        finally:
            conn.close()

    def load_latest_agent_run(self) -> dict:
        """Dernier run interrompu (planning/running/paused), sinon {}."""
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT * FROM agent_runs WHERE state IN ('planning','running','paused') "
                "AND tasks_json != '[]' ORDER BY updated_at DESC LIMIT 1").fetchone()
        finally:
            conn.close()
        if not row:
            return {}
        data = dict(row)
        try:
            data["tasks"] = json.loads(data.pop("tasks_json") or "[]")
        except (ValueError, TypeError):
            data["tasks"] = []
        return data

    def get_agent_run(self, run_id: str) -> dict:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM agent_runs WHERE run_id=?",
                               (str(run_id),)).fetchone()
        finally:
            conn.close()
        if not row:
            return {}
        data = dict(row)
        try:
            data["tasks"] = json.loads(data.pop("tasks_json") or "[]")
        except (ValueError, TypeError):
            data["tasks"] = []
        return data

    def list_agent_runs(self, limit: int = 20) -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT run_id, goal, state, mode, started_at, updated_at, finished_at "
                "FROM agent_runs ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------- sauvegardes

    @staticmethod
    def verify_backup(path: Path | str) -> tuple[bool, str]:
        """Vérifie qu'une sauvegarde est lisible et contient les tables clés.

        Une copie tronquée ou prise pendant une écriture ne doit JAMAIS être
        considérée comme valide : quick_check + tables minimales, en lecture seule.
        """
        p = Path(path)
        if not p.is_file() or p.stat().st_size <= 0:
            return False, "fichier absent ou vide"
        try:
            uri = p.resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                row = conn.execute("PRAGMA quick_check").fetchone()
                detail = str(row[0]) if row else "aucun résultat"
                if detail.lower() != "ok":
                    return False, f"quick_check={detail[:160]}"
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                # Tables indispensables au cœur (missions + mémoire). Les
                # anciennes sauvegardes peuvent précéder agent_runs : on les
                # accepte, mais on le signale pour ne pas faire croire à une
                # restauration identique au schéma courant.
                required = {"missions", "tasks", "memory_facts"}
                missing = sorted(required - tables)
                if missing:
                    return False, f"tables manquantes : {', '.join(missing)}"
                if "agent_runs" not in tables:
                    return True, "ok (ancien schéma, sans agent_runs)"
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"[:200]
        return True, "ok"

    def backup_now(self) -> Path:
        """Copie cohérente de agent.db, VÉRIFIÉE avant d'être conservée."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        # Microsecondes : deux sauvegardes rapprochées ne s'écrasent jamais.
        stamp = datetime.fromtimestamp(self.now()).strftime("%Y%m%d-%H%M%S-%f")
        dest = self.backup_dir / f"agent-{stamp}.db"
        src = self._conn()
        try:
            out = sqlite3.connect(str(dest))
            try:
                src.backup(out)
                out.commit()
            finally:
                out.close()
        finally:
            src.close()
        ok, detail = self.verify_backup(dest)
        if not ok:
            try:
                dest.unlink()
            except OSError:
                pass
            raise RuntimeError(f"sauvegarde invalide supprimée : {detail}")
        self._rotate_backups()
        return dest

    def list_backups(self, verify: bool = True) -> list[dict]:
        """Sauvegardes présentes, de la plus récente à la plus ancienne."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        out: list[dict] = []
        for p in sorted(self.backup_dir.glob("agent-*.db"), key=lambda x: x.name, reverse=True):
            try:
                st = p.stat()
            except OSError:
                continue
            item = {"name": p.name, "path": str(p), "size": st.st_size,
                    "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")}
            if verify:
                ok, detail = self.verify_backup(p)
                item["ok"] = ok
                item["detail"] = detail
            out.append(item)
        return out

    def _rotate_backups(self) -> None:
        files = sorted(self.backup_dir.glob("agent-*.db"), key=lambda p: p.name, reverse=True)
        for old in files[self.backup_keep:]:
            try:
                old.unlink()
            except OSError:
                pass

    def restore_drill(self) -> dict:
        """Preuve de restauration : copie la dernière sauvegarde valide dans un
        dossier temporaire, la rouvre et compte les objets. La base LIVE n'est
        jamais touchée ; aucun fichier de sauvegarde n'est modifié.
        """
        items = [b for b in self.list_backups(verify=True) if b.get("ok")]
        if not items:
            return {"ok": False, "error": "aucune sauvegarde valide"}
        latest = items[0]
        src = Path(latest["path"])
        import shutil
        import tempfile
        try:
            with tempfile.TemporaryDirectory(prefix="agent-restore-") as td:
                dst = Path(td) / "agent-restaure.db"
                shutil.copy2(src, dst)
                ok, detail = self.verify_backup(dst)
                if not ok:
                    return {"ok": False, "backup": latest["name"], "error": detail}
                conn = sqlite3.connect(str(dst))
                try:
                    counts = {}
                    for table in ("missions", "tasks", "memory_facts", "agent_runs"):
                        try:
                            counts[table] = int(conn.execute(
                                f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                        except sqlite3.Error:
                            counts[table] = None
                finally:
                    conn.close()
            return {"ok": True, "backup": latest["name"], "detail": detail, **counts}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "backup": latest["name"],
                    "error": f"{type(exc).__name__}: {exc}"[:200]}

    def ensure_daily_backup(self) -> Optional[Path]:
        conn = self._conn()
        try:
            last = store.get_state(conn, "last_backup_day", "")
        finally:
            conn.close()
        today = _day(self.now())
        if last == today:
            return None
        dest = self.backup_now()
        conn = self._conn()
        try:
            store.set_state(conn, "last_backup_day", today)
            conn.commit()
        finally:
            conn.close()
        return dest

    # ------------------------------------------------------------- interne

    def _fts_add(self, conn: sqlite3.Connection, norm_content: str,
                 mission_id: str, ref_type: str, ref_id: str) -> None:
        if not self.fts_enabled:
            return
        try:
            conn.execute(
                "INSERT INTO memory_fts(content, mission_id, ref_type, ref_id) VALUES (?,?,?,?)",
                (norm_content[:20000], mission_id, ref_type, ref_id))
        except sqlite3.OperationalError:
            self.fts_enabled = False

    def _load_ref(self, conn: sqlite3.Connection, ref_type: str, ref_id: str) -> Optional[dict]:
        try:
            if ref_type == "fact":
                row = conn.execute("SELECT * FROM memory_facts WHERE id=?", (int(ref_id),)).fetchone()
                return self._fact_row(row) if row else None
            row = conn.execute("SELECT * FROM memory_episodic WHERE id=?", (int(ref_id),)).fetchone()
            return self._episode_row(row) if row else None
        except (ValueError, sqlite3.Error):
            return None

    def _fact_row(self, row: sqlite3.Row) -> dict:
        return {
            "type": "fact", "id": row["id"], "mission_id": row["mission_id"],
            "text": row["text"], "source": row["source"], "source_url": row["source_url"],
            "source_date": row["source_date"], "confidence": row["confidence"], "tags": row["tags"], "verified": bool(row["verified"]),
            "created": row["created"],
        }

    def _episode_row(self, row: sqlite3.Row) -> dict:
        return {
            "type": "episode", "id": row["id"], "mission_id": row["mission_id"],
            "ts": row["ts"], "kind": row["kind"], "tool": row["tool"], "args": row["args"],
            "text": row["result"], "duration": row["duration"], "cost": row["cost"],
            "source": row["source"], "created": row["ts"],
        }
