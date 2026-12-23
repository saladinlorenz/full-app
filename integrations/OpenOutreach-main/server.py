#!/usr/bin/env python
"""Serveur minimal pour OpenOutreach-main - exposé via la gateway."""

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
SHARED_DIR = os.environ.get("SHARED_DIR", "shared/open_outreach")
Path(SHARED_DIR).mkdir(parents=True, exist_ok=True)

# Stockage simple en mémoire pour les leads
leads_db: dict = {}
next_id = 1

# Création de l'app FastAPI
app = FastAPI(title="OpenOutreach API", version="0.1.0")


@app.get("/api/OpenOutreach/status")
async def status():
    """Santé du service OpenOutreach."""
    return JSONResponse({
        "status": "ok",
        "model": "local",
        "ctx": "OpenOutreach v0.1",
        "active_contacts": len(leads_db),
    })


@app.get("/api/OpenOutreach/leads")
async def list_leads():
    """Lister les leads."""
    return JSONResponse({"leads": list(leads_db.values())})


@app.get("/api/OpenOutreach/lead/{lead_id}")
async def lead_detail(lead_id: str):
    """Détails d'un lead."""
    lead = leads_db.get(lead_id, {"error": "lead not found"})
    return JSONResponse(lead)


@app.post("/api/OpenOutreach/create-lead")
async def create_lead(request: dict):
    """Créer un nouveau lead."""
    global next_id
    name = request.get("name", "Unknown name")
    company = request.get("company", "Unknown company")
    email = request.get("email", "unknown@example.com")
    lead_id = f"lead-{next_id:03d}"
    next_id += 1
    leads_db[lead_id] = {
        "id": lead_id,
        "name": name,
        "company": company,
        "email": email,
    }
    return JSONResponse({"id": lead_id, "name": name, "company": company, "email": email}, status_code=201)


# Point d'entrée pour uvicorn
if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("OUTREACH_PORT", 3008))
    print(f"Starting OpenOutreach server on port {port}")
    print(f"LLM_BASE_URL: {LLM_BASE_URL}")
    print(f"SHARED_DIR: {SHARED_DIR}")
    uvicorn.run(app, host="127.0.0.1", port=port)