#!/usr/bin/env python
"""Serveur minimal pour OpenMAIC-main - exposé via la gateway."""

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
SHARED_DIR = os.environ.get("SHARED_DIR", "shared/open_maic")
Path(SHARED_DIR).mkdir(parents=True, exist_ok=True)

# Stockage simple en mémoire pour les agents
agents_db: dict = {}

# Création de l'app FastAPI
app = FastAPI(title="OpenMAIC API", version="0.1.0")


@app.get("/api/OpenMAIC/status")
async def status():
    """Santé du service OpenMAIC."""
    return JSONResponse({
        "status": "ok",
        "model": "local",
        "ctx": "OpenMAIC v0.1",
        "active_agents": len(agents_db),
    })


@app.get("/api/OpenMAIC/agents")
async def list_agents():
    """Lister les agents."""
    return JSONResponse({"agents": list(agents_db.values())})


@app.get("/api/OpenMAIC/agent/{agent_id}")
async def agent_detail(agent_id: str):
    """Détails d'un agent."""
    agent = agents_db.get(agent_id, {"error": "agent not found"})
    return JSONResponse(agent)


@app.post("/api/OpenMAIC/register")
async def register_agent(request: dict):
    """Enregistrer un nouvel agent."""
    name = request.get("agent_name", "unknown")
    capabilities = request.get("capabilities", "")
    agent_id = f"agent-{len(agents_db) + 1:03d}"
    agents_db[agent_id] = {
        "id": agent_id,
        "name": name,
        "capabilities": capabilities,
    }
    return JSONResponse({"id": agent_id, "name": name, "capabilities": capabilities}, status_code=201)


@app.post("/api/OpenMAIC/dispatch")
async def dispatch_task(request: dict):
    """Dispatcher une tâche à un agent."""
    task = request.get("task", "unknown")
    target_agent = request.get("target_agent", "")
    return JSONResponse({
        "task": task,
        "target_agent": target_agent,
        "status": "dispatching",
    })


# Point d'entrée pour uvicorn
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("OpenMAIC_PORT", 3007))
    print(f"Starting OpenMAIC server on port {port}")
    print(f"LLM_BASE_URL: {LLM_BASE_URL}")
    print(f"SHARED_DIR: {SHARED_DIR}")
    uvicorn.run(app, host="127.0.0.1", port=port)