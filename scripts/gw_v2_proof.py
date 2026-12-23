"""Preuve du point d'entree unique : gateway /video/v2 -> studio (pipeline v2).

Usage : python -X utf8 scripts/gw_v2_proof.py "<message>" [recette] [secondes]

Le script ne fabrique aucune valeur : il affiche la reponse JSON de la gateway
telle quelle, puis mesure le MP4 rendu avec ffprobe (flux video et audio).
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request

GATEWAY = "http://127.0.0.1:8000/video/v2"


def main() -> int:
    message = sys.argv[1] if len(sys.argv) > 1 else "trois erreurs qui gachent le cafe maison"
    recette = sys.argv[2] if len(sys.argv) > 2 else "tiktok"
    seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 30.0
    body = json.dumps({"message": message, "recette": recette,
                       "target_seconds": seconds, "timeout": 1500}).encode("utf-8")
    req = urllib.request.Request(GATEWAY, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1700) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            code = resp.status
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read().decode("utf-8") or "{}")
        code = exc.code
    print("HTTP", code)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not payload.get("ok"):
        return 1
    path = (payload.get("video") or {}).get("path") or ""
    if not path:
        return 2
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        print("FFPROBE ECHEC", out.stderr[-500:])
        return 3
    probe = json.loads(out.stdout)
    kinds = {s.get("codec_type"): s.get("codec_name") for s in probe.get("streams", [])}
    fmt = probe.get("format", {})
    print("FFPROBE streams =", kinds)
    print("FFPROBE duration =", fmt.get("duration"), "size =", fmt.get("size"))
    for s in probe.get("streams", []):
        if s.get("codec_type") == "video":
            print("VIDEO", s.get("width"), "x", s.get("height"), s.get("codec_name"),
                  s.get("avg_frame_rate"))
        if s.get("codec_type") == "audio":
            print("AUDIO", s.get("codec_name"), s.get("sample_rate"), "Hz",
                  s.get("channels"), "canaux")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
