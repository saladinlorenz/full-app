# -*- coding: utf-8 -*-
"""Preuve réelle « vidéo pro » : brief + production + ffprobe + dossier + image.

Le studio (:3000) doit être en marche et la gateway sur :8000. Le script passe
uniquement par `/tools/run` (mêmes garde-fous que l'agent) puis relit les
fichiers produits sur le disque pour vérifier :

  * le MP4 existe, est H.264/AAC, 1080x1920, avec audio (ffprobe) ;
  * le manifeste contient la même empreinte SHA-256 que le fichier ;
  * les sous-titres et le brief existent réellement ;
  * une image (miniature) est extraite par ffmpeg.

Usage : python smoke/video_pro_proof.py
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.getenv("GATEWAY_URL", "http://127.0.0.1:8000")
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runtime" / "proofs" / "video_pro_proof.json"
CHECKS: list[dict] = []

TOPIC = ("Pourquoi la plupart des petites chaînes YouTube stagnent : "
         "elles publient sans promesse claire, sans régularité et sans mesure.")
SCRIPT = (
    "La plupart des petites chaînes ne stagnent pas à cause du montage. "
    "Elles stagnent parce qu'elles publient sans promesse claire. "
    "Choisis une seule promesse, tiens-la à chaque vidéo, et mesure une seule chose : "
    "le nombre de personnes qui reviennent. "
    "La régularité bat le matériel, et la mesure bat l'intuition."
)


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append({"name": name, "ok": bool(ok), "detail": str(detail)[:1500]})
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))
    return bool(ok)


def http(method: str, path: str, payload: dict | None = None,
         timeout: float = 300.0) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


def tool(name: str, args: dict, timeout: float = 1800.0) -> tuple[int, dict]:
    return http("POST", "/tools/run", {"name": name, "args": args}, timeout=timeout)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    status, data = http("GET", "/tools", timeout=30)
    names = {t.get("function", {}).get("name") for t in (data.get("tools") or [])}
    check("registre : 4 outils vidéo pro exposés",
          {"video_brief", "video_produce", "video_verify", "video_frame"} <= names,
          f"total {len(names)}")

    # santé du studio vérifiée séparément (URL absolue)
    try:
        with urllib.request.urlopen("http://127.0.0.1:3000/api/health", timeout=10) as resp:
            studio = json.loads(resp.read().decode("utf-8"))
        check("studio connecté sur :3000", studio.get("status") == "ok", str(studio)[:120])
    except Exception as exc:  # noqa: BLE001
        check("studio connecté sur :3000", False, f"{type(exc).__name__}: {exc}")

    status, data = tool("video_brief", {"topic": TOPIC, "language": "fr",
                                        "aspect": "9:16", "scenes": 3}, timeout=420)
    out = str(data.get("output") or "")
    check("video_brief (plan LLM réel, sans rendu)",
          status == 200 and "Brief vidéo réel" in out and "Titre :" in out,
          out[:220])

    started = time.time()
    status, data = tool("video_produce", {
        "script": SCRIPT, "topic": TOPIC, "language": "fr", "aspect": "9:16",
        "scenes": 3, "use_captions": True, "stock": False, "timeout": 900,
        "name": "preuve-video-pro"}, timeout=1200)
    out = str(data.get("output") or "")
    elapsed = time.time() - started
    video_path = (re.search(r"Vidéo produite : (.+\.mp4)", out) or [None, ""])[1].strip()
    folder = (re.search(r"Dossier de production : (.+)", out) or [None, ""])[1].strip()
    check("video_produce (MP4 rendu, ffprobe OK, 1080x1920, audio)",
          status == 200 and "ffprobe : OK" in out and "1080x1920" in out
          and "audio ABSENT" not in out and bool(video_path) and Path(video_path).is_file(),
          f"{elapsed:.0f}s · {out[:200]}")

    if video_path and Path(video_path).is_file():
        path = Path(video_path)
        status, data = tool("video_verify", {
            "path": str(path), "expect_width": 1080, "expect_height": 1920,
            "expect_audio": True, "min_duration": 3.0}, timeout=180)
        out = str(data.get("output") or "")
        check("video_verify (VÉRIFIÉ, dimensions et audio)",
              status == 200 and out.startswith("VÉRIFIÉ"), out[:240])

        manifest_path = Path(folder) / "manifest.json" if folder else None
        if manifest_path and manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            real = sha256(path)
            check("manifeste SHA-256 identique au fichier",
                  manifest.get("video", {}).get("sha256") == real,
                  f"{real[:24]}…")
            check("dossier : brief.md + manifest.json",
                  (Path(folder) / "brief.md").is_file(),
                  str(folder))
            srt = manifest.get("subtitles")
            check("sous-titres SRT copiés dans le dossier",
                  bool(srt) and Path(srt).is_file(),
                  str(srt))
            check("métadonnées de publication présentes",
                  bool((manifest.get("plan") or {}).get("copywriting", {}).get("title")),
                  str((manifest.get("plan") or {}).get("copywriting", {}))[:160])
        else:
            check("manifeste de production écrit", False, str(manifest_path))

        status, data = tool("video_frame", {"path": str(path), "at": 1.0,
                                            "width": 540}, timeout=180)
        out = str(data.get("output") or "")
        frame = (re.search(r"Image extraite à [0-9.]+s : (.+\.png)", out) or [None, ""])[1].strip()
        check("video_frame (miniature PNG réelle)",
              status == 200 and bool(frame) and Path(frame).is_file(),
              f"{frame} · {Path(frame).stat().st_size if frame and Path(frame).is_file() else 0} octets")

    failures = [c for c in CHECKS if not c["ok"]]
    result = {"ok": not failures, "checks": CHECKS, "failures": failures}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": result["ok"], "passed": len(CHECKS) - len(failures),
                      "failed": len(failures), "proof": str(OUT)}, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
