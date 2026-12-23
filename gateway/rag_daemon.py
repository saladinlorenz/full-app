#!/usr/bin/env python3
"""RAG continu local : index separé, provenance, dedupe, hybrid FTS5 + embeddings.

- Ne touche JAMAIS agent.db (index propre : gateway/rag_index.db).
- Capture les secrets avant indexation (vault) : aucun secret dans l'index.
- Provenance : source, origine (utilisateur/verifie/genere_agent), confiance, date.
- Embeddings locaux fastembed (multilingue FR/AR), basse priorite CPU.
- Heartbeat runtime/rag_heartbeat.json lu par le lanceur.
"""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Iterable, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SKIP_DIRS = {".git", "node_modules", "__pycache__", "_corbeille", "runtime", "models",
             "dist", "build", ".venv", "venv", "rag_index.db", "backups", ".aider-venv"}
# Dossiers de bancs d'essai : sorties jetables, jamais une connaissance.
SKIP_PREFIXES = ("shared/bench", "shared/test", "shared/tmp", "shared/temp")
TEXT_EXT = {".md", ".txt", ".json", ".yaml", ".yml", ".py", ".html", ".csv"}


def load_config() -> dict:
    import yaml
    with open(ROOT / "config.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[\u0623\u0625\u0622]", "\u0627", text)
    text = text.replace("\u0649", "\u064a").replace("\u0629", "\u0647")
    text = re.sub(r"[^\w\u0600-\u06ff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return []
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks, current = [], ""
    for para in paras:
        if len(current) + len(para) + 2 <= size:
            current = (current + "\n\n" + para).strip()
            continue
        if current:
            chunks.append(current)
        while len(para) > size:
            chunks.append(para[:size])
            para = para[size - overlap:]
        current = para
    if current:
        chunks.append(current)
    return chunks


def pack(vector: Iterable[float]) -> bytes:
    return array.array("f", vector).tobytes()


def unpack(blob: bytes) -> array.array:
    out = array.array("f")
    out.frombytes(blob)
    return out


def provenance(path: Path) -> tuple[str, str, float]:
    rel = path.relative_to(ROOT).as_posix()
    if rel.startswith("shared/missions/") or rel.startswith("shared/publications/"):
        return "genere_agent", "genere_agent", 0.4
    if rel.startswith("docs/") or rel.startswith("shared/verifie/"):
        return "docs", "verifie", 0.9
    if rel == "IDENTITY.md":
        return "identite", "utilisateur", 1.0
    return "shared", "utilisateur", 0.7


class RagIndex:
    def __init__(self, config: dict):
        self.config = config
        rag_cfg = config.get("rag") or {}
        self.db_path = ROOT / str(rag_cfg.get("db_path", "gateway/rag_index.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Le serveur HTTP /v1/embeddings appelle embed_texts dans un thread :
        # la connexion doit accepter cet usage et être sérialisée par _lock.
        self.conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._schema()
        self.chunk_chars = int(rag_cfg.get("chunk_chars", 900))
        self.overlap = int(rag_cfg.get("overlap_chars", 120))
        self.model_name = str(rag_cfg.get("embedding_model", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"))
        self.embedding_dim = int(rag_cfg.get("embedding_dim", 384) or 384)
        self.embedder = None
        self.embedding_error = ""
        # Mesures réelles (CPU) et cache : exposés par /v1/embeddings et le RAG.
        self.cache_hits = 0
        self.cache_misses = 0
        self.last_embed_count = 0
        self.last_embed_seconds = 0.0
        self.last_embed_at = ""
        self._load_embedder()

    def _schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript("""
        CREATE TABLE IF NOT EXISTS documents(
            id INTEGER PRIMARY KEY, path TEXT UNIQUE, sha TEXT, mtime REAL, size INTEGER,
            source TEXT, origin TEXT, confidence REAL, updated TEXT);
        CREATE TABLE IF NOT EXISTS chunks(
            id INTEGER PRIMARY KEY, doc_id INTEGER, ord INTEGER, text TEXT, norm TEXT,
            embedding BLOB, dim INTEGER, model TEXT, UNIQUE(doc_id, ord));
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            norm, tokenize='unicode61 remove_diacritics 2');
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS facts(
            id INTEGER PRIMARY KEY, key TEXT, value TEXT, confidence REAL,
            source TEXT, valid_from TEXT, valid_until TEXT);
        CREATE TABLE IF NOT EXISTS lessons(
            id INTEGER PRIMARY KEY, ts TEXT, text TEXT, source TEXT);
        CREATE TABLE IF NOT EXISTS embedding_cache(
            hash TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL,
            vector BLOB NOT NULL, created REAL NOT NULL, hits INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
        """)
        self.conn.commit()

    def _load_embedder(self) -> None:
        try:
            from fastembed import TextEmbedding
            self.embedder = TextEmbedding(model_name=self.model_name)
            self.model_version = self.model_name + ":" + str(len(list(self.embedder.embed(["x"]))[0]))
        except Exception as exc:
            self.embedding_error = type(exc).__name__ + ": " + str(exc)[:180]
            self.embedder = None
            self.model_version = ""

    def meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.conn.commit()

    def files(self) -> list[Path]:
        rag_cfg = self.config.get("rag") or {}
        sources = rag_cfg.get("sources") or ["shared", "docs"]
        out: list[Path] = []
        for source in sources:
            base = ROOT / source
            if base.is_file():
                out.append(base)
                continue
            if not base.is_dir():
                continue
            for current, dirs, names in os.walk(base):
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
                for name in names:
                    path = Path(current) / name
                    if path.suffix.lower() not in TEXT_EXT:
                        continue
                    try:
                        if path.stat().st_size > float(rag_cfg.get("max_file_mb", 2)) * 1024 * 1024:
                            continue
                    except OSError:
                        continue
                    rel = path.relative_to(ROOT).as_posix()
                    if any(rel.startswith(prefix) for prefix in SKIP_PREFIXES):
                        continue
                    out.append(path)
        def priority(item: Path) -> tuple:
            rel = item.relative_to(ROOT).as_posix()
            if rel == "IDENTITY.md":
                return (0, rel)
            if rel.startswith("docs/"):
                return (1, rel)
            if rel.startswith("shared/publications/"):
                return (2, rel)
            if rel.startswith("shared/missions/"):
                return (3, rel)
            return (4, rel)
        return sorted(out, key=priority)

    def _cache_key(self, text: str) -> str:
        raw = (self.model_name + "\x00" + text).encode("utf-8", errors="replace")
        return hashlib.sha256(raw).hexdigest()

    def _cache_get(self, key: str) -> Optional[bytes]:
        row = self.conn.execute(
            "SELECT vector, dim FROM embedding_cache WHERE hash=? AND model=?",
            (key, self.model_name)).fetchone()
        if not row:
            return None
        blob = bytes(row["vector"])
        if int(row["dim"] or 0) != self.embedding_dim:
            return None
        if self.embedding_dim and len(blob) != self.embedding_dim * 4:
            return None
        return blob

    def _cache_put(self, key: str, blob: bytes) -> None:
        self.conn.execute(
            "INSERT INTO embedding_cache(hash,model,dim,vector,created,hits)"
            " VALUES(?,?,?,?,?,0) ON CONFLICT(hash) DO UPDATE SET"
            " model=excluded.model, dim=excluded.dim, vector=excluded.vector,"
            " created=excluded.created",
            (key, self.model_name, self.embedding_dim, blob, time.time()))

    def embed_texts(self, texts: list[str]) -> list[Optional[bytes]]:
        """Embeddings avec cache persistant, sérialisés (thread HTTP sûr)."""
        with self._lock:
            return self._embed_texts_locked(texts)

    def _embed_texts_locked(self, texts: list[str]) -> list[Optional[bytes]]:
        if not texts:
            return []
        keys = [self._cache_key(str(t or "")) for t in texts]
        found: dict[int, bytes] = {}
        missing: dict[str, str] = {}
        for i, (key, text) in enumerate(zip(keys, texts)):
            blob = self._cache_get(key)
            if blob is not None:
                found[i] = blob
                self.cache_hits += 1
            else:
                missing.setdefault(key, str(text or ""))
        if missing and self.embedder:
            started = time.time()
            try:
                vectors = list(self.embedder.embed(list(missing.values()), batch_size=8))
                for key, vector in zip(missing.keys(), vectors):
                    blob = pack(vector)
                    if self.embedding_dim and len(blob) != self.embedding_dim * 4:
                        continue
                    self._cache_put(key, blob)
                    self.cache_misses += 1
                self.conn.commit()
                self.last_embed_count = len(vectors)
                self.last_embed_seconds = round(time.time() - started, 3)
                self.last_embed_at = time.strftime("%Y-%m-%dT%H:%M:%S")
                self.embedding_error = ""
                by_key = {key: pack(vec) for key, vec in zip(missing.keys(), vectors)
                          if not self.embedding_dim or len(pack(vec)) == self.embedding_dim * 4}
                for i, key in enumerate(keys):
                    if i not in found and key in by_key:
                        found[i] = by_key[key]
            except Exception as exc:
                self.embedding_error = "embed: " + type(exc).__name__ + ": " + str(exc)[:180]
                self.embedder = None
        out: list[Optional[bytes]] = [found.get(i) for i in range(len(texts))]
        if any(v is None for v in out):
            self.embedding_error = self.embedding_error or "cache/embedding incomplet"
        return out

    def embedding_stats(self) -> dict:
        total = self.cache_hits + self.cache_misses
        cache_n = self.conn.execute("SELECT COUNT(*) FROM embedding_cache").fetchone()[0]
        per_s = (round(self.last_embed_count / self.last_embed_seconds, 2)
                 if self.last_embed_seconds > 0 else None)
        return {
            "model": self.model_name,
            "model_version": getattr(self, "model_version", ""),
            "dim": self.embedding_dim,
            "backend": "fastembed (local, CPU)",
            "available": bool(self.embedder),
            "error": self.embedding_error,
            "cache_entries": cache_n,
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "cache_hit_rate": round(self.cache_hits / total, 4) if total else None,
            "last_batch": self.last_embed_count,
            "last_seconds": self.last_embed_seconds,
            "last_texts_per_second": per_s,
            "last_at": self.last_embed_at,
        }

    def index_file(self, path: Path, force: bool = False) -> tuple[str, int]:
        from gateway.agent import vault
        try:
            raw = path.read_bytes()
        except OSError:
            return "unreadable", 0
        if b"\x00" in raw[:4096]:
            return "binary", 0
        sha = hashlib.sha256(raw).hexdigest()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
        rel = path.relative_to(ROOT).as_posix()
        doc = self.conn.execute("SELECT * FROM documents WHERE path=?", (rel,)).fetchone()
        if doc and doc["sha"] == sha and not force:
            return "unchanged", 0
        masked, refs = vault.capture_text(text, origin="rag:" + rel)
        source, origin, confidence = provenance(path)
        chunks = chunk_text(masked, self.chunk_chars, self.overlap)
        if doc:
            doc_id = int(doc["id"])
            self.conn.execute("DELETE FROM chunks_fts WHERE rowid IN "
                              "(SELECT id FROM chunks WHERE doc_id=?)", (doc_id,))
            self.conn.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            self.conn.execute("UPDATE documents SET sha=?,mtime=?,size=?,source=?,origin=?,"
                              "confidence=?,updated=? WHERE id=?",
                              (sha, path.stat().st_mtime, len(raw), source, origin, confidence,
                               time.strftime("%Y-%m-%dT%H:%M:%S"), doc_id))
        else:
            cur = self.conn.execute("INSERT INTO documents(path,sha,mtime,size,source,origin,"
                                    "confidence,updated) VALUES(?,?,?,?,?,?,?,?)",
                                    (rel, sha, path.stat().st_mtime, len(raw), source, origin,
                                     confidence, time.strftime("%Y-%m-%dT%H:%M:%S")))
            doc_id = int(cur.lastrowid)
        vectors = self.embed_texts(chunks)
        for order, (chunk, vector) in enumerate(zip(chunks, vectors)):
            cur = self.conn.execute("INSERT INTO chunks(doc_id,ord,text,norm,embedding,dim,model)"
                                    " VALUES(?,?,?,?,?,?,?)",
                                    (doc_id, order, chunk, norm(chunk), vector,
                                     len(unpack(vector)) if vector else 0, self.model_version))
            self.conn.execute("INSERT INTO chunks_fts(rowid, norm) VALUES(?,?)",
                              (cur.lastrowid, norm(chunk)))
        self.conn.commit()
        if refs:
            self.set_meta("secrets_captured", str(int(self.meta("secrets_captured", "0")) + len(refs)))
        return "indexed", len(chunks)

    def scan(self, force: bool = False) -> dict:
        started = time.time()
        counts = {"indexed": 0, "unchanged": 0, "chunks": 0, "removed": 0}
        present = set()
        for path in self.files():
            state, chunks = self.index_file(path, force)
            present.add(path.relative_to(ROOT).as_posix())
            counts[state] = counts.get(state, 0) + 1
            counts["chunks"] += chunks
            if time.time() - started > 900:
                break
        for row in self.conn.execute("SELECT id,path FROM documents").fetchall():
            if row["path"] not in present or any(row["path"].startswith(p) for p in SKIP_PREFIXES):
                self.conn.execute("DELETE FROM chunks_fts WHERE rowid IN "
                                  "(SELECT id FROM chunks WHERE doc_id=?)", (row["id"],))
                self.conn.execute("DELETE FROM chunks WHERE doc_id=?", (row["id"],))
                self.conn.execute("DELETE FROM documents WHERE id=?", (row["id"],))
                counts["removed"] += 1
        self.conn.commit()
        self.set_meta("last_scan", time.strftime("%Y-%m-%dT%H:%M:%S"))
        self.set_meta("embedding_status", "ok" if self.embedder else ("indisponible: " + self.embedding_error))
        self.set_meta("model", self.model_version)
        counts["seconds"] = round(time.time() - started, 1)
        counts["embedding"] = "ok" if self.embedder else "fts-only"
        return counts

    def search(self, query: str, limit: int = 8) -> list[dict]:
        query_norm = norm(query)
        if not query_norm:
            return []
        terms = [t for t in query_norm.split() if len(t) > 1][:12]
        if not terms:
            return []
        fts_query = " OR ".join('"' + t.replace('"', "") + '"' for t in terms)
        rows = self.conn.execute(
            "SELECT c.id, c.text, c.embedding, d.path, d.source, d.origin, d.confidence,"
            " bm25(chunks_fts) AS rank FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid"
            " JOIN documents d ON d.id = c.doc_id WHERE chunks_fts MATCH ?"
            " ORDER BY rank LIMIT 60", (fts_query,)).fetchall()
        query_vec = None
        if self.embedder:
            try:
                blob = self.embed_texts([query])[0]
                query_vec = list(unpack(blob)) if blob else None
            except Exception:
                query_vec = None
        scores: dict[int, dict] = {}
        for row in rows:
            rank = float(row["rank"])
            fts = 1.0 / (1.0 + 2.718281828 ** (rank / 5.0))
            scores[row["id"]] = {"row": row, "fts": fts, "cos": 0.0}
        if query_vec is not None:
            q = array.array("f", query_vec)
            qnorm = sum(float(x) * float(x) for x in q) ** 0.5 or 1.0
            for row in self.conn.execute("SELECT c.id AS cid, c.text, c.embedding, d.path,"
                                         "d.source, d.origin, d.confidence FROM chunks c"
                                         " JOIN documents d ON d.id=c.doc_id"
                                         " WHERE c.embedding IS NOT NULL").fetchall():
                if row["cid"] in scores:
                    continue
                if len(norm(row["text"])) < 60:
                    continue
                v = unpack(row["embedding"])
                if len(v) != len(q):
                    continue
                dot = sum(float(a) * float(b) for a, b in zip(q, v))
                vnorm = sum(float(x) * float(x) for x in v) ** 0.5 or 1.0
                cosine = dot / (qnorm * vnorm)
                if cosine > 0.25:
                    scores[row["cid"]] = {"row": row, "fts": 0.0, "cos": cosine}
        ranked = []
        for item in scores.values():
            row = item["row"]
            weight = 0.8 if row["origin"] == "genere_agent" else 1.0
            score = (0.55 * item["fts"] + 0.45 * max(0.0, item["cos"])) * weight
            ranked.append({"text": row["text"][:1200], "path": row["path"],
                           "source": row["source"], "origin": row["origin"],
                           "confidence": row["confidence"], "score": round(score, 4)})
        ranked.sort(key=lambda item: item["score"], reverse=True)
        return ranked[:limit]

    def maintain(self, retention_days: int = 90) -> dict:
        """Consolidation quotidienne : faits expires, lecons, purge du genere ancien."""
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        expired = self.conn.execute(
            "UPDATE facts SET valid_until=? WHERE valid_until IS NOT NULL "
            "AND valid_until<>'' AND valid_until<?", (now, now)).rowcount
        cutoff = time.time() - retention_days * 86400
        old = self.conn.execute(
            "SELECT id, path FROM documents WHERE source='genere_agent' AND mtime<?",
            (cutoff,)).fetchall()
        for row in old:
            self.conn.execute("DELETE FROM chunks_fts WHERE rowid IN "
                              "(SELECT id FROM chunks WHERE doc_id=?)", (row["id"],))
            self.conn.execute("DELETE FROM chunks WHERE doc_id=?", (row["id"],))
            self.conn.execute("DELETE FROM documents WHERE id=?", (row["id"],))
        doc_n = self.conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunk_n = self.conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        self.conn.execute("INSERT INTO lessons(ts,text,source) VALUES(?,?,?)",
                          (now, "consolidation: %d documents, %d chunks" % (doc_n, chunk_n),
                           "daemon"))
        self.conn.commit()
        self.set_meta("last_maintenance", now)
        return {"expired_facts": expired, "purged_generated": len(old),
                "documents": doc_n, "chunks": chunk_n, "at": now}
    def stats(self) -> dict:
        docs = self.conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"]
        chunks = self.conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
        embedded = self.conn.execute("SELECT COUNT(*) AS n FROM chunks "
                                     "WHERE embedding IS NOT NULL").fetchone()["n"]
        return {"documents": docs, "chunks": chunks, "embedded": embedded,
                "embedding_status": self.meta("embedding_status", "inconnu"),
                "model": self.meta("model", ""), "last_scan": self.meta("last_scan", ""),
                "secrets_captured": self.meta("secrets_captured", "0"),
                "last_maintenance": self.meta("last_maintenance", ""),
                "facts": self.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
                "lessons": self.conn.execute("SELECT COUNT(*) FROM lessons").fetchone()[0],
                "embedding": self.embedding_stats()}


def set_low_priority() -> None:
    if os.name != "nt":
        return
    try:
        import psutil
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass


_LOCK_HANDLE = None


def _acquire_lock() -> bool:
    """Verrou exclusif : un seul demon RAG a la fois.

    Mesure du 2026-11-28 : deux daemons coexistaient (relance du superviseur +
    demarrage manuel), d'ou les `sqlite3.OperationalError: database is locked`
    constates sur gateway/rag_index.db.
    """
    global _LOCK_HANDLE
    path = ROOT / "runtime" / "rag.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+", encoding="utf-8")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write("0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _LOCK_HANDLE = handle
    return True


def daemon() -> int:
    if not _acquire_lock():
        print("[rag] un autre demon tient runtime/rag.lock : sortie sans creer de doublon",
              flush=True)
        return 0
    config = load_config()
    rag_cfg = config.get("rag") or {}
    index = RagIndex(config)
    heartbeat = ROOT / str(rag_cfg.get("heartbeat", "runtime/rag_heartbeat.json"))
    heartbeat.parent.mkdir(parents=True, exist_ok=True)
    interval = float(rag_cfg.get("interval_seconds", 45))
    set_low_priority()
    print("[rag] index=%s model=%s" % (index.db_path, index.model_name), flush=True)
    while True:
        try:
            counts = index.scan()
            if index.meta("last_maintenance", "")[:10] != time.strftime("%Y-%m-%d"):
                counts["maintenance"] = index.maintain()
            payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
                       **counts, **index.stats()}
            heartbeat.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print("[rag] " + json.dumps(counts, ensure_ascii=False), flush=True)
        except Exception as exc:
            payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
                       "error": type(exc).__name__ + ": " + str(exc)[:300], **index.stats()}
            heartbeat.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print("[rag] ERREUR " + payload["error"], flush=True)
        time.sleep(interval)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--maintain", action="store_true")
    parser.add_argument("--search", default="")
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()
    if args.maintain:
        index = RagIndex(load_config())
        print(json.dumps(index.maintain(), ensure_ascii=False, indent=2))
        return 0
    if args.status or args.search:
        index = RagIndex(load_config())
        if args.search:
            print(json.dumps(index.search(args.search, args.limit), ensure_ascii=False, indent=2))
        else:
            print(json.dumps(index.stats(), ensure_ascii=False, indent=2))
        return 0
    if args.once:
        index = RagIndex(load_config())
        print(json.dumps(index.scan(args.force), ensure_ascii=False, indent=2))
        return 0
    return daemon()


if __name__ == "__main__":
    raise SystemExit(main())