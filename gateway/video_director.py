# -*- coding: utf-8 -*-
"""Réalisateur vidéo composite : brief -> script -> storyboard -> médias ->
voix -> style -> rendu Remotion -> contrôle ffprobe.

Aucun média n'est inventé : une scène sans résultat stock garde le fond animé
du modèle, et ce fait est écrit dans le storyboard.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Sequence

from gateway import studio_tools as st
from gateway import video_studio as vs
from gateway.agent.autonomy import _ffprobe

OUT_DIR = Path("shared/video/productions")


def _slug(text: str, limit: int = 48) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return (base[:limit].strip("-") or "video")


def _split_script(script: str, count: int = 6) -> list[str]:
    text = re.sub(r"\s+", " ", str(script or "")).strip()
    if not text:
        return []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", text) if s.strip()]
    if len(sentences) <= count:
        return sentences
    groups: list[str] = []
    size = max(1, round(len(sentences) / count))
    for i in range(0, len(sentences), size):
        group = " ".join(sentences[i:i + size]).strip()
        if group:
            groups.append(group)
    if len(groups) > count:
        groups = groups[:count - 1] + [" ".join(groups[count - 1:])]
    return groups


def _title(text: str) -> str:
    first = re.split(r"(?<=[.!?…])\s+|,\s+", str(text or ""), maxsplit=1)[0].strip()
    words = first.split()
    return " ".join(words[:9])[:70]


def _srt(cues: Sequence[dict]) -> str:
    def stamp(value: Any) -> str:
        try:
            seconds = float(value or 0)
        except Exception:
            seconds = 0.0
        h = int(seconds // 3600)
        m = int((seconds % 3600) // 60)
        s = int(seconds % 60)
        ms = int(round((seconds - int(seconds)) * 1000))
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    lines = []
    for i, cue in enumerate(cues, 1):
        start = cue.get("start", cue.get("start_time", cue.get("from", 0)))
        end = cue.get("end", cue.get("end_time", cue.get("to", float(start or 0) + 1)))
        text = str(cue.get("text") or cue.get("word") or "").strip()
        if text:
            lines.extend([str(i), f"{stamp(start)} --> {stamp(end)}", text, ""])
    return "\n".join(lines)



_STOP_MEDIA = {
    "dans", "avec", "pour", "cette", "cette", "leur", "leurs", "elle", "elles", "nous",
    "vous", "mais", "plus", "sans", "sont", "être", "etre", "fait", "faire", "tout",
    "tous", "toute", "toutes", "comme", "aussi", "peut", "doit", "chaque", "entre",
    "the", "and", "for", "with", "this", "that", "from", "into", "your", "you",
    "not", "are", "was", "were", "has", "have", "its", "their", "they", "will",
}


def _media_query(text: str, limit: int = 4) -> str:
    low = str(text or "").lower()
    low = "".join(c for c in __import__("unicodedata").normalize("NFKD", low)
                  if not __import__("unicodedata").combining(c))
    words = [w for w in re.findall(r"[a-z0-9]{4,}", low) if w not in _STOP_MEDIA]
    seen: list[str] = []
    for word in words:
        if word not in seen:
            seen.append(word)
    return " ".join(seen[:limit])


class VideoDirector:
    def __init__(self, llm_fn: Optional[Callable[[str, str], Awaitable[str]]] = None,
                 keywords_fn: Optional[Callable[[list[str]], Awaitable[list[str]]]] = None) -> None:
        self.llm_fn = llm_fn
        self.keywords_fn = keywords_fn

    async def _script(self, brief: str, language: str, script: str, scenes_n: int) -> str:
        if str(script or "").strip():
            return str(script).strip()
        if self.llm_fn:
            try:
                text = await self.llm_fn(str(brief), str(language))
                if text and len(str(text).strip()) >= 60:
                    return str(text).strip()
            except Exception:
                pass
        # Repli honnête : la phrase du brief devient la narration, sans invention.
        return str(brief or "").strip()

    def _choose_style(self, brief: str, style: str, fmt: str) -> str:
        if style:
            try:
                vs.style_get(style)
                return style
            except Exception:
                pass
        query = str(brief or "")
        try:
            data = vs.styles_list(query=query, limit=60)
            styles = data.get("styles") or []
            if not styles:
                styles = (vs.styles_list(limit=60) or {}).get("styles") or []
            want = "16:9" if fmt in ("horizontal", "16:9", "youtube", "landscape") else "9:16"
            compatible = [s for s in styles if not s.get("formats") or want in (s.get("formats") or [])]
            pick = (compatible or styles or [{}])[0]
            return str(pick.get("id") or "")
        except Exception:
            return ""

    async def _media(self, query: str, kind: str) -> dict:
        try:
            data = await asyncio.to_thread(
                vs._api, "POST", "/api/stock/search",
                {"query": query, "kind": kind, "limit": 4}, timeout=45)
            items = data.get("items") or []
            if not items and kind != "video":
                data = await asyncio.to_thread(
                    vs._api, "POST", "/api/stock/search",
                    {"query": query, "kind": "video", "limit": 4}, timeout=45)
                items = data.get("items") or []
            if not items:
                return {"ok": False, "error": "aucun resultat stock"}
            item = items[0]
            imported = await asyncio.to_thread(
                vs._api, "POST", "/api/stock/import",
                {"url": item.get("url"), "source": item.get("source") or "stock",
                 "title": item.get("title") or "", "licence": item.get("licence") or ""},
                timeout=120)
            mid = imported.get("media_id")
            if not mid:
                return {"ok": False, "error": f"import sans media_id ({imported})"}
            return {"ok": True, "media_id": str(mid), "source": item.get("source"),
                    "title": item.get("title"), "licence": item.get("licence"),
                    "url": item.get("url")}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    async def produce(self, brief: str, *, script: str = "", style: str = "",
                      fmt: str = "vertical", language: str = "fr", voice_id: str = "",
                      scenes_n: int = 6, media: str = "photo", render: bool = True,
                      title: str = "") -> dict:
        brief = str(brief or "").strip()
        if not brief and not script:
            return {"ok": False, "error": "brief ou script obligatoire"}
        fmt = str(fmt or "vertical").lower()
        scenes_n = max(2, min(12, int(scenes_n or 6)))
        narration = await self._script(brief, language, script, scenes_n)
        chunks = _split_script(narration, scenes_n)
        if not chunks:
            return {"ok": False, "error": "script vide : aucun plan à produire"}
        scenes: list[dict] = []
        media_notes: list[dict] = []
        sem = asyncio.Semaphore(3)
        visuals: list[str] = []
        if self.keywords_fn:
            try:
                raw_visuals = await self.keywords_fn(list(chunks))
                visuals = [str(x or "").strip() for x in (raw_visuals or [])]
            except Exception:
                visuals = []

        async def _scene(i: int, chunk: str) -> tuple[dict, dict]:
            scene_title = _title(chunk) or f"Scene {i + 1}"
            query = (visuals[i] if i < len(visuals) and visuals[i]
                     else (_media_query(chunk) or _media_query(brief) or scene_title))
            async with sem:
                found = await self._media(
                    query, "photo" if media == "photo" else "video")
            scene = {"title": scene_title, "text": chunk}
            if found.get("ok"):
                scene["media_id"] = found["media_id"]
                note = {"scene": i + 1, "query": query, **found}
            else:
                note = {"scene": i + 1, "query": query, "ok": False,
                        "error": found.get("error")}
            return scene, note

        pairs = await asyncio.gather(*[_scene(i, chunk) for i, chunk in enumerate(chunks)])
        for scene, note in pairs:
            scenes.append(scene)
            media_notes.append(note)
        name = _slug(title or brief or "video")
        style_id = await asyncio.to_thread(self._choose_style, brief or narration, style, fmt)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = OUT_DIR / f"{name}-{stamp}"
        folder.mkdir(parents=True, exist_ok=True)
        storyboard = {
            "brief": brief, "narration": narration, "format": fmt, "language": language,
            "style": style_id, "scenes": scenes, "media_notes": media_notes,
            "visuals": visuals,
            "created": time.time(), "tool_chain": ["video_styles", "video_stock", "video_tts",
                                                   "video_faceless", "video_style_change",
                                                   "video_render"],
        }
        (folder / "storyboard.json").write_text(
            json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            built = await asyncio.to_thread(
                vs.build_faceless, narration, name=name, fmt=fmt, voice_id=voice_id,
                scenes=scenes, language=language, captions=True, transition="fade",
                effects=True)
        except Exception as exc:
            return {"ok": False, "error": f"construction video: {type(exc).__name__}: {exc}",
                    "storyboard": str(folder / "storyboard.json"), "media": media_notes}
        project = built.get("project") or {}
        pname = str(project.get("name") or name)
        tts = built.get("tts") or {}
        (folder / "narration.srt").write_text(_srt(tts.get("cues") or []), encoding="utf-8")
        storyboard["project"] = pname
        storyboard["tts"] = {k: tts.get(k) for k in ("ref", "media_id", "duration", "voice", "job_id")}
        storyboard["duration"] = built.get("duration")
        (folder / "storyboard.json").write_text(
            json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
        await asyncio.to_thread(vs.save_project, project, pname)
        if style_id:
            try:
                restyled = await asyncio.to_thread(vs.style_restyle, pname, style_id)
                project = restyled.get("project") or project
                await asyncio.to_thread(vs.save_project, project, pname)
                storyboard["style_applied"] = style_id
            except Exception as exc:
                storyboard["style_error"] = f"{type(exc).__name__}: {exc}"
        if not render:
            storyboard["rendered"] = False
            (folder / "storyboard.json").write_text(
                json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"ok": True, "rendered": False, "project": pname,
                    "storyboard": str(folder / "storyboard.json"),
                    "folder": str(folder), "media": media_notes}
        try:
            result = await asyncio.to_thread(vs.render_project, project, pname)
        except Exception as exc:
            return {"ok": False, "error": f"rendu: {type(exc).__name__}: {exc}",
                    "project": pname, "storyboard": str(folder / "storyboard.json"),
                    "media": media_notes}
        mp4 = Path(str(result.get("path") or ""))
        probe = _ffprobe(mp4) if mp4.exists() else {"ok": False, "error": "MP4 absent"}
        storyboard["render"] = result
        storyboard["probe"] = probe
        (folder / "storyboard.json").write_text(
            json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
        warnings = list(result.get("warnings") or [])
        if not probe.get("ok"):
            warnings.append(f"ffprobe: {probe.get('error')}")
        if not any(m.get("ok") for m in media_notes):
            warnings.append("aucun média stock importé ; fonds animés du modèle utilisés")
        return {"ok": bool(mp4.exists()) and bool(probe.get("ok")),
                "rendered": True, "mp4": str(mp4), "project": pname,
                "storyboard": str(folder / "storyboard.json"), "folder": str(folder),
                "duration": result.get("duration"), "width": result.get("width"),
                "height": result.get("height"), "has_audio": result.get("has_audio"),
                "size_bytes": result.get("size_bytes"), "style": style_id,
                "media": media_notes, "warnings": warnings, "probe": probe}
