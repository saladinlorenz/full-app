# -*- coding: utf-8 -*-
"""llama_tools — doc_parse via LlamaParse API v2, façon officielle :
upload multipart (configuration JSON string tier+version), polling `job.status`,
puis GET ...?expand=markdown_full (SANS expand le contenu est null — piège
d'API documenté ici pour qu'on ne le redécouvre jamais).
Budget : capacité 'llamaparse' (crédits 10k gratuits/mois, usage pro OK),
réservation atomique avant envoi du document."""
from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

from gateway.agent import capacity

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
B = "https://api.cloud.llamaindex.ai"
ROOT = Path("E:/my full app")
TIERS = ("fast", "cost_effective", "agentic", "agentic_plus")
PAGE_CREDITS = {"fast": 1.0, "cost_effective": 2.0, "agentic": 10.0, "agentic_plus": 15.0}


def _key() -> str:
    for line in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
        if line.strip().startswith("LLAMAPARSE_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("LLAMAPARSE_API_KEY absente de .env racine")


def _npages(data: bytes) -> int:
    try:
        from pypdf import PdfReader
        import io
        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return data.count(b"/Type /Page") or 1


async def parse(file: str, tier: str = "fast", save_as: str = "") -> str:
    tier = tier if tier in TIERS else "fast"
    p = (ROOT / file) if not Path(file).is_absolute() else Path(file)
    if not p.is_file() or p.suffix.lower() != ".pdf":
        return "Erreur: chemin PDF introuvable sous shared/ (paramètre file)."
    data = p.read_bytes()
    pages = max(1, _npages(data))
    ok, why = capacity.route_allowed("llamaparse")
    if not ok:
        return f"Refusé: {why}"
    est = PAGE_CREDITS[tier] * pages
    try:
        res_id = capacity.reserve("llamaparse", est, "credits")
    except capacity.CapacityExhausted as exc:
        return f"Erreur: {exc} — repli: pdf_extract_text (local, gratuit)."
    if tier in ("agentic", "agentic_plus") and \
            capacity._DBX.spent("llamaparse", "credits", daily=False) > 8000:
        capacity.release(res_id)
        return ("Refusé: garde-fou — le mode agentic consomme 10+ crédits/page ; "
                "il ne reste pas de marge. Utiliser tier 'fast'.")
    cfg = {"configuration": json.dumps({"tier": tier, "version": "latest"})}
    H = {"Authorization": f"Bearer {_key()}"}
    try:
        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(f"{B}/api/v2/parse/upload", headers=H,
                             files={"file": (p.name, data, "application/pdf")},
                             data=cfg)
            if r.status_code not in (200, 201):
                capacity.release(res_id)
                return f"Erreur: upload HTTP {r.status_code} {r.text[:150]}"
            jid = r.json().get("id")
            status = ""
            for _ in range(100):  # 5 min max
                await asyncio_sleep(3)
                g = (await c.get(f"{B}/api/v2/parse/{jid}", headers=H)).json()
                status = (g.get("job") or {}).get("status", "")
                if status in ("COMPLETED", "FAILED", "CANCELLED"):
                    break
            if status != "COMPLETED":
                capacity.release(res_id)
                return f"Erreur: parse {status or 'timeout'} (job {jid}) — repli pdf_extract_text possible."
            full = (await c.get(f"{B}/api/v2/parse/{jid}", headers=H,
                                params={"expand": "markdown_full,metadata"})).json()
            md = full.get("markdown_full") or ""
            used = (full.get("job") or {}).get("credits_used")
            capacity.settle(res_id, float(used) if used else est)
    except httpx.HTTPError as exc:
        capacity.release(res_id)
        return f"Erreur: LlamaParse {type(exc).__name__}"
    if not md.strip():
        return f"Erreur: job {jid} COMPLETED mais markdown vide (document sans texte ?)"
    out = save_as or f"shared/pdf/{p.stem}.md"
    op = (ROOT / out) if not Path(out).is_absolute() else Path(out)
    op.parent.mkdir(parents=True, exist_ok=True)
    op.write_text(md, encoding="utf-8")
    spent = capacity._DBX.spent("llamaparse", "credits", daily=False)
    return (f"doc_parse OK: {len(md)} caractères markdown ({pages} pages, tier {tier}) "
            f"-> {out} | crédits llamaparse consommés ce mois: {spent:g}/9500")


async def asyncio_sleep(s: float) -> None:
    import asyncio
    await asyncio.sleep(s)
