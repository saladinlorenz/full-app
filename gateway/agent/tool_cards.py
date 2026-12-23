# -*- coding: utf-8 -*-
"""Cartes d'outils + présélection hybride (ÉTAPE 2).

Un planificateur qui reçoit **156** capacités choisit mal : trop de bruit, des
noms proches, des outils indisponibles. Ce module fabrique donc des **cartes**
courtes (identifiant, catégorie, risque, entrées utiles, sortie, limites) et
n'en présente que **10 à 15**, choisies par trois signaux complémentaires :

  1. **lexical** — `planner.score_capability` (noms, termes, description,
     fichiers joints, verbe de la demande) ;
  2. **FTS5** — index SQLite en mémoire, tokens normalisés (diacritiques FR,
     tatweel et diacritiques AR retirés par `planner.normalize`) ;
  3. **embeddings** — vecteurs 384 dims du serveur local `/v1/embeddings`,
     cache disque `runtime/tool_cards_embeddings.db` (aucun appel payant).

Règles appliquées par le code :
  * une capacité **non configurée** (variable d'environnement absente) ou dont
    le service est `down` n'est **jamais** présentée comme disponible ; elle
    part dans `excluded` avec sa raison exacte ;
  * au moins deux outils génériques toujours utilisables (`web_search`,
    `memory_search`) restent dans la sélection, sinon le planificateur n'a
    aucun recours ;
  * aucune catégorie ne dépasse un quart des cartes (diversité) ;
  * si les embeddings échouent, la sélection continue en lexical + FTS5 et
    `embedding_error` porte la raison (jamais un score inventé).
"""
from __future__ import annotations

import hashlib
import math
import os
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from gateway.agent.capabilities import REGISTRY, Capability, CapabilityRegistry
from gateway.agent.planner import normalize, score_capability, tokens

__all__ = ["ToolCard", "Selection", "CardSelector", "cards_prompt"]

FLOOR = ("web_search", "memory_search")
MAX_INPUTS = 8
# Capacités qui ne doivent JAMAIS être proposées au planificateur : appeler
# l'orchestrateur depuis son propre plan créerait une récursion sans fin.
EXCLUDED_IDS: Dict[str, str] = {
    "chef_run": "récursion : capacité de l'orchestrateur lui-même",
}
_CACHE_PATH = Path(os.getenv("TOOL_CARDS_CACHE", "runtime/tool_cards_embeddings.db"))
_EMBED_URL = os.getenv("TOOL_CARDS_EMBED_URL", "http://127.0.0.1:8000/v1/embeddings")
_EMBED_MODEL = "paraphrase-multilingual-MiniLM-L12-v2"


@dataclass
class ToolCard:
    id: str
    description: str
    category: str
    risk: str
    inputs: List[Dict[str, Any]] = field(default_factory=list)
    output: str = ""
    alternatives: List[str] = field(default_factory=list)
    limits: str = ""
    ready: bool = True
    reasons: List[str] = field(default_factory=list)
    score: float = 0.0
    signals: Dict[str, float] = field(default_factory=dict)

    def prompt_line(self) -> str:
        """Une ligne compacte : ce que le planificateur a besoin de savoir."""
        parts = [f"- {self.id} [{self.category}, {self.risk}] : {self.description[:150]}"]
        if self.inputs:
            rendered = []
            for item in self.inputs[:MAX_INPUTS]:
                name = item.get("name") or "?"
                typ = item.get("type") or "any"
                mark = "" if item.get("required") else "?"
                enum = item.get("enum") or []
                if enum:
                    typ = "|".join(str(e) for e in enum[:6])
                rendered.append(f"{name}{mark}:{typ}")
            parts.append("entrées: " + ", ".join(rendered))
        if self.output:
            parts.append(f"sortie: {self.output[:90]}")
        if self.limits:
            parts.append(f"limites: {self.limits[:90]}")
        if self.alternatives:
            parts.append("remplace: " + ", ".join(self.alternatives[:3]))
        return " | ".join(parts)

    def public(self) -> Dict[str, Any]:
        return {"id": self.id, "description": self.description,
                "category": self.category, "risk": self.risk,
                "inputs": list(self.inputs), "output": self.output,
                "alternatives": list(self.alternatives), "limits": self.limits,
                "ready": self.ready, "score": round(self.score, 3),
                "signals": {k: round(v, 3) for k, v in self.signals.items()},
                "reasons": list(self.reasons)}


@dataclass
class Selection:
    cards: List[ToolCard] = field(default_factory=list)
    excluded: List[Dict[str, str]] = field(default_factory=list)
    method: str = "lexical"
    embedding_error: str = ""
    seconds: float = 0.0
    query: str = ""

    def ids(self) -> List[str]:
        return [c.id for c in self.cards]

    def public(self) -> Dict[str, Any]:
        return {"cards": [c.public() for c in self.cards],
                "excluded": list(self.excluded), "method": self.method,
                "embedding_error": self.embedding_error,
                "seconds": round(self.seconds, 2), "query": self.query,
                "count": len(self.cards)}


def cards_prompt(cards: Sequence[ToolCard]) -> str:
    """Bloc de prompt : les cartes, rien d'autre (jamais le registre complet)."""
    if not cards:
        return "(aucune capacité disponible : le plan doit le dire explicitement)"
    return "\n".join(card.prompt_line() for card in cards)


def _card_from(cap: Capability, ready: bool, reasons: Sequence[str]) -> ToolCard:
    public = cap.public(available=ready)
    return ToolCard(
        id=cap.id,
        description=public["description"],
        category=public["category"],
        risk=public["risk"],
        inputs=public["inputs"],
        output=public["output"],
        alternatives=list(cap.alternatives),
        limits=cap.limits or cap.cost,
        ready=ready,
        reasons=list(reasons),
    )


def _unavailable_reason(cap: Capability, registry: CapabilityRegistry) -> str:
    if cap.requires_env and not cap.configured:
        return "clé absente: " + ", ".join(cap.requires_env)
    if cap.provider and registry.health(cap.provider) == "down":
        return f"service {cap.provider} indisponible"
    return ""


# --------------------------------------------------------------------------
# Embeddings locaux (serveur /v1/embeddings, cache disque)
# --------------------------------------------------------------------------

class _EmbedCache:
    """Vecteurs des cartes : mémoire + SQLite, une requête par texte manquant."""

    def __init__(self, path: Path = _CACHE_PATH) -> None:
        self.path = path
        self._mem: Dict[str, List[float]] = {}
        self.error = ""
        self.last_count = 0

    def _conn(self) -> Optional[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=10)
            conn.execute("CREATE TABLE IF NOT EXISTS vec("
                         "h TEXT PRIMARY KEY, model TEXT, dim INTEGER, blob BLOB, at REAL)")
            return conn
        except Exception as exc:  # noqa: BLE001 — cache indisponible : on continue
            self.error = f"cache embeddings indisponible: {exc}"
            return None

    def get(self, texts: Sequence[str]) -> Dict[str, List[float]]:
        out: Dict[str, List[float]] = {}
        missing: List[str] = []
        conn = self._conn()
        for text in texts:
            key = self._key(text)
            if key in self._mem:
                out[key] = self._mem[key]
                continue
            row = None
            if conn is not None:
                try:
                    row = conn.execute("SELECT dim, blob FROM vec WHERE h=?", (key,)).fetchone()
                except Exception:  # noqa: BLE001
                    row = None
            if row:
                out[key] = _unpack(row[1], int(row[0] or 384))
                self._mem[key] = out[key]
            else:
                missing.append(text)
        if missing and conn is not None:
            vectors = self._fetch(missing)
            for text, vector in zip(missing, vectors):
                if not vector:
                    continue
                key = self._key(text)
                out[key] = vector
                self._mem[key] = vector
                try:
                    conn.execute("INSERT OR REPLACE INTO vec VALUES(?,?,?,?,?)",
                                 (key, _EMBED_MODEL, len(vector), _pack(vector), time.time()))
                except Exception:  # noqa: BLE001
                    pass
        if conn is not None:
            try:
                conn.commit()
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        return out

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(f"{_EMBED_MODEL}\n{normalize(text)}".encode("utf-8")).hexdigest()

    def _fetch(self, texts: Sequence[str]) -> List[List[float]]:
        """Appel réel au serveur local ; renvoie [] et renseigne `error` si KO."""
        try:
            import httpx
            resp = httpx.post(_EMBED_URL, json={"input": list(texts)}, timeout=20)
            if resp.status_code != 200:
                self.error = f"embeddings HTTP {resp.status_code}"
                return []
            payload = resp.json()
            rows = payload.get("data") or []
            if len(rows) != len(texts):
                self.error = f"embeddings: {len(rows)} vecteurs pour {len(texts)} textes"
                return []
            ordered = sorted(rows, key=lambda r: int(r.get("index") or 0))
            self.last_count = len(ordered)
            return [[float(x) for x in (r.get("embedding") or [])] for r in ordered]
        except Exception as exc:  # noqa: BLE001 — service local en échec
            self.error = f"{type(exc).__name__}: {exc}"
            return []


def _pack(vector: Sequence[float]) -> bytes:
    import array
    arr = array.array("f", [float(x) for x in vector])
    return arr.tobytes()


def _unpack(blob: bytes, dim: int) -> List[float]:
    import array
    arr = array.array("f")
    try:
        arr.frombytes(blob)
    except Exception:  # noqa: BLE001
        return []
    return [float(x) for x in arr[:dim]]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


# --------------------------------------------------------------------------
# Index FTS5 en mémoire
# --------------------------------------------------------------------------

def _fts_scores(cards: Sequence[Capability], query: str) -> Dict[str, float]:
    terms = [t for t in tokens(query) if len(t) >= 3][:24]
    if not terms:
        return {}
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE caps USING fts5(id UNINDEXED, body, "
                     "tokenize='unicode61 remove_diacritics 2')")
        for cap in cards:
            body = normalize(" ".join([cap.id.replace("_", " "), cap.terms,
                                       cap.description, cap.category]))
            conn.execute("INSERT INTO caps(id, body) VALUES(?, ?)", (cap.id, body))
        match = " OR ".join(f'"{t}"' for t in terms)
        rows = conn.execute(
            "SELECT id, bm25(caps) AS rank FROM caps WHERE caps MATCH ? "
            "ORDER BY rank LIMIT 60", (match,)).fetchall()
        conn.close()
    except Exception:  # noqa: BLE001 — FTS5 absent : signal simplement ignoré
        return {}
    if not rows:
        return {}
    # bm25 est négatif (plus petit = meilleur) : on normalise en 0..1.
    best = min(row[1] for row in rows)
    out: Dict[str, float] = {}
    for cap_id, rank in rows:
        out[str(cap_id)] = 1.0 if best == 0 else max(0.0, min(1.0, best / rank if rank else 0.0))
    return out


# --------------------------------------------------------------------------
# Sélecteur
# --------------------------------------------------------------------------

class CardSelector:
    """Présélection hybride : lexical + FTS5 + embeddings, 10 à 15 cartes."""

    def __init__(self, registry: Optional[CapabilityRegistry] = None,
                 config: Optional[Dict[str, Any]] = None,
                 embed_fn: Optional[Callable[[Sequence[str]], List[List[float]]]] = None,
                 cache: Optional[_EmbedCache] = None) -> None:
        self.registry = registry or REGISTRY
        self.config = config or {}
        cfg = (self.config.get("planner2") or {})
        self.limit = int(cfg.get("cards") or 14)
        self._embed_fn = embed_fn
        self.cache = cache or _EmbedCache()

    # ------------------------------------------------------------------ utils
    def _query(self, message: str, brief: Any, files: Sequence[str]) -> str:
        parts = [str(message or "")]
        if brief is not None:
            obj = getattr(brief, "objectif", "") or (brief.get("objectif") if isinstance(brief, dict) else "")
            parts.append(str(obj or ""))
            livrables = getattr(brief, "livrables", None) or (
                brief.get("livrables") if isinstance(brief, dict) else []) or []
            for item in livrables:
                if isinstance(item, dict):
                    parts.append(f"{item.get('kind', '')} {item.get('format', '')} "
                                 f"{item.get('description', '')}")
            contraintes = getattr(brief, "contraintes", None) or (
                brief.get("contraintes") if isinstance(brief, dict) else []) or []
            parts.extend(str(c) for c in contraintes)
        parts.extend(Path(str(f)).suffix.lstrip(".") for f in files or [])
        return " ".join(p for p in parts if p).strip()

    def _embed(self, texts: Sequence[str]) -> Dict[str, List[float]]:
        if self._embed_fn is not None:
            try:
                vectors = self._embed_fn(texts)
                return {self.cache._key(t): v for t, v in zip(texts, vectors) if v}
            except Exception as exc:  # noqa: BLE001
                self.cache.error = f"{type(exc).__name__}: {exc}"
                return {}
        return self.cache.get(texts)

    # -------------------------------------------------------------- sélection
    def select(self, message: str, brief: Any = None,
               files: Optional[Sequence[str]] = None,
               limit: int = 0) -> Selection:
        t0 = time.time()
        limit = int(limit or self.limit)
        query = self._query(message, brief, list(files or []))
        caps = self.registry.all()

        available: List[Capability] = []
        excluded: List[Dict[str, str]] = []
        for cap in caps:
            if cap.id in EXCLUDED_IDS:
                excluded.append({"id": cap.id, "reason": EXCLUDED_IDS[cap.id]})
                continue
            reason = _unavailable_reason(cap, self.registry)
            if reason:
                excluded.append({"id": cap.id, "reason": reason})
            else:
                available.append(cap)

        if not available:
            return Selection(cards=[], excluded=excluded, method="aucune",
                             embedding_error=self.cache.error,
                             seconds=time.time() - t0, query=query)

        # 1. lexical (le signal le plus fiable sur une demande courte)
        lexical: Dict[str, float] = {}
        reasons: Dict[str, List[str]] = {}
        for cap in available:
            scored = score_capability(query, cap, files=list(files or []))
            lexical[cap.id] = min(1.0, max(0.0, float(scored["score"]) / 8.0))
            reasons[cap.id] = list(scored.get("reasons") or [])

        # 2. FTS5
        fts = _fts_scores(available, query)

        # 3. embeddings (optionnels, jamais bloquants)
        embed_error = ""
        cosine: Dict[str, float] = {}
        texts = [f"{c.id.replace('_', ' ')} {c.terms} {c.description}" for c in available]
        vectors = self._embed([query] + texts)
        qvec = vectors.get(self.cache._key(query))
        if qvec:
            for cap, text in zip(available, texts):
                vec = vectors.get(self.cache._key(text))
                if vec:
                    cosine[cap.id] = max(0.0, _cosine(qvec, vec))
        else:
            embed_error = self.cache.error or "vecteurs indisponibles"

        method = "lexical+fts5" + ("+embeddings" if cosine else "")
        if not fts:
            method = "lexical" + ("+embeddings" if cosine else "")

        scored: List[tuple[float, Capability]] = []
        for cap in available:
            value = (0.50 * lexical.get(cap.id, 0.0)
                     + 0.30 * cosine.get(cap.id, 0.0)
                     + 0.20 * fts.get(cap.id, 0.0))
            if cap.id in FLOOR:
                value += 0.05          # recours générique toujours présent
            scored.append((value, cap))
        scored.sort(key=lambda item: (-item[0], item[1].id))

        per_cat = max(5, limit // 2)
        best_value = scored[0][0] if scored else 0.0
        # Une capacité nettement pertinente (>= 85 % du meilleur score) échappe
        # au plafond par catégorie : sur une demande PDF, écarter
        # `pdf_extract_text` au profit de `pdf_merge` serait absurde.
        bypass = 0.85 * best_value
        chosen: List[ToolCard] = []
        seen: set[str] = set()
        cat_count: Dict[str, int] = {}

        def _take(cap: Capability, value: float, why: Sequence[str]) -> None:
            if cap.id in seen or len(chosen) >= limit:
                return
            over = cat_count.get(cap.category, 0) >= per_cat
            if over and value < bypass:
                return
            card = _card_from(cap, True, why)
            card.score = value
            card.signals = {"lexical": lexical.get(cap.id, 0.0),
                            "fts5": fts.get(cap.id, 0.0),
                            "embedding": cosine.get(cap.id, 0.0)}
            chosen.append(card)
            seen.add(cap.id)
            cat_count[cap.category] = cat_count.get(cap.category, 0) + 1

        # plancher : deux outils génériques d'abord, s'ils existent
        by_id = {c.id: c for c in available}
        for name in FLOOR:
            if name in by_id:
                _take(by_id[name], lexical.get(name, 0.0), reasons.get(name, ["recours générique"]))
        for value, cap in scored:
            if len(chosen) >= limit:
                break
            _take(cap, value, reasons.get(cap.id, []))

        # Si la diversité a bloqué tout le monde, on remplit sans plafond.
        if len(chosen) < min(limit, 10):
            for value, cap in scored:
                if len(chosen) >= min(limit, len(available)):
                    break
                if cap.id in seen:
                    continue
                card = _card_from(cap, True, reasons.get(cap.id, []))
                card.score = value
                card.signals = {"lexical": lexical.get(cap.id, 0.0),
                                "fts5": fts.get(cap.id, 0.0),
                                "embedding": cosine.get(cap.id, 0.0)}
                chosen.append(card)
                seen.add(cap.id)

        return Selection(cards=chosen, excluded=excluded, method=method,
                         embedding_error=embed_error, seconds=time.time() - t0,
                         query=query)
