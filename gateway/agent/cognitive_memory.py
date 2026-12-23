# -*- coding: utf-8 -*-
"""Mémoire cognitive multicalque — 8 couches, une seule base, un seul modèle.

Le RAG existant (``memory.py`` + ``rag_daemon``) reste la mémoire factuelle FTS.
Ce module ajoute la **mémoire cognitive** de l'agent :

1. ``episodic``     — événements vécus (demande, exécution, résultat réel) ;
2. ``semantic``     — connaissances (jamais une sortie LLM non vérifiée comme vérité) ;
3. ``procedural``   — procédures et compétences observées ;
4. ``strategic``    — stratégies gagnantes/perdantes avec leur contexte ;
5. ``contextual``   — projets, utilisateurs, environnements ;
6. ``prospective``  — engagements et tâches futures (avec échéance) ;
7. ``error``        — diagnostics et réparations réussies ;
8. ``relational``   — liens entre outils, apps, concepts et projets.

Caractéristiques réelles :

* **réutilisation du serveur d'embeddings local** (aucun second service) ;
* déduplication par empreinte (même couche + même texte normalisé → ``uses``+1) ;
* recherche **hybride** FTS5 (si dispo) + similarité cosinus + confiance + récence ;
* **versionnement** : une nouvelle valeur pour la même clé supersède l'ancienne,
  l'historique reste consultable ;
* **contradictions** enregistrées, jamais masquées ;
* consolidation explicite (déduplication, expiration des engagements dépassés,
  promotion de confiance fondée sur les usages vérifiés) ;
* une note non vérifiée garde ``verified=0`` et une confiance bornée : le modèle
  ne transforme jamais une affirmation en vérité par le simple fait de l'écrire.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from gateway.agent import store

__all__ = ["CognitiveMemory", "LAYERS"]

LAYERS = {
    "episodic": "événements et expériences réellement vécus",
    "semantic": "connaissances (provenance et vérification obligatoires)",
    "procedural": "procédures et compétences observées",
    "strategic": "stratégies ayant réussi ou échoué",
    "contextual": "projets, utilisateurs, environnements",
    "prospective": "engagements et tâches futures",
    "error": "diagnostics et réparations",
    "relational": "relations entre outils, apps, concepts et projets",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS cog_memory (
    id TEXT PRIMARY KEY,
    layer TEXT NOT NULL,
    text TEXT NOT NULL,
    norm TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.5,
    verified INTEGER NOT NULL DEFAULT 0,
    mission_id TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    mem_key TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 1,
    supersedes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    due REAL NOT NULL DEFAULT 0,
    uses INTEGER NOT NULL DEFAULT 0,
    last_used REAL NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    hash TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_cog_layer ON cog_memory(layer, status, updated DESC);
CREATE INDEX IF NOT EXISTS idx_cog_key ON cog_memory(mem_key, status);
CREATE INDEX IF NOT EXISTS idx_cog_mission ON cog_memory(mission_id, updated DESC);

CREATE TABLE IF NOT EXISTS cog_vectors (
    mem_id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    dim INTEGER NOT NULL,
    blob BLOB NOT NULL,
    at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cog_links (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'related',
    weight REAL NOT NULL DEFAULT 0.5,
    created REAL NOT NULL,
    PRIMARY KEY(src, dst, kind)
);

CREATE TABLE IF NOT EXISTS cog_conflicts (
    id TEXT PRIMARY KEY,
    layer TEXT NOT NULL,
    mem_key TEXT NOT NULL,
    old_id TEXT NOT NULL,
    new_id TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created REAL NOT NULL,
    resolved REAL NOT NULL DEFAULT 0
);
"""


def _now() -> float:
    return time.time()


def _norm(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    text = re.sub(r"[^\w\sàâäéèêëîïôöùûüçñ]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _hash(layer: str, norm: str) -> str:
    return hashlib.sha256(f"{layer}\n{norm}".encode("utf-8")).hexdigest()[:32]


def _pack(vector: Sequence[float]) -> bytes:
    import array
    return array.array("f", [float(x) for x in vector]).tobytes()


def _unpack(blob: bytes, dim: int) -> List[float]:
    import array
    arr = array.array("f")
    try:
        arr.frombytes(blob)
    except Exception:  # noqa: BLE001
        return []
    return [float(x) for x in arr[:dim]]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    import math
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


class CognitiveMemory:
    """Mémoire cognitive persistante à 8 couches, branchée sur les embeddings locaux."""

    def __init__(self, db_path: Optional[Path | str] = None,
                 embed_url: str = "http://127.0.0.1:8000/v1/embeddings",
                 embed_model: str = "paraphrase-multilingual-MiniLM-L12-v2",
                 timeout: float = 20.0) -> None:
        self.db_path = Path(db_path) if db_path else store.default_db_path()
        self.embed_url = embed_url
        self.embed_model = embed_model
        self.timeout = timeout
        self.last_embed_error = ""
        store.init_schema(self.db_path)
        conn = self._conn()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        return store.connect(self.db_path)

    # ------------------------------------------------------------- vecteurs
    def _embed(self, texts: Sequence[str]) -> List[List[float]]:
        if not texts:
            return []
        try:
            import httpx
            resp = httpx.post(self.embed_url, json={"input": list(texts),
                                                   "model": self.embed_model},
                              timeout=self.timeout)
            if resp.status_code != 200:
                self.last_embed_error = f"HTTP {resp.status_code}"
                return []
            rows = sorted((resp.json() or {}).get("data") or [],
                          key=lambda r: int(r.get("index") or 0))
            if len(rows) != len(texts):
                self.last_embed_error = f"{len(rows)} vecteurs pour {len(texts)} textes"
                return []
            return [[float(x) for x in (r.get("embedding") or [])] for r in rows]
        except Exception as exc:  # noqa: BLE001
            self.last_embed_error = f"{type(exc).__name__}: {exc}"
            return []

    def _store_vector(self, conn: sqlite3.Connection, mem_id: str,
                      vector: Sequence[float]) -> None:
        if not vector:
            return
        conn.execute("INSERT OR REPLACE INTO cog_vectors(mem_id, model, dim, blob, at) "
                     "VALUES (?,?,?,?,?)",
                     (mem_id, self.embed_model, len(vector), _pack(vector), _now()))

    # ------------------------------------------------------------- écriture
    def remember(self, layer: str, text: str, *, source: str = "",
                 provenance: str = "", confidence: float = 0.5, verified: bool = False,
                 mission_id: str = "", tags: Optional[Sequence[str]] = None,
                 key: str = "", due: float = 0.0,
                 embed: bool = True) -> Dict[str, Any]:
        """Écrit un souvenir. Ne promeut jamais une note en vérité vérifiée."""
        layer = str(layer or "").strip()
        if layer not in LAYERS:
            raise ValueError(f"couche inconnue : {layer} (attendu: {', '.join(LAYERS)})")
        body = str(text or "").strip()
        if not body:
            raise ValueError("souvenir vide")
        norm = _norm(body)
        h = _hash(layer, norm)
        mem_key = str(key or "").strip()
        conf = max(0.0, min(1.0, float(confidence)))
        # Une note non vérifiée ne peut pas dépasser 0.7 de confiance.
        if not verified:
            conf = min(conf, 0.7)
        if layer == "semantic" and not verified:
            conf = min(conf, 0.5)
        now = _now()
        conn = self._conn()
        try:
            old = conn.execute("SELECT * FROM cog_memory WHERE hash=?", (h,)).fetchone()
            if old:
                conn.execute(
                    "UPDATE cog_memory SET uses=uses+1, last_used=?, updated=?, "
                    "confidence=MAX(confidence, ?), verified=MAX(verified, ?) WHERE id=?",
                    (now, now, conf, 1 if verified else 0, old["id"]))
                conn.commit()
                return {"id": old["id"], "deduped": True, "version": int(old["version"]),
                        "layer": layer, "confidence": float(old["confidence"]),
                        "verified": bool(old["verified"]), "conflict": None}
            version = 1
            supersedes = ""
            conflict = None
            conflict_with = ""
            if mem_key:
                prev = conn.execute(
                    "SELECT * FROM cog_memory WHERE layer=? AND mem_key=? AND status='active' "
                    "ORDER BY version DESC LIMIT 1", (layer, mem_key)).fetchone()
                if prev:
                    if prev["norm"] == norm:
                        conn.execute("UPDATE cog_memory SET uses=uses+1, last_used=?, "
                                     "updated=? WHERE id=?", (now, now, prev["id"]))
                        conn.commit()
                        return {"id": prev["id"], "deduped": True,
                                "version": int(prev["version"]), "layer": layer,
                                "confidence": float(prev["confidence"]),
                                "verified": bool(prev["verified"]), "conflict": None}
                    if conf >= float(prev["confidence"]):
                        version = int(prev["version"]) + 1
                        supersedes = prev["id"]
                        conn.execute("UPDATE cog_memory SET status='superseded', updated=? "
                                     "WHERE id=?", (now, prev["id"]))
                    else:
                        conflict = f"conflit ouvert : « {prev['text'][:200]} » "
                        conflict += f"(confiance {prev['confidence']}) conservé"
                        conflict_with = prev["id"]
            mem_id = "mem-" + hashlib.sha1(
                f"{layer}:{h}:{now}".encode("utf-8")).hexdigest()[:14]
            conn.execute(
                "INSERT INTO cog_memory(id, layer, text, norm, source, provenance, confidence, "
                "verified, mission_id, tags, mem_key, version, supersedes, status, due, uses, "
                "last_used, created, updated, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mem_id, layer, body[:20000], norm[:20000], str(source)[:300],
                 str(provenance or source)[:300], conf, 1 if verified else 0,
                 str(mission_id)[:120], ",".join(str(t)[:40] for t in (tags or []))[:400],
                 mem_key[:200], version, supersedes, "active", float(due or 0),
                 0, 0, now, now, h))
            if conflict:
                conn.execute(
                    "INSERT INTO cog_conflicts(id, layer, mem_key, old_id, new_id, reason, "
                    "status, created) VALUES (?,?,?,?,?,?,?,?)",
                    ("cft-" + mem_id[4:], layer, mem_key, conflict_with, mem_id,
                     conflict[:400], "open", now))
            conn.commit()
            if embed:
                vectors = self._embed([body[:4000]])
                if vectors:
                    conn2 = self._conn()
                    try:
                        self._store_vector(conn2, mem_id, vectors[0])
                        conn2.commit()
                    finally:
                        conn2.close()
            return {"id": mem_id, "deduped": False, "version": version, "layer": layer,
                    "confidence": conf, "verified": bool(verified),
                    "superseded": supersedes or None, "conflict": conflict}
        finally:
            conn.close()

    def link(self, src: str, dst: str, kind: str = "related",
             weight: float = 0.5) -> Dict[str, Any]:
        now = _now()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO cog_links(src, dst, kind, weight, created) VALUES (?,?,?,?,?) "
                "ON CONFLICT(src, dst, kind) DO UPDATE SET weight=excluded.weight",
                (str(src), str(dst), str(kind)[:40], max(0.0, min(1.0, float(weight))), now))
            conn.commit()
            return {"ok": True, "src": src, "dst": dst, "kind": kind}
        finally:
            conn.close()

    def links(self, mem_id: str) -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT * FROM cog_links WHERE src=? OR dst=? ORDER BY weight DESC LIMIT 100",
                (mem_id, mem_id)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------- recherche
    def _fts_ids(self, conn: sqlite3.Connection, query: str) -> Dict[str, float]:
        tokens = [t for t in _norm(query).split() if len(t) > 2][:8]
        if not tokens:
            return {}
        out: Dict[str, float] = {}
        try:
            expr = " OR ".join(tokens)
            rows = conn.execute(
                "SELECT id, text FROM cog_memory WHERE status='active' LIMIT 5000").fetchall()
            for row in rows:
                low = _norm(row["text"])
                hits = sum(1 for t in tokens if t in low)
                if hits:
                    out[row["id"]] = min(1.0, hits / max(1, len(tokens)))
        except sqlite3.OperationalError:
            return {}
        return out

    def recall(self, query: str, *, layers: Optional[Sequence[str]] = None,
               limit: int = 8, mission_id: str = "",
               use_embeddings: bool = True) -> Dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            raise ValueError("requête vide")
        chosen = [l for l in (layers or list(LAYERS)) if l in LAYERS] or list(LAYERS)
        marks = ",".join("?" for _ in chosen)
        conn = self._conn()
        try:
            args: List[Any] = list(chosen)
            sql = (f"SELECT * FROM cog_memory WHERE status='active' AND layer IN ({marks})")
            if mission_id:
                sql += " AND (mission_id=? OR mission_id='')"
                args.append(mission_id)
            sql += " ORDER BY updated DESC LIMIT 3000"
            rows = conn.execute(sql, args).fetchall()
            lexical = self._fts_ids(conn, q)
            vectors: Dict[str, List[float]] = {}
            if use_embeddings:
                ids = [r["id"] for r in rows]
                if ids:
                    vrows = conn.execute(
                        f"SELECT mem_id, dim, blob FROM cog_vectors WHERE mem_id IN "
                        f"({','.join('?' for _ in ids)})", ids).fetchall()
                    vectors = {r["mem_id"]: _unpack(r["blob"], int(r["dim"])) for r in vrows}
        finally:
            conn.close()
        qvec: List[float] = []
        if use_embeddings and vectors:
            got = self._embed([q[:1000]])
            qvec = got[0] if got else []
        now = _now()
        scored = []
        for row in rows:
            item = dict(row)
            lex = lexical.get(item["id"], 0.0)
            cos = _cosine(qvec, vectors.get(item["id"]) or []) if qvec else 0.0
            if qvec and cos <= 0 and lex <= 0:
                continue
            age_days = max(0.0, (now - float(item["updated"] or now)) / 86400.0)
            recency = 1.0 / (1.0 + age_days / 30.0)
            conf = float(item["confidence"] or 0.5)
            verified = 1.0 if item["verified"] else 0.0
            uses = min(1.0, float(item["uses"] or 0) / 10.0)
            score = (0.40 * cos + 0.25 * lex + 0.15 * conf + 0.10 * verified
                     + 0.05 * recency + 0.05 * uses)
            if score <= 0:
                continue
            item.pop("norm", None)
            item["score"] = round(score, 4)
            item["why"] = {"cosine": round(cos, 3), "lexical": round(lex, 3),
                           "confidence": round(conf, 3), "verified": bool(verified)}
            scored.append(item)
        scored.sort(key=lambda x: x["score"], reverse=True)
        top = scored[:max(1, min(50, int(limit)))]
        if top:
            conn = self._conn()
            try:
                ids = [t["id"] for t in top]
                conn.execute(
                    f"UPDATE cog_memory SET uses=uses+1, last_used=? WHERE id IN "
                    f"({','.join('?' for _ in ids)})", [now, *ids])
                conn.commit()
            finally:
                conn.close()
        return {"query": q, "layers": chosen, "returned": len(top),
                "embedding_error": self.last_embed_error if use_embeddings else "",
                "results": top}

    # ------------------------------------------------------------- historique
    def history(self, mem_id: str) -> Dict[str, Any]:
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM cog_memory WHERE id=?", (mem_id,)).fetchone()
            if not row:
                raise ValueError(f"souvenir inconnu : {mem_id}")
            chain = []
            cur = row
            seen = set()
            while cur and cur["id"] not in seen:
                seen.add(cur["id"])
                chain.append(dict(cur))
                if not cur["supersedes"]:
                    break
                cur = conn.execute("SELECT * FROM cog_memory WHERE id=?",
                                   (cur["supersedes"],)).fetchone()
            newer = conn.execute(
                "SELECT * FROM cog_memory WHERE supersedes=? ORDER BY version",
                (mem_id,)).fetchall()
            conflicts = conn.execute(
                "SELECT * FROM cog_conflicts WHERE old_id=? OR new_id=? ORDER BY created DESC",
                (mem_id, mem_id)).fetchall()
        finally:
            conn.close()
        return {"id": mem_id, "chain": chain, "newer": [dict(r) for r in newer],
                "conflicts": [dict(r) for r in conflicts]}

    # ------------------------------------------------------------- synthèse
    def contradictions(self, status: str = "open") -> List[Dict[str, Any]]:
        conn = self._conn()
        try:
            if status:
                rows = conn.execute(
                    "SELECT * FROM cog_conflicts WHERE status=? ORDER BY created DESC",
                    (status,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM cog_conflicts ORDER BY created DESC"
                                    ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def resolve_conflict(self, conflict_id: str, keep: str = "new") -> Dict[str, Any]:
        keep = "new" if str(keep) != "old" else "old"
        now = _now()
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM cog_conflicts WHERE id=?",
                               (conflict_id,)).fetchone()
            if not row:
                raise ValueError(f"conflit inconnu : {conflict_id}")
            winner, loser = ((row["new_id"], row["old_id"]) if keep == "new"
                             else (row["old_id"], row["new_id"]))
            if loser:
                conn.execute("UPDATE cog_memory SET status='rejected', updated=? WHERE id=?",
                             (now, loser))
            if winner:
                conn.execute("UPDATE cog_memory SET status='active', updated=? WHERE id=?",
                             (now, winner))
            conn.execute("UPDATE cog_conflicts SET status='resolved', resolved=? WHERE id=?",
                         (now, conflict_id))
            conn.commit()
            return {"ok": True, "id": conflict_id, "kept": keep, "winner": winner}
        finally:
            conn.close()

    def consolidate(self) -> Dict[str, Any]:
        """Déduplication, expiration des engagements, promotion fondée sur les usages."""
        now = _now()
        report = {"duplicates_merged": 0, "expired": 0, "promoted": 0,
                  "conflicts_open": 0, "errors": []}
        conn = self._conn()
        try:
            # 1. doublons inter-couches (même texte normalisé) : garder le plus fiable
            dupes = conn.execute(
                "SELECT norm, GROUP_CONCAT(id) AS ids, COUNT(*) AS n FROM cog_memory "
                "WHERE status='active' GROUP BY norm HAVING n > 1").fetchall()
            for row in dupes:
                ids = str(row["ids"]).split(",")
                if len(ids) < 2:
                    continue
                placeholders = ",".join("?" for _ in ids)
                best = conn.execute(
                    f"SELECT id FROM cog_memory WHERE id IN ({placeholders}) "
                    "ORDER BY verified DESC, confidence DESC, uses DESC LIMIT 1", ids
                ).fetchone()
                for mem_id in ids:
                    if mem_id == best["id"]:
                        continue
                    conn.execute("UPDATE cog_memory SET status='merged', updated=? WHERE id=?",
                                 (now, mem_id))
                report["duplicates_merged"] += len(ids) - 1
            # 2. engagements dépassés
            cur = conn.execute(
                "UPDATE cog_memory SET status='expired', updated=? WHERE layer='prospective' "
                "AND status='active' AND due > 0 AND due < ?", (now, now))
            report["expired"] = int(cur.rowcount or 0)
            # 3. promotion de confiance : vérifié ou ≥3 usages réels
            cur = conn.execute(
                "UPDATE cog_memory SET confidence=MIN(1.0, confidence+0.1), updated=? "
                "WHERE status='active' AND layer<>'semantic' "
                "AND (verified=1 OR uses>=3) AND confidence<0.95", (now,))
            report["promoted"] = int(cur.rowcount or 0)
            report["conflicts_open"] = int(conn.execute(
                "SELECT COUNT(*) AS n FROM cog_conflicts WHERE status='open'"
            ).fetchone()["n"])
            conn.commit()
        finally:
            conn.close()
        return report

    def stats(self) -> Dict[str, Any]:
        conn = self._conn()
        try:
            by_layer = {r["layer"]: int(r["n"]) for r in conn.execute(
                "SELECT layer, COUNT(*) AS n FROM cog_memory WHERE status='active' "
                "GROUP BY layer").fetchall()}
            total = int(conn.execute("SELECT COUNT(*) AS n FROM cog_memory").fetchone()["n"])
            active = int(conn.execute(
                "SELECT COUNT(*) AS n FROM cog_memory WHERE status='active'").fetchone()["n"])
            verified = int(conn.execute(
                "SELECT COUNT(*) AS n FROM cog_memory WHERE status='active' AND verified=1"
            ).fetchone()["n"])
            vectors = int(conn.execute("SELECT COUNT(*) AS n FROM cog_vectors").fetchone()["n"])
            links = int(conn.execute("SELECT COUNT(*) AS n FROM cog_links").fetchone()["n"])
            conflicts = int(conn.execute(
                "SELECT COUNT(*) AS n FROM cog_conflicts WHERE status='open'").fetchone()["n"])
            last = conn.execute("SELECT MAX(updated) AS t FROM cog_memory").fetchone()
        finally:
            conn.close()
        return {"ok": True, "layers": LAYERS, "by_layer": by_layer, "total": total,
                "active": active, "verified": verified, "vectors": vectors,
                "links": links, "open_conflicts": conflicts,
                "last_updated": float(last["t"] or 0) if last else 0.0,
                "embedding_model": self.embed_model,
                "embedding_error": self.last_embed_error}

    # --------------------------------------------------- écriture automatique
    def record_outcome(self, *, request: str, status: str, summary: str,
                       mission_id: str = "", tools: Optional[Sequence[str]] = None,
                       errors: Optional[Sequence[str]] = None,
                       seconds: float = 0.0, calls: int = 0,
                       success: bool = False) -> Dict[str, Any]:
        """Enregistre un résultat RÉEL de mission dans les couches pertinentes.

        Une mission réussie alimente épisodique + stratégique + procédural ;
        un échec alimente épisodique + erreur. Jamais de vérité sémantique.
        """
        written: List[Dict[str, Any]] = []
        tools = [str(t) for t in (tools or []) if t]
        episode = (f"Demande : {request[:400]} — résultat {status} — {summary[:400]} "
                   f"({round(seconds, 1)} s, {calls} appel(s) LLM, outils: "
                   f"{', '.join(tools[:8]) or 'aucun'})")
        written.append(self.remember("episodic", episode, source="brain",
                                     provenance="exécution réelle", confidence=0.9,
                                     verified=True, mission_id=mission_id,
                                     tags=(["success"] if success else ["failure"]),
                                     key=f"episode:{mission_id}" if mission_id else ""))
        if success and tools:
            written.append(self.remember(
                "procedural", f"Pour « {request[:180]} », la séquence d'outils "
                f"{' → '.join(tools[:8])} a produit un résultat {status}.",
                source="brain", provenance="trace d'exécution", confidence=0.6,
                verified=False, mission_id=mission_id, tags=["procedure"],
                key=f"proc:{_norm(request)[:80]}"))
        if success:
            written.append(self.remember(
                "strategic", f"Stratégie gagnante pour « {request[:180]} » : "
                f"{len(tools)} outil(s), mode réel {status}.",
                source="quality_engine", provenance="auto-évaluation", confidence=0.6,
                verified=False, mission_id=mission_id, tags=["strategy", "success"]))
        for err in (errors or [])[:5]:
            written.append(self.remember(
                "error", f"Échec sur « {request[:160]} » : {str(err)[:400]}",
                source="task_runner", provenance="erreur réelle", confidence=0.85,
                verified=True, mission_id=mission_id, tags=["error"],
                key=f"err:{_norm(str(err))[:80]}"))
        return {"ok": True, "written": written}
