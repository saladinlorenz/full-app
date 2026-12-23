"""RAG local simple : indexation SQLite + recherche hybride mots-clés / TF-IDF.

Les embeddings (sentence-transformers, sqlite-vec) sont une option future,
désactivée par défaut : cette version n'utilise aucune base vectorielle.
"""

from agent.rag.indexer import index_docs
from agent.rag.search import build_context_block, search_docs

__all__ = ["index_docs", "search_docs", "build_context_block"]
