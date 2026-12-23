"""Compatibility HTTP facade; generation and persistent jobs live in gateway.

No independent agent, model client or in-memory book database. The gateway
loads the original Infinite Bookshelf writers with its configured LLM hub.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from urllib.parse import quote

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

BASE = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
if BASE.endswith("/v1"):
    BASE = BASE[:-3]
PREFIX = "/api/infinite-bookshelf"


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(base_url=BASE, timeout=30, trust_env=False) as client:
        app.state.client = client
        yield


app = FastAPI(title="Infinite Bookshelf — gateway adapter", version="1.0.0", lifespan=lifespan)


async def relay(method: str, path: str, **kwargs):
    try:
        response = await app.state.client.request(method, path, **kwargs)
        return Response(content=response.content, status_code=response.status_code,
                        media_type=response.headers.get("content-type", "application/json"))
    except httpx.HTTPError as exc:
        return JSONResponse({"ok": False, "error": f"Gateway indisponible : {type(exc).__name__}"}, status_code=502)


@app.get("/")
@app.get("/health")
@app.get(PREFIX + "/health")
@app.get("/status")
@app.get(PREFIX + "/status")
async def status():
    return await relay("GET", "/books/status")


@app.get(PREFIX + "/books")
async def list_books(query: str = "", limit: int = 30):
    return await relay("GET", "/books", params={"query": query, "limit": limit})


@app.post(PREFIX + "/search")
async def search_books(request: dict):
    return await relay("GET", "/books", params={"query": request.get("query", ""), "limit": 30})


@app.get(PREFIX + "/book/{book_id}")
async def book_detail(book_id: str):
    return await relay("GET", "/books/" + quote(book_id, safe=""))


@app.post("/create")
@app.post(PREFIX + "/create")
async def create_book(request: Request):
    return await relay("POST", "/books/create", content=await request.body(),
                       headers={"Content-Type": "application/json"})


@app.get("/jobs")
@app.get(PREFIX + "/jobs")
async def jobs():
    return await relay("GET", "/jobs", params={"app": "infinite-bookshelf"})


@app.get(PREFIX + "/jobs/{job_id}")
async def job_status(job_id: str):
    return await relay("GET", "/jobs/" + quote(job_id, safe=""))


@app.post(PREFIX + "/jobs/{job_id}/cancel")
async def job_cancel(job_id: str):
    return await relay("POST", "/jobs/" + quote(job_id, safe="") + "/cancel")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("INFINITE_BOOKSHELF_PORT", "3005")))
