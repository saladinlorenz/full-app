"""Verification reelle du mixage audio : un export MP4 avec musique de fond.

Etape par etape, contre le serveur local demarre :
1. import d'un fichier audio (nouveau type autorise) ;
2. projet modele + audio active ;
3. export via /api/exports (la chaine du lot) ;
4. contrôle que le MP4 contient bien une piste sonore.

Usage : python E:/youtube/_verif_audio_export.py
"""
from __future__ import annotations

import json
import subprocess
import time

import imageio_ffmpeg
import requests

BASE = "http://127.0.0.1:8000"
WAV = r"E:\youtube\_verif_fond_sonore.wav"
OUT_NAME = "verif-audio"


def step(message: str) -> None:
    print(f"-> {message}", flush=True)


def main() -> int:
    step("import du fichier audio")
    with open(WAV, "rb") as handle:
        response = requests.post(
            f"{BASE}/api/media/upload",
            files={"file": ("fond-sonore.wav", handle, "audio/wav")},
            data={"source": "genere localement pour la verification", "licence": " Creation locale - verification technique"},
            timeout=60,
        )
    response.raise_for_status()
    media = response.json()
    media_id = media.get("id") or media.get("media_id")
    print(f"   media://  type={media.get('content_type')} taille={media.get('size_bytes') or media.get('size')}")

    step("chargement du modele de reference")
    project = requests.get(f"{BASE}/api/library/citation-cinematique", timeout=30).json()["project"]
    audio = project.setdefault("audio", {})
    audio["enabled"] = True
    audio["music"] = f"media://{media_id}"
    audio["music_volume"] = 0.35
    audio["music_fade_in"] = 1.0
    audio["music_fade_out"] = 1.5
    project["name"] = OUT_NAME

    step("validation serveur")
    check = requests.post(f"{BASE}/api/projects/validate", json={"project": project}, timeout=60)
    payload = check.json()
    print(f"   erreurs={payload.get('errors')} avertissements={payload.get('warnings')}")

    step("lancement de l'export")
    launch = requests.post(
        f"{BASE}/api/exports",
        json={"name": OUT_NAME, "project": project, "overwrite": True},
        timeout=60,
    )
    if launch.status_code != 200:
        print("ECHEC :", launch.status_code, launch.text[:600])
        return 1
    job_id = launch.json()["job_id"]
    print(f"   job {job_id}")

    last = None
    deadline = time.time() + 900
    while time.time() < deadline:
        job = requests.get(f"{BASE}/api/exports/{job_id}", timeout=30).json()
        state = (job.get("status"), job.get("progress"), job.get("message"))
        if state != last:
            print(f"   {state[0]} {int((state[1] or 0) * 100)}% {state[2] or ''}", flush=True)
            last = state
        if state[0] in ("succeeded", "failed", "cancelled", "error"):
            break
        time.sleep(3)
    else:
        print("ECHEC : delai depasse")
        return 1

    if job.get("status") != "succeeded":
        print("ECHEC :", json.dumps(job, ensure_ascii=False)[:900])
        return 1

    result = job.get("result") or {}
    path = result.get("path") or rf"E:\youtube\youtube_clipper\exports\{OUT_NAME}.mp4"
    print(f"   resultat : {path}")
    print(f"   video : {result.get('width')}x{result.get('height')} {result.get('fps')} fps, {result.get('frames')} frames, {result.get('duration')} s, {result.get('size_bytes')} octets")

    step("controle de la piste sonore (ffmpeg -i)")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    listing = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    streams = [line.strip() for line in (listing.stderr or "").splitlines() if "Stream #" in line]
    for line in streams:
        print(f"   {line}")
    has_audio = any("Audio:" in line for line in streams)
    print(f"   piste audio presente : {has_audio}")

    step("mesure du niveau sonore (volumedetect)")
    levels = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", path, "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    for line in (levels.stderr or "").splitlines():
        if "mean_volume" in line or "max_volume" in line:
            print(f"   {line.strip()}")

    return 0 if has_audio else 1


if __name__ == "__main__":
    raise SystemExit(main())
