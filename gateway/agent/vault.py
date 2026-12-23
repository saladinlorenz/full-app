"""Coffre de secrets local (hors depot), chiffre DPAPI, avec capture automatique.

L utilisateur colle une cle dans le chat : elle est detectee AVANT tout appel
LLM, chiffree, stockee hors du depot, puis remplacee par {{secret:nom}} dans
le texte qui part au modele, a la memoire, au RAG et aux journaux.

API : capture_text, capture_messages, mask_text, list_secrets (metadonnees),
resolve (code connecteur uniquement), dereference, sweep.
"""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

HOME = Path.home()
VAULT_DIR = Path(os.getenv("LLM_PILOT_VAULT_DIR", str(
    Path(os.getenv("LOCALAPPDATA", str(HOME / "AppData" / "Local"))) / "llm-pilot" / "vault")))
VAULT_DB = VAULT_DIR / "vault.db"
REF_RE = re.compile(r"\{\{secret:([a-zA-Z0-9_.-]{1,64})\}\}")

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

def _dpapi(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI indisponible hors Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = _DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DATA_BLOB()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI a echoue (erreur %s)" % ctypes.GetLastError())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)

def _encrypt(value: str) -> str:
    return "dpapi:" + base64.b64encode(_dpapi(value.encode("utf-8"), True)).decode("ascii")

def _decrypt(blob: str) -> str:
    if blob.startswith("dpapi:"):
        return _dpapi(base64.b64decode(blob[6:]), False).decode("utf-8")
    raise ValueError("format de coffre inconnu")

_PATTERNS: List[Tuple[re.Pattern, str, str]] = [
    (re.compile(r"(?<![A-Za-z0-9])(sk-[A-Za-z0-9_-]{16,})"), "openai", "sk"),
    (re.compile(r"(?<![A-Za-z0-9])(gh[pousr]_[A-Za-z0-9]{20,})"), "github", "github"),
    (re.compile(r"(?<![A-Za-z0-9])(xox[baprs]-[A-Za-z0-9-]{10,})"), "slack", "slack"),
    (re.compile(r"(?<![A-Za-z0-9])(eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"), "jwt", "jwt"),
    (re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/-]{16,}=*)"), "bearer", "bearer"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", re.S), "private_key", "cle-privee"),
    (re.compile(r"(?i)\b(?:voici|voila|la|ma|mon|the)\s+(?:cle|api[ _-]?key|token|mot\s+de\s+passe|password|secret)\s+(?:de|du|pour|of)?\s*([A-Za-z0-9._-]{2,24})?\s*(?:[:=]|\best\b)\s*([^\s\"\x27`,;]{8,})"), "phrase", "cle"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|token|secret|mot\s+de\s+passe|password|passwd|pwd)\b\s*(?:de\s+([A-Za-z0-9._-]{2,24}))?\s*[:=]\s*([^\s\"\x27`,;]{8,})"), "assignment", "cle"),
]

def _slug(text: str, fallback: str) -> str:
    raw = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return (raw[:32] or fallback)

def _connect() -> sqlite3.Connection:
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(VAULT_DB), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn

def init_vault() -> None:
    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(VAULT_DIR, 0o700)
    except OSError:
        pass
    with _connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS secrets (
            name TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, kind TEXT, origin TEXT,
            hint TEXT, created REAL, last_used REAL, uses INTEGER DEFAULT 0)""")
        conn.commit()

def _put(name: str, value: str, kind: str, origin: str) -> str:
    init_vault()
    base = _slug(name, kind or "secret")
    with _connect() as conn:
        row = conn.execute("SELECT name, ciphertext FROM secrets WHERE name=?", (base,)).fetchone()
        if row:
            try:
                if _decrypt(row["ciphertext"]) == value:
                    return row["name"]
            except Exception:
                pass
            base = base + "-" + hashlib.sha256(value.encode()).hexdigest()[:6]
            if conn.execute("SELECT 1 FROM secrets WHERE name=?", (base,)).fetchone():
                return base
        hint = (value[:3] + "..." + value[-2:]) if len(value) > 8 else "***"
        conn.execute("INSERT INTO secrets (name,ciphertext,kind,origin,hint,created,last_used,uses) VALUES (?,?,?,?,?,?,?,0)",
                     (base, _encrypt(value), kind, origin, hint, time.time(), 0))
        conn.commit()
    return base

def capture_text(text: str, origin: str = "chat") -> Tuple[str, List[Dict[str, str]]]:
    value_text = str(text or "")
    if not value_text:
        return value_text, []
    spans: List[Tuple[int, int, str]] = []
    refs: List[Dict[str, str]] = []
    for pattern, kind, prefix in _PATTERNS:
        for match in pattern.finditer(value_text):
            groups = [g for g in match.groups() if g]
            if not groups:
                continue
            value = match.group(match.lastindex or 0)
            if not value or len(value) < 8:
                continue
            if value.startswith("{{secret:") or value.lower() in ("mot-de-passe", "password"):
                continue
            start, end = match.span(match.lastindex or 0)
            if any(not (end <= s or start >= e) for s, e, _ in spans):
                continue
            full = match.group(0).lower()
            if kind in ("phrase", "assignment"):
                if "passe" in full or "password" in full or "passwd" in full or "pwd" in full:
                    label = "mot-de-passe"
                elif "token" in full:
                    label = "token"
                elif "api" in full or "cle" in full:
                    label = "api-key"
                else:
                    label = prefix
                provider = next((p for p in ("openai", "anthropic", "gemini", "google", "groq",
                                             "github", "slack", "deepseek", "mistral", "huggingface",
                                             "jina", "elevenlabs", "postiz", "imap", "smtp",
                                             "chat2api", "freellmapi") if p in full), "")
                name_hint = (provider + "-" + label) if provider else label
            else:
                name_hint = {"openai": "openai-key", "github": "github-token",
                             "slack": "slack-token", "jwt": "jwt", "bearer": "bearer-token",
                             "private_key": "cle-privee"}.get(kind, prefix)
            try:
                name = _put(name_hint, value, kind, origin)
            except Exception as exc:
                name = "non-stocke-" + hashlib.sha256(value.encode()).hexdigest()[:6]
                print("[vault] stockage impossible: %s" % type(exc).__name__, file=sys.stderr)
            spans.append((start, end, "{{secret:" + name + "}}"))
            refs.append({"name": name, "kind": kind, "hint": value[:3] + "..." + value[-2:]})
    if not spans:
        return value_text, []
    spans.sort(key=lambda x: x[0])
    parts, cursor = [], 0
    for start, end, repl in spans:
        parts.append(value_text[cursor:start])
        parts.append(repl)
        cursor = end
    parts.append(value_text[cursor:])
    return "".join(parts), refs

def capture_messages(messages: Any, origin: str = "chat") -> Tuple[Any, List[Dict[str, str]]]:
    if not isinstance(messages, list):
        return messages, []
    captured: List[Dict[str, str]] = []
    out = []
    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        msg = dict(message)
        content = msg.get("content")
        if isinstance(content, str):
            msg["content"], refs = capture_text(content, origin)
            captured.extend(refs)
        elif isinstance(content, list):
            chunks = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    masked, refs = capture_text(part["text"], origin)
                    captured.extend(refs)
                    chunks.append({**part, "text": masked})
                else:
                    chunks.append(part)
            msg["content"] = chunks
        out.append(msg)
    return out, captured

def mask_text(text: str) -> str:
    value = str(text or "")
    for pattern, _kind, _prefix in _PATTERNS:
        try:
            value = pattern.sub("***", value)
        except Exception:
            pass
    return value

def list_secrets() -> List[Dict[str, Any]]:
    init_vault()
    with _connect() as conn:
        rows = conn.execute("SELECT name,kind,origin,hint,created,last_used,uses FROM secrets ORDER BY created DESC").fetchall()
    return [dict(r) for r in rows]

def resolve(name: str) -> str:
    init_vault()
    with _connect() as conn:
        row = conn.execute("SELECT ciphertext FROM secrets WHERE name=?", (name,)).fetchone()
        if not row:
            raise KeyError("secret inconnu: " + name)
        conn.execute("UPDATE secrets SET last_used=?, uses=uses+1 WHERE name=?", (time.time(), name))
        conn.commit()
    return _decrypt(row["ciphertext"])

def delete(name: str) -> bool:
    init_vault()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM secrets WHERE name=?", (name,))
        conn.commit()
        return cur.rowcount > 0

def dereference(text: str) -> str:
    return REF_RE.sub(lambda m: resolve(m.group(1)), str(text or ""))

def references(text: str) -> List[str]:
    return REF_RE.findall(str(text or ""))

def sweep(paths: Iterable) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []
    for raw in paths:
        path = Path(raw)
        files = [path] if path.is_file() else list(path.rglob("*")) if path.is_dir() else []
        for file in files:
            if not file.is_file() or file.stat().st_size > 20000000:
                continue
            try:
                text = file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for pattern, kind, _prefix in _PATTERNS:
                for match in pattern.finditer(text):
                    value = match.group(match.lastindex or 0)
                    if not value or len(value) < 8:
                        continue
                    findings.append({"path": str(file), "kind": kind, "sample": value[:3] + "..." + value[-2:]})
                    break
    return findings

def sanitize_payload(payload: Dict[str, Any], origin: str = "llm") -> Dict[str, Any]:
    """Copie du payload OpenAI dont les messages sont captures puis masques."""
    if not isinstance(payload, dict):
        return payload
    clean = dict(payload)
    if isinstance(clean.get("messages"), list):
        clean["messages"], _refs = capture_messages(clean["messages"], origin)
    return clean

def ack_text(refs: List[Dict[str, str]]) -> str:
    names = ", ".join(r["name"] for r in refs)
    return "enregistre OK - " + names + " (utilise {{secret:nom}} pour y faire reference)"

def _main(argv: List[str]) -> int:
    if not argv or argv[0] == "list":
        for item in list_secrets():
            print(json.dumps(item, ensure_ascii=False))
        return 0
    if argv[0] == "add" and len(argv) >= 2:
        value = sys.stdin.readline().strip()
        if not value:
            print("aucune valeur sur stdin", file=sys.stderr)
            return 2
        print(_put(argv[1], value, "manuel", "cli"))
        return 0
    if argv[0] == "delete" and len(argv) >= 2:
        print("supprime" if delete(argv[1]) else "inconnu")
        return 0
    if argv[0] == "sweep":
        findings = sweep(argv[1:])
        for finding in findings:
            print(json.dumps(finding, ensure_ascii=False))
        print("%d motif(s) en clair" % len(findings), file=sys.stderr)
        return 0 if not findings else 1
    print("usage: list | add <nom> | delete <nom> | sweep <chemins...>", file=sys.stderr)
    return 2

if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))