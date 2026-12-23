"""Outils studio vidéo avancés : templates, faceless vertical/horizontal, TTS.

Le studio (youtube_clipper, Remotion) est la seule app qui rend réellement des
MP4. Ces outils exposent ses capacités réelles sans simuler :
  * bibliothèque de modèles (citation, récit, showcase, horizontal) ;
  * production faceless : script -> voix Piper -> scènes -> rendu Remotion ;
  * voix disponibles et synthèse réelle avec alignement de sous-titres.

Aucun média n'est inventé : sans `media_id`, le fond animé du thème est utilisé.
Les dimensions sont vérifiées après rendu (ffprobe) et renvoyées à l'agent.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict

from gateway import video_studio as vs

SHARED_PROJECTS = Path("shared/video/projects")


SCHEMAS: list[dict] = [
    {"type": "function", "function": {
        "name": "video_templates",
        "description": ("Liste les modèles de projets RÉELS du studio (citation, récit 5 scènes, "
                        "showcase, horizontal), les modèles de rendu v2 et le nombre d'effets. "
                        "À appeler avant de produire une vidéo pour choisir le bon format."),
        "parameters": {"type": "object", "properties": {
            "details": {"type": "boolean"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_template",
        "description": ("Détaille un modèle de projet : scènes, rôles des calques (hook, quote, "
                        "caption, signature), durées, dimensions. Utiliser l'id renvoyé par video_templates."),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string"},
        }, "required": ["id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_faceless",
        "description": ("PRODUIT une vraie vidéo cashcow faceless (voix off + sous-titres "
                        "synchronisés + texte animé pro + images/vidéos par scène) pour "
                        "TikTok/Shorts (vertical 9:16) ou YouTube (horizontal 16:9). "
                        "Script -> voix Piper (fr/en/ar) -> scènes calées sur la durée réelle "
                        "de la voix -> transitions fade, animations mask_reveal/shine/spring_pop, "
                        "sous-titres aux couleurs de la voix -> MP4 Remotion dans shared/video/. "
                        "Média par scène : media_id (video_media/video_stock) ou media_path "
                        "(fichier dans shared/). Sans média = fond animé du thème (rien d'inventé). "
                        "Le MP4 est vérifié par ffprobe après rendu (dimensions, durée, audio)."),
        "parameters": {"type": "object", "properties": {
            "script": {"type": "string"},
            "format": {"type": "string", "enum": ["vertical", "horizontal"]},
            "name": {"type": "string"},
            "voice_id": {"type": "string"},
            "language": {"type": "string"},
            "speed": {"type": "number"},
            "scenes": {"type": "array", "items": {"type": "object"},
                       "description": ("Scènes contrôlées : [{title, text, media_id|media_path}]. "
                                       "media_path = fichier de shared/ importé automatiquement ; "
                                       "media_id = mémathèque studio ou video_stock.")},
            "captions": {"type": "boolean"},
            "transition": {"type": "string",
                           "enum": ["none", "fade", "dip_black", "slide_left", "slide_right",
                                     "slide_up", "slide_down", "wipe", "zoom", "push"]},
            "transition_frames": {"type": "integer"},
            "effects": {"type": "boolean"},
            "theme": {"type": "object"},
            "music_id": {"type": "string"},
            "music_volume": {"type": "number"},
            "template_id": {"type": "string"},
            "render": {"type": "boolean"},
        }, "required": ["script"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_tts",
        "description": ("Voix off réelle du studio. action=voices liste les voix Piper prêtes "
                        "(fr/en/ar). action=generate synthétise un texte et renvoie un média "
                        "media://<id>, sa durée et les cues d'alignement. Utile pour un projet "
                        "existant ou pour vérifier une voix avant un rendu."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["voices", "generate"]},
            "text": {"type": "string"},
            "voice_id": {"type": "string"},
            "speed": {"type": "number"},
            "language": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_media",
        "description": ("Mémathèque réelle du studio. action=list : images/vidéos/audios "
                        "déjà importés (id, kind, licence). action=upload : importe un "
                        "fichier de shared/ vers le studio et renvoie media://<id> utilisable "
                        "comme fond de scène. action=provenance : déclare source/licence d'un média."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["list", "upload", "provenance"]},
            "kind": {"type": "string", "enum": ["image", "video", "audio", "any"]},
            "path": {"type": "string"},
            "media_id": {"type": "string"},
            "source": {"type": "string"},
            "licence": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_stock",
        "description": ("Banque d'images/vidéos extérieures via le studio (Pexels/Pixabay/"
                        "Unsplash/Freesound). action=status : providers et si une clé API est "
                        "configurée (avec lien d'inscription). action=search : résultats réels. "
                        "action=import : télécharge un résultat dans la mémathèque et renvoie "
                        "media://<id>. Sans clé configurée, la recherche renvoie vide : le dire "
                        "à l'utilisateur, ne JAMAIS inventer d'images."),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["status", "search", "import"]},
            "query": {"type": "string"},
            "kind": {"type": "string", "enum": ["video", "photo", "music"]},
            "source": {"type": "string"},
            "limit": {"type": "integer"},
            "url": {"type": "string"},
            "title": {"type": "string"},
            "licence": {"type": "string"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_styles",
        "description": ("Liste les DIRECTIONS ARTISTIQUES réellement rendables du studio "
                        "(catalogue Lemo-Opuscar + styles perso) : id, nom, catégorie, tags, "
                        "formats, fidélité. À appeler POUR PROPOSER DES STYLES à l'utilisateur "
                        "avant de générer une vidéo, ou quand il veut changer de style. "
                        "fidelity=direction = palette/typo/motifs/mouvements portés par une "
                        "recette ; approximation = fiche sans recette complète, le dire."),
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "recherche libre (ex: 'art deco', 'paper', 'isometric')"},
            "category": {"type": "string"},
            "limit": {"type": "integer"},
        }, "required": [], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_style_apply",
        "description": ("Crée un projet vidéo NEUF dans le style choisi (récupère la recette "
                        "complète : palette, typographie, motifs, matières, animations, "
                        "transitions). topic/hook/script/author/brand reprennent la demande. "
                        "Renvoie le nom du projet : passer ce nom à video_render (project=...) "
                        "pour produire le MP4. Ne rend pas le MP4 lui-même."),
        "parameters": {"type": "object", "properties": {
            "style_id": {"type": "string"},
            "topic": {"type": "string"},
            "hook": {"type": "string"},
            "script": {"type": "string"},
            "author": {"type": "string"},
            "brand": {"type": "string"},
            "format": {"type": "string", "enum": ["vertical", "horizontal", "9:16", "16:9"]},
            "render": {"type": "boolean", "description": "true = enchaîne le rendu MP4 directement"},
        }, "required": ["style_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "video_style_change",
        "description": ("CHANGE le style d'une vidéo DÉJÀ générée sans toucher les textes, les "
                        "médias, le minutage ni la voix : tout est redessiné d'après la nouvelle "
                        "recette (fond, couleurs, polices, animations, transitions). Utiliser "
                        "quand l'utilisateur dit 'garde la vidéo, mets-la en X' ou 'plus clair / "
                        "grain moins fort / autre police'. overrides = réglages fins en clés "
                        "'section.cle' : palette.background, palette.accent, palette.text, "
                        "texture.grain, texture.halftone, texture.glow, texture.vignette, "
                        "motif.density, motif.rays, type.heading.font, type.heading.weight, "
                        "type.heading.uppercase, motion.in, motion.transition, motion.frames. "
                        "Le studio refuse une clé ou une valeur inconnue au lieu de l'ignorer."),
        "parameters": {"type": "object", "properties": {
            "project": {"type": "string", "description": "nom du projet (retour de video_style_apply / video_faceless / video_create_project)"},
            "style_id": {"type": "string"},
            "overrides": {"type": "object", "description": "ex: {\"palette.background\": \"#F3EDE2\", \"texture.grain\": 0.4}"},
            "render": {"type": "boolean", "description": "true = relance le rendu MP4 après le changement de style"},
        }, "required": ["project", "style_id"], "additionalProperties": False}}},
]

HANDLED = {str(s["function"]["name"]) for s in SCHEMAS}


def _fmt_seconds(value: Any) -> str:
    try:
        return f"{float(value):.1f}s"
    except (TypeError, ValueError):
        return "?"


def _fmt_templates(details: bool = False) -> str:
    templates = vs.library_templates()
    lines = ["Modèles de projets du studio :"]
    for t in templates:
        lines.append(
            f"- {t.get('id')} · {t.get('label')} · {t.get('model_id')} "
            f"{t.get('width')}x{t.get('height')} · {_fmt_seconds(t.get('duration'))} · "
            f"{t.get('scenes')} scènes · média={t.get('media_count', 0)}"
            + (f" · {t.get('description')}" if details else ""))
    try:
        models = vs._api("GET", "/api/studio/models", timeout=10).get("models") or []
        lines.append("Modèles de rendu v2 : " + ", ".join(
            f"{m.get('id')} ({'/'.join(m.get('aspect_ratios') or [])})" for m in models
            if str(m.get("id")) in vs.V2_MODELS))
    except Exception:
        lines.append("Modèles de rendu v2 : " + ", ".join(vs.V2_MODELS))
    try:
        eff = vs._api("GET", "/api/studio/effects", timeout=10)
        lines.append(f"Effets disponibles : {len(eff.get('effects') or [])} "
                     f"(max {eff.get('max_per_target', 4)} par cible).")
    except Exception:
        pass
    lines.append("Flux conseillé : video_templates -> video_template -> video_faceless "
                 "(format vertical ou horizontal) -> vérifier le MP4 rendu.")
    return "\n".join(lines)


def _fmt_template(tid: str) -> str:
    project = vs.get_template(tid)
    scenes = project.get("content", {}).get("scenes") or []
    lines = [f"Modèle {tid} · {project.get('model', {}).get('id')} · "
             f"{len(scenes)} scène(s) · export {project.get('export', {}).get('width')}x"
             f"{project.get('export', {}).get('height')}"]
    for i, sc in enumerate(scenes, 1):
        roles = [f"{l.get('role') or l.get('id')}={str(l.get('text') or '')[:45]!r}"
                 for l in sc.get("layers", []) if l.get("type") == "text"]
        lines.append(f"- scène {i} « {sc.get('label')} » {_fmt_seconds(sc.get('duration'))} : "
                     + " | ".join(roles))
    audio = project.get("audio") or {}
    lines.append(f"Audio : voice={audio.get('voice') or '(vide)'} music={audio.get('music') or '(vide)'}")
    return "\n".join(lines)


def _store_project(project: dict, meta: dict) -> Path:
    name = str(project.get("name") or "video")
    folder = SHARED_PROJECTS / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "project.v2.json").write_text(
        json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "project.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return folder


def _fmt_video(result: dict, extras: dict) -> str:
    info = vs.probe(result.get("path") or "")
    audio = "audio OK" if info.get("has_audio") else "SANS AUDIO"
    dims = f"{info.get('width')}x{info.get('height')}" if info.get("ok") else "dimensions inconnues"
    lines = [
        f"Vidéo faceless rendue : {result.get('path')}",
        f"Format {extras.get('model')} · {dims} · {_fmt_seconds(info.get('duration') or result.get('duration'))} "
        f"· {audio} · {result.get('size_bytes', 0) // 1024} Ko",
        f"Voix : {extras.get('tts', {}).get('voice')} · "
        f"{len(extras.get('segments') or [])} scène(s) · "
        f"durée voix {_fmt_seconds(extras.get('tts', {}).get('duration'))}",
        (f"Sous-titres synchronisés : {'OUI (' + str(len(extras.get('tts', {}).get('cues') or [])) + ' cues)'
         if extras.get('captions') else 'non'} · "
         f"Transition : {extras.get('transition')} · Effets pro : "
         f"{'oui' if extras.get('effects') else 'non'}"),
    ]
    if extras.get("media_notes"):
        lines.append("Médias importés : " + "; ".join(extras["media_notes"][:6]))
    if result.get("warnings"):
        lines.append("Avertissements studio : " + " ; ".join(str(w) for w in result["warnings"][:5]))
    if not info.get("ok"):
        lines.append(f"ffprobe : {info.get('error')}")
    elif not info.get("has_audio"):
        lines.append("ATTENTION : le MP4 n'a pas de piste audio.")
    return "\n".join(lines)


def _fmt_style_video(result: dict, pname: str, project: dict) -> str:
    """Resume honnete d'un rendu de projet style (pas de voix ni de cues)."""
    info = vs.probe(result.get("path") or "")
    dims = f"{info.get('width')}x{info.get('height')}" if info.get("ok") else "dimensions inconnues"
    style = project.get("style") or {}
    return (f"MP4 rendu : {result.get('path')}\n"
            f"  projet {pname} · style {style.get('id')} (famille {style.get('recipe_family')}, "
            f"niveau {style.get('recipe_level')}) · composition {project.get('model', {}).get('id') if isinstance(project.get('model'), dict) else project.get('model')}\n"
            f"  {dims} · {_fmt_seconds(info.get('duration') or result.get('duration'))} · "
            f"{'audio OK' if info.get('has_audio') else 'SANS AUDIO'} · "
            f"{int(result.get('size_bytes') or info.get('size') or 0) // 1024} Ko")


async def execute(name: str, args: Dict[str, Any]) -> str:
    try:
        if name == "video_styles":
            data = vs.styles_list(query=str(args.get("query") or ""),
                                   category=str(args.get("category") or ""),
                                   limit=int(args.get("limit") or 40))
            rows = data.get("styles") or []
            if not rows:
                return ("Aucun style ne correspond. Essaie un autre mot-cle ou liste sans filtre "
                        f"(catalogue total : {data.get('total_catalogue')} styles).")
            lines = [f"{len(rows)} style(s) correspondent" + (f" à « {args.get('query')} »" if args.get("query") else "")
                     + f" ({data.get('total_catalogue')} au catalogue total) :"]
            for s in rows:
                fmt = "/".join(s.get("formats") or []) or "?"
                lvl = {"port": "technique portee", "family": "rendu par famille",
                       "none": "PAS de recette"}.get(s.get("render_level") or "none", "?")
                lines.append(f"- {s['id']} · {s.get('name')} · {s.get('category')} · {fmt} · "
                             f"{lvl}" + (" · perso" if s.get("source") == "custom" else ""))
                if s.get("tags"):
                    lines.append(f"    tags: {', '.join(s['tags'])}")
            cats = data.get("categories") or []
            if cats:
                lines.append("Categories : " + ", ".join(f"{c.get('id')} ({c.get('count')})" for c in cats[:16]))
            lines.append("Pour generer : video_style_apply avec style_id=… ; pour changer une video deja faite : video_style_change.")
            return "\n".join(lines)
        if name == "video_style_apply":
            style_id = str(args.get("style_id") or "").strip()
            if not style_id:
                return "Erreur: 'style_id' est requis (voir video_styles)."
            out = vs.style_apply(style_id, {
                "topic": args.get("topic"), "hook": args.get("hook"), "script": args.get("script"),
                "author": args.get("author"), "brand": args.get("brand"), "format": args.get("format"),
            })
            project = out.get("project") or {}
            pname = out.get("name") or project.get("name") or style_id
            _store_project(project, {"slug": pname, "keyword": str(args.get("topic") or style_id)[:300],
                                     "model": project.get("model"), "style": style_id,
                                     "created": time.time(), "lines": []})
            vs.save_project(project, pname)
            recipe = (project.get("style") or {})
            head = (f"Projet '{pname}' cree dans le style {style_id} "
                    f"(famille {recipe.get('recipe_family')}, niveau {recipe.get('recipe_level')}, "
                    f"fond {((recipe.get('recipe') or {}).get('palette') or {}).get('background')}).")
            warn = out.get("warnings") or []
            body = ("\n".join(f"  ! {w}" for w in warn) if warn else "")
            if args.get("render") is False:
                return head + ("\n" + body if body else "") + f"\nAppelle video_render avec project='{pname}' pour produire le MP4."
            result = vs.render_project(project, pname)
            return head + ("\n" + body if body else "") + "\n" + _fmt_style_video(result, pname, project)
        if name == "video_style_change":
            pname = str(args.get("project") or "").strip()
            style_id = str(args.get("style_id") or "").strip()
            if not pname or not style_id:
                return "Erreur: 'project' et 'style_id' sont requis."
            overrides = args.get("overrides") if isinstance(args.get("overrides"), dict) else None
            out = vs.style_restyle(pname, style_id, overrides)
            project = out.get("project") or {}
            vs.save_project(project, out.get("name") or pname)
            changed = out.get("changed") or []
            warn = out.get("warnings") or []
            head = (f"Style {style_id} applique au projet '{pname}' : redessine "
                    + (", ".join(changed) if changed else "la direction artistique") + ".")
            body = "\n".join(f"  ! {w}" for w in warn) if warn else ""
            if args.get("render") is False:
                return head + ("\n" + body if body else "") + f"\nAppelle video_render avec project='{pname}' pour regenerator le MP4."
            result = vs.render_project(project, pname)
            return head + ("\n" + body if body else "") + "\n" + _fmt_style_video(result, pname, project)
        if name == "video_templates":
            return _fmt_templates(bool(args.get("details")))
        if name == "video_template":
            tid = str(args.get("id") or "").strip()
            if not tid:
                return "Erreur: 'id' est requis (voir video_templates)."
            return _fmt_template(tid)
        if name == "video_tts":
            action = str(args.get("action") or "voices").lower()
            if action == "voices":
                voices = vs.tts_voices()
                if not voices:
                    return "Aucune voix TTS prête dans le studio."
                return "Voix prêtes :\n" + "\n".join(
                    f"- {v.get('id')} · {v.get('label')} · {v.get('language')} · {v.get('engine')}"
                    for v in voices)
            text = str(args.get("text") or "").strip()
            if not text:
                return "Erreur: 'text' est requis pour action=generate."
            out = vs.tts_generate(text, voice_id=str(args.get("voice_id") or ""),
                                  speed=float(args.get("speed") or 1.0),
                                  language=str(args.get("language") or ""))
            return (f"Voix off générée : {out.get('ref')} · {_fmt_seconds(out.get('duration'))} · "
                    f"voix {out.get('voice')} · {len(out.get('cues') or [])} cue(s) de sous-titres.")
        if name == "video_faceless":
            script = str(args.get("script") or "").strip()
            if not script:
                return "Erreur: 'script' est requis pour video_faceless."
            fmt = str(args.get("format") or "vertical")
            built = vs.build_faceless(
                script,
                name=str(args.get("name") or ""),
                fmt=fmt,
                voice_id=str(args.get("voice_id") or ""),
                speed=float(args.get("speed") or 1.0),
                scenes=args.get("scenes") if isinstance(args.get("scenes"), list) else None,
                theme=args.get("theme") if isinstance(args.get("theme"), dict) else None,
                music_id=str(args.get("music_id") or ""),
                music_volume=float(args.get("music_volume") or 0.12),
                template_id=str(args.get("template_id") or ""),
                language=str(args.get("language") or ""),
                captions=bool(args.get("captions", True)),
                transition=str(args.get("transition") or "fade"),
                transition_frames=int(args.get("transition_frames") or 12),
                effects=bool(args.get("effects", True)),
            )
            project = built["project"]
            meta = {"slug": project["name"], "keyword": script[:300], "model": built["model"],
                    "lines": [s["text"][:200] for s in built["segments"]],
                    "slogan": script[:200], "created": time.time(),
                    "voice": built["tts"].get("voice"), "format": fmt,
                    "template": built["template"], "duration": built["duration"]}
            _store_project(project, meta)
            do_render = args.get("render") is not False
            if not do_render:
                vs.save_project(project, project["name"])
                return (f"Projet faceless '{project['name']}' créé et validé "
                        f"({len(built['segments'])} scènes, {_fmt_seconds(built['duration'])}). "
                        f"Appelle video_render avec project='{project['name']}' pour produire le MP4.")
            result = vs.render_project(project, project["name"])
            return _fmt_video(result, built)
        if name == "video_media":
            action = str(args.get("action") or "list").lower()
            if action == "list":
                data = vs._api("GET", "/api/media", timeout=30)
                items = data.get("items") or []
                want = str(args.get("kind") or "any")
                if want != "any":
                    items = [x for x in items if x.get("kind") == want]
                if not items:
                    return "Mémathèque vide (aucun média de ce type)."
                return (f"Mémathèque studio : {len(items)} média(s) "
                        f"(total {data.get('count')}).\n" + "\n".join(
                            f"- {x.get('id')} · {x.get('kind')} · {x.get('size', 0) // 1024} Ko · "
                            f"licence {x.get('licence') or '(non déclarée)'} · source "
                            f"{x.get('source') or '(inconnue)'}" for x in items[:30]))
            if action == "upload":
                rel = str(args.get("path") or "").strip()
                if not rel:
                    return "Erreur: 'path' (fichier dans shared/) est requis."
                from gateway.agent.paths import PathEscape, safe_path
                try:
                    p = safe_path(rel if rel.startswith("shared/") or Path(rel).is_absolute()
                                  else "shared/" + rel)
                except (PathEscape, ValueError) as exc:
                    return f"Erreur: chemin refusé: {exc}"
                if not p.is_file():
                    return f"Erreur: fichier introuvable: {rel} (placez-le dans shared/)."
                up = vs.upload_media(p)
                mid = up.get("id")
                if not mid:
                    return f"Erreur: upload studio a échoué ({up})"
                return (f"Média importé : media://{mid} ({p.name}, "
                        f"{p.stat().st_size // 1024} Ko). Utilisable dans scenes[].media_id.")
            if action == "provenance":
                mid = str(args.get("media_id") or "").replace("media://", "")
                if not mid:
                    return "Erreur: 'media_id' est requis."
                payload = {"media_id": mid}
                if args.get("source"):
                    payload["source"] = str(args.get("source"))
                if args.get("licence"):
                    payload["licence"] = str(args.get("licence"))
                if len(payload) == 1:
                    prov = vs._api("GET", f"/api/studio/provenance/{mid}", timeout=20)
                    return (f"Provenance {mid} : source={prov.get('source') or '(non déclarée)'} "
                            f"licence={prov.get('licence') or '(non déclarée)'}")
                prov = vs._api("POST", "/api/studio/provenance", payload, timeout=20)
                return (f"Provenance enregistrée pour {mid} : source={prov.get('source')} "
                        f"licence={prov.get('licence')}")
            return "Erreur: action video_media inconnue (list|upload|provenance)."
        if name == "video_stock":
            action = str(args.get("action") or "status").lower()
            if action == "status":
                data = vs._api("GET", "/api/sources", timeout=20)
                ready = [p for p in (data.get("providers") or []) if p.get("key_configured")]
                lines = ["Fournisseurs de médias (recherche par le studio) :"]
                for pv in data.get("providers") or []:
                    mark = "CLÉ CONFIGURÉE" if pv.get("key_configured") else "sans clé"
                    lines.append(f"- {pv.get('id')} ({'/'.join(pv.get('kinds') or [])}) : {mark}")
                    if not pv.get("key_configured") and pv.get("signup_url"):
                        lines.append(f"    inscription : {pv['signup_url']} — puis coller la clé "
                                     f"dans le studio (Paramètres → Sources).")
                if not ready:
                    lines.append("Aucune clé configurée : la recherche renverra vide. Le dire "
                                 "explicitement à l'utilisateur ; utiliser video_media (fichiers "
                                 "locaux) en attendant.")
                return "\n".join(lines)
            if action == "search":
                query = str(args.get("query") or "").strip()
                if not query:
                    return "Erreur: 'query' est requis pour search."
                data = vs._api("POST", "/api/stock/search", {
                    "query": query, "kind": str(args.get("kind") or "video"),
                    "source": str(args.get("source") or ""),
                    "limit": int(args.get("limit") or 5)}, timeout=45)
                items = data.get("items") or []
                if not items:
                    return ("Aucun résultat réel (clé API non configurée ou rien trouvé). "
                            "video_stock action=status indique où inscrire la clé ; ne jamais "
                            "inventer d'URL de média.")
                return "Résultats stock :\n" + "\n".join(
                    f"- {it.get('source')}/{it.get('kind')} · {it.get('title')[:80]} · "
                    f"licence {it.get('licence') or it.get('license') or '(à déclarer)'} · "
                    f"{it.get('url')}" for it in items[:10])
            if action == "import":
                url = str(args.get("url") or "").strip()
                if not url:
                    return "Erreur: 'url' est requis pour import."
                data = vs._api("POST", "/api/stock/import", {
                    "url": url, "source": str(args.get("source") or "stock"),
                    "title": str(args.get("title") or ""),
                    "licence": str(args.get("licence") or "")}, timeout=120)
                mid = data.get("media_id")
                if not mid:
                    return f"Erreur: import stock a échoué ({data})"
                return (f"Média stock importé : media://{mid} "
                        f"(licence {args.get('licence') or 'stock'}). Utilisable dans "
                        f"scenes[].media_id.")
            return "Erreur: action video_stock inconnue (status|search|import)."
        return f"[unknown_studio_tool] {name}"
    except (RuntimeError, ValueError, FileNotFoundError) as exc:
        return f"Erreur: {exc}"
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: studio vidéo indisponible ({type(exc).__name__}: {exc})"
