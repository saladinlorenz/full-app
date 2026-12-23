# -*- coding: utf-8 -*-
"""Vidéo cashcow LONGUE format : chapitres ≤180 s, concat et SRT réels.

Le studio (:3000) refuse toute durée hors 5-180 s
(`pipeline_editorial.requestedDuration` → 422 « La durée demandée doit être
comprise entre 5 et 180 secondes ») et plafonne la timeline à 300 s
(`schema.TOTAL_DURATION_MAX`). Une vidéo YouTube longue (> 10 min) ne peut
donc pas être rendue d'un seul jet : on la découpe en **chapitres**
(~150 s visés, 180 s au maximum), chacun rendu par le pipeline EXISTANT du
studio avec la **même voix**, puis on concatène les MP4 réels (ffmpeg) et on
fusionne les sous-titres avec un décalage **mesuré au ffprobe**.

Aucun nouveau moteur :

* script structuré  : `_llm_json` / `ROLES` (cloud d'abord, repli local selon
  la route demandée) — ou découpage d'un script fourni, SANS appel LLM ;
* chapitres         : `video_pro_tools._pipeline_patient` → studio (:3000) ;
* concat + ffprobe  : `gateway.video_studio` (ffmpeg/ffprobe déjà installés) ;
* progression       : `workflow.report_workflow_progress` (sink imbriqué qui
  remappe la progression studio sur l'échelle globale des chapitres).

Règles AGENTS.md respectées :

* aucune valeur simulée : un chapitre annoncé existe, est reconnu par ffprobe
  et son SHA-256 est calculé sur le fichier ; un échec est explicite ;
* reprise par chapitre : l'état est écrit APRÈS CHAQUE chapitre, une relance
  aux mêmes arguments ne produit que les chapitres manquants ;
* publication : impossible avec cet outil (aucun argument `publish`) ;
* étape longue = job : progression réelle et annulation coopérative
  (CancelledError entre deux chapitres, état déjà sauvé).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from gateway import video_studio as vs
from gateway.agent import workflow as _wf
from gateway.agent.paths import root as _root
from gateway.agent.video_pro_tools import (
    _pipeline_patient, _sha256, _slug, _unique_export_name,
)

# --------------------------------------------------------------------------- constantes

CHAPTER_TARGET = 150.0     # cible par chapitre (marge sous le plafond de 180 s)
CHAPTER_MAX = 180.0        # plafond studio par rendu
MIN_TARGET = 180.0         # en dessous : video_make suffit (un seul rendu)
DEFAULT_TARGET = 600.0     # 10 min quand la demande ne fixe pas de durée
MAX_TARGET = 3600.0        # 60 min : borne haute assumée du format chapitres
MAX_CHAPTERS = 24
WORDS_PER_SECOND = 2.5     # même hypothèse que le studio (pipeline.ts:487)
BUDGET_DEFAULT = 7200.0    # budget total de l'outil (secondes)
CHAPTER_TIMEOUT_CAP = 1800.0
CHAPTER_TIMEOUT_FLOOR = 300.0

WORK_DIR = _root() / "shared" / "video" / "cashcow"

# --------------------------------------------------------------------------- structures éditoriales

# Détection sur texte replié (sans accents, minuscules) — voir `_fold`.
STRUCTURES: Dict[str, Dict[str, str]] = {
    "top10": {
        "label": "Top / classement",
        "detect": r"\btop\s?\d{1,2}\b|\btop\s?(?:dix|cent)\b|classement|"
                  r"meilleurs?\s+\d{1,2}",
        "outline": (
            "Format classement : accroche qui annonce le sujet et le nombre de "
            "places, une transition courte entre chaque place, le classement "
            "monte du moins important au plus important, la fin rappelle la "
            "première place et invite à commenter."),
    },
    "actualite": {
        "label": "Actualité",
        "detect": r"\bactualit\w*|\bnews\b|revue de presse|infos du jour|"
                  r"dernieres? infos",
        "outline": (
            "Format revue d'actualité : accroche qui annonce les sujets, un "
            "chapitre par fait récent avec son contexte et ce qu'il change, "
            "des transitions factuelles, une fin qui résume les points à "
            "retenir. N'invente AUCUN fait : reste strictement sur les "
            "informations fournies."),
    },
    "faits": {
        "label": "Faits et curiosités",
        "detect": r"faits?\s+divers|curiosit\w*|saviez[- ]vous|chiffres? cles?"
                  r"|anecdotes?",
        "outline": (
            "Format faits et curiosités : accroche qui promet des choses "
            "surprenantes, un chapitre = un fait autonome avec son contexte et "
            "sa conséquence, une fin qui renvoie au fait le plus marquant."),
    },
    "histoire": {
        "label": "Histoire",
        "detect": r"\bhistoire\b|historique|chronolog\w*|civilisations?|"
                  r"antiquit\w*|medieval|moyen age|guerre mondiale|prehistoire",
        "outline": (
            "Format historique : accroche qui pose la question, chapitres "
            "ordonnés dans le temps, faits datés quand les sources le "
            "permettent, transitions chronologiques, fin qui relie le passé au "
            "présent. N'invente AUCUNE date ni AUCUN fait non fourni."),
    },
    "documentaire": {
        "label": "Documentaire",
        "detect": r"documentaire|enquete|explique|comprendre|dossier complet",
        "outline": (
            "Format documentaire : accroche qui pose le sujet, un chapitre = "
            "une facette du sujet (contexte, mécanisme, exemples, enjeux), "
            "transitions qui enchaînent logiquement, conclusion qui synthétise."),
    },
}

# Signaux FORTS de long format : sans durée explicite, ils déclenchent
# video_cashcow côté planificateur (les demandes courtes restent sur video_make).
TRIGGER_RE = re.compile(
    r"\btop\s?\d{1,2}\b|\btop\s?(?:dix|cent)\b|classement|meilleurs?\s+\d{1,2}|"
    r"\bactualit\w*|\bnews\b|faits?\s+divers|curiosit\w*|saviez[- ]vous|"
    r"documentaire|mini[- ]?doc|revue de presse|infos du jour")

_REASONING_RE = re.compile(
    r"</?(?:think|analysis)>|```|\b(?:word count|chain of thought|"
    r"let['’]s (?:think|count)|narration :|script :)\b", re.I)

_LANG_NAMES = {"fr": "français", "en": "anglais", "ar": "arabe"}


def _fold(text: str) -> str:
    import unicodedata
    value = unicodedata.normalize("NFKD", str(text or "")).lower()
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def detect_structure(text: str) -> str:
    """Clé de structure la plus probable ; `documentaire` par défaut."""
    folded = _fold(text)
    for key, spec in STRUCTURES.items():
        if re.search(spec["detect"], folded):
            return key
    return "documentaire"


# --------------------------------------------------------------------------- découpage

def plan_chapters(target: float) -> List[float]:
    """Découpe la durée cible en chapitres ≤180 s (~150 s visés).

    La somme des chapitres reprend la cible ; le dernier absorbe l'arrondi.
    """
    value = max(MIN_TARGET, min(MAX_TARGET, float(target)))
    if value <= CHAPTER_MAX:
        return [round(value, 1)]
    count = min(MAX_CHAPTERS, max(2, int(math.ceil(value / CHAPTER_TARGET))))
    durations = [round(value / count, 1)] * count
    durations[-1] = round(value - sum(durations[:-1]), 1)
    if max(durations) > CHAPTER_MAX:  # garde-fou défensif (pas atteint ≤ 3600 s)
        count += 1
        durations = [round(value / count, 1)] * count
        durations[-1] = round(value - sum(durations[:-1]), 1)
    return durations


def _words(text: str) -> int:
    return len(str(text or "").split())


def split_script(script: str, durations: Sequence[float]) -> List[str]:
    """Découpe un script FOURNI en autant de blocs que de chapitres.

    Aucun appel LLM : paragraphes d'abord, sinon phrases ; le groupement est
    proportionnel aux budgets de mots de chaque chapitre.
    """
    clean = str(script or "").strip()
    if not clean:
        return []
    parts = [p.strip() for p in re.split(r"\n\s*\n", clean) if p.strip()]
    if len(parts) < 2:
        parts = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", clean) if s.strip()]
    budgets = [max(1.0, float(d)) * WORDS_PER_SECOND for d in durations]
    blocks: List[str] = []
    idx = 0
    for c, budget in enumerate(budgets):
        remaining_chapters = len(budgets) - c - 1
        current: List[str] = []
        words = 0
        while idx < len(parts):
            # Il faut garder au moins un morceau par chapitre restant.
            if remaining_chapters and len(parts) - idx <= remaining_chapters:
                break
            current.append(parts[idx])
            words += _words(parts[idx])
            idx += 1
            if words >= budget * 0.9:
                break
        blocks.append(" ".join(current).strip())
    if idx < len(parts) and blocks:
        blocks[-1] = (blocks[-1] + " " + " ".join(parts[idx:])).strip()
    return blocks


def script_problems(chapters: Sequence[Dict[str, Any]],
                    durations: Sequence[float]) -> str:
    """'' si le script tient dans les budgets ; sinon le motif exact."""
    if len(chapters) != len(durations):
        return (f"{len(chapters)} chapitre(s) reçu(s), {len(durations)} attendu(s)")
    problems: List[str] = []
    for index, (chapter, duration) in enumerate(zip(chapters, durations), 1):
        narration = str((chapter or {}).get("narration") or "").strip()
        budget = float(duration) * WORDS_PER_SECOND
        if not narration:
            problems.append(f"chapitre {index} : narration vide")
            continue
        count = _words(narration)
        # Le studio exige une durée à ±15 % du script (durationTolerance).
        # Laisser 0,4×–2× ici faisait rendre un chapitre puis échouer la
        # vérification de durée après la synthèse vocale : une minute perdue.
        if count < budget * 0.8:
            problems.append(f"chapitre {index} : {count} mots pour ~{budget:.0f} attendus "
                            "(minimum 80 %)")
        elif count > budget * 1.25:
            problems.append(f"chapitre {index} : {count} mots pour ~{budget:.0f} maximum "
                            "(plafond 125 %)")
        if _REASONING_RE.search(narration):
            problems.append(f"chapitre {index} : marqueurs de rédaction détectés")
    return " ; ".join(problems[:4])


# --------------------------------------------------------------------------- SRT

_SRT_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*"
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")


def _srt_seconds(parts: Sequence[str]) -> float:
    return (int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
            + int(str(parts[3]).ljust(3, "0")[:3]) / 1000.0)


def _parse_srt(text: str) -> List[Tuple[float, float, str]]:
    out: List[Tuple[float, float, str]] = []
    for block in re.split(r"\n\s*\n", str(text or "").strip()):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        for position, line in enumerate(lines):
            match = _SRT_TIME.search(line)
            if match:
                start = _srt_seconds(match.group(1, 2, 3, 4))
                end = _srt_seconds(match.group(5, 6, 7, 8))
                payload = "\n".join(lines[position + 1:]).strip()
                if payload:
                    out.append((start, end, payload))
                break
    return out


def _srt_ts(seconds: float) -> str:
    millis = max(0, int(round(float(seconds) * 1000)))
    hours, rest = divmod(millis, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def merge_subtitles(parts: Sequence[Tuple[float, str]]) -> str:
    """Fusionne des SRT avec un décalage (secondes) mesuré par segment.

    La numérotation est reprise de 1 à N ; les entrées sont triées par début
    (les chapitres se succèdent, donc l'ordre naturel est préservé).
    """
    entries: List[Tuple[float, float, str]] = []
    for offset, text in parts:
        for start, end, payload in _parse_srt(text):
            entries.append((max(0.0, start + float(offset)),
                            max(0.0, end + float(offset)), payload))
    entries.sort(key=lambda item: item[0])
    blocks = [f"{i}\n{_srt_ts(start)} --> {_srt_ts(end)}\n{payload}"
              for i, (start, end, payload) in enumerate(entries, 1)]
    return ("\n\n".join(blocks) + "\n") if blocks else ""


# --------------------------------------------------------------------------- état / reprise

def _request_key(args: Dict[str, Any]) -> str:
    """Empreinte de la demande : la reprise ne mélange jamais deux projets."""
    basis = {str(k): v for k, v in (args or {}).items()
             if str(k) not in ("timeout", "publish")}
    raw = json.dumps(basis, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
    seed = str(args.get("name") or args.get("topic") or args.get("script") or "video")
    return f"{_slug(seed, 40)}-{digest}"


def _load_state(workdir: Path, key: str, durations: Sequence[float]) -> Dict[str, Any]:
    path = workdir / "state.json"
    if path.is_file():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if (isinstance(state, dict) and state.get("key") == key
                    and state.get("durations") == list(durations)):
                state.setdefault("chapters", [])
                state.setdefault("notes", [])
                return state
        except (ValueError, OSError):
            pass
    return {"key": key, "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "durations": list(durations), "chapters": [], "notes": [],
            "outline": None, "concat": None, "subtitles": None}


def _save_state(workdir: Path, state: Dict[str, Any]) -> None:
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    path = workdir / "state.json"
    tmp = workdir / "state.json.tmp"
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, default=str),
                   encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------- LLM (script structuré)

def _content(data: Dict[str, Any]) -> str:
    try:
        return str((((data or {}).get("choices") or [{}])[0].get("message")
                    or {}).get("content") or "")
    except (TypeError, ValueError, KeyError):
        return ""


def _parse_json(text: str) -> Dict[str, Any]:
    cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(text or "").strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("aucun objet JSON dans la réponse")
    data = json.loads(cleaned[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("JSON racine non objet")
    return data


def _llm_error(status: int, data: Any, err: str) -> str:
    if isinstance(data, dict) and data.get("type") == "route_disabled":
        return f"route LLM désactivée : {data.get('error') or err or ''}"
    if err:
        return f"{err} (HTTP {status})"
    return f"HTTP {status} sans contenu exploitable"


async def _chat(payload: Dict[str, Any], route: str) -> Tuple[int, Dict[str, Any], str]:
    """Un appel LLM via la route demandée, sans repli caché.

    auto/configured : politique de la gateway (cloud d'abord, repli local) ;
    local : moteur local forcé ; cloud : cloud sans repli local.
    """
    from gateway import server as gw  # déjà chargé : on est appelé par lui
    chosen = str(route or "auto").strip().lower()
    if chosen == "cloud":
        return await gw.ROLES.chat_cloud_only(payload)
    if chosen == "local":
        return await gw._engine_json(payload, gw.PRIORITY_AGENT, "video_cashcow")
    status, data, err = await gw._llm_json(payload, gw.PRIORITY_AGENT, "video_cashcow")
    if status == 200 and not err and isinstance(data, dict) and data.get("choices"):
        return status, data, err
    # Certains moteurs refusent response_format : une seule relance sans lui
    # (jamais sur une route coupée, qui ne doit pas être rejouée).
    if payload.get("response_format") and not (
            isinstance(data, dict) and data.get("type") == "route_disabled"):
        retry = {k: v for k, v in payload.items() if k != "response_format"}
        return await gw._llm_json(retry, gw.PRIORITY_AGENT, "video_cashcow")
    return status, data, err


async def _generate_outline(topic: str, brief: str, structure_key: str,
                            durations: Sequence[float], language: str,
                            route: str) -> Tuple[Dict[str, Any], str]:
    """Appel 1 : titre, description, hashtags, titres + angles des chapitres."""
    spec = STRUCTURES.get(structure_key) or STRUCTURES["documentaire"]
    lang = _LANG_NAMES.get(language, language)
    budget_lines = [{"index": i + 1, "target_seconds": float(d),
                     "words": int(round(float(d) * WORDS_PER_SECOND))}
                    for i, d in enumerate(durations)]
    payload = {
        "messages": [
            {"role": "system", "content": (
                "Tu es scénariste pour une chaîne YouTube faceless. Structure "
                f"éditoriale : {spec['label']}. {spec['outline']}\n"
                "Réponds UNIQUEMENT en JSON, sans texte autour, avec la "
                "forme exacte : {\"title\": str, \"description\": str, "
                "\"hashtags\": [str, ...], \"chapters\": [{\"title\": str, "
                "\"angle\": str, \"terms\": [str, ...]}, ...]}\n"
                f"- exactement {len(durations)} chapitres, dans l'ordre ;\n"
                "- chaque titre de chapitre fait moins de 60 caractères ;\n"
                "- angle : 1-2 phrases sur ce que traite le chapitre ;\n"
                "- terms : 4 à 8 mots-clés VISUELS par chapitre (matière "
                "stock à rechercher) ;\n"
                "- aucun fait inventé, aucune source citée, aucun raisonnement.")},
            {"role": "user", "content": json.dumps({
                "topic": topic, "brief": brief[:4000], "language": language,
                "chapters": budget_lines,
            }, ensure_ascii=False)},
        ],
        "max_tokens": 2500, "temperature": 0.4, "stream": False,
        "response_format": {"type": "json_object"},
    }
    status, data, err = await _chat(payload, route)
    if status != 200 or err or not _content(data):
        return {}, _llm_error(status, data, err)
    try:
        outline = _parse_json(_content(data))
    except (ValueError, TypeError) as exc:
        return {}, f"JSON de plan illisible ({exc})"
    chapters = outline.get("chapters")
    if not isinstance(chapters, list) or len(chapters) != len(durations):
        got = len(chapters) if isinstance(chapters, list) else 0
        return {}, f"{got} chapitre(s) dans le plan, {len(durations)} attendus"
    return outline, ""


async def _generate_narration(outline: Dict[str, Any], index: int,
                              duration: float, language: str, route: str,
                              feedback: str = "") -> Tuple[str, str]:
    """Appel 2..N : narration d'UN chapitre (sortie bornée, budget précis)."""
    budget = int(round(float(duration) * WORDS_PER_SECOND))
    chapters = outline.get("chapters") or []
    chapter = chapters[index] if index < len(chapters) else {}
    lang = _LANG_NAMES.get(language, language)
    user: Dict[str, Any] = {
        "titre_video": str(outline.get("title") or ""),
        "chapitre": {"index": index + 1, "titre": str(chapter.get("title") or ""),
                     "angle": str(chapter.get("angle") or "")},
        "chapitres_precedents": [
            str((chapters[i] or {}).get("title") or "")
            for i in range(min(index, len(chapters)))],
        "language": language,
        "words_target": budget,
        "consigne": (f"Écris exactement autour de {budget} mots en {lang}, "
                     "en enchaînant naturellement sur les chapitres précédents, "
                     "sans répéter leurs formulations."),
    }
    if feedback:
        user["correction"] = feedback
    payload = {
        "messages": [
            {"role": "system", "content": (
                f"Tu écris la narration d'UN chapitre d'une vidéo YouTube "
                f"faceless, en {lang}. Texte prêt à être lu à voix haute : "
                "phrases fluides, pas de titre, pas de liste, pas de "
                "métadonnée, pas de raisonnement visible, pas d'explication de "
                "ta méthode. Réponds par le SEUL texte de la narration.")},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
        ],
        "max_tokens": max(1000, budget * 3 + 500), "temperature": 0.7,
        "stream": False,
    }
    status, data, err = await _chat(payload, route)
    if status != 200 or err:
        return "", _llm_error(status, data, err)
    text = _content(data).strip()
    if not text:
        return "", "réponse vide"
    return text, ""


# --------------------------------------------------------------------------- rendu / concat

async def _render_chapter(args: Dict[str, Any], rec: Dict[str, Any],
                          total: int, brief: str, voice_id: str,
                          sources: Any, chapter_timeout: float) -> Dict[str, Any]:
    """Rend UN chapitre via le pipeline studio existant, puis le vérifie."""
    index = int(rec["index"]) + 1
    payload: Dict[str, Any] = {
        "action": "run",
        "topic": str(args.get("topic") or rec.get("title") or ""),
        "script": str(rec.get("narration") or ""),
        "brief": f"{brief}\nChapitre {index}/{total} : {rec.get('title') or ''}"[:7900],
        "language": str(args.get("language") or "fr"),
        "aspect": str(args.get("aspect") or "16:9"),
        "use_voice": bool(args.get("use_voice", True)),
        "use_captions": bool(args.get("use_captions", True)),
        "use_music": bool(args.get("use_music", True)),
        "stock": bool(args.get("stock", True)),
        "auto_direction": bool(args.get("auto_direction", True)),
        "llm_route": str(args.get("llm_route") or "auto"),
        "target_seconds": float(rec["target"]),
        "name": _unique_export_name(
            f"{str(args.get('name') or args.get('topic') or 'cashcow')}-{index:02d}"),
        "timeout": float(chapter_timeout),
        "publish": False,
    }
    for key in ("stock_kind", "music_query", "template"):
        if args.get(key) not in (None, ""):
            payload[key] = args[key]
    if voice_id:
        payload["voice_id"] = voice_id
    if sources:
        payload["research_sources"] = sources
    if args.get("reference_context"):
        payload["reference_context"] = str(args["reference_context"])

    result = await _pipeline_patient(payload)
    transient = ("bundling", "browserrunner", "target closed", "econn",
                 "renderer", "chromium", "browser has been closed")
    if (not result.get("ok") and (not result.get("job_id")
                                  or result.get("status") == "error")
            and any(word in str(result.get("error") or "").lower()
                    for word in transient)):
        # Panne transitoire connue de Remotion/Chromium : un seul nouvel essai
        # (même payload), le second échec est rapporté tel quel.
        await asyncio.sleep(4)
        retry = await _pipeline_patient(payload)
        if retry.get("ok"):
            result = retry
        else:
            result = {"ok": False,
                      "error": f"{result.get('error')} | nouvel essai : "
                               f"{retry.get('error')}"}
    if not result.get("ok"):
        raise RuntimeError(str(result.get("error") or "échec du pipeline studio"))

    video = result.get("video") or {}
    path = Path(str(video.get("path") or ""))
    if not path.is_file():
        raise RuntimeError(f"MP4 absent après rendu : {path}")
    probe = await asyncio.to_thread(vs.probe, path)
    if not probe.get("ok") or not (probe.get("duration") or 0) > 0:
        raise RuntimeError(f"ffprobe : {probe.get('error') or 'piste illisible'}")
    target = float(rec["target"])
    # Même règle que le studio (durationTolerance : 15 % plafonné à 10 s).
    tolerance = max(2.0, min(10.0, target * 0.15))
    if abs(float(probe["duration"]) - target) > tolerance:
        raise RuntimeError(
            f"chapitre de {probe['duration']:.1f} s pour {target:g} s demandées "
            f"(tolérance ±{tolerance:.1f} s)")
    thumb = Path(str((result.get("thumbnail") or {}).get("path") or ""))
    return {"mp4": str(path), "probe": probe,
            "sha256": await asyncio.to_thread(_sha256, path),
            "job_id": str(result.get("job_id") or ""),
            "srt": str(video.get("srt") or ""),
            "thumb": str(thumb) if thumb.is_file() else "",
            "rendered_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def _concat_chapters(records: Sequence[Dict[str, Any]], out_path: Path) -> Dict[str, Any]:
    """Concatène les MP4 de chapitres (copy si compatible, sinon ré-encodage).

    Exige des chapitres homogènes (dimensions, codec, piste audio) : un mélange
    serait un fichier cassé, pas une vidéo.
    """
    probes = [rec.get("probe") or {} for rec in records]
    signatures = {(p.get("width"), p.get("height"), p.get("codec"),
                   bool(p.get("has_audio")), p.get("audio_codec"))
                  for p in probes}
    if len(signatures) != 1:
        return {"ok": False,
                "error": "chapitres incompatibles (dimensions/codec/audio "
                         "différents) : " + " ; ".join(
                             f"{p.get('width')}x{p.get('height')}/"
                             f"{p.get('codec')}/audio={p.get('has_audio')}"
                             for p in probes)}
    exe = vs._find_exe("ffmpeg")
    if not exe:
        return {"ok": False, "error": "ffmpeg introuvable (FFMPEG_HOME ou installation)"}
    list_path = out_path.parent / "concat.txt"
    list_path.write_text(
        "".join(f"file '{Path(rec['mp4']).as_posix()}'\n" for rec in records),
        encoding="utf-8")
    base = [exe, "-y", "-f", "concat", "-safe", "0", "-i", str(list_path)]
    attempts = [
        (["-c", "copy", "-movflags", "+faststart"], "concat copy"),
        (["-c:v", "libx264", "-preset", "medium", "-crf", "18",
          "-c:a", "aac", "-ar", "48000", "-movflags", "+faststart"],
         "concat ré-encodé"),
    ]
    errors: List[str] = []
    for extra, label in attempts:
        completed = subprocess.run(base + extra + [str(out_path)],
                                   capture_output=True, text=True, timeout=3600)
        if completed.returncode == 0 and out_path.is_file():
            break
        errors.append(f"{label}: {(completed.stderr or '').strip()[-400:]}")
    else:
        return {"ok": False, "error": "ffmpeg : " + " | ".join(errors)}
    probe = vs.probe(out_path)
    if not probe.get("ok") or not (probe.get("duration") or 0) > 0:
        return {"ok": False,
                "error": f"ffprobe sur le fichier concaténé : "
                         f"{probe.get('error') or ' illisible'}"}
    expected = sum(float(p.get("duration") or 0) for p in probes)
    tolerance = max(3.0, expected * 0.02)
    if expected and abs(float(probe["duration"]) - expected) > tolerance:
        return {"ok": False,
                "error": f"concat de {probe['duration']:.1f} s alors que la somme "
                         f"des chapitres mesure {expected:.1f} s "
                         f"(tolérance ±{tolerance:.1f} s)"}
    return {"ok": True, "path": str(out_path), "probe": probe,
            "expected_seconds": round(expected, 2)}


# --------------------------------------------------------------------------- progression

class _Progress:
    """Remplace le sink studio : la progression d'UN chapitre devient la
    progression globale (chapitre fini + avance du chapitre courant)."""

    def __init__(self, total: int, forward: Any) -> None:
        self.total = max(1, int(total))
        self.forward = forward
        self.chapter = -1

    def __call__(self, details: Dict[str, Any]) -> None:
        data = dict(details)
        if data.get("source") == "studio" and self.chapter >= 0:
            sub = data.get("progress")
            if isinstance(sub, (int, float)) and 0 <= sub <= 1:
                data["progress"] = round((self.chapter + float(sub)) / self.total, 3)
            message = str(data.get("message") or "")
            if message:
                data["message"] = (
                    f"Chapitre {self.chapter + 1}/{self.total} — {message}")[:240]
        if self.forward is not None:
            self.forward(data)


# --------------------------------------------------------------------------- exécution

class _ChapterError(RuntimeError):
    """Échec explicite d'un chapitre (le message est rapporté tel quel)."""


async def execute(args: Dict[str, Any]) -> str:
    try:
        return await _execute(args or {})
    except asyncio.CancelledError:
        # Annulation coopérative : l'état des chapitres déjà rendus est sauvé,
        # une relance aux mêmes arguments reprend exactement là.
        raise
    except _ChapterError as exc:
        return f"Erreur: cashcow — {exc}"
    except Exception as exc:  # noqa: BLE001 — erreur explicite > faux succès
        return f"Erreur: cashcow — {type(exc).__name__}: {exc}"


async def _execute(args: Dict[str, Any]) -> str:
    started = time.time()
    topic = str(args.get("topic") or "").strip()
    script = str(args.get("script") or "").strip()
    if not topic and not script:
        return "Erreur: topic ou script obligatoire pour video_cashcow (aucun rendu lancé)."
    brief = str(args.get("brief") or topic or script).strip()[:7000]
    try:
        target = float(args.get("target_seconds") or DEFAULT_TARGET)
    except (TypeError, ValueError):
        return f"Erreur: target_seconds invalide ({args.get('target_seconds')!r})."
    if target < MIN_TARGET:
        return (f"Erreur: durée {target:g} s trop courte pour le format chapitres "
                f"(minimum {MIN_TARGET:g} s) — utilisez video_make. "
                "Aucun rendu lancé.")
    if target > MAX_TARGET:
        return (f"Erreur: durée {target:g} s au-dessus du maximum {MAX_TARGET:g} s. "
                "Aucun rendu lancé.")
    language = str(args.get("language") or "fr").strip() or "fr"
    aspect = str(args.get("aspect") or "16:9").strip()
    if aspect not in ("9:16", "16:9", "1:1"):
        return f"Erreur: aspect {aspect!r} non pris en charge (9:16, 16:9, 1:1)."
    structure_arg = str(args.get("structure") or "auto").strip().lower()
    if structure_arg not in tuple(["auto"] + list(STRUCTURES)):
        return (f"Erreur: structure {structure_arg!r} inconnue "
                f"({', '.join(['auto'] + list(STRUCTURES))}).")
    structure_key = (detect_structure(f"{topic} {brief}")
                     if structure_arg == "auto" else structure_arg)
    label = (STRUCTURES.get(structure_key) or STRUCTURES["documentaire"])["label"]
    durations = plan_chapters(target)
    total = len(durations)

    # ---------------------------------------------------------- dossier d'état
    key = _request_key(args)
    workdir = WORK_DIR / key
    workdir.mkdir(parents=True, exist_ok=True)
    state = _load_state(workdir, key, durations)
    state.setdefault("structure", structure_key)
    state["target_seconds"] = target

    forward = _wf.get_progress_sink()
    progress = _Progress(total, forward)
    token = _wf.push_progress_sink(progress)
    stages: List[Dict[str, Any]] = []

    def set_stage(stage_id: str, label_: str, status: str, message: str = "") -> None:
        for stage in stages:
            if stage["id"] == stage_id:
                stage.update(label=label_, status=status, message=message[:240])
                return
        stages.append({"id": stage_id, "label": label_, "status": status,
                       "message": message[:240]})

    def report(message: str = "", value: Optional[float] = None) -> None:
        _wf.report_workflow_progress(source="video_cashcow", progress=value,
                                     message=message[:240],
                                     stages=[dict(s) for s in stages])

    try:
        # ------------------------------------------------------ 1. script
        set_stage("script", "Script structuré", "running",
                  f"Structure {label} · {total} chapitres")
        report(f"Script structuré ({label}, {total} chapitres, {target:g} s)…", 0.0)
        records: Dict[int, Dict[str, Any]] = {
            int(rec.get("index")): rec for rec in state["chapters"]
            if isinstance(rec, dict) and rec.get("index") is not None}
        # Un état antérieur n'est cru que s'il est réellement vérifiable :
        # la narration est conservée, seules les preuves de rendu sont retirées.
        for index, rec in list(records.items()):
            path = Path(str(rec.get("mp4") or ""))
            probe = rec.get("probe") or {}
            tolerance = max(2.0, min(10.0, float(rec.get("target") or 0) * 0.15))
            if (not path.is_file() or not probe.get("duration")
                    or abs(float(probe["duration"]) - float(rec.get("target") or 0)) > tolerance):
                for field in ("mp4", "probe", "sha256", "job_id", "srt", "rendered_at"):
                    rec.pop(field, None)
                note = (f"chapitre {index + 1} : fichier d'état absent ou illisible, "
                        "à reproduire")
                if note not in state["notes"]:
                    state["notes"].append(note)
        state["chapters"] = [records[i] for i in sorted(records)]

        narrated = {i for i, rec in records.items() if str(rec.get("narration") or "").strip()}
        missing_narration = [i for i in range(total) if i not in narrated]
        outline: Dict[str, Any] = dict(state.get("outline") or {})
        split_blocks: List[str] = []
        if script:
            split_blocks = split_script(script, durations)
            if not split_blocks:
                return "Erreur: script fourni vide ou non découplable. Aucun rendu lancé."
        elif missing_narration and not outline:
            route = str(args.get("llm_route") or "auto")
            outline, error = await _generate_outline(
                topic, brief, structure_key, durations, language, route)
            if error:
                return (f"Erreur: script cashcow impossible — {error}. "
                        "Aucun chapitre rendu.")
            state["outline"] = outline
            _save_state(workdir, state)
        if outline:
            state["outline"] = outline

        for index in missing_narration:
            if script:
                narration = split_blocks[index] if index < len(split_blocks) else ""
                rec = {"index": index,
                       "title": f"Chapitre {index + 1}",
                       "angle": "", "terms": [], "narration": narration,
                       "target": durations[index], "words": _words(narration)}
                problem = script_problems([rec], [durations[index]])
                if problem:
                    total_words = _words(script)
                    return (f"Erreur: script fourni inadéquat — {problem}. "
                            f"Script de {total_words} mots pour {target:g} s "
                            f"(~{int(target * WORDS_PER_SECOND)} mots attendus). "
                            "Aucun rendu lancé.")
            else:
                route = str(args.get("llm_route") or "auto")
                chapters_meta = outline.get("chapters") or []
                meta = chapters_meta[index] if index < len(chapters_meta) else {}
                narration, error, rec = "", "", None
                feedback = ""
                for attempt in range(2):
                    narration, error = await _generate_narration(
                        outline, index, durations[index], language, route, feedback)
                    if error:
                        break
                    rec = {"index": index,
                           "title": str(meta.get("title") or f"Chapitre {index + 1}"),
                           "angle": str(meta.get("angle") or ""),
                           "terms": list(meta.get("terms") or []),
                           "narration": narration,
                           "target": durations[index], "words": _words(narration)}
                    problem = script_problems([rec], [durations[index]])
                    if not problem:
                        break
                    feedback = (f"Ta narration était invalide ({problem}). "
                                f"Réécris-la en visant "
                                f"{int(durations[index] * WORDS_PER_SECOND)} mots.")
                    error = problem
                    rec = None
                if error or rec is None:
                    rendered_count = sum(1 for r in records.values() if r.get("mp4"))
                    return (f"Erreur: narration du chapitre {index + 1}/{total} "
                            f"impossible — {error or 'réponse vide'}. "
                            f"{rendered_count} chapitre(s) déjà produit(s) conservé(s) "
                            "(relance possible).")
            records[index] = rec
            state["chapters"] = [records[i] for i in sorted(records)]
            _save_state(workdir, state)
        set_stage("script", "Script structuré", "done",
                  f"{total} narration(s) prête(s)")
        report("Script prêt, passage au rendu des chapitres…", 0.02)

        # ------------------------------------------------------ 2. sources (si historique)
        sources: Any = None
        if _historical(f"{topic} {script}".strip(), brief):
            from gateway.agent.video_evidence import clean_sources, collect_sources
            supplied = args.get("research_sources")
            sources = clean_sources(supplied) if supplied else []
            if not sources:
                set_stage("sources", "Sources historiques", "running",
                          "Recherche des références…")
                report("Recherche des références pour le script…", 0.03)
                from gateway import server as gw
                sources = await collect_sources(gw.PC_APP_BASE, topic, brief)
            if not sources:
                return ("Erreur: aucune source historique consultable — "
                        "production arrêtée avant tout rendu (0 chapitre lancé).")
            set_stage("sources", "Sources historiques", "done",
                      f"{len(sources)} source(s)")

        # ------------------------------------------------------ 3. chapitres
        try:
            budget = float(args.get("timeout") or BUDGET_DEFAULT)
        except (TypeError, ValueError):
            budget = BUDGET_DEFAULT
        deadline = started + max(600.0, budget)
        voice_id = ""
        if bool(args.get("use_voice", True)):
            voice_id = str(args.get("voice_id") or "").strip()
            if not voice_id:
                voice_id, note = await _resolve_voice(language)
                if note and note not in state["notes"]:
                    state["notes"].append(note)
        absent = [i + 1 for i in range(total) if i not in records]
        if absent:
            return (f"Erreur: narration manquante pour le(s) chapitre(s) "
                    f"{absent} — relancez pour la générer. Aucun rendu lancé.")
        ordered = [records[i] for i in range(total)]
        reused = 0
        for index, rec in enumerate(ordered):
            set_stage(f"chapitre-{index}",
                      f"Chapitre {index + 1}/{total} · {str(rec.get('title') or '')[:40]}",
                      "done" if rec.get("mp4") else "pending",
                      "repris de l'état antérieur" if rec.get("mp4") else "")
        report("", 0.05)

        for index in range(total):
            rec = records[index]
            title = str(rec.get("title") or f"Chapitre {index + 1}")
            stage_id = f"chapitre-{index}"
            if rec.get("mp4"):
                reused += 1
                set_stage(stage_id, f"Chapitre {index + 1}/{total} · {title[:40]}",
                          "done", "repris de l'état antérieur (déjà rendu)")
                progress.chapter = index
                report(f"Chapitre {index + 1}/{total} repris de l'état antérieur.",
                       (index + 1) / total)
                continue
            remaining = deadline - time.time()
            if remaining < CHAPTER_TIMEOUT_FLOOR + 30:
                set_stage(stage_id, f"Chapitre {index + 1}/{total} · {title[:40]}",
                          "failed", "budget épuisé")
                report(f"Budget épuisé après {index} chapitre(s).", (index) / total)
                return (f"Erreur: budget de {budget:g} s épuisé après {index} "
                        f"chapitre(s) sur {total}. {reused} chapitre(s) conservé(s) : "
                        "relancez avec les mêmes arguments pour reprendre.")
            chapter_timeout = max(CHAPTER_TIMEOUT_FLOOR,
                                  min(CHAPTER_TIMEOUT_CAP, remaining - 30.0))
            set_stage(stage_id, f"Chapitre {index + 1}/{total} · {title[:40]}",
                      "running", "rendu studio en cours")
            progress.chapter = index
            report(f"Chapitre {index + 1}/{total} : {title}", index / total)
            try:
                rendered = await _render_chapter(args, rec, total, brief, voice_id,
                                                 sources, chapter_timeout)
            except RuntimeError as exc:
                raise _ChapterError(
                    f"chapitre {index + 1}/{total} « {title} » — {exc}") from exc
            rec.update(rendered)
            rec["words"] = _words(str(rec.get("narration") or ""))
            state["chapters"] = [records[i] for i in sorted(records)]
            _save_state(workdir, state)
            set_stage(stage_id, f"Chapitre {index + 1}/{total} · {title[:40]}",
                      "done", f"{rendered['probe']['duration']:.1f} s rendues")
            report(f"Chapitre {index + 1}/{total} terminé "
                   f"({rendered['probe']['duration']:.1f} s).",
                   (index + 1) / total)
        progress.chapter = -1

        ordered = [records[i] for i in range(total)]

        # ------------------------------------------------------ 4. concat + SRT
        final_name = f"{_slug(str(args.get('name') or (state.get('outline') or {}).get('title') or topic), 40)}.mp4"
        final_path = workdir / final_name
        concat = state.get("concat") or {}
        if not (isinstance(concat, dict) and Path(str(concat.get("path") or "")).is_file()
                and final_path.is_file()):
            set_stage("concat", "Concaténation", "running",
                      f"{total} chapitres → 1 MP4")
            report("Concaténation des chapitres (ffmpeg)…", 0.95)
            concat = await asyncio.to_thread(_concat_chapters, ordered, final_path)
            if not concat.get("ok"):
                set_stage("concat", "Concaténation", "failed",
                          str(concat.get("error") or "")[:200])
                return (f"Erreur: concaténation — {concat.get('error')}. "
                        f"{total} chapitres sont conservés dans l'état : "
                        "relancez pour réessayer sans les re-rendre.")
            state["concat"] = {"path": concat["path"],
                               "probe": concat["probe"],
                               "expected_seconds": concat.get("expected_seconds")}
            _save_state(workdir, state)
        set_stage("concat", "Concaténation", "done",
                  f"{concat['probe']['duration']:.1f} s")
        probe = concat["probe"]

        subtitles_path = workdir / "subtitles.srt"
        missing_notes: List[str] = []
        srt_parts: List[Tuple[float, str]] = []
        offset = 0.0
        for rec in ordered:
            srt_file = Path(str(rec.get("srt") or ""))
            if bool(args.get("use_captions", True)) and srt_file.is_file():
                try:
                    srt_parts.append((offset, srt_file.read_text(encoding="utf-8",
                                                                errors="replace")))
                except OSError as exc:
                    missing_notes.append(
                        f"chapitre {int(rec.get('index') or 0) + 1} : SRT illisible ({exc})")
            elif bool(args.get("use_captions", True)):
                missing_notes.append(
                    f"chapitre {int(rec.get('index') or 0) + 1} : sous-titres absents "
                    "(alignement indisponible)")
            offset += float((rec.get("probe") or {}).get("duration") or 0)
        subtitle_note = " ; ".join(missing_notes[:3])
        merged = merge_subtitles(srt_parts) if srt_parts else ""
        if merged:
            subtitles_path.write_text(merged, encoding="utf-8")
            state["subtitles"] = {"path": str(subtitles_path),
                                  "cues": merged.count("-->"),
                                  "offsets": "durées ffprobe mesurées par chapitre"}
            if subtitle_note and f"sous-titres partiels : {subtitle_note}" not in state["notes"]:
                state["notes"].append(f"sous-titres partiels : {subtitle_note}")
        else:
            reason = subtitle_note or (
                "narration désactivée" if not bool(args.get("use_voice", True))
                else "aucun sous-titre produit par le studio")
            state["subtitles"] = {"path": None, "reason": reason}
            note = f"sous-titres : {reason}"
            if note not in state["notes"]:
                state["notes"].append(note)
        _save_state(workdir, state)

        # ------------------------------------------------------ 5. dossier
        # Miniature éditoriale : celle rendue par le studio pour le chapitre 1
        # (premier plan + titre du hook), copiée à côté du MP4 final.
        thumb_path: Optional[Path] = workdir / f"{final_path.stem}-thumb.png"
        first_thumb = Path(str(ordered[0].get("thumb") or "")) if ordered else Path("")
        if first_thumb.is_file():
            if (not thumb_path.is_file()
                    or thumb_path.stat().st_size != first_thumb.stat().st_size):
                thumb_path.write_bytes(first_thumb.read_bytes())
        else:
            thumb_path = None
        sha = await asyncio.to_thread(_sha256, final_path)
        outline_final = state.get("outline") or {}
        manifest = {
            "ok": True,
            "tool": "video_cashcow",
            "created_at": state.get("created_at"),
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "structure": structure_key,
            "structure_label": label,
            "target_seconds": target,
            "measured_seconds": probe.get("duration"),
            "language": language,
            "aspect": aspect,
            "voice_id": voice_id or None,
            "outline": {k: outline_final.get(k)
                        for k in ("title", "description", "hashtags")},
            "chapters": [
                {"index": int(rec.get("index")) + 1,
                 "title": rec.get("title"),
                 "target_seconds": rec.get("target"),
                 "measured_seconds": (rec.get("probe") or {}).get("duration"),
                 "words": rec.get("words"),
                 "mp4": rec.get("mp4"),
                 "sha256": rec.get("sha256"),
                 "job_id": rec.get("job_id"),
                 "srt": rec.get("srt") or None,
                 "thumbnail": rec.get("thumb") or None}
                for rec in ordered],
            "concat": {**(state.get("concat") or {}), "sha256": sha},
            "thumbnail": ({"path": str(thumb_path),
                           "source": "chapitre 1 (premier plan, titre du hook)"}
                          if thumb_path else None),
            "subtitles": state.get("subtitles"),
            "notes": state.get("notes") or [],
            "publish": {"requested": False,
                        "reason": "publication jamais automatique (outil video_cashcow)"},
            "reprise": "relancer avec les mêmes arguments ne produit que les "
                       "chapitres manquants (état : state.json)",
        }
        manifest_path = workdir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2,
                                            default=str), encoding="utf-8")
        brief_lines = [
            f"# {outline_final.get('title') or args.get('name') or topic}", "",
            f"Structure : {label} · {total} chapitres · cible {target:g} s · "
            f"mesuré {probe.get('duration')} s", "",
            str(outline_final.get("description") or "(pas de description)"),
            f"Hashtags : {' '.join(outline_final.get('hashtags') or []) or '(aucun)'}",
            "", "## Chapitres", ""]
        for rec in ordered:
            brief_lines.append(
                f"{int(rec.get('index')) + 1}. {rec.get('title')} — "
                f"cible {rec.get('target')} s · mesuré "
                f"{(rec.get('probe') or {}).get('duration')} s · {rec.get('words')} mots")
        brief_lines += ["", f"MP4 : {final_path}", f"SHA-256 : {sha}", ""]
        (workdir / "brief.md").write_text("\n".join(brief_lines), encoding="utf-8")

        # ------------------------------------------------------ 6. sortie
        def relative(path: Path) -> str:
            try:
                return path.resolve().relative_to(_root()).as_posix()
            except ValueError:
                return str(path)

        copywriting = outline_final.get("title") or topic
        audio = probe.get("audio_codec") or "ABSENT"
        lines = [
            f"Vidéo cashcow produite : {relative(final_path)}",
            f"  Structure : {label} · {total} chapitres · cible {target:g} s · "
            f"mesuré {float(probe.get('duration') or 0):.1f} s",
            f"  ffprobe : {'OK' if probe.get('ok') else 'ÉCHEC'} · "
            f"{probe.get('width')}x{probe.get('height')} · codec {probe.get('codec')} · "
            f"audio {audio} · {int(probe.get('size') or 0) // 1024} Ko",
            f"  SHA-256 : {sha}",
            f"  Titre : {copywriting}",
            "  Chapitres : " + " · ".join(
                f"{int(rec.get('index')) + 1}/{total} "
                f"{float((rec.get('probe') or {}).get('duration') or 0):.0f}s "
                f"« {str(rec.get('title') or '')[:30]} »" for rec in ordered),
        ]
        if reused:
            lines.append(f"  Reprise : {reused} chapitre(s) déjà rendu(s) conservé(s), "
                         f"{total - reused} rendu(s) à l'instant.")
        subs = state.get("subtitles") or {}
        if subs.get("path"):
            lines.append(f"  Sous-titres : {relative(Path(subs['path']))} "
                         f"({subs.get('cues')} répliques, décalages ffprobe)")
        else:
            lines.append(f"  Sous-titres : absents — {subs.get('reason') or 'raison inconnue'}")
        if thumb_path:
            lines.append(f"  Miniature : {relative(thumb_path)}")
        lines += [
            f"  Manifeste : {relative(manifest_path)}",
            "  Reprise : une relance aux mêmes arguments ne produit que les "
            "chapitres manquants.",
            "  Publication : non effectuée (aucune publication automatique).",
        ]
        if state.get("notes"):
            lines.append("  Notes : " + " ; ".join(str(n) for n in state["notes"][:4]))
        return "\n".join(lines)
    finally:
        _wf.pop_progress_sink(token)


def _historical(topic: str, brief: str) -> bool:
    from gateway.agent.video_evidence import historical_video
    return bool(historical_video(topic, brief))


async def _resolve_voice(language: str) -> Tuple[str, str]:
    """Voix UNIQUE pour tous les chapitres : choisie une fois, jamais par
    chapitre. En cas d'échec, le studio choisira (signalé, jamais supposé)."""
    try:
        voices = await asyncio.to_thread(vs.tts_voices)
    except Exception as exc:  # noqa: BLE001 — la voix n'est pas bloquante ici
        return "", (f"catalogue de voix injoignable ({type(exc).__name__}) : "
                    "le studio choisira la voix de la langue")
    lang = (language or "fr").lower()[:2]
    pick = next((v for v in voices
                 if str(v.get("language") or "").lower()[:2] == lang), None)
    if pick:
        return str(pick.get("id") or ""), ""
    return "", ("aucune voix prête pour la langue demandée : le studio "
                "choisira (voix unique non garantie)")
