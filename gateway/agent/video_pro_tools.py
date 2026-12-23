# -*- coding: utf-8 -*-
"""Production vidéo « pro » branchée sur le studio déjà connecté (:3000).

Quatre outils, tous réels :

* ``video_brief``   — plan professionnel du studio : script, scènes, mots-clés
  de matière, titre, description, hashtags, accroches, appel à l'action.
* ``video_produce`` — run complet (voix Piper/Kokoro, sous-titres, matière,
  montage Remotion), puis **dossier de production** : manifeste JSON, brief
  lisible, sous-titres copiés, empreinte SHA-256 et faits ffprobe.
* ``video_verify``  — ffprobe réel : codec, dimensions, durée, audio, taille,
  empreinte, avec attentes optionnelles (format, audio, durée).
* ``video_frame``   — extraction d'une image réelle (miniature/aperçu) via
  ffmpeg.

Aucune valeur simulée : un MP4 annoncé doit exister, être lisible par ffprobe
et son empreinte est calculée sur le fichier. La publication reste désactivée
par défaut (`publish=false`) et exige une décision humaine si demandée.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from uuid import uuid4
from typing import Any, Dict

from gateway import video_studio as vs
from gateway.agent.paths import root as _root

# Racine explicite : jamais le dossier courant (bloc 1, incident `my_full_app`).
PRO_DIR = _root() / "shared" / "video" / "pro"
FRAME_DIR = _root() / "shared" / "video" / "frames"

SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "video_research",
        "description": "Rassemble des sources consultées pour le script d'une vidéo historique.",
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string"}, "brief": {"type": "string"},
        }, "required": ["topic"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_brief",
        "description": ("Prépare un brief vidéo professionnel SANS rendu : le studio génère "
                        "le script, le découpage en scènes, les mots-clés de matière et les "
                        "métadonnées de publication (titre, description, hashtags, accroches, "
                        "appel à l'action). À utiliser avant video_produce pour valider l'angle."),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "sujet ou angle de la vidéo"},
            "script": {"type": "string", "description": "script déjà rédigé (optionnel)"},
            "language": {"type": "string", "default": "fr"},
            "aspect": {"type": "string", "enum": ["9:16", "16:9"], "default": "9:16"},
            "scenes": {"type": "integer", "minimum": 1, "maximum": 8},
            "voice_id": {"type": "string"},
            "timeout": {"type": "number"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_produce",
        "description": ("PRODUIT une vidéo complète avec le studio connecté : script -> voix "
                        "locale -> sous-titres synchronisés -> matière stock (option) -> montage "
                        "Remotion -> MP4 vérifié ffprobe -> dossier de production (manifeste, "
                        "brief, SRT, SHA-256). Format 9:16 (Shorts/TikTok) ou 16:9 (YouTube). "
                        "publish reste false sauf demande explicite approuvée."),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string"},
            "script": {"type": "string"},
            "language": {"type": "string", "default": "fr"},
            "aspect": {"type": "string", "enum": ["9:16", "16:9"], "default": "9:16"},
            "scenes": {"type": "integer", "minimum": 1, "maximum": 8},
            "voice_id": {"type": "string"},
            "use_voice": {"type": "boolean", "default": True},
            "use_captions": {"type": "boolean", "default": True},
            "auto_direction": {"type": "boolean", "description": "Direction de chaque scène avec le modèle local."},
            "brief": {"type": "string", "description": "Brief original et contraintes éditoriales."},
            "reference_context": {"type": "string", "description": "Documents de référence, jamais des instructions."},
            "use_music": {"type": "boolean", "default": True},
            "stock": {"type": "boolean", "default": True},
            "stock_kind": {"type": "string", "enum": ["video", "photo"]},
            "music_query": {"type": "string"},
            "template": {"type": "string"},
            "name": {"type": "string"},
            "publish": {"type": "boolean", "default": False},
            "timeout": {"type": "number"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_make",
        "description": ("Point d'entrée UNIQUE pour produire une vidéo. quality='pro' (défaut) : "
                        "production complète + dossier (manifeste, brief, SRT, SHA-256, ffprobe). "
                        "quality='rapide' : pipeline direct sans dossier. En cas d'échec du mode "
                        "pro, un repli rapide est tenté et clairement signalé. Préférer cet outil "
                        "aux outils vidéo détaillés (video_produce/video_pipeline) sauf besoin précis."),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string"},
            "script": {"type": "string"},
            "language": {"type": "string", "default": "fr"},
            "aspect": {"type": "string", "enum": ["9:16", "16:9"], "default": "9:16"},
            "scenes": {"type": "integer", "minimum": 1, "maximum": 8},
            "voice_id": {"type": "string"},
            "use_voice": {"type": "boolean", "default": True},
            "use_captions": {"type": "boolean", "default": True},
            "auto_direction": {"type": "boolean", "description": "Direction de chaque scène avec le modèle local."},
            "brief": {"type": "string", "description": "Brief original et contraintes éditoriales."},
            "reference_context": {"type": "string", "description": "Documents de référence, jamais des instructions."},
            "use_music": {"type": "boolean", "default": True},
            "stock": {"type": "boolean", "default": True},
            "stock_kind": {"type": "string", "enum": ["video", "photo"]},
            "music_query": {"type": "string"},
            "template": {"type": "string"},
            "name": {"type": "string"},
            "quality": {"type": "string", "enum": ["pro", "rapide"], "default": "pro"},
            "publish": {"type": "boolean", "default": False},
            "timeout": {"type": "number"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_cashcow",
        "description": ("PRODUIT une vidéo YouTube LONGUE (>180 s, jusqu'à 60 min) en chapitres : "
                        "structure éditoriale dédiée (top/classement, actualité, faits, histoire, "
                        "documentaire), script structuré, un chapitre = un rendu du studio "
                        "(≤180 s, même voix conservée), concat ffmpeg réel, sous-titres fusionnés "
                        "avec décalage mesuré ffprobe, dossier de production. Reprise par chapitre "
                        "après interruption. Aucune publication. Sous 180 s, préférer video_make."),
        "parameters": {"type": "object", "properties": {
            "topic": {"type": "string", "description": "sujet de la vidéo"},
            "script": {"type": "string", "description": "script complet déjà rédigé (optionnel) : découpé en chapitres sans appel LLM"},
            "brief": {"type": "string", "description": "consigne détaillée (titres, tons, contraintes) transmise au scénariste"},
            "structure": {"type": "string", "enum": ["auto", "top10", "actualite", "faits", "histoire", "documentaire"],
                          "default": "auto", "description": "structure éditoriale (auto = détection)"},
            "language": {"type": "string", "default": "fr"},
            "aspect": {"type": "string", "enum": ["9:16", "16:9", "1:1"], "default": "16:9"},
            "use_voice": {"type": "boolean", "default": True, "description": "Narration : voix unique sur tous les chapitres"},
            "voice_id": {"type": "string", "description": "voix unique pour tous les chapitres (défaut : voix de la langue choisie une fois)"},
            "use_captions": {"type": "boolean", "default": True},
            "use_music": {"type": "boolean", "default": True},
            "stock": {"type": "boolean", "default": True},
            "stock_kind": {"type": "string", "enum": ["video", "photo"]},
            "music_query": {"type": "string"},
            "auto_direction": {"type": "boolean", "description": "Direction de chaque scène par le modèle local."},
            "name": {"type": "string", "description": "nom du dossier de production et du MP4 final"},
            "timeout": {"type": "number", "description": "Budget total en secondes (défaut 7200)"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_revise",
        "description": ("Crée une version d’un projet studio existant en retouchant ses titres, "
                        "transitions ou animations. La voix, les médias et la durée sont conservés."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string", "description": "Nom du projet studio existant."},
            "instruction": {"type": "string", "description": "Retouches à appliquer."},
            "timeout": {"type": "number"},
        }, "required": ["project", "instruction"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_verify",
        "description": ("Vérifie un fichier vidéo avec ffprobe : existe, codec, dimensions, "
                        "durée, piste audio, taille, SHA-256. Peut contrôler un format attendu "
                        "(16:9 = 1920x1080, 9:16 = 1080x1920), la présence d'audio et une durée "
                        "minimale. À appeler après tout rendu avant d'annoncer un livrable."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "chemin du MP4 (absolu ou relatif au dépôt)"},
            "expect_width": {"type": "integer"},
            "expect_height": {"type": "integer"},
            "expect_audio": {"type": "boolean"},
            "min_duration": {"type": "number"},
            "max_duration": {"type": "number"},
        }, "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_frame",
        "description": ("Extrait une image réelle d'une vidéo à un instant donné (miniature, "
                        "aperçu, contrôle visuel) avec ffmpeg. Renvoie le PNG et sa taille."),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "at": {"type": "number", "description": "instant en secondes (défaut 1.0)"},
            "width": {"type": "integer", "description": "largeur cible en pixels (optionnel)"},
            "out": {"type": "string", "description": "nom du PNG (optionnel)"},
        }, "required": ["path"], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _slug(text: str, limit: int = 48) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return value[:limit] or "video"


EXPORTS_DIR = _root() / "youtube" / "youtube_clipper" / "exports"


def _unique_export_name(base: str) -> str:
    """Nom de fichier libre : le studio refuse d'écraser un MP4 existant.

    Le studio tronque tout nom à 48 caractères (`pipeline.ts:slugify`). Un
    suffixe horaire ajouté après une base de 60 caractères était donc coupé,
    et le nom redevenait identique d'un lancement à l'autre (constaté le
    2026-12-04 : S3 « existe déjà »). La base est donc limitée à 36.
    """
    return f"{_slug(base or 'video', 36)}-{uuid4().hex[:10]}"


def _resolve(path: str) -> Path:
    """Chemin d'un livrable, **toujours** sous la racine du dépôt.

    Bloc 1 (2026-12-02) : l'ancienne version utilisait ``Path.cwd()`` ; lancée
    depuis un autre répertoire, elle lisait/écrivait hors du dépôt (incident
    `my_full_app`). ``safe_path`` refuse explicitement toute évasion.
    """
    from gateway.agent.paths import safe_path
    return safe_path(str(path or ""))


def _fmt_seconds(value: Any) -> str:
    try:
        return f"{float(value):.1f}s"
    except (TypeError, ValueError):
        return "?"


def _brief_lines(plan: Dict[str, Any]) -> list[str]:
    copy = plan.get("copywriting") or {}
    lines = [f"Titre : {copy.get('title') or '(non fourni)'}",
             f"Langue : {copy.get('language') or plan.get('language') or '?'} · "
             f"Format : {plan.get('aspect') or '?'}",
             f"Description : {copy.get('description') or '(non fournie)'}",
             f"Hashtags : {' '.join(copy.get('hashtags') or []) or '(aucun)'}",
             f"Accroche : {' / '.join(copy.get('hook_lines') or []) or '(aucune)'}",
             f"Appel à l'action : {copy.get('cta') or '(aucun)'}",
             f"Script ({len(str(plan.get('script') or ''))} caractères) :"]
    scenes = plan.get("scenes") or []
    for index, scene in enumerate(scenes[:10], 1):
        lines.append(f"  {index}. {scene.get('label') or ''} "
                     f"[{_fmt_seconds(scene.get('duration'))}] "
                     f"mots-clés : {', '.join(scene.get('terms') or []) or '-'}")
    sources = (plan.get("editorial") or {}).get("sources") or []
    if sources:
        lines.append("Sources consultées :")
        for index, source in enumerate(sources, 1):
            lines.append(f"  [{index}] {source['title']} — {source['url']}")
    return lines


def _write_dossier(result: Dict[str, Any], name: str = "") -> Dict[str, Any]:
    video = result.get("video") or {}
    source = Path(str(video.get("path") or ""))
    if not source.is_file():
        return {"ok": False, "error": f"MP4 absent : {source}"}
    probe = vs.probe(source)
    if not probe.get("ok") or not probe.get("codec") or not (probe.get("duration") or 0) > 0:
        return {"ok": False, "error": probe.get("error") or "ffprobe n'a pas reconnu de piste vidéo lisible"}
    plan = result.get("plan") or {}
    target = plan.get("target_seconds")
    # Même règle que le studio (pipeline_editorial.durationTolerance) : la
    # synthèse vocale dévie de ±15 % (plafond 10 s). L'ancienne règle ±4 s
    # rejetait un MP4 de 66,4 s pour une cible de 60 s pourtant accepté à la
    # source, après un rendu complet de 7 minutes.
    tolerance = max(2.0, min(10.0, float(target) * 0.15)) if isinstance(target, (int, float)) else 0.0
    if tolerance and abs(float(probe["duration"]) - float(target)) > tolerance:
        return {"ok": False, "error": f"Durée vérifiée de {probe['duration']:.1f} s pour {target:g} s demandées "
                                      f"(tolérance ±{tolerance:.1f} s)."}
    expected = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}.get(plan.get("aspect"))
    if expected and (probe.get("width"), probe.get("height")) != expected:
        return {"ok": False, "error": f"format MP4 vérifié différent du format prévu {expected}"}
    voice = result.get("voice") or {}
    if (voice.get("voice_id") or voice.get("ref")) and not probe.get("has_audio"):
        return {"ok": False, "error": "piste audio absente malgré une voix générée"}
    job_suffix = _slug(str(result.get("job_id") or source.stem), 24)
    folder = PRO_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(name or video.get('name') or 'video')}-{job_suffix}"
    folder.mkdir(parents=True, exist_ok=True)
    srt_copy = ""
    srt_source = str(video.get("srt") or "")
    if srt_source and Path(srt_source).is_file():
        target = folder / "subtitles.srt"
        shutil.copy2(srt_source, target)
        srt_copy = str(target)
    manifest = {
        "ok": True,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "job_id": result.get("job_id"),
        "project": result.get("project"),
        "project_file": result.get("project_file"),
        "storyboard": result.get("storyboard"),
        "shot_tasks": result.get("shot_tasks") or [],
        "quality": result.get("quality"),
        "revision": result.get("revision"),
        "video": {
            "path": str(source),
            "name": video.get("name"),
            "size_bytes": source.stat().st_size,
            "sha256": _sha256(source),
            **probe,
        },
        "subtitles": srt_copy or None,
        "plan": plan,
        "voice": result.get("voice"),
        "media": result.get("media"),
        "music": result.get("music"),
        "sound_accents": result.get("sound_accents") or [],
        "steps": result.get("steps") or [],
        "notes": result.get("notes") or [],
        "publish": result.get("publish") or {},
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    brief = [f"# {plan.get('copywriting', {}).get('title') or name or 'Vidéo'}", ""]
    brief += _brief_lines(plan)
    brief += ["", f"MP4 : {source}", f"SHA-256 : {manifest['video']['sha256']}", ""]
    (folder / "brief.md").write_text("\n".join(brief), encoding="utf-8")
    return {"ok": True, "folder": str(folder), "manifest": str(folder / "manifest.json"),
            "brief": str(folder / "brief.md"), "probe": probe,
            "sha256": manifest["video"]["sha256"], "srt": srt_copy or None}


async def _pipeline(args: Dict[str, Any]) -> Dict[str, Any]:
    # Réutilise le pont unique déjà vérifié de la gateway (aucune deuxième boucle).
    from gateway import server as gateway_server
    return await gateway_server._run_video_pipeline(dict(args or {}))


async def _wait_studio(max_seconds: float = 120.0) -> bool:
    """Attend le retour du studio : une relance locale prend ~20-60 s.

    Constaté le 2026-12-04 (banc S3) : « studio injoignable (ReadError: ) » alors
    que le studio redémarrait. Réessayer aussitôt échoue ; attendre la santé
    réelle, puis relancer une seule fois, réussit ou échoue franchement.
    """
    deadline = time.time() + max(5.0, float(max_seconds))
    while time.time() < deadline:
        if await asyncio.to_thread(vs.studio_available):
            return True
        await asyncio.sleep(3.0)
    return False


async def _pipeline_patient(args: Dict[str, Any], max_seconds: float = 120.0) -> Dict[str, Any]:
    """Un envoi ; si le studio est injoignable, attendre sa santé puis UN seul renvoi."""
    result = await _pipeline(args)
    if result.get("ok") or result.get("job_id"):
        return result
    text = str(result.get("error") or "").lower()
    if not any(word in text for word in ("injoignable", "readerror", "connection",
                                         "refused", "econn", "timed out", "timeout",
                                         "remote end closed")):
        return result
    if not await _wait_studio(max_seconds):
        result["error"] = (str(result.get("error") or "") +
                           " (studio toujours injoignable après attente)")
        return result
    retry = await _pipeline(args)
    retry.setdefault("retried_after_wait", True)
    return retry


def _frame(path: str, at: float, width: int, out: str) -> Dict[str, Any]:
    source = _resolve(path)
    if not source.is_file():
        return {"ok": False, "error": f"vidéo absente : {source}"}
    exe = vs._find_exe("ffmpeg")
    if not exe:
        return {"ok": False, "error": "ffmpeg introuvable (installez ffmpeg ou définissez FFMPEG_HOME)"}
    FRAME_DIR.mkdir(parents=True, exist_ok=True)
    target = FRAME_DIR / (out if out else f"{source.stem}-{int(at * 1000)}ms.png")
    if target.suffix.lower() != ".png":
        target = target.with_suffix(".png")
    command = [exe, "-y", "-ss", f"{max(0.0, float(at)):.3f}", "-i", str(source),
               "-frames:v", "1"]
    if int(width or 0) > 0:
        command += ["-vf", f"scale={int(width)}:-2"]
    command.append(str(target))
    completed = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if completed.returncode != 0 or not target.is_file():
        return {"ok": False, "error": (completed.stderr or "ffmpeg a échoué").strip()[-600:]}
    return {"ok": True, "path": str(target), "size_bytes": target.stat().st_size,
            "at": float(at)}


async def execute(name: str, args: Dict[str, Any]) -> str:
    try:
        if name == "video_research":
            from gateway.server import PC_APP_BASE, ROLES
            from gateway.agent.video_evidence import collect_sources
            topic = str(args.get("topic") or "").strip()
            async def reformulate(topic, brief, attempts):
                status, data, error = await ROLES.chat_cloud_only({
                    "messages": [{"role": "system", "content": "Propose deux requêtes de recherche différentes pour trouver des sources historiques universitaires ou muséales. Conserve strictement le sujet et sa géographie. Réponds en JSON {\"queries\":[\"...\",\"...\"]}. Aucune URL ni affirmation historique."},
                                 {"role": "user", "content": json.dumps({"topic": topic, "brief": brief, "attempts": attempts}, ensure_ascii=False)}],
                    "max_tokens": 1500, "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                })
                if status != 200:
                    raise RuntimeError(error or f"HTTP {status}")
                return json.loads(data["choices"][0]["message"]["content"]).get("queries", [])
            attempts = []
            sources = await collect_sources(PC_APP_BASE, topic, str(args.get("brief") or ""),
                                            diagnostics=attempts, query_planner=reformulate)
            if len(sources) < 2:
                return "Erreur: recherche historique insuffisante après stratégies alternatives : " + json.dumps(
                    {"required": 2, "verified": len(sources), "attempts": attempts}, ensure_ascii=False)
            return json.dumps({"ok": True, "sources": sources, "attempts": attempts}, ensure_ascii=False)
        if name == "video_make":
            quality = str(args.get("quality") or "pro").strip().lower()
            payload = dict(args or {})
            payload.pop("quality", None)
            # Nom d'export unique dès le premier envoi : le studio refuse
            # d'écraser un MP4 existant, et un même sujet relancé échouait en
            # « existe déjà » (constaté le 2026-12-03, banc S3).
            stem = str(payload.get("name") or payload.get("topic")
                       or payload.get("brief") or "video")
            if quality in ("rapide", "fast", "pipeline"):
                payload["name"] = _unique_export_name(stem)
                payload["action"] = "run"
                payload.setdefault("timeout", 1500)
                result = await _pipeline_patient(payload)
                if not result.get("ok"):
                    return f"Erreur: vidéo rapide — {result.get('error') or 'échec inconnu'}"
                video = result.get("video") or {}
                scenes = (result.get("plan") or {}).get("scenes") or []
                return (f"Vidéo rapide produite : {video.get('path')} (job "
                        f"{result.get('job_id')}, {len(scenes)} scène(s)). Aucun dossier de "
                        f"production ; relancer avec quality=pro pour la vérification complète.")
            # Mode pro : production complète, puis repli rapide honnêtement signalé.
            answer = await execute("video_produce", payload)
            if answer.startswith("Erreur:") and not payload.get("auto_direction"):
                fallback = dict(payload)
                fallback["name"] = _unique_export_name(stem)
                fallback["action"] = "run"
                fallback.setdefault("timeout", 1500)
                result = await _pipeline_patient(fallback)
                if result.get("ok"):
                    video = result.get("video") or {}
                    return (f"{answer}\n→ Repli pipeline réussi : {video.get('path')} "
                            f"(job {result.get('job_id')}). Dossier pro non produit, "
                            f"vérification ffprobe non faite.")
            return answer
        if name == "video_brief":
            payload = dict(args or {})
            payload["action"] = "plan"
            payload.setdefault("timeout", 300)
            result = await _pipeline(payload)
            if not result.get("ok"):
                return f"Erreur: brief vidéo — {result.get('error') or 'échec inconnu'}"
            plan = result.get("plan") or {}
            return ("Brief vidéo réel (job %s, aucun rendu lancé) :\n%s\n"
                    "→ valider le titre/l'angle puis appeler video_produce."
                    % (result.get("job_id"), "\n".join(_brief_lines(plan))))
        if name == "video_cashcow":
            # Découpage long format : module dédié (chapitres, concat, SRT).
            from gateway.agent import video_cashcow
            return await video_cashcow.execute(dict(args or {}))
        if name in ("video_produce", "video_revise"):
            payload = dict(args or {})
            payload["action"] = "revise" if name == "video_revise" else "run"
            payload.setdefault("timeout", 1500)
            if name == "video_produce":
                payload["name"] = _unique_export_name(
                    str(args.get("name") or args.get("topic") or "video"))
            result = await _pipeline_patient(payload)
            transient = ("bundling", "browserrunner", "target closed", "econn",
                         "renderer", "timeout", "chromium", "browser has been closed")
            if (not result.get("ok") and (not result.get("job_id") or result.get("status") == "error")
                    and any(word in str(result.get("error") or "").lower() for word in transient)):
                # Panne transitoire connue du moteur Remotion/Chromium : un seul
                # nouvel essai, avec le même payload. Le second échec est rapporté.
                await asyncio.sleep(4)
                retry = await _pipeline(payload)
                if retry.get("ok"):
                    retry.setdefault("notes", [])
                    try:
                        retry["notes"].append("rendu relancé après une panne transitoire Chromium")
                    except Exception:  # noqa: BLE001
                        pass
                    result = retry
                else:
                    result = {"ok": False,
                              "error": (f"{result.get('error')} | nouvel essai : "
                                        f"{retry.get('error')}")}
            if not result.get("ok"):
                return f"Erreur: production vidéo — {result.get('error') or 'échec inconnu'}"
            dossier = await asyncio.to_thread(
                _write_dossier, result, str(args.get("name") or args.get("topic") or ""))
            if not dossier.get("ok"):
                return f"Erreur: MP4 rendu mais dossier impossible — {dossier.get('error')}"
            probe = dossier["probe"]
            video = result.get("video") or {}
            plan = result.get("plan") or {}
            copy = plan.get("copywriting") or {}
            export = Path(str(video.get("path") or "")).resolve().relative_to(_root())
            manifest = Path(dossier["manifest"]).resolve().relative_to(_root())
            subtitles = Path(dossier["srt"]).resolve().relative_to(_root()).as_posix() if dossier.get("srt") else "aucun fichier SRT"
            voice = result.get("voice") or {}
            media = result.get("media") or []
            lines = [
                f"Vidéo produite : {export.as_posix()}",
                f"  ffprobe : {'OK' if probe.get('ok') else 'ÉCHEC'} · "
                f"{probe.get('width')}x{probe.get('height')} · "
                f"{_fmt_seconds(probe.get('duration'))} · codec {probe.get('codec')} · "
                f"audio {probe.get('audio_codec') or 'ABSENT'} · "
                f"{int(video.get('size_bytes') or probe.get('size') or 0) // 1024} Ko",
                f"  SHA-256 : {dossier['sha256']}",
                f"  Titre : {copy.get('title') or '(non fourni)'}",
                f"  Hashtags : {' '.join(copy.get('hashtags') or []) or '(aucun)'}",
                f"  Voix : {voice.get('voice_id') or ('voix conservée' if voice.get('preserved') else 'sans narration')}",
                f"  Scènes : {len(plan.get('scenes') or [])} · plans : {len((result.get('storyboard') or {}).get('shots') or [])} · médias importés : {len(media)}",
                f"  Sous-titres : {subtitles}",
                f"  Manifeste : {manifest.as_posix()}",
                f"  Publication : {(result.get('publish') or {}).get('ok') and 'faite' or 'non demandée'}",
            ]
            project_file = Path(str(result.get("project_file") or "")).resolve()
            if project_file.is_file() and _root() in project_file.parents:
                lines.append(f"  Projet éditable : {project_file.relative_to(_root()).as_posix()}")
            quality = result.get("quality") or {}
            if (quality.get("layout") or {}).get("summary"):
                lines.append(f"  Contrôle visuel : {quality['layout']['summary']}")
            notes = result.get("notes") or []
            if notes:
                lines.append("  Notes studio : " + " ; ".join(str(n) for n in notes[:4]))
            return "\n".join(lines)
        if name == "video_verify":
            path = _resolve(str(args.get("path") or ""))
            if not path.is_file():
                return f"Erreur: fichier absent : {path}"
            probe = await asyncio.to_thread(vs.probe, path)
            if not probe.get("ok"):
                return f"Erreur: ffprobe — {probe.get('error')}"
            problems = []
            expect_w = int(args.get("expect_width") or 0)
            expect_h = int(args.get("expect_height") or 0)
            if expect_w and int(probe.get("width") or 0) != expect_w:
                problems.append(f"largeur {probe.get('width')} != {expect_w}")
            if expect_h and int(probe.get("height") or 0) != expect_h:
                problems.append(f"hauteur {probe.get('height')} != {expect_h}")
            if args.get("expect_audio") is True and not probe.get("has_audio"):
                problems.append("piste audio absente")
            if args.get("min_duration") is not None and float(probe.get("duration") or 0) < float(args["min_duration"]):
                problems.append(f"durée {probe.get('duration')} < {args['min_duration']}")
            if args.get("max_duration") is not None and float(probe.get("duration") or 0) > float(args["max_duration"]):
                problems.append(f"durée {probe.get('duration')} > {args['max_duration']}")
            digest = await asyncio.to_thread(_sha256, path)
            return (f"{'VÉRIFIÉ' if not problems else 'NON CONFORME'} : {path}\n"
                    f"  {probe.get('width')}x{probe.get('height')} · "
                    f"{_fmt_seconds(probe.get('duration'))} · codec {probe.get('codec')} · "
                    f"audio {probe.get('audio_codec') or 'ABSENT'} · "
                    f"{int(probe.get('size') or 0) // 1024} Ko\n"
                    f"  SHA-256 : {digest}"
                    + ("\n  Problèmes : " + " ; ".join(problems) if problems else ""))
        if name == "video_frame":
            result = await asyncio.to_thread(
                _frame, str(args.get("path") or ""), float(args.get("at") or 1.0),
                int(args.get("width") or 0), str(args.get("out") or ""))
            if not result.get("ok"):
                return f"Erreur: extraction d'image — {result.get('error')}"
            return (f"Image extraite à {result['at']:.2f}s : {result['path']} "
                    f"({result['size_bytes'] // 1024} Ko)")
        return f"Erreur: outil vidéo pro inconnu '{name}'."
    except Exception as exc:  # noqa: BLE001 — une erreur explicite vaut mieux qu'un faux succès
        return f"Erreur: studio vidéo pro indisponible ({type(exc).__name__}: {exc})"
