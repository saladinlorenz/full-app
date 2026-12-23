#!/usr/bin/env python
"""Serveur d'embeddings local - exposé via la gateway."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

# Lecture de LLM_BASE_URL depuis l'environnement
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8000")

# Dossier partagé
SHARED_DIR = os.environ.get("SHARED_DIR", "shared/embeddings")
Path(SHARED_DIR).mkdir(parents=True, exist_ok=True)

# Modèle d'embedding fastembed
try:
    from fastembed import TextEmbedding
    EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "jinaai/jina-embeddings-v3")
    print(f"Loading embedding model: {EMBEDDING_MODEL}...")
    embedding_model = TextEmbedding(EMBEDDING_MODEL)
    print(f"Embedding model loaded: dimension={embedding_model.dim}")
except Exception as e:
    print(f"Failed to load embedding model: {e}")
    embedding_model = None

# Base de données simple en mémoire pour les vecteurs
embeddings_db: dict = {}
next_id = 1

# Création de l'app FastAPI
app = FastAPI(title="Embeddings API", version="0.1.0")


@app.get("/api/embeddings/status")
async def status():
    """Santé du service d'embeddings."""
    return JSONResponse({
        "status": "ok",
        "model": EMBEDDING_MODEL if embedding_model else "unavailable",
        "dimension": embedding_model.dim if embedding_model else 0,
        "total_vectors": len(embeddings_db),
    })


@app.post("/api/embeddings/encode")
async def encode(request: dict):
    """Générer des embeddings pour un ou plusieurs textes."""
    global next_id
    texts = request.get("texts", [])
    if not texts:
        return JSONResponse({"error": "texts is required"}, status_code=400)
    
    # S'assurer que c'est une liste
    if isinstance(texts, str):
        texts = [texts]
    
    if not embedding_model:
        return JSONResponse({"error": "Embedding model not loaded"}, status_code=503)
    
    # Générer les embeddings
    vectors = []
    for text in texts:
        try:
            vecs = list(embedding_model.embed([text]))
            if vecs:
                v = vecs[0].embedding
                # Stocker le vecteur
                vec_id = f"vec-{next_id:03d}"
                next_id += 1
                embeddings_db[vec_id] = {
                    "id": vec_id,
                    "text": text,
                    "vector": v,
                    "dimension": len(v),
                }
                vectors.append({
                    "id": vec_id,
                    "text": text,
                    "vector": v.tolist() if hasattr(v, 'tolist') else v,
                    "dimension": len(v),
                })
            else:
                vectors.append({"id": "", "text": text, "error": "no vector generated"})
        except Exception as e:
            vectors.append({"id": "", "text": text, "error": str(e)})
    
    return JSONResponse({"vectors": vectors, "model": EMBEDDING_MODEL, "dimension": embedding_model.dim if embedding_model else 0})


@app.get("/api/embeddings/vectors")
async def list_vectors():
    """Lister les vecteurs stockés."""
    # Retourner sans les vecteurs bruts pour des raisons de confidentialité
    return JSONResponse({
        "vectors": [
            {"id": v["id"], "text": v["text"], "dimension": v["dimension"]}
            for v in embeddings_db.values()
        ],
        "total": len(embeddings_db),
    })


@app.post("/api/embeddings/search")
async def search(request: dict):
    """Recherche par similarité cosinus."""
    global embeddings_db
    query = request.get("query", "")
    limit = request.get("limit", 5)
    
    if not query or not embedding_model:
        return JSONResponse({"error": "query required and model loaded"}, status_code=400)
    
    try:
        # Embedding de la requête
        query_vecs = list(embedding_model.embed([query]))
        if not query_vecs:
            return JSONResponse({"error": "no query vector"}, status_code=500)
        query_vec = query_vecs[0].embedding
        
        # Similarité cosinus avec tous les vecteurs stockés
        results = []
        for vec_id, stored in embeddings_db.items():
            stored_vec = stored["vector"]
            # Similarité cosinus
            dot = sum(a * b for a, b in zip(query_vec, stored_vec))
            norm_a = sum(a * a for a in query_vec) ** 0.5
            norm_b = sum(b * b for b in stored_vec) ** 0.5
            if norm_a > 0 and norm_b > 0:
                cos_sim = dot / (norm_a * norm_b)
            else:
                cos_sim = 0
            results.append({
                "id": stored["id"],
                "text": stored["text"],
                "similarity": cos_sim,
                "dimension": stored["dimension"],
            })
        
        # Trier par similarité décroissante et limiter
        results.sort(key=lambda x: x["similarity"], reverse=True)
        results = results[:limit]
        
        return JSONResponse({
            "query": query,
            "results": results,
            "model": EMBEDDING_MODEL,
            "dimension": embedding_model.dim if embedding_model else 0,
        })
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


# Point d'entrée pour uvicorn
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("EMBEDDING_PORT", 3010))
    print(f"Starting embeddings server on port {port}")
    print(f"LLM_BASE_URL: {LLM_BASE_URL}")
    print(f"SHARED_DIR: {SHARED_DIR}")
    print(f"Embedding model: {EMBEDDING_MODEL}")
    uvicorn.run(app, host="127.0.0.1", port=port)