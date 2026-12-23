"""Adaptateur vidéo RÉEL : gateway -> studio YouTube (youtube_clipper, Remotion).

Contrat (voir CONNEXIONS.md, section « Contrats d'outils ») :
  * modèles v2 autorisés : quote_cinematic (9:16), quote_horizontal (16:9) ;
  * quote_vertical est une composition v1 héritée -> REFUSÉE explicitement ;
  * rendu = POST /api/exports + suivi GET /api/exports/{job_id} (progression réelle) ;
  * montage = POST /api/montage avec un EDL `media://<id>` ; une piste audio est
    obligatoire, sinon ffmpeg échoue -> l'adaptateur vérifie avec ffprobe et
    ajoute une piste silencieuse si nécessaire.

Aucune simulation : si le studio ne répond pas, on lève une erreur explicite.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

STUDIO = os.getenv("STUDIO_URL", "http://127.0.0.1:3000")
STUDIO_ROOT = Path("youtube/youtube_clipper")
SHARED_VIDEO = Path("shared/video")

# Modèles v2 réellement rendables (validé par test réel : 405 frames, ffprobe OK).
V2_MODELS = ("quote_cinematic", "quote_horizontal")
# Compositions v1 héritées : elles attendent p.export/p.timing et cassent en v2.
LEGACY_MODELS = ("quote_vertical", "quote_horizontal_v1")

THEME = {
    "palette_id": "custom",
    "background_color": "#080C13",
    "surface_color": "#15151F",
    "text_color": "#F0F4F8",
    "accent_color": "#5EEAD4",
    "author_color": "#5EEAD4",
    "muted_color": "#94A3B8",
    "font_family": "space-grotesk",
    "font_weight": 700,
    "font_size": 96,
    "line_height": 1.12,
    "letter_spacing": -0.01,
    "shadow": True,
}


# --------------------------------------------------------------------- outils système

def _find_exe(name: str) -> str | None:
    """Localise ffmpeg/ffprobe : PATH puis emplacements usuels Windows."""
    found = shutil.which(name)
    if found:
        return found
    candidates = [
        Path("C:/ffmpeg/bin") / f"{name}.exe",
        Path(os.getenv("FFMPEG_HOME", "")) / f"{name}.exe" if os.getenv("FFMPEG_HOME") else None,
        Path("C:/Program Files/ffmpeg/bin") / f"{name}.exe",
        Path("C:/ProgramData/chocolatey/bin") / f"{name}.exe",
        Path.home() / "scoop/shims" / f"{name}.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def ffprobe_available() -> bool:
    return _find_exe("ffprobe") is not None


def ffmpeg_available() -> bool:
    return _find_exe("ffmpeg") is not None


def probe(path: str | Path) -> dict:
    """ffprobe réel : renvoie {ok, has_audio, duration, width, height, codec}."""
    exe = _find_exe("ffprobe")
    if not exe:
        return {"ok": False, "error": "ffprobe introuvable (installez ffmpeg ou définissez FFMPEG_HOME)"}
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace",
        )
        if out.returncode != 0:
            return {"ok": False, "error": (out.stderr or "ffprobe a échoué").strip()[:300]}
        data = json.loads(out.stdout or "{}")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"ffprobe: {type(exc).__name__}: {exc}"}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "ok": True,
        "has_audio": audio is not None,
        "audio_codec": (audio or {}).get("codec_name"),
        "duration": round(duration, 2),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "codec": video.get("codec_name"),
        "size": int(fmt.get("size") or 0),
    }


# --------------------------------------------------------------------- API studio

def _api(method: str, path: str, payload: dict | None = None, timeout: float = 60.0) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(STUDIO + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            detail = ""
        raise RuntimeError(f"Studio HTTP {exc.code}: {detail[:900]}") from None
    return json.loads(body or b"{}")


def studio_available() -> bool:
    try:
        return _api("GET", "/api/health", timeout=3).get("status") == "ok"
    except Exception:
        return False


def check_model(model_id: str) -> str:
    """Refuse clairement les compositions v1 héritées ; valide les v2."""
    mid = str(model_id or "").strip()
    if not mid:
        return "quote_cinematic"
    if mid in LEGACY_MODELS:
        raise ValueError(
            f"Le modèle '{mid}' est une composition v1 héritée (QuoteVertical) : "
            "elle casse avec un projet v2 (p.export undefined). "
            f"Utilisez l'un de : {', '.join(V2_MODELS)}."
        )
    if mid not in V2_MODELS:
        raise ValueError(f"Modèle vidéo inconnu '{mid}'. Modèles v2 disponibles : {', '.join(V2_MODELS)}.")
    return mid


# --------------------------------------------------------------------- projet v2

def _slug(text: str) -> str:
    t = "".join(c for c in unicodedata.normalize("NFD", text or "video") if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
    return (t[:48] or "video")


def _layer(lid: str, role: str, text: str, y: float, size: int, color: str, start: int) -> dict:
    return {
        "id": lid, "type": "text", "role": role, "text": text,
        "emphasis": [], "hidden": False, "locked": False, "effects": [],
        "position": {"x": 0.5, "y": y, "width": 0.86, "align": "center", "direction": "ltr"},
        "style": {"font_family": THEME["font_family"], "font_weight": 700, "font_size": size,
                  "line_height": 1.05, "letter_spacing": 0.0, "color": color},
        "animation": {"in": "mask_reveal", "out": "fade", "unit": "line", "stagger_frames": 4,
                      "start_frames": start, "in_frames": 24, "out_frames": 10,
                      "easing": "spring", "spring": {"damping": 16, "stiffness": 140, "mass": 1},
                      "distance": 0.06},
    }


def build_project(slogan: str, lines: list[str], duration: float = 6.0,
                  model_id: str = "quote_cinematic") -> dict:
    """Construit un projet v2 valide (validé par POST /api/projects/validate)."""
    model_id = check_model(model_id)
    layers = []
    for i, line in enumerate(lines[:4]):
        is_number = line.strip().isdigit() or line.strip().lower() in ("numéro 1", "numero 1", "n°1")
        layers.append(_layer(
            f"l{i}", "hook" if i == 0 else "caption", line.strip(),
            min(0.34 + i * 0.16, 0.82),
            168 if is_number else (104 if i == 0 else 64),
            THEME["accent_color"] if is_number else (THEME["text_color"] if i == 0 else THEME["muted_color"]),
            4 + i * 6,
        ))
    horizontal = model_id == "quote_horizontal"
    return {
        "version": 2,
        "model": {"id": model_id, "version": 1},
        "name": _slug(slogan),
        "content": {"scenes": [{
            "id": "s1", "label": "Slogan", "duration": float(duration), "hidden": False, "effects": [],
            "background": {"media": "", "fit": "cover", "animation": "zoom_slow"},
            "transition": {"type": "none", "frames": 0},
            "layers": layers,
        }]},
        "theme": dict(THEME),
        "audio": {"music": "", "voice": "", "music_volume": 0.3, "voice_volume": 1,
                  "music_fade_in": 1, "music_fade_out": 1.5, "markers": []},
        "variation": {"seed": 1},
        "export": {"width": 1920 if horizontal else 1080, "height": 1080 if horizontal else 1920,
                   "fps": 30, "output_dir": "", "filename": ""},
    }


# --------------------------------------------------------------------- rendu

def save_project(project: dict, name: str = "") -> dict:
    """Crée/remplace un projet complet dans le studio et renvoie le projet nommé."""
    import copy
    nm = _slug(name or project.get("name") or "video")
    project = copy.deepcopy(project)
    project["name"] = nm
    _api("POST", "/api/projects", {"name": nm, "project": project})
    return project


def prepare_project(project: dict) -> dict:
    """Validation réelle studio : erreurs, avertissements, composition, licences."""
    return _api("POST", "/api/studio/prepare", {"project": project}, timeout=60)


def render_project(project: dict, name: str = "", copy_to_shared: bool = True,
                   on_progress=None) -> dict:
    """Rend un projet v2 déjà construit (pas seulement les modèles « quote »)."""
    if not studio_available():
        raise RuntimeError(f"Studio vidéo indisponible sur {STUDIO}. Démarrez youtube_clipper (start_web.bat) puis réessayez.")
    nm = _slug(name or project.get("name") or "video")
    project = dict(project)
    project["name"] = nm
    # Validation avant rendu : on ne lance pas un rendu qui échouera à la fin.
    prep = prepare_project(project)
    if prep.get("errors"):
        raise RuntimeError(f"Projet invalide : {prep.get('errors')}")
    _api("POST", "/api/projects", {"name": nm, "project": project})
    job = _api("POST", "/api/exports", {"project": project, "name": nm, "overwrite": True})
    job_id = job.get("job_id")
    if not job_id:
        raise RuntimeError(f"Studio : aucun job_id renvoyé ({job})")

    deadline = time.time() + 900
    last: dict = {}
    while time.time() < deadline:
        last = _api("GET", f"/api/exports/{job_id}", timeout=30)
        status = str(last.get("status") or "")
        if on_progress:
            try:
                on_progress(status, last.get("progress"), last.get("message"))
            except Exception:
                pass
        if status in ("done", "completed", "success", "finished"):
            break
        if status in ("error", "failed", "cancelled"):
            err = re.sub(r"\x1b\[[0-9;]*m", "", str(last.get("error") or last))
            raise RuntimeError(f"Studio : rendu échoué — {err[:600]}")
        time.sleep(1.5)
    else:
        raise RuntimeError("Studio : délai de rendu dépassé (900 s)")

    info = last.get("result") or {}
    out = info.get("path") or ""
    if not out or not Path(out).is_file():
        cand = STUDIO_ROOT / "exports" / f"{nm}.mp4"
        out = str(cand) if cand.is_file() else ""
    if not out or not Path(out).is_file():
        raise RuntimeError(f"Studio : fichier de sortie introuvable ({last})")

    final = Path(out)
    if copy_to_shared:
        SHARED_VIDEO.mkdir(parents=True, exist_ok=True)
        dest = SHARED_VIDEO / f"{nm}.mp4"
        if final.resolve() != dest.resolve():
            shutil.copy2(final, dest)
        final = dest
    return {
        "path": final.as_posix(), "studio": True, "model": project.get("model", {}).get("id"),
        "frames": info.get("frames"), "duration": info.get("duration"),
        "width": info.get("width"), "height": info.get("height"),
        "has_audio": info.get("has_audio"),
        "size_bytes": final.stat().st_size,
        "lines": [str(l.get("text") or "") for sc in project.get("content", {}).get("scenes", [])
                  for l in sc.get("layers", []) if l.get("type") == "text"],
        "warnings": prep.get("warnings") or [],
    }


def render(slogan: str, lines: list[str], duration: float = 6.0,
           model_id: str = "quote_cinematic", copy_to_shared: bool = True,
           on_progress=None) -> dict:
    """Crée le projet « citation » puis le rend réellement."""
    model_id = check_model(model_id)
    project = build_project(slogan, lines, duration, model_id)
    return render_project(project, project["name"], copy_to_shared, on_progress)


# --------------------------------------------------------------------- faceless / templates

def library_templates() -> list[dict]:
    """Modèles de projets réellement présents dans la bibliothèque du studio."""
    data = _api("GET", "/api/library", timeout=30)
    return data.get("models") or []


def get_template(template_id: str) -> dict:
    data = _api("GET", f"/api/library/{template_id}", timeout=30)
    project = data.get("project")
    if not isinstance(project, dict):
        raise RuntimeError(f"Modèle de projet introuvable : {template_id}")
    return project


def _split_segments(script: str, max_scenes: int = 6) -> list[str]:
    """Découpe le script en scènes : une par paragraphe, puis groupes équilibrés.

    Une vidéo faceless doit avoir plusieurs beats visuels ; on vise 2 à
    `max_scenes` scènes sans jamais inventer de texte (découpage du script)."""
    script = (script or "").strip()
    if not script:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", script) if p.strip()]
    if len(paragraphs) < 2:
        sentences = [x.strip() for x in re.split(r"(?<=[.!?…])\s+", script) if x.strip()]
        paragraphs = sentences or [script]
    if len(paragraphs) <= 1:
        return paragraphs
    target = max(2, min(max_scenes, len(paragraphs)))
    # Grouper les paragraphes pour obtenir environ `target` scènes équilibrées.
    total = sum(len(p) for p in paragraphs)
    per_scene = max(1.0, total / target)
    out: list[str] = []
    cur = ""
    for para in paragraphs:
        if cur and len(cur) + 1 + len(para) > per_scene * 1.35:
            out.append(cur)
            cur = para
        else:
            cur = (cur + "\n" + para).strip() if cur else para
    if cur:
        out.append(cur)
    # Éviter une toute dernière scène (< 25 % de la moyenne) : la fusionner.
    if len(out) > 2 and len(out[-1]) < 0.25 * (total / len(out)):
        out[-2] = out[-2] + "\n" + out[-1]
        out.pop()
    return out


def build_faceless(script: str, *, name: str = "", fmt: str = "vertical",
                   voice_id: str = "", speed: float = 1.0,
                   scenes: list[dict] | None = None, theme: dict | None = None,
                   music_id: str = "", music_volume: float = 0.12,
                   template_id: str = "", language: str = "",
                   captions: bool = True, transition: str = "fade",
                   transition_frames: int = 12, effects: bool = True,
                   auto_background: bool = False) -> dict:
    """Construit un projet faceless PROFESSIONNEL : voix Piper, sous-titres
    synchronisés (markers), transitions de scènes, animations de texte pro
    (kinetic_letters/mask_reveal, shine, spring_pop) et images/vidéothèques par scène.

    - vertical (9:16) ou horizontal (16:9) ;
    - la durée des scènes est calée sur la durée RÉELLE de la voix ;
    - `scenes` = [{title, text, media_id|media_path}] pour contrôler les plans ;
    - aucun média inventé : sans media, fond animé du thème (ou auto_background
      si l'appelant l'assume comme simple fond graphique) ;
    - `captions=true` injecte les cues d'alignement TTS dans audio.markers : le
      rendu Remotion affiche les sous-titres mot-à-mot synchronisés avec la voix.
    """
    import copy
    fmt = str(fmt or "vertical").lower()
    horizontal = fmt in ("horizontal", "16:9", "paysage", "landscape", "youtube")
    model_id = "quote_horizontal" if horizontal else "quote_cinematic"
    tid = template_id or ("citation-horizontale" if horizontal else "recit-cinematique")
    base = get_template(tid)

    # 1) Voix réelle : Piper via le studio. La durée pilote le montage.
    tts = tts_generate(script, voice_id=voice_id, speed=speed, language=language)
    duration = float(tts.get("duration") or 0)
    if duration <= 0:
        raise RuntimeError("TTS : durée nulle, impossible de construire la vidéo.")

    # 2) Segments : fournis par l'appelant, sinon découpage du script.
    media_notes = []
    if scenes:
        segs = []
        for item in scenes:
            if isinstance(item, str):
                segs.append({"title": "", "text": item})
            elif isinstance(item, dict):
                media = str(item.get("media_id") or "")
                mpath = str(item.get("media_path") or "")
                if not media and mpath:
                    p = Path(mpath)
                    if not p.is_absolute():
                        p = Path("shared") / str(mpath).replace("shared/", "", 1)
                    if not p.is_file():
                        raise FileNotFoundError(f"média introuvable : {mpath}")
                    up = upload_media(p)
                    media = str(up.get("id") or "")
                    if not media:
                        raise RuntimeError(f"upload média échoué ({up})")
                    media_notes.append(f"{p.name} -> media://{media}")
                segs.append({"title": str(item.get("title") or ""),
                             "text": str(item.get("text") or ""),
                             "media_id": media.replace("media://", "")})
        segs = [x for x in segs if x["text"] or x["title"]]
    else:
        segs = [{"title": "", "text": x} for x in _split_segments(script)]
    if not segs:
        raise RuntimeError("Script vide : aucune scène à produire.")
    # Un titre court par scène, sans inventer de contenu : première phrase/clause.
    for seg in segs:
        if not seg["title"]:
            first = re.split(r"(?<=[.!?…])\s+|,\s+|\n", seg["text"], maxsplit=1)[0].strip()
            seg["title"] = (first[:70] + ("…" if len(first) > 70 else "")) or ""

    # 3) Durées proportionnelles au texte, total = durée réelle de la voix + marge.
    total = max(3.0, duration + 0.6)
    weights = [max(1, len(s["text"] or s["title"])) for s in segs]
    wsum = sum(weights) or 1
    durations = [max(1.2, total * w / wsum) for w in weights]
    scale = total / sum(durations)
    durations = [round(d * scale, 2) for d in durations]

    # 4) Scènes : structure v2 du modèle + animations/effets professionnels.
    base_scenes = base.get("content", {}).get("scenes") or []
    if not base_scenes:
        raise RuntimeError(f"Modèle {tid} sans scène.")
    proto = base_scenes[0]
    title_proto = next((l for l in proto.get("layers", []) if l.get("type") == "text"
                        and l.get("role") not in ("caption",)), None)
    caption_proto = next((l for l in proto.get("layers", []) if l.get("type") == "text"
                          and l.get("role") == "caption"), None)
    if title_proto is None and proto.get("layers"):
        title_proto = proto["layers"][0]
    last_i = len(segs) - 1
    scenes_out = []
    for i, seg in enumerate(segs):
        sc = copy.deepcopy(proto)
        sc["id"] = f"s{i + 1}"
        sc["label"] = (seg["title"] or f"Scène {i + 1}")[:60]
        sc["duration"] = durations[i]
        sc["hidden"] = False
        sc["transition"] = ({"type": transition, "frames": int(transition_frames)}
                            if i > 0 and transition and transition != "none" else
                            {"type": "none", "frames": 0})
        sc["effects"] = []
        layers = []
        if title_proto:
            title = copy.deepcopy(title_proto)
            title["id"] = f"title-{i + 1}"
            title["role"] = "hook" if i == 0 else ("reveal" if i == last_i else "body")
            title["text"] = seg["title"] or seg["text"][:70]
            anim = title.setdefault("animation", {})
            if effects:
                if i == 0:
                    anim["in"] = "mask_reveal"
                    anim["unit"] = "line"
                    title["effects"] = [{"id": "shine",
                                         "params": {"once": True, "period_frames": 60,
                                                    "width": 0.2, "intensity": 1.4, "opacity": 0.4}}]
                elif i == last_i:
                    anim["in"] = "scale"
                    title["effects"] = [{"id": "spring_pop",
                                         "params": {"damping": 18, "stiffness": 160, "mass": 1,
                                                    "overshoot": 1.06, "rotate_deg": 0}}]
                else:
                    anim["in"] = "slide_up"
                    anim["unit"] = "word" if len(str(title["text"]).split()) <= 7 else "line"
                    title["effects"] = []
            layers.append(title)
        if caption_proto:
            cap = copy.deepcopy(caption_proto)
            cap["id"] = f"caption-{i + 1}"
            cap["role"] = "caption"
            cap["text"] = seg["text"]
            layers.append(cap)
        if not layers:
            raise RuntimeError("Modèle sans calque texte exploitable.")
        sc["layers"] = layers
        sc.setdefault("background", {})
        if seg.get("media_id"):
            sc["background"]["media"] = f"media://{seg['media_id']}"
            sc["background"]["fit"] = "cover"
            sc["background"]["animation"] = "zoom_slow" if i % 2 == 0 else "zoom_out"
        else:
            sc["background"]["media"] = ""
            sc["background"]["animation"] = "zoom_slow" if i % 2 == 0 else "zoom_out"
        if effects:
            if i == 0:
                sc["effects"].append({"id": "light_leak",
                                      "params": {"intensity": 0.08, "size": 0.6, "cycle_frames": 240}})
            elif i == last_i:
                sc["effects"].append({"id": "color_grade",
                                      "params": {"look": "teal_orange", "strength": 0.12,
                                                 "contrast": 1.04, "vignette": 0.08}})
        scenes_out.append(sc)

    project = copy.deepcopy(base)
    project["name"] = _slug(name or script[:40] or "faceless")
    project["model"] = {"id": model_id, "version": 1}
    project["content"]["scenes"] = scenes_out
    project["export"]["width"] = 1920 if horizontal else 1080
    project["export"]["height"] = 1080 if horizontal else 1920
    project["export"]["fps"] = 30
    if theme:
        project.setdefault("theme", {}).update({k: v for k, v in theme.items() if v is not None})
    project.setdefault("audio", {})
    project["audio"].update({
        "voice": str(tts.get("ref") or ""),
        "voice_volume": 1.0,
        "enabled": True,
        "music": (f"media://{str(music_id).replace('media://', '')}" if music_id else ""),
        "music_volume": float(music_volume),
    })
    cues = tts.get("cues") or []
    if captions and cues:
        project["audio"]["captions_enabled"] = True
        project["audio"]["markers"] = cues
    else:
        project["audio"]["captions_enabled"] = False
        project["audio"]["markers"] = []
    project.setdefault("content", {})["signature"] = {
        "enabled": False, "media": "", "handle": "", "name": ""}
    return {"project": project, "tts": tts, "segments": segs,
            "duration": total, "model": model_id, "template": tid,
            "captions": bool(captions and cues), "media_notes": media_notes,
            "effects": bool(effects),
            "transition": transition if transition and transition != "none" else "none"}


def tts_voices() -> list[dict]:
    data = _api("GET", "/api/tts/status", timeout=30)
    return [v for v in (data.get("voices") or []) if v.get("ready")]


def tts_generate(text: str, voice_id: str = "", speed: float = 1.0,
                 language: str = "", timeout: float = 600.0) -> dict:
    """Synthèse Piper réelle + alignement des sous-titres (via job studio)."""
    text = (text or "").strip()
    if not text:
        raise RuntimeError("TTS : texte vide.")
    voices = tts_voices()
    if not voices:
        raise RuntimeError("TTS : aucune voix installée/prête dans le studio.")
    if not voice_id:
        lang = (language or "fr").lower()[:2]
        pick = next((v for v in voices if str(v.get("language") or "").lower()[:2] == lang), None)
        pick = pick or voices[0]
        voice_id = str(pick.get("id") or "")
    if not any(str(v.get("id")) == voice_id for v in voices):
        raise RuntimeError(f"TTS : voix inconnue ou non prête '{voice_id}'. Disponibles : "
                           + ", ".join(str(v.get("id")) for v in voices))
    job = _api("POST", "/api/tts/generate",
               {"text": text, "voice_id": voice_id, "speed": float(speed)}, timeout=60)
    jid = job.get("job_id")
    if not jid:
        raise RuntimeError(f"TTS : aucun job_id ({job})")
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = _api("GET", f"/api/jobs/{jid}", timeout=30)
        status = str(last.get("status") or "")
        if status == "done":
            break
        if status in ("error", "cancelled"):
            raise RuntimeError(f"TTS {status} : {last.get('error') or last.get('message')}")
        time.sleep(1.0)
    else:
        raise RuntimeError("TTS : délai dépassé.")
    res = last.get("result") or {}
    if not res.get("ref"):
        raise RuntimeError(f"TTS : résultat sans média ({res})")
    return {"ref": res.get("ref"), "media_id": res.get("media_id"),
            "duration": float(res.get("duration") or 0),
            "voice": res.get("voice") or voice_id,
            "cues": res.get("cues") or [], "job_id": jid}


# --------------------------------------------------------------------- montage

def upload_media(path: str | Path) -> dict:
    """POST /api/media/upload en multipart avec un MIME vidéo explicite."""
    import uuid
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"média introuvable: {p}")
    boundary = "----gw" + uuid.uuid4().hex
    head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"{p.name}\"\r\nContent-Type: video/mp4\r\n\r\n").encode()
    body = head + p.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(STUDIO + "/api/media/upload", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read() or b"{}")


def ensure_audio(path: str | Path, out_dir: str | Path | None = None) -> tuple[Path, str]:
    """Garantit une piste audio (vérifiée par ffprobe). Ajoute une piste muette si absente."""
    p = Path(path)
    info = probe(p)
    if not info.get("ok"):
        # ffprobe absent : on ne peut pas garantir -> erreur claire, pas de crash ffmpeg.
        raise RuntimeError(f"Impossible de vérifier l'audio de {p.name} : {info.get('error')}")
    if info.get("has_audio"):
        return p, "audio présent (vérifié ffprobe)"
    exe = _find_exe("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg introuvable : impossible d'ajouter une piste audio silencieuse.")
    dest_dir = Path(out_dir) if out_dir else (SHARED_VIDEO / "_tmp")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{p.stem}_audio.mp4"
    dur = max(0.5, float(info.get("duration") or 1.0))
    cmd = [exe, "-y", "-i", str(p),
           "-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate=48000",
           "-shortest", "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", str(dest)]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                         encoding="utf-8", errors="replace")
    if res.returncode != 0 or not dest.is_file():
        raise RuntimeError(f"ajout d'une piste audio impossible: {(res.stderr or '')[-300:]}")
    return dest, f"piste silencieuse ajoutée ({dur:.1f}s)"


def montage(clips: list[str | Path], transition_seconds: float = 0.35,
            out_name: str = "montage", copy_to_shared: bool = True) -> dict:
    """Montage réel via POST /api/montage ; vérifie/ajoute l'audio avant."""
    if not studio_available():
        raise RuntimeError(f"Studio vidéo indisponible sur {STUDIO}.")
    if not clips:
        raise ValueError("Aucun clip fourni pour le montage.")
    cuts, notes = [], []
    for clip in clips:
        src, note = ensure_audio(clip)
        notes.append(f"{Path(clip).name}: {note}")
        up = upload_media(src)
        mid = up.get("id")
        if not mid:
            raise RuntimeError(f"upload du média échoué ({up})")
        info = probe(src)
        dur = max(0.5, float(info.get("duration") or 2.0))
        cuts.append({"media": f"media://{mid}", "in": 0, "out": round(dur, 2)})
    edl = {"cuts": cuts, "transition_seconds": transition_seconds}
    val = _api("POST", "/api/montage/validate", {"edl": edl}, timeout=60)
    if not val.get("valid"):
        raise RuntimeError(f"EDL invalide: {val.get('errors')}")
    job = _api("POST", "/api/montage", {"edl": edl, "name": out_name, "overwrite": True}, timeout=60)
    job_id = job.get("job_id")
    if not job_id:
        raise RuntimeError(f"Studio : aucun job_id de montage ({job})")
    deadline = time.time() + 900
    last: dict = {}
    while time.time() < deadline:
        last = _api("GET", f"/api/montage/{job_id}", timeout=30)
        status = str(last.get("status") or "")
        if status in ("done", "completed", "success", "finished"):
            break
        if status in ("error", "failed", "cancelled"):
            err = re.sub(r"\x1b\[[0-9;]*m", "", str(last.get("error") or last))
            raise RuntimeError(f"Studio : montage échoué — {err[:600]}")
        time.sleep(1.5)
    else:
        raise RuntimeError("Studio : délai de montage dépassé (900 s)")
    info = last.get("result") or {}
    out = info.get("path") or str(STUDIO_ROOT / "exports" / f"{out_name}.mp4")
    final = Path(out)
    if not final.is_file():
        raise RuntimeError(f"Studio : fichier de montage introuvable ({last})")
    if copy_to_shared and final.suffix == ".mp4":
        SHARED_VIDEO.mkdir(parents=True, exist_ok=True)
        dest = SHARED_VIDEO / f"{_slug(out_name)}.mp4"
        shutil.copy2(final, dest)
        final = dest
    return {"path": final.as_posix(), "cuts": len(cuts), "duration": info.get("duration"),
            "width": info.get("width"), "height": info.get("height"),
            "has_audio": info.get("has_audio"), "size_bytes": final.stat().st_size,
            "audio_notes": notes}


# --------------------------------------------------------------------- styles (direction artistique)

# Francais (parle par l'utilisateur) -> termes du catalogue anglais (familles
# de recettes + mots des fiches). Une seule table, assumée, pas de devinette.
STYLE_QUERY_FR_EN: dict[str, str] = {
    "papier": "paper", "carte": "card", "encre": "ink", "peinture": "paint",
    "aquarelle": "watercolor", "crayon": "crayon", "fusain": "chalk",
    "tableau": "chalkboard", "neon": "neon", "lumiere": "light", "lueur": "glow",
    "film": "film", "vieux": "vintage", "archive": "archive", "journal": "news",
    "actualite": "news", "cartoon": "cartoon", "dessin": "sketch", "manga": "manga",
    "anime": "anime", "bulle": "comic", "geometrie": "geometric", "bauhaus": "bauhaus",
    "suisse": "swiss", "art deco": "deco", "mecanique": "mechanism",
    "plan": "blueprint", "diagramme": "diagram", "donnees": "data",
    "graphique": "chart", "carte": "map", "isometrie": "isometric",
    "3d": "iso", "jouet": "toy", "pixel": "pixel", "jeu": "game",
    "ordinateur": "crt", "bureau": "desktop", "taille": "cutout",
    "vitrail": "stained", "or": "gilded", "bois": "woodcut",
    "gravure": "engraving", "risographie": "riso", "serigraphie": "screen",
    "demie": "halftone", "collage": "collage", "documentaire": "documentary",
    "enquete": "investigation", "thermique": "thermal", "satellite": "satellite",
}


def _style_query_candidates(query: str) -> list[str]:
    """Requetes a tenter : la demande telle quelle, puis chaque equivalent anglais.

    Le serveur filtre sur « la fiche contient la chaine complete » : coller les
    synonymes a la suite ne marcherait pas (« papier paper » ne matche rien).
    On teste donc les candidats un par un.
    """
    q = (query or "").strip()
    if not q:
        return [""]
    lower = q.lower()
    out = [q]
    for fr, en in STYLE_QUERY_FR_EN.items():
        if fr in lower and en.lower() not in lower and en not in out:
            out.append(en)
    return out


def styles_list(query: str = "", category: str = "", limit: int = 40) -> dict:
    """Catalogue RÉEL des styles du studio (fiches Lemo-Opuscar + styles perso).

    Le catalogue est anglais : on teste les equivalents francais courants plutôt
    que de renvoyer vide sur « papier ». Les expansions viennent des familles de
    recettes (web/src/remotion/style/recipes.json), rien d'inventé.
    """
    limit_n = max(1, min(int(limit or 40), 100))
    tried: list[str] = []
    data: dict = {"styles": []}
    for candidate in _style_query_candidates(query):
        tried.append(candidate)
        data = _api("GET", "/api/styles?" + urllib.parse.urlencode(
            {"q": candidate, "category": category, "limit": limit_n}), timeout=30)
        if data.get("styles"):
            break
    meta = _api("GET", "/api/styles/meta", timeout=30)
    styles = data.get("styles") or []
    return {
        "count": data.get("count", len(styles)),
        "total_catalogue": meta.get("count"),
        "queried": tried,
        "categories": meta.get("categories") or [],
        "styles": [{
            "id": s.get("id"),
            "name": s.get("name"),
            "category": s.get("category"),
            "tags": (s.get("tags") or [])[:4],
            "formats": s.get("aspect_ratios") or [],
            "fidelity": s.get("fidelity"),
            "source": s.get("source") or "lemo",
            # niveau de rendu REEL : port = technique portee, family = rendu par
            # la famille de motifs, none = pas de recette (donc pas de rendu dedie)
            "render_level": s.get("render_level") or "none",
            "render_family": s.get("render_family"),
        } for s in styles],
    }


def style_get(style_id: str) -> dict:
    """Fiche complète d'un style (document lisible) — aucune valeur inventée."""
    return _api("GET", f"/api/styles/{style_id}", timeout=30)


def style_apply(style_id: str, brief: dict | None = None) -> dict:
    """Crée un projet neuf AU style choisi : textes du brief, recette embarquée."""
    payload = {k: v for k, v in (brief or {}).items() if v not in (None, "")}
    return _api("POST", f"/api/styles/{style_id}/apply", payload, timeout=90)


def style_restyle(project_name: str, style_id: str, overrides: dict | None = None) -> dict:
    """Change le style d'un projet DÉJÀ généré, sans toucher textes, médias, minutage.

    `overrides` = réglages fins demandés par l'utilisateur, sous forme
    "section.cle" : palette.background, palette.accent, texture.grain,
    texture.halftone, motif.density, type.heading.font, type.heading.uppercase,
    motion.in, motion.transition... Le studio refuse une clé ou une valeur
    inconnue au lieu de l'ignorer en silence.
    """
    body: dict = {"style_id": style_id}
    if overrides:
        body["overrides"] = overrides
    return _api("POST", f"/api/projects/{project_name}/restyle", body, timeout=90)
