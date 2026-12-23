# -*- coding: utf-8 -*-
"""transcribe — audio/vidéo -> texte via l'escalier de secours FreeLLMAPI.

Anti-blocage :
  * la rotation comptes/plateformes est gérée par FreeLLMAPI (groq ×3,
    cooldowns par clé, secours siliconflow) ; ici on ne fait qu'UNE requête
    avec timeout dur — jamais de boucle infinie ;
  * si tout est mort : message explicite + suggestion de contournement
    (sous-titres depuis le script écrit) — la mission continue ;
  * mp4/mov : extraction ffmpeg locale ; ffmpeg absent = erreur honnête.
Fichiers acceptés : sous shared/ uniquement.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict

import httpx

try:
    from gateway.llm_hub import api_key
except ImportError:  # exécution en module autonome (cwd = gateway/)
    from llm_hub import api_key  # type: ignore

BASE = os.environ.get("FREELLM_STT_URL", "http://127.0.0.1:3001")
SHARED = Path("E:/my full app/shared").resolve()
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".aac", ".opus"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm"}


def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg") or (r"C:\ffmpeg\bin\ffmpeg.exe"
                                      if Path(r"C:\ffmpeg\bin\ffmpeg.exe").exists() else None)


def _safe(path: str) -> Path | None:
    p = str(path).strip()
    q = (SHARED / p.replace("shared/", "", 1)).resolve() if not p.startswith("E:") else Path(p).resolve()
    try:
        q.relative_to(SHARED)
    except ValueError:
        return None
    return q if q.exists() else None


async def tool_transcribe(args: Dict[str, Any]) -> str:
    f = str(args.get("file") or "").strip()
    if not f:
        return "Erreur: 'file' requis (chemin sous shared/, ex. shared/video/clip.mp4)."
    src = _safe(f)
    if src is None:
        return f"Erreur: fichier introuvable ou hors shared/ : {f!r}"
    ext = src.suffix.lower()
    tmp_wav: Path | None = None
    audio = src
    if ext in VIDEO_EXT:
        ff = _ffmpeg()
        if not ff:
            return ("Erreur: ffmpeg introuvable pour extraire le son. Rien n'est simulé "
                    "— donne un fichier audio directement.")
        tmp_wav = Path(tempfile.gettempdir()) / f"_stt_{uuid.uuid4().hex[:8]}.wav"
        try:
            subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(src),
                            "-vn", "-ac", "1", "-ar", "16000", str(tmp_wav)],
                           timeout=180, check=True)
        except subprocess.TimeoutExpired:
            if tmp_wav and tmp_wav.exists():
                tmp_wav.unlink()
            return "Erreur: extraction audio >180 s — abandon propre, rien n'est bloqué."
        except subprocess.CalledProcessError as exc:
            return f"Erreur extraction audio : {exc}"
        audio = tmp_wav
    elif ext not in AUDIO_EXT:
        return f"Erreur: type non géré '{ext}' (audio: {', '.join(sorted(AUDIO_EXT))}; vidéo: {', '.join(sorted(VIDEO_EXT))})."

    try:
        with open(audio, "rb") as fh:
            audio_bytes = fh.read()
        async with httpx.AsyncClient(timeout=180) as client:
            r = await client.post(f"{BASE}/v1/audio/transcriptions",
                                  headers={"Authorization": f"Bearer {api_key('FREELLM_API_KEY')}"},
                                  files={"file": (audio.name, audio_bytes, "application/octet-stream")},
                                  data={"model": "auto"})
    except httpx.HTTPError as exc:
        return (f"Erreur: service STT injoignable ({type(exc).__name__}). Le reste du "
                "système continue — contourne (sous-titres depuis le script) et réessaie plus tard.")
    finally:
        if tmp_wav and tmp_wav.exists():
            tmp_wav.unlink()
    if r.status_code != 200:
        return f"Erreur STT (toutes routes essayées par FreeLLMAPI) : {r.text[:240]}"
    txt = (r.json().get("text") or "").strip()
    return txt or "Transcription vide (aucune parole détectée)."
