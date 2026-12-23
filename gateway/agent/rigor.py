"""Recherche et rigueur (étape 6).

  * `record_research` enregistre un résultat avec **URL obligatoire**, date de
    source, statut vérifié/non vérifié et confiance. Deux URLs différentes sur
    le même sujet coexistent (conflits conservés), chacune avec sa source.
  * circuit de publication : `draft_create` → `draft_submit` (crée une
    approbation) → `draft_publish` (refuse sans approbation approuvée, quel que
    soit le mode). Le code ne permet pas de passer directement de `draft` à
    `published`.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from gateway.agent import store
from gateway.agent.memory import MemoryService, redact

_URL_RE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


class RigorService:
    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        memory: Optional[MemoryService] = None,
        shared_root: Optional[Path | str] = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        self.memory = memory or MemoryService(db_path=self.db_path, now_fn=now_fn)
        self.shared_root = Path(shared_root) if shared_root else Path("shared")
        self.now = now_fn
        store.init_schema(self.db_path)
        self._ensure_columns()

    def _conn(self):
        return store.connect(self.db_path)

    def _ensure_columns(self) -> None:
        conn = self._conn()
        try:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(drafts)").fetchall()}
            for name, ddl in (("approval_id", "TEXT NOT NULL DEFAULT ''"),
                              ("source_ref", "TEXT NOT NULL DEFAULT ''")):
                if name not in cols:
                    conn.execute(f"ALTER TABLE drafts ADD COLUMN {name} {ddl}")
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ recherche

    def record_research(
        self,
        text: str,
        url: str,
        mission_id: str = "",
        verified: bool = False,
        source_date: str = "",
        confidence: float = 0.5,
        tags: Optional[list] = None,
    ) -> dict:
        url = str(url or "").strip()
        if not url:
            raise ValueError("URL obligatoire : un résultat de recherche sans URL est refusé")
        if not _URL_RE.match(url):
            raise ValueError("URL invalide : http(s):// attendu")
        if not str(text or "").strip():
            raise ValueError("texte du résultat vide")
        tag_list = list(tags or []) + ["recherche", "verifie" if verified else "non-verifie"]
        result = self.memory.write_fact(
            text=text, source=url, mission_id=mission_id, source_url=url,
            source_date=source_date, confidence=confidence, tags=tag_list,
            verified=bool(verified))
        return {**result, "url": url, "verified": bool(verified),
                "source_date": source_date}

    def check_conflict(self, mission_id: str, query: str) -> list[dict]:
        """Renvoie tous les faits trouvés, sources multiples incluses."""
        return [f for f in self.memory.search(query, mission_id=mission_id or None, limit=30)
                if f.get("type") == "fact"]

    # ------------------------------------------------------------------ brouillons

    def create_draft(self, title: str, content: str, mission_id: str = "") -> dict:
        title = str(title or "").strip()
        if not title:
            raise ValueError("titre du brouillon obligatoire")
        did = f"d-{uuid.uuid4().hex[:10]}"
        now = self.now()
        conn = self._conn()
        try:
            conn.execute("INSERT INTO drafts(id, mission_id, title, content, status, "
                         "created, updated) VALUES (?,?,?,?,?,?,?)",
                         (did, mission_id, title, str(content), "draft", now, now))
            conn.commit()
        finally:
            conn.close()
        return self.get_draft(did) or {}

    def get_draft(self, draft_id: str) -> Optional[dict]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM drafts WHERE id=?", (str(draft_id),)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def list_drafts(self, mission_id: str = "", status: str = "") -> list[dict]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM drafts WHERE (? = '' OR mission_id = ?) "
                "AND (? = '' OR status = ?) ORDER BY updated DESC",
                (mission_id, mission_id, status, status)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def submit_draft(self, draft_id: str, reason: str = "") -> dict:
        draft = self.get_draft(draft_id)
        if not draft:
            raise ValueError("brouillon inconnu")
        if draft["status"] != "draft":
            raise ValueError(f"brouillon déjà soumis ({draft['status']})")
        aid = f"a-{uuid.uuid4().hex[:10]}"
        now = self.now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO approvals(id, mission_id, kind, action, risk, payload_json, "
                "status, reason, created) VALUES (?,?,?,?,?,?,?,?,?)",
                (aid, draft["mission_id"], "publication", f"publish_draft:{draft_id}",
                 "irreversible",
                 json.dumps({"draft_id": draft_id, "title": draft["title"]}, ensure_ascii=False),
                 "pending", redact(reason or "publication à valider"), now))
            conn.execute("UPDATE drafts SET status='pending_approval', approval_id=?, "
                         "updated=? WHERE id=?", (aid, now, draft_id))
            conn.commit()
        finally:
            conn.close()
        conn = self._conn()
        try:
            conn.execute("INSERT INTO audit(ts, mission_id, connector, action, risk, mode, "
                         "status, detail) VALUES (?,?,?,?,?,?,?,?)",
                         (now, draft["mission_id"], "publication", f"submit:{draft_id}",
                          "irreversible", "manuel", "pending_approval",
                          "brouillon soumis à validation"))
            conn.commit()
        finally:
            conn.close()
        return {**self.get_draft(draft_id), "approval_id": aid}

    def publish_draft(self, draft_id: str, approval_id: str = "") -> dict:
        draft = self.get_draft(draft_id)
        if not draft:
            raise ValueError("brouillon inconnu")
        if draft["status"] == "published":
            raise ValueError("brouillon déjà publié")
        if draft["status"] == "draft":
            raise ValueError("circuit invalide : soumettre le brouillon à validation d'abord")
        aid = str(approval_id or draft.get("approval_id") or "")
        if not aid:
            raise ValueError("aucune approbation associée : publication refusée")
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
        finally:
            conn.close()
        if not row:
            raise ValueError("approbation introuvable : publication refusée")
        if row["status"] != "approved":
            raise ValueError(f"publication refusée : approbation '{row['status']}' "
                             "(elle doit être approuvée)")
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", draft["title"]).strip("-").lower()[:50] or draft_id
        out_dir = self.shared_root / "publications"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{draft_id}-{slug}.md"
        path.write_text(f"# {draft['title']}\n\n{draft['content']}\n", encoding="utf-8")
        now = self.now()
        conn = self._conn()
        try:
            conn.execute("UPDATE drafts SET status='published', source_ref=?, updated=? "
                         "WHERE id=?", (str(path), now, draft_id))
            conn.execute("INSERT INTO audit(ts, mission_id, connector, action, risk, mode, "
                         "status, detail) VALUES (?,?,?,?,?,?,?,?)",
                         (now, draft["mission_id"], "publication", f"publish:{draft_id}",
                          "irreversible", "manuel", "ok", str(path)))
            conn.commit()
        finally:
            conn.close()
        try:
            self.memory.write_fact(
                f"Publication « {draft['title']} » ({draft_id}) après approbation {aid}.",
                source=f"draft:{draft_id}", mission_id=draft["mission_id"],
                confidence=0.8, tags=["publication", "verifie"], verified=True)
        except ValueError:
            pass
        return {**self.get_draft(draft_id), "path": str(path)}
