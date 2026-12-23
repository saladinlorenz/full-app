#!/usr/bin/env python
"""Serveur minimal pour Marketing-Agent-OS-main - exposé via la gateway."""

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
SHARED_DIR = os.environ.get("SHARED_DIR", "shared/marketing_agents")
Path(SHARED_DIR).mkdir(parents=True, exist_ok=True)

# Stockage simple en mémoire pour les campaigns
campaigns_db: dict = {}
next_id = 1

# Création de l'app FastAPI
app = FastAPI(title="Marketing-Agent-OS API", version="0.1.0")


@app.get("/api/Marketing-Agent-OS/status")
async def status():
    """Santé du service Marketing-Agent-OS."""
    return JSONResponse({
        "status": "ok",
        "model": "local",
        "ctx": "Marketing-Agent-OS v0.1",
        "active_scripts": len(campaigns_db),
    })


@app.get("/api/Marketing-Agent-OS/campaigns")
async def list_campaigns():
    """Lister les campaigns."""
    return JSONResponse({"campaigns": list(campaigns_db.values())})


@app.get("/api/Marketing-Agent-OS/campaign/{campaign_id}")
async def campaign_detail(campaign_id: str):
    """Détails d'une campagne."""
    campaign = campaigns_db.get(campaign_id, {"error": "campaign not found"})
    return JSONResponse(campaign)


@app.post("/api/Marketing-Agent-OS/create-campaign")
async def create_campaign(request: dict):
    """Créer une nouvelle campaign."""
    global next_id
    theme = request.get("theme", "Unknown theme")
    channels = request.get("channels", [])
    duration = request.get("duration", "Unknown")
    campaign_id = f"camp-{next_id:03d}"
    next_id += 1
    campaigns_db[campaign_id] = {
        "id": campaign_id,
        "theme": theme,
        "channels": channels,
        "duration": duration,
    }
    return JSONResponse({"id": campaign_id, "theme": theme, "channels": channels}, status_code=201)


# Point d'entrée pour uvicorn
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("MARKETING_AGENT_PORT", 3006))
    print(f"Starting Marketing-Agent-OS server on port {port}")
    print(f"LLM_BASE_URL: {LLM_BASE_URL}")
    print(f"SHARED_DIR: {SHARED_DIR}")
    uvicorn.run(app, host="127.0.0.1", port=port)