from __future__ import annotations

import math
import re
import sqlite3

from agent.rag.indexer import db_path


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]{2,}", text.lower())


def _load_chunks() -> list[tuple[str, str]]:
    path = db_path()
    if not path.exists():
        return []
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute("SELECT file, content FROM chunks ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        connection.close()
    return [(file, content) for file, content in rows]


def search_docs(query: str, limit: int = 3) -> list[tuple[str, str]]:
    """Recherche hybride : score = mots-clés partagés + TF-IDF simple."""
    query_tokens = set(_tokenize(query))
    if not query_tokens:
        return []
    chunks = _load_chunks()
    if not chunks:
        return []
    chunk_tokens = [_tokenize(content) for _, content in chunks]
    total = len(chunks)
    doc_freq: dict[str, int] = {}
    for tokens in chunk_tokens:
        for token in set(tokens):
            doc_freq[token] = doc_freq.get(token, 0) + 1
    scored: list[tuple[float, str, str]] = []
    for (name, content), tokens in zip(chunks, chunk_tokens):
        token_set = set(tokens)
        keyword = len(query_tokens & token_set)
        if keyword == 0:
            continue
        tfidf = 0.0
        for token in query_tokens & token_set:
            tf = tokens.count(token) / len(tokens)
            idf = math.log((total + 1) / (doc_freq.get(token, 0) + 1)) + 1.0
            tfidf += tf * idf
        scored.append((keyword + tfidf, name, content))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [(name, content[:300]) for _, name, content in scored[:limit]]


def build_context_block(query: str) -> str:
    results = search_docs(query)
    if not results:
        return ""
    parts = "\n---\n".join(f"[{name}] {chunk}" for name, chunk in results)
    return f"Extraits de la documentation locale :\n{parts}"
