from __future__ import annotations
import base64
import io
import time
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..db import get_db
from .middleware import extract_api_token, validate_unified_key

router = APIRouter()

def _err(s,m,t="invalid_request_error"):
    return JSONResponse(status_code=s, content={"error":{"message":m,"type":t}})

@router.post("/v1/images/generations")
async def images_generations(request: Request):
    """Escalier image : media_models(image) par priorité, toutes les clés saines,
    cooldown par clé sur 429, diagnostic complet si tout échoue. Ne bloque jamais."""
    conn=get_db()
    token=extract_api_token(request)
    if not validate_unified_key(token, conn):
        return _err(401, "Invalid API key","authentication_error")
    try:
        body=await request.json()
    except Exception:
        return _err(400, "Invalid JSON")
    prompt=body.get("prompt")
    if not prompt:
        return _err(400, "prompt is required")
    n=min(max(1, body.get("n",1)), 4)
    size=body.get("size") or "1024x1024"
    requested=(body.get("model") or "").strip()

    rows=conn.execute("SELECT platform, model_id FROM media_models WHERE modality='image' AND enabled=1 ORDER BY priority ASC").fetchall()
    ladder=[]
    for r in rows:
        keys=conn.execute("SELECT id,label,encrypted_key,iv,auth_tag FROM api_keys WHERE platform=? AND enabled=1",(r[0],)).fetchall()
        for k in keys:
            ladder.append((r[0], r[1], k))
    if not ladder:
        return _err(429, "Aucune route image configurée (media_models modality='image' vide)")
    from ..crypto import decrypt
    from ..services.ratelimit import is_on_cooldown, set_cooldown
    from ..providers.registry import get_provider
    diagnostics=[]
    for plat, mid, k in ladder:
        if requested and requested not in ("auto",) and mid!=requested:
            continue
        if is_on_cooldown(conn, plat, mid, k["id"]):
            diagnostics.append(f"{plat}/{mid} {k['label']}: cooldown")
            continue
        try:
            key=decrypt(k["encrypted_key"], k["iv"], k["auth_tag"])
        except Exception:
            diagnostics.append(f"{plat}/{mid} {k['label']}: clé illisible")
            continue
        prov=get_provider(plat)
        base=getattr(prov,"base_url","") if prov else ""
        if plat=="siliconflow":
            base="https://api.siliconflow.cn/v1"
        if not base:
            diagnostics.append(f"{plat}: base inconnue")
            continue
        headers={"Authorization": f"Bearer {key}","Content-Type":"application/json"}
        payload={"model": mid, "prompt": prompt, "n": n, "size": size, "response_format": body.get("response_format") or "url"}
        try:
            async with httpx.AsyncClient(timeout=120) as client:
                resp=await client.post(f"{base}/images/generations", headers=headers, json=payload)
            if resp.is_success:
                data=resp.json()
                if "images" in data and "data" not in data:
                    data={"created": int(time.time()), "data": [{"url": im.get("url") or (im.get("b64_json") and f"data:image/png;base64,{im['b64_json']}")} for im in data["images"]]}
                try:
                    from ..services.ratelimit import clear_cooldown
                    clear_cooldown(conn, plat, mid, k["id"])
                except Exception:
                    pass
                conn.execute("INSERT INTO requests(platform, model_id, status, input_tokens, output_tokens, latency_ms, request_type) VALUES(?,?, 'success',0,0,0,'image')", (plat, mid))
                conn.commit()
                return JSONResponse(content=data)
            if resp.status_code in (429, 503):
                set_cooldown(conn, plat, mid, k["id"], duration_ms=600000, source="image")
                diagnostics.append(f"{plat}/{mid} {k['label']}: HTTP {resp.status_code} (cooldown 10 min)")
            else:
                diagnostics.append(f"{plat}/{mid} {k['label']}: HTTP {resp.status_code} {resp.text[:100]}")
        except httpx.HTTPError as exc:
            diagnostics.append(f"{plat}/{mid} {k['label']}: {type(exc).__name__}")
            continue
    return _err(429, "Image: toutes routes essayées. " + " | ".join(diagnostics[-8:]))

@router.post("/v1/videos/generations")
async def videos_generations(request: Request):
    conn=get_db()
    token=extract_api_token(request)
    if not validate_unified_key(token, conn):
        return _err(401, "Invalid API key","authentication_error")
    # stub: not yet supported, return 501
    return _err(501, "Video generation not yet implemented in Python port — use image/audio providers or add a custom media endpoint")

@router.post("/v1/audio/speech")
async def audio_speech(request: Request):
    conn=get_db()
    token=extract_api_token(request)
    if not validate_unified_key(token, conn):
        return _err(401, "Invalid API key","authentication_error")
    try:
        body=await request.json()
    except Exception:
        return _err(400, "Invalid JSON")
    model=body.get("model") or "FunAudioLLM/CosyVoice2-0.5B"
    inp=body.get("input") or ""
    if not inp:
        return _err(400, "input is required")
    voice=body.get("voice") or "alloy"
    row=conn.execute("SELECT platform FROM media_models WHERE modality='audio' AND enabled=1 LIMIT 1").fetchone()
    plat=row[0] if row else "siliconflow"
    krow=conn.execute("SELECT encrypted_key, iv, auth_tag FROM api_keys WHERE platform=? LIMIT 1", (plat,)).fetchone()
    if not krow:
        return _err(429, f"No key for audio provider {plat}")
    from ..crypto import decrypt
    try:
        key=decrypt(krow[0], krow[1], krow[2])
    except Exception:
        return _err(500, "decrypt failed")
    # call upstream TTS
    async with httpx.AsyncClient(timeout=120) as client:
        resp=await client.post("https://api.siliconflow.cn/v1/audio/speech", headers={"Authorization": f"Bearer {key}","Content-Type":"application/json"}, json={"model": model, "input": inp, "voice": voice, "response_format": body.get("response_format") or "mp3"})
        if not resp.is_success:
            return _err(resp.status_code, resp.text[:500])
        # proxy binary
        from fastapi.responses import Response
        return Response(content=resp.content, media_type=resp.headers.get("content-type","audio/mpeg"))

TRANSCRIPTION_BASES = {
    "groq": "https://api.groq.com/openai/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}

@router.post("/v1/audio/transcriptions")
async def audio_transcriptions(request: Request):
    """Escalier de secours : jamais bloqué sur une seule plateforme/compte.
    Ordre = media_models(transcription, priority), TOUTES les clés saines de
    chaque plateforme, cooldown par clé sur 429, diagnostic honnête si tout est mort."""
    conn=get_db()
    token=extract_api_token(request)
    if not validate_unified_key(token, conn):
        return _err(401, "Invalid API key","authentication_error")
    form=await request.form()
    file=form.get("file")
    if not file:
        return _err(400, "file is required")
    requested_model=(form.get("model") or "").strip()
    content=await file.read()
    filename=file.filename or "audio.wav"
    ctype=file.content_type or "audio/wav"

    rows=conn.execute("SELECT platform,model_id FROM media_models WHERE modality='transcription' AND enabled=1 ORDER BY priority").fetchall()
    ladder=[]
    for r in rows:
        keys=conn.execute("SELECT id,label,encrypted_key,iv,auth_tag,status FROM api_keys "
                          "WHERE platform=? AND enabled=1",(r["platform"],)).fetchall()
        for k in keys:
            ladder.append((r["platform"], r["model_id"], k))
    if not ladder:
        return _err(429, "Aucune route de transcription configurée (media_models vide) — "
                         "ajouter: INSERT INTO media_models(modality,platform,model_id,priority,enabled)")
    from ..crypto import decrypt
    from ..services.ratelimit import is_on_cooldown, set_cooldown
    diagnostics=[]
    for plat,mid,k in ladder:
        base=TRANSCRIPTION_BASES.get(plat)
        if not base:
            diagnostics.append(f"{plat}/{mid}: base d'API inconnue")
            continue
        if is_on_cooldown(conn, plat, mid, k["id"]):
            diagnostics.append(f"{plat}/{mid} clé {k['label']}: cooldown")
            continue
        if requested_model and requested_model not in ("", "auto") and mid!=requested_model and plat!="custom":
            continue
        try:
            key=decrypt(k["encrypted_key"], k["iv"], k["auth_tag"])
        except Exception:
            diagnostics.append(f"{plat}/{mid} clé {k['label']}: illisible")
            continue
        files={"file": (filename, content, ctype)}
        try:
            async with httpx.AsyncClient(timeout=120) as client:
                resp=await client.post(f"{base}/audio/transcriptions",
                                       headers={"Authorization": f"Bearer {key}"},
                                       files=files, data={"model": mid})
            if resp.is_success:
                return JSONResponse(content=resp.json())
            if resp.status_code in (429, 503):
                set_cooldown(conn, plat, mid, k["id"], duration_ms=300000, source="transcription")
                diagnostics.append(f"{plat}/{mid} clé {k['label']}: HTTP {resp.status_code} (cooldown 5 min)")
            else:
                diagnostics.append(f"{plat}/{mid} clé {k['label']}: HTTP {resp.status_code} {resp.text[:100]}")
        except httpx.HTTPError as exc:
            diagnostics.append(f"{plat}/{mid} clé {k['label']}: {type(exc).__name__} (timeout/éseau)")
            continue
    return _err(429, "Transcription: toutes les routes essayées. " + " | ".join(diagnostics[-8:]))
