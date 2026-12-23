# -*- coding: utf-8 -*-
"""vision — analyse d'images avec escalier de secours (Moondream -> Gemini -> refus honnête).

Principe cardinal : si une route ne répond pas, on change de moyen, on ne
bloque jamais. Chaque tentative a son timeout ; à la fin, l'agent reçoit le
diagnostic complet et peut continuer autrement.

Budget : Moondream est payant (~5 $/mois) — l'appelant passe par FreeLLMAPI
qui gère quotas/cooldowns ; on ne passe sur Gemini gratuit que si Moondream
échoue, et jamais en boucle.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any, Dict

import httpx

try:
    from gateway.llm_hub import api_key
except ImportError:  # exécution en module autonome (cwd = gateway/)
    from llm_hub import api_key  # type: ignore

BASE = os.environ.get("FREELLM_VL_URL", "http://127.0.0.1:3001")
SHARED = Path("E:/my full app/shared").resolve()
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
ROUTES = [  # escalier : gratuit d'abord, payant en dernier (garde-fou budget)
    "glm-4v-flash",                      # Z.ai — vision gratuite (réactivera si Z.ai rouvre le modèle)
    "gemini-3.6-flash",                  # google — gratuit, 20 RPD
    "moondream/moondream3-preview",      # Moondream — payant, piloté par capacity("moondream")
]
# Pricing RÉEL du compte (moondream.ai/pricing, relevé 2026-11-24) :
#   Moondream 3 Preview temps réel = 0.30 $/1M tokens entrée, 2.50 $/1M sortie.
# Une image = 729 tokens (SuperBPE Moondream) -> ~0.022 ¢ l'image seule.
# La réservation de 0.15 ¢/appel couvre le pire cas de cette route
# (729 tokens image + 400 tokens de sortie ≈ 0.12 ¢) : elle n'est plus le coût.
MOONDREAM_IN_USD_PER_MTOK = 0.30
MOONDREAM_OUT_USD_PER_MTOK = 2.50
MOONDREAM_IMAGE_TOKENS = 729
PAID_ROUTE = {"moondream/moondream3-preview": ("moondream", 0.15)}  # (capacité, ¢ réservés)
MAX_BYTES = 3 * 1024 * 1024


def _safe(path: str) -> Path | None:
    p = str(path).strip()
    q = (SHARED / p.replace("shared/", "", 1)).resolve() if not p.startswith("E:") else Path(p).resolve()
    try:
        q.relative_to(SHARED)
    except ValueError:
        return None
    return q if q.exists() and q.suffix.lower() in IMG_EXT else None


async def tool_vision_analyze(args: Dict[str, Any]) -> str:
    f = str(args.get("file") or "").strip()
    q = str(args.get("question") or "Décris cette image en français, puis lis tout le texte visible.").strip()
    if not f:
        return "Erreur: 'file' requis (chemin sous shared/, ex. shared/video/_frame_2.jpg)."
    src = _safe(f)
    if src is None:
        return f"Erreur: image introuvable ou hors shared/ : {f!r}"
    data = src.read_bytes()
    if len(data) > MAX_BYTES:
        return f"Erreur: image trop lourde ({len(data)//1024} Ko > 3 Mo). Compresse-la d'abord (pdf_image ou ffmpeg)."
    mime = {".png": "image/png", ".webp": "image/webp", ".bmp": "image/bmp"}.get(src.suffix.lower(), "image/jpeg")
    b64 = base64.b64encode(data).decode()
    body_common = {"messages": [{"role": "user", "content": [
        {"type": "text", "text": q},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}],
        "max_tokens": int(args.get("max_tokens") or 400), "temperature": 0.2}
    diag = []
    from gateway.agent import capacity
    async with httpx.AsyncClient(timeout=60) as client:
        for model in ROUTES:
            res_id = None
            if model in PAID_ROUTE:
                capname, cents = PAID_ROUTE[model]
                try:
                    # RÉSERVATION atomique avant l'appel (anti-concurrence) :
                    # si deux missions veulent Moondream en même temps avec un
                    # centime de marge, une seule passe.
                    res_id = capacity.reserve(capname, cents, "usd_cents")
                except capacity.CapacityExhausted as exc:
                    diag.append(f"{model}: BUDGET {capname} atteint — étape sautée")
                    continue
            try:
                r = await client.post(f"{BASE}/v1/chat/completions",
                                      headers={"Authorization": f"Bearer {api_key('FREELLM_API_KEY')}"},
                                      json={**body_common, "model": model})
                d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
                if r.status_code == 200 and ((d.get("choices") or [{}])[0].get("message") or {}).get("content"):
                    if res_id:
                        # Coût réel : tokens facturés x pricing du compte (voir
                        # constantes ci-dessus). Sans usage, on retombe sur
                        # l'estimation minimale image 729 tokens + texte produit.
                        try:
                            u = d.get("usage") or {}
                            in_tok = int(u.get("prompt_tokens") or 0) or MOONDREAM_IMAGE_TOKENS
                            out_tok = int(u.get("completion_tokens") or 0)
                            cents_real = (
                                in_tok * MOONDREAM_IN_USD_PER_MTOK / 1e6 * 100.0
                                + out_tok * MOONDREAM_OUT_USD_PER_MTOK / 1e6 * 100.0)
                            capacity.settle(res_id, max(cents_real, 0.001))
                        except Exception:
                            capacity.settle(res_id, PAID_ROUTE[model][1])
                    return str(((d["choices"][0]["message"]["content"]) or "").strip())
                if res_id:
                    capacity.release(res_id)
                diag.append(f"{model}: HTTP {r.status_code} {str(d.get('error', {}).get('message', r.text))[:90]}")
            except httpx.HTTPError as exc:
                if res_id:
                    capacity.release(res_id)
                diag.append(f"{model}: {type(exc).__name__} (timeout/réseau)")
                continue
    return ("Vision indisponible sur toutes les routes essayées — passe à autre chose, "
            "ne bloque pas la mission. Diagnostic : " + " | ".join(diag))
