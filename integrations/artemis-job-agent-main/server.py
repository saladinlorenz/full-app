#!/usr/bin/env python
"""Serveur minimal pour artemis-job-agent-main - exposé via la gateway."""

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
SHARED_DIR = os.environ.get("SHARED_DIR", "shared/artemis_jobs")
Path(SHARED_DIR).mkdir(parents=True, exist_ok=True)

# Stockage simple en mémoire pour les experiments
experiments_db: dict = {}

# Création de l'app FastAPI
app = FastAPI(title="artemis-job-agent API", version="0.1.0")


@app.get("/api/artemis-job-agent/status")
async def status():
    """Santé du service artemis-job-agent."""
    return JSONResponse({
        "status": "ok",
        "model": "local",
        "ctx": "artemis-job-agent v0.1",
        "experiments": len(experiments_db),
    })


@app.get("/api/artemis-job-agent/experiments")
async def list_experiments():
    """Lister les experiments."""
    return JSONResponse({"experiments": list(experiments_db.keys())})


@app.post("/api/artemis-job-agent/create_experiment")
async def create_experiment(request: dict):
    """Créer une nouvelle experiment."""
    name = request.get("name", "unknown")
    hypothesis = request.get("hypothesis", "unknown")
    experiment_id = f"exp-{len(experiments_db) + 1:03d}"
    experiments_db[experiment_id] = {
        "id": experiment_id,
        "name": name,
        "hypothesis": hypothesis,
        "status": "created",
    }
    return JSONResponse({
        "experiment_id": experiment_id,
        "name": name,
        "hypothesis": hypothesis,
        "status": "created",
    }, status_code=201)


# Point d'entrée pour uvicorn
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("ARTemis_JOB_AGENT_PORT", 3004))
    print(f"Starting artemis-job-agent server on port {port}")
    print(f"LLM_BASE_URL: {LLM_BASE_URL}")
    print(f"SHARED_DIR: {SHARED_DIR}")
    uvicorn.run(app, host="127.0.0.1", port=port)