# -*- coding: utf-8 -*-
"""Boucle client (bloc 6) : sources publiques, CRM, preuves, contrôles qualité.

Règles appliquées par le code :

* **Aucune automatisation d'une plateforme connectée.** Une source déclare
  `automation_allowed` ; la valeur par défaut est `false` et le code ne s'en
  sert que pour information. Ce module *lit* des flux publics (RSS/Atom, JSON,
  CSV, page), il ne publie rien et ne se connecte nulle part.
* Chaque élément ingéré est dédupliqué par une empreinte stable (source +
  identifiant/lien + titre) : relancer un `sync` ne crée pas de doublons.
* Une **preuve** est un fichier réel : le chemin doit exister, sa taille et son
  SHA-256 sont calculés au moment de l'ajout. Un chemin absent est refusé.
* Les contrôles qualité sont **déterministes** (pas de LLM) : ils disent ce qui
  manque avec le chiffre exact, et rendent un verdict `ok` / `a_corriger`.
* Tout est stocké dans `runtime/client_loop.db`.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

from gateway.agent import browse

ROOT = Path(__file__).resolve().parent.parent.parent
DB_PATH = ROOT / "runtime" / "client_loop.db"


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS clients(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, email TEXT,
            company TEXT, stage TEXT DEFAULT 'prospect', tags TEXT, created REAL,
            updated REAL);
        CREATE TABLE IF NOT EXISTS interactions(
            id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL, ts REAL, kind TEXT,
            note TEXT);
        CREATE TABLE IF NOT EXISTS sources(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, url TEXT NOT NULL,
            options TEXT, automation_allowed INTEGER DEFAULT 0, allow_local INTEGER DEFAULT 0,
            created REAL, last_sync REAL, last_status TEXT);
        CREATE TABLE IF NOT EXISTS items(
            id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL, key TEXT NOT NULL,
            title TEXT, url TEXT, published TEXT, summary TEXT, fetched REAL, raw TEXT,
            UNIQUE(source_id, key));
        CREATE TABLE IF NOT EXISTS proofs(
            id INTEGER PRIMARY KEY, ts REAL, title TEXT NOT NULL, kind TEXT, path TEXT,
            sha256 TEXT, bytes INTEGER, meta TEXT, client_id INTEGER);
    """)
    return conn


def _sha_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8", "replace")).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


# ------------------------------------------------------------------- CRM

def client_add(name: str, email: str = "", company: str = "", stage: str = "prospect",
               tags: str = "") -> Dict[str, Any]:
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "nom requis"}
    now = time.time()
    with _conn() as conn:
        row = conn.execute("SELECT id FROM clients WHERE name=?", (name,)).fetchone()
        if row:
            conn.execute("UPDATE clients SET email=COALESCE(NULLIF(?,''),email),"
                         " company=COALESCE(NULLIF(?,''),company),"
                         " stage=COALESCE(NULLIF(?,''),stage),"
                         " tags=COALESCE(NULLIF(?,''),tags), updated=? WHERE id=?",
                         (email, company, stage, tags, now, row["id"]))
            return {"ok": True, "id": int(row["id"]), "updated": True}
        cur = conn.execute(
            "INSERT INTO clients(name,email,company,stage,tags,created,updated)"
            " VALUES(?,?,?,?,?,?,?)",
            (name, email, company, stage or "prospect", tags, now, now))
        return {"ok": True, "id": int(cur.lastrowid or 0), "created": True}


def clients(stage: str = "", limit: int = 100) -> Dict[str, Any]:
    sql = ("SELECT c.*, (SELECT COUNT(*) FROM interactions i WHERE i.client_id=c.id) AS notes"
           " FROM clients c")
    params: List[Any] = []
    if stage:
        sql += " WHERE c.stage=?"
        params.append(stage)
    sql += " ORDER BY c.updated DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with _conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params)]
    return {"ok": True, "clients": rows, "count": len(rows)}


def client_note(client_id: int, note: str, kind: str = "note") -> Dict[str, Any]:
    if not str(note or "").strip():
        return {"ok": False, "error": "note vide"}
    with _conn() as conn:
        row = conn.execute("SELECT id FROM clients WHERE id=?", (int(client_id),)).fetchone()
        if not row:
            return {"ok": False, "error": "client inconnu: %s" % client_id}
        cur = conn.execute("INSERT INTO interactions(client_id,ts,kind,note) VALUES(?,?,?,?)",
                           (int(client_id), time.time(), str(kind or "note"), str(note)[:4000]))
        conn.execute("UPDATE clients SET updated=? WHERE id=?", (time.time(), int(client_id)))
        return {"ok": True, "id": int(cur.lastrowid or 0), "client_id": int(client_id)}


# --------------------------------------------------------------- sources

def source_add(name: str, kind: str, url: str, options: Optional[Dict[str, Any]] = None,
               automation_allowed: bool = False, allow_local: bool = False) -> Dict[str, Any]:
    kind = str(kind or "").lower().strip()
    if kind not in ("rss", "atom", "json", "csv", "page"):
        return {"ok": False, "error": "type inconnu (rss, atom, json, csv, page)"}
    if not str(url or "").strip():
        return {"ok": False, "error": "url ou chemin requis"}
    if automation_allowed:
        return {"ok": False,
                "error": ("automation_allowed doit rester false : ce module lit des "
                          "sources publiques, il n'automatise aucune plateforme connectée")}
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO sources(name,kind,url,options,automation_allowed,allow_local,created)"
            " VALUES(?,?,?,?,0,?,?)",
            (str(name or kind), kind, str(url), _json(options or {}),
             1 if allow_local else 0, time.time()))
        return {"ok": True, "id": int(cur.lastrowid or 0), "kind": kind,
                "automation_allowed": False}


def sources() -> Dict[str, Any]:
    with _conn() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM sources ORDER BY id")]
    for row in rows:
        try:
            row["options"] = json.loads(row.get("options") or "{}")
        except json.JSONDecodeError:
            row["options"] = {}
        row["automation_allowed"] = bool(row.get("automation_allowed"))
        row["allow_local"] = bool(row.get("allow_local"))
    return {"ok": True, "sources": rows, "count": len(rows)}


def _read_csv(url: str, options: Dict[str, Any], allow_local: bool) -> List[Dict[str, Any]]:
    if re.match(r"^https?://", url):
        fetched = browse._fetch(url, allow_local=allow_local)
        text = fetched["raw"].decode("utf-8", "replace")
    else:
        path = Path(url)
        if not path.is_absolute():
            path = ROOT / url
        if not path.is_file():
            raise browse.BrowseError("CSV introuvable: " + str(url))
        text = path.read_text(encoding="utf-8", errors="replace")
    delimiter = str(options.get("delimiter") or ",")
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    title_key = str(options.get("title") or "title")
    url_key = str(options.get("url") or "url")
    summary_key = str(options.get("summary") or "summary")
    out = []
    for row in reader:
        title = str(row.get(title_key) or "").strip()
        link = str(row.get(url_key) or "").strip()
        if not title and not link:
            continue
        out.append({"title": title or link, "url": link,
                    "summary": str(row.get(summary_key) or "")[:800], "published": ""})
    return out


def _read_feed(text: str) -> List[Dict[str, Any]]:
    root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    tag = lambda node, name: next((c for c in node if c.tag.split("}")[-1] == name), None)  # noqa: E731
    out: List[Dict[str, Any]] = []
    entries = [n for n in root.iter() if n.tag.split("}")[-1] in ("item", "entry")]
    for entry in entries:
        title = (tag(entry, "title").text or "").strip() if tag(entry, "title") is not None else ""
        link_node = tag(entry, "link")
        link = ""
        if link_node is not None:
            link = link_node.get("href") or (link_node.text or "")
        summary_parts = []
        for name in ("description", "summary", "content"):
            node = tag(entry, name)
            if node is not None and node.text:
                summary_parts.append(node.text.strip())
        published = ""
        for name in ("pubDate", "updated", "published", "date"):
            node = tag(entry, name)
            if node is not None and (node.text or "").strip():
                published = node.text.strip()[:60]
                break
        if not title and not link:
            continue
        clean = re.sub(r"<[^>]+>", " ", " ".join(summary_parts))
        out.append({"title": title[:300], "url": str(link)[:800],
                    "summary": re.sub(r"\s+", " ", clean).strip()[:800],
                    "published": published})
    return out


def _read_json(text: str, options: Dict[str, Any]) -> List[Dict[str, Any]]:
    data = json.loads(text)
    list_path = str(options.get("list_path") or "").strip()
    node: Any = data
    for part in [p for p in list_path.split(".") if p]:
        node = node.get(part) if isinstance(node, dict) else None
    if node is None:
        node = data
    if isinstance(node, dict):
        node = node.get("items") or node.get("data") or []
    if not isinstance(node, list):
        raise ValueError("liste JSON introuvable (options.list_path)")
    title_key = str(options.get("title") or "title")
    url_key = str(options.get("url") or "url")
    summary_key = str(options.get("summary") or "summary")
    published_key = str(options.get("published") or "published")
    out = []
    for row in node[:500]:
        if not isinstance(row, dict):
            continue
        title = str(row.get(title_key) or "").strip()
        link = str(row.get(url_key) or "").strip()
        if not title and not link:
            continue
        out.append({"title": title or link, "url": link,
                    "summary": str(row.get(summary_key) or "")[:800],
                    "published": str(row.get(published_key) or "")[:60]})
    return out


def sync(source_id: int) -> Dict[str, Any]:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM sources WHERE id=?", (int(source_id),)).fetchone()
    if not row:
        return {"ok": False, "error": "source inconnue: %s" % source_id}
    options = {}
    try:
        options = json.loads(row["options"] or "{}")
    except json.JSONDecodeError:
        pass
    kind, url, allow_local = row["kind"], row["url"], bool(row["allow_local"])
    started = time.time()
    try:
        if kind == "csv":
            entries = _read_csv(url, options, allow_local)
        elif kind in ("rss", "atom"):
            fetched = browse._fetch(url, allow_local=allow_local)
            entries = _read_feed(fetched["raw"].decode("utf-8", "replace"))
        elif kind == "json":
            fetched = browse._fetch(url, allow_local=allow_local)
            entries = _read_json(fetched["raw"].decode("utf-8", "replace"), options)
        else:  # page
            page = browse.extract(url, allow_local=allow_local, max_chars=4000)
            entries = [{"title": page.get("title") or url, "url": page.get("url") or url,
                        "summary": str(page.get("text") or "")[:800], "published": ""}]
    except Exception as exc:  # noqa: BLE001 - l'erreur réelle est conservée
        with _conn() as conn:
            conn.execute("UPDATE sources SET last_sync=?, last_status=? WHERE id=?",
                         (time.time(), "erreur: " + str(exc)[:300], int(source_id)))
        return {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:400],
                "source_id": int(source_id)}
    new = duplicates = 0
    with _conn() as conn:
        for entry in entries:
            key = _sha_text("%s|%s|%s" % (row["name"], entry.get("url") or "",
                                          entry.get("title") or ""))[:40]
            cur = conn.execute(
                "INSERT OR IGNORE INTO items(source_id,key,title,url,published,summary,"
                "fetched,raw) VALUES(?,?,?,?,?,?,?,?)",
                (int(source_id), key, str(entry.get("title") or "")[:400],
                 str(entry.get("url") or "")[:800], str(entry.get("published") or "")[:80],
                 str(entry.get("summary") or "")[:2000], time.time(),
                 _json(entry)[:4000]))
            if cur.rowcount:
                new += 1
            else:
                duplicates += 1
        conn.execute("UPDATE sources SET last_sync=?, last_status=? WHERE id=?",
                     (time.time(), "ok: %d nouveaux / %d doublons" % (new, duplicates),
                      int(source_id)))
    return {"ok": True, "source_id": int(source_id), "kind": kind,
            "fetched": len(entries), "new": new, "duplicates": duplicates,
            "seconds": round(time.time() - started, 2)}


def items(source_id: int = 0, limit: int = 50) -> Dict[str, Any]:
    sql = "SELECT i.*, s.name AS source_name, s.kind AS source_kind FROM items i" \
          " JOIN sources s ON s.id = i.source_id"
    params: List[Any] = []
    if source_id:
        sql += " WHERE i.source_id=?"
        params.append(int(source_id))
    sql += " ORDER BY i.fetched DESC, i.id DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with _conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params)]
    return {"ok": True, "items": rows, "count": len(rows)}


# --------------------------------------------------------------- preuves

_KINDS = {"document", "video", "image", "page", "json", "log", "archive"}


def proof_add(title: str, path: str, kind: str = "document", client_id: int = 0,
              meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not str(title or "").strip():
        return {"ok": False, "error": "titre requis"}
    target = Path(str(path or ""))
    if not target.is_absolute():
        target = ROOT / target
    if not target.is_file():
        return {"ok": False, "error": "fichier absent (une preuve doit exister): " + str(path)}
    digest = _sha_file(target)
    with _conn() as conn:
        cur = conn.execute(
            "INSERT INTO proofs(ts,title,kind,path,sha256,bytes,meta,client_id)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (time.time(), str(title)[:300], str(kind or "document")[:40],
             str(target.relative_to(ROOT)).replace("\\", "/") if ROOT in target.parents
             else str(target), digest, target.stat().st_size,
             _json(meta or {}), int(client_id or 0)))
        return {"ok": True, "id": int(cur.lastrowid or 0), "sha256": digest,
                "bytes": target.stat().st_size, "path": str(target)}


def proofs(limit: int = 50, kind: str = "") -> Dict[str, Any]:
    sql = "SELECT * FROM proofs"
    params: List[Any] = []
    if kind:
        sql += " WHERE kind=?"
        params.append(kind)
    sql += " ORDER BY ts DESC LIMIT ?"
    params.append(max(1, int(limit)))
    with _conn() as conn:
        rows = [dict(r) for r in conn.execute(sql, params)]
    for row in rows:
        try:
            row["meta"] = json.loads(row.get("meta") or "{}")
        except json.JSONDecodeError:
            row["meta"] = {}
    return {"ok": True, "proofs": rows, "count": len(rows)}


# --------------------------------------------------------------- qualite

_LANG_RANGES = {"fr": [(0x00C0, 0x017F)], "ar": [(0x0600, 0x06FF)],
                "en": [], "ru": [(0x0400, 0x04FF)], "zh": [(0x4E00, 0x9FFF)]}
_FR_WORDS = {"le", "la", "les", "des", "une", "est", "pour", "avec", "dans", "sur", "pas"}
_EN_WORDS = {"the", "and", "for", "with", "this", "that", "from", "not", "are", "you"}


def _language(text: str) -> Dict[str, Any]:
    letters = [c for c in text if c.isalpha()]
    total = max(1, len(letters))
    counts = {"fr": 0, "ar": 0, "ru": 0, "zh": 0}
    for ch in letters:
        code = ord(ch)
        if 0x0600 <= code <= 0x06FF:
            counts["ar"] += 1
        elif 0x0400 <= code <= 0x04FF:
            counts["ru"] += 1
        elif 0x4E00 <= code <= 0x9FFF:
            counts["zh"] += 1
    words = re.findall(r"[a-zà-ÿ']+", text.lower())
    fr = sum(1 for w in words if w in _FR_WORDS)
    en = sum(1 for w in words if w in _EN_WORDS)
    counts["fr"] = sum(1 for ch in letters if 0x00C0 <= ord(ch) <= 0x017F) + fr * 3
    counts["en"] = en * 3
    lang = max(counts, key=lambda k: counts[k])
    return {"language": lang if counts[lang] else "inconnu",
            "shares": {k: round(v / total, 3) for k, v in counts.items() if v}}


def quality_document(path: str, expected_language: str = "", min_words: int = 120) -> Dict[str, Any]:
    target = Path(str(path or ""))
    if not target.is_absolute():
        target = ROOT / target
    if not target.is_file():
        return {"ok": False, "error": "document absent: " + str(path)}
    text = target.read_text(encoding="utf-8", errors="replace")
    words = re.findall(r"[\w\u0600-\u06FF'-]+", text)
    sentences = [s for s in re.split(r"[.!?؟]+", text) if s.strip()]
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    shingles = [" ".join(words[i:i + 6]).lower() for i in range(max(0, len(words) - 5))]
    repeated = len(shingles) - len(set(shingles))
    repetition = round(repeated / max(1, len(shingles)), 3)
    lang = _language(text)
    headings = len(re.findall(r"^#{1,6}\s", text, re.M))
    avg_sentence = round(len(words) / max(1, len(sentences)), 1)
    problems = []
    if len(words) < int(min_words):
        problems.append("trop court : %d mots < %d" % (len(words), int(min_words)))
    if headings == 0 and len(words) > 300:
        problems.append("aucun titre : document long sans structure")
    if repetition > 0.25:
        problems.append("répétition élevée : %.0f%% de segments répétés" % (repetition * 100))
    if avg_sentence > 45:
        problems.append("phrases trop longues en moyenne : %.1f mots" % avg_sentence)
    if expected_language and lang["language"] != expected_language:
        problems.append("langue détectée %s, attendue %s" % (lang["language"], expected_language))
    return {"ok": not problems, "path": str(target), "sha256": _sha_file(target),
            "words": len(words), "sentences": len(sentences), "paragraphs": len(paragraphs),
            "headings": headings, "avg_sentence_words": avg_sentence,
            "repetition": repetition, "language": lang,
            "problems": problems, "verdict": "ok" if not problems else "a_corriger"}


def quality_video(path: str) -> Dict[str, Any]:
    import shutil
    import subprocess
    from gateway import video_studio as vs
    target = Path(str(path or ""))
    if not target.is_absolute():
        target = ROOT / target
    if not target.is_file():
        return {"ok": False, "error": "vidéo absente: " + str(path)}
    exe = vs._find_exe("ffprobe") or shutil.which("ffprobe")
    if not exe:
        return {"ok": False, "error": "ffprobe introuvable"}
    proc = subprocess.run([exe, "-v", "quiet", "-print_format", "json", "-show_format",
                           "-show_streams", str(target)],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or "ffprobe a échoué")[-400:]}
    data = json.loads(proc.stdout or "{}")
    video = next((s for s in data.get("streams") or [] if s.get("codec_type") == "video"), {})
    audio = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), {})
    duration = float((data.get("format") or {}).get("duration") or 0)
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    problems = []
    if duration < 3:
        problems.append("durée trop courte : %.1f s" % duration)
    if not video:
        problems.append("aucun flux vidéo")
    if not audio:
        problems.append("aucune piste audio")
    if width and height and width < 720:
        problems.append("largeur faible : %dx%d" % (width, height))
    return {"ok": not problems, "path": str(target), "sha256": _sha_file(target),
            "duration": round(duration, 2), "width": width, "height": height,
            "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name"),
            "bytes": target.stat().st_size, "problems": problems,
            "verdict": "ok" if not problems else "a_corriger"}


def quality(path: str, kind: str = "document", expected_language: str = "",
            min_words: int = 120) -> Dict[str, Any]:
    if str(kind).lower() in ("video", "mp4"):
        return quality_video(path)
    return quality_document(path, expected_language, min_words)


def status() -> Dict[str, Any]:
    with _conn() as conn:
        counts = {table: conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
                  for table in ("clients", "interactions", "sources", "items", "proofs")}
        auto = conn.execute("SELECT COUNT(*) FROM sources WHERE automation_allowed=1"
                            ).fetchone()[0]
    return {"ok": True, "db": str(DB_PATH), "counts": counts,
            "automation_enabled_sources": int(auto),
            "automation_default": False,
            "rule": ("lecture de sources publiques uniquement ; aucune automatisation "
                     "d'une plateforme connectée, aucun envoi automatique")}
