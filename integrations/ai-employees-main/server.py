#!/usr/bin/env python
"""Serveur minimal pour ai-employees-main - exposé via la gateway."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

# Lecture de LLM_BASE_URL depuis l'environnement
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8000")

# Dossier partagé
SHARED_DIR = os.environ.get("SHARED_DIR", "shared/ai_employees")
Path(SHARED_DIR).mkdir(parents=True, exist_ok=True)

# Stockage simple en mémoire pour les jobs
jobs_db: dict = {}

# Création de l'app FastAPI
app = FastAPI(title="ai-employees API", version="0.1.0")


@app.get("/api/ai-employees/status")
async def status():
    """Santé du service ai-employees."""
    return JSONResponse({
        "status": "ok",
        "model": "local",
        "ctx": "ai-employees v0.1",
    })


@app.get("/api/ai-employees/jobs")
async def list_jobs():
    """Liste des jobs en cours."""
    return JSONResponse({"jobs": list(jobs_db.values())})


@app.get("/api/ai-employees/jobs/{job_id}")
async def job_detail(job_id: str):
    """État détaillé d'un job spécifique."""
    job = jobs_db.get(job_id, {})
    return JSONResponse(job)


@app.post("/api/ai-employees/create")
async def create_job(request: dict):
    """Crée un nouveau job."""
    topic = request.get("topic", "unknown")
    mission = request.get("mission", "unknown")
    job_id = f"job-{len(jobs_db) + 1:03d}"
    jobs_db[job_id] = {
        "id": job_id,
        "topic": topic,
        "mission": mission,
        "status": "queued",
    }
    return JSONResponse({"job_id": job_id, "status": "queued", "topic": topic, "mission": mission}, status_code=201)


@app.post("/api/ai-employees/chat")
async def chat(request: dict):
    """Chat completion (simulé)."""
    messages = request.get("messages", [])
    return JSONResponse({
        "response": f"Chat simulation: {len(messages)} messages reçus",
        "simulation": True,
    })


# Point d'entrée pour uvicorn
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("AI_EMPLOYEES_PORT", 3003))
    print(f"Starting ai-employees server on port {port}")
    print(f"LLM_BASE_URL: {LLM_BASE_URL}")
    print(f"SHARED_DIR: {SHARED_DIR}")
    uvicorn.run(app, host="127.0.0.1", port=port)