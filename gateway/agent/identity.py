"""Bloc d identite compact injecte dans chaque prompt systeme (< 400 tokens)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FILE = ROOT / "IDENTITY.md"
MAX_CHARS = 1600
_cache: tuple[float, str] | None = None


def compact_block() -> str:
    global _cache
    try:
        mtime = FILE.stat().st_mtime
    except OSError:
        return ""
    if _cache and _cache[0] == mtime:
        return _cache[1]
    try:
        text = FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rsplit("\n", 1)[0] + "\n[...]"
    block = "\n\n--- IDENTITE (invariante) ---\n" + text
    _cache = (mtime, block)
    return block