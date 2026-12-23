# -*- coding: utf-8 -*-
"""tts_eleven — voix premium ElevenLabs, ENCADRÉE PAR LE CODE :
  * budget du plan FREE : 9 500 caractères/mois (capacity 'elevenlabs',
    réservation atoms = len(texte), régularisée après appel) ;
  * mission commerciale -> REFUS (licence du plan free = non commerciale) ;
  * l'appelant ne choisit jamais l'ID de voix à l'aveugle : résolution par
    nom depuis /v1/voices (GET gratuit)."""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from gateway.agent import capacity

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
API = "https://api.elevenlabs.io"
MODEL = "eleven_multilingual_v2"   # caisse à phrases FR/EN


def _key() -> str:
    for line in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
        if line.strip().startswith("ELEVENLABS_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("ELEVENLABS_API_KEY absente de .env racine")


def voices() -> list:
    r = httpx.get(f"{API}/v1/voices", headers={"xi-api-key": _key()}, timeout=30)
    r.raise_for_status()
    return r.json().get("voices", [])


def _find_voice(name: str) -> dict:
    vs = voices()
    pat = re.compile(re.escape(name), re.I)
    for v in vs:
        if pat.search(v.get("name", "")):
            return v
    raise ValueError(f"voix '{name}' introuvable — disponibles: "
                     + ", ".join(v["name"].split(" - ")[0] for v in vs[:10]))


async def tts(text: str, voice: str = "Roger", out_path: str = "") -> str:
    text = str(text or "").strip()
    if not text:
        return "Erreur: texte vide."
    ok, why = capacity.route_allowed("elevenlabs")
    if not ok:
        return f"Refusé: {why}"
    n = len(text)
    try:
        res_id = capacity.reserve("elevenlabs", float(n), "chars")
    except capacity.CapacityExhausted as exc:
        return (f"Erreur: {exc} — le quota du plan FREE ElevenLabs (10 000 "
                "caractères/mois) est épuisé. Repli : voix piper/edge du "
                "studio (gratuites, illimitées) via video_tts.")
    try:
        v = _find_voice(voice)
    except Exception as exc:
        capacity.release(res_id)
        return f"Erreur: {exc}"
    try:
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(f"{API}/v1/text-to-speech/{v['voice_id']}",
                             headers={"xi-api-key": _key(),
                                      "Content-Type": "application/json"},
                             json={"text": text, "model_id": MODEL})
            ct = r.headers.get("content-type", "")
            if r.status_code != 200 or "json" in ct or len(r.content) < 200:
                capacity.release(res_id)
                return f"Erreur: HTTP {r.status_code} {r.text[:150] if 'json' in ct else '(audio vide)'}"
    except httpx.HTTPError as exc:
        capacity.release(res_id)
        return f"Erreur: ElevenLabs {type(exc).__name__}"
    capacity.settle(res_id, float(n))
    if not out_path:
        stamp = re.sub(r"\W+", "_", v["name"].split(" - ")[0])[:20]
        out_path = f"shared/audio/eleven_{stamp}_{n}c.mp3"
    full = Path("E:/my full app") / out_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(r.content)
    return (f"Audio premium OK: {out_path} — voix « {v['name']} », {n} "
            f"caractères débités du quota free ({capacity._DBX.spent('elevenlabs','chars',daily=False)}"
            f"/9500 ce mois).")
