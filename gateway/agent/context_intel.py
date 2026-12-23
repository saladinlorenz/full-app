# -*- coding: utf-8 -*-
"""Intelligence contextuelle de l'agent.

Ce module fait le "cerveau de liaison" entre les actions : il mémorise ce qui
vient d'être fait (extraction PDF, fichier créé, texte généré) et l'injecte
automatiquement dans les appels d'outils suivants, pour que l'agent n'ait pas
à spécifier manuellement ce que le système vient de produire.

Concepts clés :
  * RecentContext : garde les ~20 dernières actions en mémoire (moins de 24h).
  * Enrichment    : injecte le texte extrait / fichiers / résultats dans les args.
  * LLM-bridge    : quand l'enrichissement automatique n'est pas possible,
                    demande au LLM de faire le lien (optionnel, désactivé par
                    défaut pour rester rapide).

Usage :
    ctx = get_context()
    ctx.record("pdf_extract_text", {"file": "x.pdf"}, "texte extrait ...")
    # Plus tard, video_pipeline reçoit automatiquement le texte comme script.
    enriched = ctx.enrich_args("video_pipeline", {"topic": "...", "script": ""})
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
CONTEXT_FILE = ROOT / "shared" / "agent_context.json"
MAX_EVENTS = 20
MAX_AGE_HOURS = 24.0
MAX_TEXT_CHARS = 8000


# --------------------------------------------------------------------------- #
# Détection des actions productrices de contenu
# --------------------------------------------------------------------------- #

# Chaque entrée : (outil, regex_sur_resultat, clé_output)
# La regex s'applique au résultat pour extraire le texte à mémoriser.
_PRODUCERS: List[Tuple[str, str, str]] = [
    ("pdf_extract_text", r"(.+)", "text"),
    ("pdf_ocr", r"(.+)", "text"),
    ("doc_parse", r"(.+)", "text"),
    ("file_write", r"(.+)", "text"),
    ("file_create", r"(.+)", "text"),
    ("text_generate", r"(.+)", "text"),
    ("code_agent", r"(.+)", "text"),
    ("research_result", r"(.+)", "text"),
    ("web_search", r"(.+)", "text"),
    ("jina_read", r"(.+)", "text"),
    ("ocr_image", r"(.+)", "text"),
    ("tts_generate", r"(.+)", "text"),
]

# Outils qui pourraient bénéficier d'un script / texte en entrée.
_TEXT_CONSUMERS = {
    "video_pipeline": ["script", "topic", "text"],
    "video_faceless": ["script", "text"],
    "pdf_export": ["content"],
    "file_write": ["content", "text"],
    "tts_generate": ["text"],
    "code_agent": ["request", "prompt"],
    "text_generate": ["prompt"],
}

# Outils qui produisent du texte exploitable.
_TEXT_PRODUCERS = {
    "pdf_extract_text", "pdf_ocr", "doc_parse", "file_read",
    "web_search", "jina_read", "ocr_image", "text_generate",
    "code_agent", "research_result",
}


class RecentEvent:
    """Une action récente avec sa sortie textuelle (extraite ou complète)."""

    __slots__ = ("tool", "args", "output", "ts", "kind")

    def __init__(self, tool: str, args: Dict[str, Any], output: str, ts: float, kind: str = ""):
        self.tool = tool
        self.args = args or {}
        self.output = output or ""
        self.ts = ts
        self.kind = kind or ("producer" if tool in _TEXT_PRODUCERS else "other")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool": self.tool, "args": self.args,
            "output": self.output, "ts": self.ts, "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RecentEvent":
        return cls(str(d.get("tool") or ""), d.get("args") or {},
                   str(d.get("output") or ""), float(d.get("ts") or 0),
                   str(d.get("kind") or ""))

    def age_hours(self) -> float:
        return max(0.0, (time.time() - self.ts) / 3600.0)


class ContextIntel:
    """Cerveau de liaison : mémorise les productions et enrichit les appels."""

    def __init__(self, path: Path | str | None = CONTEXT_FILE):
        self.path = Path(path) if path is not None else None
        self._events: List[RecentEvent] = []
        self._loaded = False

    # ---------------------------------------------------------------- load/save

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            if self.path is not None and self.path.is_file():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                events = data.get("events") or []
                self._events = [RecentEvent.from_dict(e) for e in events][-MAX_EVENTS:]
        except Exception:
            self._events = []

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"events": [e.to_dict() for e in self._events[-MAX_EVENTS:]],
                       "updated": time.time()}
            self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        except Exception:
            pass

    # ------------------------------------------------------------------ record

    def record(self, tool: str, args: Dict[str, Any], output: str) -> None:
        """Mémorise une action productrice de contenu."""
        self._load()
        if not output or not output.strip():
            return
        # Extraire le texte pertinent du résultat.
        text = self._extract_text(tool, output)
        if not text:
            return
        # Aucun cache global : l'agent reçoit le texte via l'événement de
        # contexte, et un workflow qui enchaîne PDF -> vidéo doit le passer
        # explicitement (audit 2026-11-28).
        # Éviter les doublons rapprochés.
        for ev in self._events:
            if ev.tool == tool and ev.age_hours() < 0.05 and ev.output[:200] == text[:200]:
                ev.ts = time.time()
                self._save()
                return
        event = RecentEvent(tool, args, text[:MAX_TEXT_CHARS], time.time())
        self._events.append(event)
        # Garder seulement les plus récents.
        self._events = sorted(self._events, key=lambda e: e.ts, reverse=True)[:MAX_EVENTS]
        self._save()

    def _extract_text(self, tool: str, output: str) -> str:
        """Nettoie la sortie pour ne garder que le texte exploitable."""
        text = str(output).strip()
        # Retirer les préfixes d'erreur.
        if text.lower().startswith(("erreur", "error")):
            return ""
        # Retirer les limites de caractères (ex: txt[:4000]).
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS]
        # Si c'est JSON, chercher le champ texte.
        if text.startswith("{") or text.startswith("["):
            try:
                obj = json.loads(text)
                if isinstance(obj, dict):
                    for key in ("text", "content", "result", "output", "script"):
                        if isinstance(obj.get(key), str) and obj[key].strip():
                            text = obj[key].strip()
                            break
            except (json.JSONDecodeError, ValueError):
                pass
        return self._clean_artifacts(text)

    @staticmethod
    def _clean_artifacts(text: str) -> str:
        """Retire les marqueurs d'outils (logs OCR, pagination) du texte.

        Exemple : « OCR PDFSurgeon (latin) sur 6 page(s) de … : » et
        « [page 2 (confiance 76.5)] » ne doivent jamais atterrir dans un
        script vidéo.
        """
        lines = text.split("\n")
        # 1. Supprimer la ligne d'en-tête d'un outil (« OCR … page(s) de … »).
        while lines and (
            re.match(r"^OCR\b", lines[0], re.IGNORECASE)
            or ("page(s)" in lines[0] and len(lines[0]) < 400)
            or re.match(r"^(?:copie|written|saved)\s+(?:dans|to)\s+\S+", lines[0],
                        re.IGNORECASE)
        ):
            lines = lines[1:]
        text = "\n".join(lines)
        # 2. Supprimer les marqueurs de page OCR : « [page 3 (confiance 78.0)] ».
        text = re.sub(
            r"\[\s*page\s+\d+(?:\s*/\s*\d+)?(?:\s*\([^)]*\))?\s*\]",
            " ", text, flags=re.IGNORECASE)
        # 3. Réduire les lignes vides consécutives.
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    # ------------------------------------------------------------------ enrich

    def enrich_args(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Enrichit automatiquement les arguments avec le contexte récent.

        Règle stricte : si N'IMPORTE laquelle des clés de contenu est déjà
        fournie (script, topic, text, content...), on ne touche à rien. Avant,
        un `topic` explicite n'empêchait pas de remplir `script` avec le
        dernier PDF extrait : le sujet demandé était ignoré (audit 2026-11-28).
        """
        self._load()
        if tool not in _TEXT_CONSUMERS:
            return args
        keys = _TEXT_CONSUMERS[tool]
        if not keys:
            return args
        # 1. Une clé de contenu explicite (même secondaire) gagne toujours.
        if any(str(args.get(key) or "").strip() for key in keys):
            return args
        primary = keys[0]

        # 2. Chercher le texte le plus pertinent parmi les récentes productions.
        recent_text = self._best_text_for(tool, args)
        if not recent_text:
            return args

        # 3. Injecter le texte dans la clé primaire.
        args[primary] = recent_text
        return args

    def _best_text_for(self, tool: str, args: Dict[str, Any]) -> str:
        """Trouve le texte le plus pertinent pour l'outil demandé."""
        # Regarder la dernière action de type "producer" (extraction PDF, etc.)
        producers = [e for e in self._events if e.kind == "producer"]
        if not producers:
            return ""
        latest = producers[0]  # Le plus récent.
        # Si le texte est trop vieux, ne pas l'utiliser.
        if latest.age_hours() > MAX_AGE_HOURS:
            return ""
        # Un texte récent n'est pas automatiquement le bon texte. Un ancien
        # PDF ou résultat de recherche ne doit jamais devenir le script d'une
        # nouvelle vidéo uniquement parce que l'utilisateur a omis `script`.
        # On applique ici un garde lexical léger, sans charger un second modèle
        # d'embeddings dans le workflow.
        query = " ".join(str(args.get(key) or "") for key in
                         ("topic", "query", "request", "prompt", "goal"))
        if query.strip() and not self._related(query, latest.output):
            requested_file = str(args.get("file") or "")
            if not requested_file or requested_file not in str(latest.args.get("file") or ""):
                for ev in producers[1:]:
                    if ev.age_hours() <= MAX_AGE_HOURS and self._related(query, ev.output):
                        return ev.output
                return ""
        # Si on demande explicitement un fichier spécifique, vérifier la cohérence.
        requested_file = str(args.get("file") or "")
        if requested_file and requested_file not in (latest.args.get("file") or ""):
            # Chercher un événement correspondant.
            for ev in producers:
                if requested_file in str(ev.args.get("file") or ""):
                    return ev.output
            if self.path is None:
                return ""
        return latest.output

    @staticmethod
    def _related(query: str, text: str) -> bool:
        """Vérifie une relation minimale avant de propager du contexte.

        Les mots courts et les mots fonctionnels sont ignorés. Deux termes
        significatifs communs suffisent ; pour un sujet très court, un seul
        terme est requis. Ce filtre évite les contaminations de contexte tout
        en conservant les enchaînements naturels (« PDF sur les volcans » →
        vidéo sur les volcans).
        """
        def tokens(value: str) -> set[str]:
            words = re.findall(r"[\wÀ-ÿ]{4,}", str(value or "").lower())
            stop = {"avec", "pour", "dans", "cette", "cette", "faire", "fais", "video",
                    "vidéo", "texte", "script", "document", "résumé", "resume", "create",
                    "make", "about", "from", "with", "that", "this", "your"}
            return {word for word in words if word not in stop}
        q = tokens(query)
        body = tokens(text)
        if not q:
            return True
        overlap = len(q & body)
        return overlap >= (1 if len(q) <= 3 else 2)

    # ------------------------------------------------------------------- query

    def recent(self, limit: int = 10) -> List[Dict[str, Any]]:
        self._load()
        return [e.to_dict() for e in self._events[:limit]]

    def last_text(self) -> str:
        self._load()
        for ev in self._events:
            if ev.kind == "producer" and ev.age_hours() <= MAX_AGE_HOURS:
                return ev.output
        return ""

    def clear(self) -> None:
        self._events = []
        self._loaded = True
        self._save()

    def status(self) -> Dict[str, Any]:
        self._load()
        producers = [e for e in self._events if e.kind == "producer"]
        return {
            "total_events": len(self._events),
            "producers": len(producers),
            "last_producer": producers[0].tool if producers else "",
            "last_age_hours": round(producers[0].age_hours(), 2) if producers else 0,
            "has_recent_text": bool(self.last_text()),
            "file": str(self.path),
        }


# --------------------------------------------------------------------------- #
# Singleton global
# --------------------------------------------------------------------------- #

_context: Optional[ContextIntel] = None


def get_context() -> ContextIntel:
    global _context
    if _context is None:
        _context = ContextIntel()
    return _context


# --------------------------------------------------------------------------- #
# Intégration LLM (optionnel, désactivé par défaut)
# --------------------------------------------------------------------------- #

_LLM_PROMPT = """Tu es l'intelligence de liaison d'un agent. 
Tu reçois :
1. La dernière action effectuée (outil + résultat)
2. La nouvelle demande de l'utilisateur

Si le résultat de l'action précédente peut servir à la nouvelle demande,
réponds UNIQUEMENT par le texte exact à utiliser comme script/paramètre.
Sinon, réponds par "NON" (sans guillemets).

=== Dernière action ===
Outil: {tool}
Résultat (extrait): {output}

=== Nouvelle demande ===
Outil cible: {target_tool}
Arguments actuels: {args}

Réponds maintenant :"""


async def llm_enrich(tool: str, args: Dict[str, Any],
                     llm_call: Optional[callable] = None) -> Dict[str, Any]:
    """Demande au LMM de faire le lien si l'enrichissement automatique échoue.

    `llm_call` : coroutine async (messages) -> str. Si None, retourne args inchangés.
    """
    if llm_call is None:
        return args
    # Si enrich_args a déjà fonctionné, ne pas appeler le LLM.
    ctx = get_context()
    before = dict(args)
    args = ctx.enrich_args(tool, args)
    if args != before:
        return args  # Enrichi automatiquement, pas besoin de LLM.
    # Sinon, on pourrait appeler le LLM — désactivé par défaut pour la vitesse.
    return args
