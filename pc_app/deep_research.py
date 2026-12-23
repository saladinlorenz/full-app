"""Deep Research : recherche approfondie iterative, pilotee par le modele local.

Methodologie (recherche profonde, pas une simple requete) :
1. question precisee : perimetre, periode, pays/langues, criteres, livrable attendu ;
2. equation de recherche : concepts cles, synonymes, termes anglais, operateurs ;
3. tours iteratifs : recherche web -> lecture des pages -> NOTES sourcées ;
4. analyse des lacunes : nouvelles requetes construites a partir de ce qui manque ;
5. croisement : une note est "confirmee" si plusieurs domaines independants l'appuient ;
6. rapport de synthese : constats, comparaison, recommandation, incertitudes, sources.

Le module n'utilise aucune cle API : moteurs publics (web_search) + modele local
via un callback llm(prompt, timeout) -> texte. Sans modele (llm=None), il produit
un rapport de consolidation des notes (repli heuristique).

API publique : Research (etat + iteration) et run() pour un usage direct.
"""
from __future__ import annotations

import difflib
import ipaddress
import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlparse

import osint_tools
import web_search

# (prompt, timeout) -> texte brut du modele
LLM = Callable[[str, float], str]

MAX_ROUNDS_DEFAULT = 4
BUDGET_DEFAULT = 240.0
MAX_SOURCES = 40
MAX_NOTES = 40

# --------------------------------------------------------------------------- #
# Prompts (modeles locaux : consignes courtes, sortie JSON stricte)
# --------------------------------------------------------------------------- #
_BRIEF_PROMPT = """Tu dirigees une recherche web approfondie.
Question de l'utilisateur :
---
{query}
---
Reponds UNIQUEMENT par un objet JSON :
{{"question": "question de recherche precisee (perimetre, periode, pays/langues, criteres)",
  "queries": ["requete mots-cles 1", "requete 2", "requete 3", "requete 4", "requete 5", "requete 6"]}}
Regles : 2 a 8 mots-cles par requete (jamais une question), varie les langues pertinentes
(contexte geographique compris : Algerie -> arabe, Israel -> hebreu, tech -> anglais),
et couvre plusieurs angles (definition, documentation officielle, comparatif, avis, actualites)."""

_NOTES_PROMPT = """Tu consignes les notes d'une recherche web.
Question : {question}
Sources numeroes :
{digest}
Donne les FAITS utiles retenus dans ces extraits (chiffres, dates, noms, mecanismes).
Reponds UNIQUEMENT par un objet JSON :
{{"notes": [{{"text": "fait factuel en une phrase", "sources": [1, 2], "type": "fait|chiffre|avis|limite"}}]}}
Regles : 2 a 6 notes, chaque note 10 a 30 mots, cites les numeros de sources entre crochets,
aucune opinion personnelle, rien qui ne soit presente dans les extraits."""

_GAPS_PROMPT = """Tu diriges une recherche web approfondie.
Question : {question}
Notes deja recueillies :
{notes}
Quelles questions importantes restent sans reponse ?
Reponds UNIQUEMENT par un objet JSON :
{{"queries": ["requete mots-cles pour combler une lacune", "requete 2", "requete 3"]}}
Regles : 2 a 8 mots-cles, angles differs de ceux deja explores, sans reformuler les notes."""

_REPORT_PROMPT = """Tu rediges le rapport final d'une recherche web approfondie.
Question : {question}
Notes recueillies (source : numeros entre crochets) :
{notes}
Sources :
{sources}
Redige le rapport en Markdown, en francais, avec ces rubriques exactes :
## Synthese (3 a 6 phrases)
## Constats cles (puces factuelles avec citations [n])
## Analyse et comparaison
## Recommandation
## Incertitudes et limites
## Sources (liste numerotee : titre - url - date si connue)
Reste factuel : n'ecris rien qui ne soit dans les notes, cite chaque constat."""


# --------------------------------------------------------------------------- #
# Utilitaires
# --------------------------------------------------------------------------- #
def _fold(value: str) -> str:
    return web_search._fold(value)


def _safe_json(text: str) -> dict[str, Any] | list[Any] | None:
    """Extrait le premier objet/tableau JSON valide d'une reponse de modele."""
    if not text:
        return None
    match = re.search(r"\{.*\}|\[.*\]", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except ValueError:
        pass
    # repli : premier { ... } delimiter (utile si le modele ajoute du texte)
    start = text.find("{")
    while start != -1:
        depth = 0
        for index in range(start, min(len(text), start + 4000)):
            if text[index] == "{":
                depth += 1
            elif text[index] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:index + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None


def _llm_json(llm: LLM | None, prompt: str, timeout: float) -> dict[str, Any]:
    if llm is None:
        return {}
    try:
        raw = llm(prompt, timeout)
    except Exception:
        return {}
    data = _safe_json(str(raw or ""))
    return data if isinstance(data, dict) else {}


def _clean_queries(items: Any, limit: int = 6) -> list[str]:
    out: list[str] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, str):
            continue
        candidate = re.sub(r"\s+", " ", item).strip().strip('"')
        if not 3 <= len(candidate) <= 200:
            continue
        if web_search._INJECTION_RE.search(candidate):
            continue
        key = web_search._dedupe_key(candidate)
        if not key or any(web_search._jaccard(key, web_search._dedupe_key(x))
                          >= web_search._DEDUPE_MAX for x in out):
            continue
        out.append(candidate)
        if len(out) >= limit:
            break
    return out


def _domain(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _digest(sources: list[dict[str, Any]], start: int, per_source: int = 3,
            char_budget: int = 6000) -> str:
    """Extraits numerotes pour le modele : [n] titre (domaine, date) puis passages."""
    lines: list[str] = []
    used = 0
    for offset, source in enumerate(sources[start:]):
        number = start + offset + 1
        head = (f"[{number}] {source.get('title') or source.get('domain') or ''} "
                f"({source.get('domain', '')}, {source.get('date') or 'date inconnue'}) "
                f"{source.get('url', '')}")
        passages = [p for p in (source.get("passages") or []) if p] or [
            source.get("excerpt") or source.get("snippet") or ""
        ]
        block = head + "\n" + "\n".join(f"- {p[:420]}" for p in passages[:per_source])
        if used + len(block) > char_budget:
            break
        lines.append(block)
        used += len(block)
    return "\n".join(lines)


def _extract_bullet_notes(text: str) -> list[str]:
    """Repli sans modele : puces de la reponse du modele ou extraits bruts."""
    notes: list[str] = []
    for line in str(text or "").splitlines():
        line = re.sub(r"^[\s\-*•#>]+", "", line).strip()
        line = re.sub(r"^\d+[.)]\s*", "", line)
        if 15 <= len(line) <= 300 and not line.lower().startswith(("http", "note")):
            notes.append(line)
        if len(notes) >= 6:
            break
    return notes


# --------------------------------------------------------------------------- #
# Etat d'une recherche (pilote par le serveur)
# --------------------------------------------------------------------------- #
class Research:
    """Une session de deep research : iteration, evenements, etat partage."""

    def __init__(self, query: str, *, llm: LLM | None, searxng_url: str = "",
                 use_relay: bool = True, timeout: float = 8.0, max_rounds: int = 4,
                 budget: float = BUDGET_DEFAULT) -> None:
        self.id = f"res-{int(time.time() * 1000)}"
        self.query = str(query or "").strip()[:600]
        self.llm = llm
        self.searxng_url = str(searxng_url or "")
        self.use_relay = bool(use_relay)
        self.timeout = max(3.0, min(20.0, float(timeout)))
        self.max_rounds = max(1, min(6, int(max_rounds)))
        self.budget = max(60.0, min(900.0, float(budget)))
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {
            "id": self.id,
            "query": self.query,
            "question": "",
            "status": "pending",
            "round": 0,
            "partial": False,
            "notes": [],
            "sources": [],
            "report": "",
            "plan": "heuristique",
            "error": "",
            "started": datetime.now(timezone.utc).isoformat(),
            "elapsed": 0.0,
        }
        self._started = time.monotonic()
        self._seen_urls: set[str] = set()
        self._sources: list[dict[str, Any]] = []
        self._notes: list[dict[str, Any]] = []
        self._queue: list[str] = []

    # -- evenements ------------------------------------------------------- #
    def emit(self, kind: str, **payload: Any) -> None:
        event = {"type": kind, "at": datetime.now(timezone.utc).isoformat(), **payload}
        with self.lock:
            self.events.append(event)
            if len(self.events) > 300:
                del self.events[:100]

    def checkpoint(self) -> None:
        if self.cancel.is_set():
            raise _Stop("cancelled")
        if time.monotonic() - self._started > self.budget:
            raise _Stop("budget")

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            state = dict(self.state)
            state["events"] = list(self.events)
            state["elapsed"] = round(time.monotonic() - self._started, 1)
            state["sources_count"] = len(self._sources)
            state["notes_count"] = len(self._notes)
            return state

    # -- etapes ----------------------------------------------------------- #
    def _brief(self) -> None:
        """Etape 1 : question precisee + equation de recherche (LLM ou heuristique)."""
        self.checkpoint()
        self.emit("step", label="Question et equation de recherche")
        data = _llm_json(
            self.llm,
            _BRIEF_PROMPT.format(query=self.query),
            min(self.timeout, 20.0) if self.llm else 0.0,
        )
        question = str(data.get("question") or "").strip()[:400]
        queries = _clean_queries(data.get("queries"), 6)
        plan = "llm" if (question or queries) else "heuristique"
        if not question:
            question = self.query
        if not queries:
            queries, plan = web_search.plan_queries(self.query, 6, llm=self.llm,
                                                     timeout=min(self.timeout, 8.0))
        self._queue = queries
        self.state["question"] = question
        self.state["plan"] = plan
        self.emit("brief", question=question, queries=queries, plan=plan)

    def _search_round(self, round_index: int) -> int:
        """Etape 3 : un tour de recherche web -> nouvelles sources (dedupliquees)."""
        batch = self._queue[:2]
        del self._queue[:2]
        new_sources = 0
        for query in batch:
            self.checkpoint()
            try:
                payload = web_search.search(
                    query,
                    searxng_url=self.searxng_url,
                    max_results=8,
                    pages=4,
                    timeout=self.timeout,
                    use_relay=self.use_relay,
                    depth=2,
                    budget=min(45.0, max(20.0, self.budget / max(1, self.max_rounds))),
                )
            except Exception as exc:
                self.emit("error", round=round_index, query=query,
                          message=web_search._error_text(exc))
                continue
            for source in payload.get("sources") or []:
                key = web_search._canon_url(source.get("url") or "")
                if not key or key in self._seen_urls:
                    continue
                self._seen_urls.add(key)
                source["domain"] = source.get("domain") or _domain(key)
                self._sources.append(source)
                new_sources += 1
            for note_err in (payload.get("errors") or [])[:2]:
                self.emit("warn", round=round_index, message=str(note_err)[:200])
        if len(self._sources) > MAX_SOURCES:
            self._sources = self._sources[:MAX_SOURCES]
        return new_sources

    def _take_notes(self, round_index: int, start: int) -> None:
        """Etape 3 bis : notes sourcées a partir des nouveaux extraits."""
        self.checkpoint()
        if start >= len(self._sources):
            return
        digest = _digest(self._sources, start)
        if not digest:
            return
        data = _llm_json(
            self.llm,
            _NOTES_PROMPT.format(question=self.state["question"], digest=digest),
            min(self.timeout, 25.0) if self.llm else 0.0,
        )
        items = data.get("notes") if isinstance(data.get("notes"), list) else []
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
            if not 15 <= len(text) <= 400:
                continue
            refs = [n for n in (item.get("sources") or []) if isinstance(n, int)]
            note = {
                "text": text,
                "sources": [start + n for n in refs if 1 <= n <= len(self._sources) - start],
                "type": str(item.get("type") or "fait")[:40],
                "round": round_index,
            }
            # croisement : confirmation si >= 2 domaines independants
            domains = {_fold(note_domain(self._sources, n)) for n in note["sources"]}
            note["confirmed"] = len(domains) >= 2
            self._notes.append(note)
            added += 1
            if len(self._notes) >= MAX_NOTES:
                break
        if not added:
            # repli sans modele : consolidation des extraits les plus informatifs
            for source in self._sources[start:]:
                passage = (source.get("passages") or [source.get("excerpt") or ""])[0]
                passage = re.sub(r"\s+", " ", str(passage or "")).strip()
                if len(passage) < 40:
                    continue
                index = self._sources.index(source) + 1
                self._notes.append({"text": passage[:240], "sources": [index],
                                    "type": "extrait", "round": round_index,
                                    "confirmed": False})
                if added >= 4:
                    break
                added += 1
        self.emit("notes", round=round_index, added=added,
                  total=len(self._notes), confirmed=sum(1 for n in self._notes if n["confirmed"]))

    def _fill_gaps(self, round_index: int) -> None:
        """Etape 4 : nouvelles requetes construites a partir des lacunes."""
        self.checkpoint()
        notes_text = "\n".join(f"- {n['text']} [{','.join(map(str, n['sources'])) or '-'}]"
                               for n in self._notes[-12:])
        data = _llm_json(
            self.llm,
            _GAPS_PROMPT.format(question=self.state["question"], notes=notes_text or "(aucune)"),
            min(self.timeout, 20.0) if self.llm else 0.0,
        )
        queries = _clean_queries(data.get("queries"), 3)
        if not queries and self._sources:
            pages = {str(s.get("url")): {"passages": s.get("passages") or []}
                     for s in self._sources}
            queries = web_search._followup_queries(self.query, pages, 2)
        self._queue.extend(q for q in queries if q not in self._queue)
        if queries:
            self.emit("gaps", round=round_index, queries=queries)

    def _synthesize(self, force: bool = False) -> None:
        """Etape 6 : rapport de synthese structure et source."""
        if not force:
            self.checkpoint()
        self.emit("step", label="Synthese du rapport")
        question = self.state["question"]
        numbered = [f"[{i + 1}] {s.get('title') or s.get('domain')} — {s.get('url')} "
                     f"({s.get('date') or 'date inconnue'})"
                     for i, s in enumerate(self._sources)]
        notes_text = "\n".join(
            f"- {n['text']} (sources {', '.join(map(str, n['sources'])) or 'n/a'}"
            f"{', confirme par plusieurs sources' if n['confirmed'] else ''})"
            for n in self._notes
        )
        report = ""
        if self.llm and notes_text:
            try:
                raw = self.llm(
                    _REPORT_PROMPT.format(
                        question=question,
                        notes=notes_text[:7000],
                        sources="\n".join(numbered[:40])[:3000] or "(aucune)",
                    ),
                    min(max(self.timeout, 15.0), 40.0),
                )
                report = str(raw or "").strip()
            except Exception as exc:
                self.emit("error", message=web_search._error_text(exc))
        if not report:
            report = _fallback_report(question, self._notes, self._sources)
        self.state["report"] = report

    # -- boucle ----------------------------------------------------------- #
    def run(self) -> dict[str, Any]:
        self.state["status"] = "running"
        try:
            try:
                self._brief()
                for round_index in range(1, self.max_rounds + 1):
                    if not self._queue:
                        break
                    self.checkpoint()
                    self.state["round"] = round_index
                    self.emit("round", round=round_index, queries=self._queue[:2])
                    start = len(self._sources)
                    found = self._search_round(round_index)
                    self.emit("searched", round=round_index, new_sources=found,
                              sources=len(self._sources))
                    if not self._sources:
                        break
                    self._take_notes(round_index, start)
                    if round_index < self.max_rounds:
                        self._fill_gaps(round_index)
                if not self._sources:
                    raise RuntimeError("Aucune source web disponible pour cette question.")
            except _Stop as stop:
                if stop.reason == "budget" and self._sources:
                    # budget epuise : on consolide quand meme les notes deja recueillies
                    self.state["partial"] = True
                    self.emit("step", label="Budget epuise : consolidation des notes recoltees")
                elif stop.reason == "budget":
                    raise RuntimeError("Budget de temps epuise avant de trouver des sources.") from None
                else:
                    raise  # annulation explicite de l'utilisateur
            self._synthesize(force=bool(self.state.get("partial")))
            self.state["status"] = "done"
            self.emit("done", notes=len(self._notes), sources=len(self._sources),
                      partial=bool(self.state.get("partial")))
        except _Stop:
            self.state["status"] = "cancelled"
            self.emit("cancelled")
        except Exception as exc:
            self.state["status"] = "error"
            self.state["error"] = web_search._error_text(exc)
            self.emit("error", message=self.state["error"])
        self.state["notes"] = list(self._notes)
        self.state["sources"] = [
            {"n": i + 1, "title": s.get("title") or "", "url": s.get("url") or "",
             "domain": s.get("domain") or "", "date": s.get("date") or ""}
            for i, s in enumerate(self._sources)
        ]
        self.state["elapsed"] = round(time.monotonic() - self._started, 1)
        return self.snapshot()


class _Stop(RuntimeError):
    """Arret du cycle : "cancelled" (demande utilisateur) ou "budget" (temps epuise)."""

    def __init__(self, reason: str = "cancelled") -> None:
        super().__init__(reason)
        self.reason = reason


def note_domain(sources: list[dict[str, Any]], index: int) -> str:
    if 1 <= index <= len(sources):
        return str(sources[index - 1].get("domain") or "")
    return ""


def _fallback_report(question: str, notes: list[dict[str, Any]],
                     sources: list[dict[str, Any]]) -> str:
    """Repli sans modele : consolidation des notes + liste des sources."""
    lines = [f"# Rapport de recherche : {question}", "", "## Notes consignees", ""]
    if notes:
        for note in notes:
            refs = ", ".join(str(n) for n in note.get("sources") or [])
            flag = " **[confirme par plusieurs sources]**" if note.get("confirmed") else ""
            lines.append(f"- {note['text']} (sources {refs or 'n/a'}){flag}")
    else:
        lines.append("- Aucune note exploitable n'a pu etre consignee.")
    lines += ["", "## Sources", ""]
    for i, source in enumerate(sources):
        date = f" — {source.get('date')}" if source.get("date") else ""
        lines.append(f"{i + 1}. {source.get('title') or source.get('domain')} — "
                     f"{source.get('url')}{date}")
    if not sources:
        lines.append("- Aucune source.")
    return "\n".join(lines)


def public_state(state: dict[str, Any]) -> dict[str, Any]:
    """Etat public : evenements limites et notes tronquees (affichage UI)."""
    events = [dict(e) for e in (state.get("events") or [])][-60:]
    notes = [{**n, "text": str(n.get("text") or "")[:400]} for n in (state.get("notes") or [])]
    actions = [
        {**a,
         "reason": str(a.get("reason") or "")[:180],
         "summary": str(a.get("summary") or "")[:240]}
        for a in (state.get("actions") or [])
    ]
    return {**state, "events": events, "notes": notes, "actions": actions}


# =========================================================================== #
# Agent d'enquete : missions (la bibliotheque de competences)
# =========================================================================== #
MISSIONS: dict[str, dict[str, Any]] = {
    "personne": {
        "label": "Personne",
        "focus": "identifiants, pseudos, profils, publications, employeurs, relations",
        "checks": ["Identifiants et pseudos", "Profils et publications", "Photos",
                   "Relations publiques"],
        "seed": ["{subject} identite profil", "{subject} LinkedIn GitHub Twitter",
                 "{subject} pseudonyme comptes"],
    },
    "entreprise": {
        "label": "Entreprise",
        "focus": "registre, dirigeants, domaine, adresse, avis, litiges, filiales",
        "checks": ["Registre et dirigeants", "Domaine et infrastructure", "Avis et litiges",
                   "Filialisation"],
        "seed": ["{subject} registre dirigeants", "{subject} avis clients litiges",
                 "{subject} mentions legales adresse"],
    },
    "site": {
        "label": "Site / domaine",
        "focus": "WHOIS/RDAP, DNS, IP, certificats, archives, code source",
        "checks": ["WHOIS/RDAP", "DNS, IP, certificats", "Archives (Wayback)", "Reputation"],
        "seed": ["{subject} whois proprietaire", "{subject} hebergeur infrastructure",
                 "{subject} historique site archives"],
    },
    "evenement": {
        "label": "Evenement",
        "focus": "chronologie, temoignages, medias, lieux, sources officielles",
        "checks": ["Chronologie", "Temoignages et medias", "Sources officielles",
                   "Lieu et circonstances"],
        "seed": ["{subject} chronologie", "{subject} temoignages", "{subject} sources officielles"],
    },
    "media": {
        "label": "Image / video",
        "focus": "origine de l'image, premiere apparition, contexte, metadonnees",
        "checks": ["Premiere apparition", "Contexte de publication", "Recadrage / montage",
                   "Geolocalisation"],
        "seed": ["{subject} premiere publication origine", "{subject} contexte image",
                 "{subject} fact check verification"],
    },
    "affirmation": {
        "label": "Affirmation / rumeur",
        "focus": "source originale, propagation, contradicteurs, donnees primaires",
        "checks": ["Source primaire", "Chaine de propagation", "Contradicteurs",
                   "Donnees primaires"],
        "seed": ["{subject} source originale", "{subject} verification contredit",
                 "{subject} fact check sources"],
    },
    "fraude": {
        "label": "Fraude / arnaque",
        "focus": "signaux de fraude, registres, avis, infrastructure, historique du domaine",
        "checks": ["Signaux de fraude", "WHOIS et infrastructure", "Avis et plaintes",
                   "Historique du domaine"],
        "seed": ["{subject} arnaque avis", "{subject} signaux fraudes retour",
                 "{subject} victimes plaintes escroquerie"],
    },
    "reseau": {
        "label": "Reseau / influence",
        "focus": "comptes, financements, amplification, coordination, communautes",
        "checks": ["Comptes et coordination", "Financements", "Amplification", "Communautes"],
        "seed": ["{subject} financement comptes", "{subject} amplification coordination",
                 "{subject} reseau soutiens lobby"],
    },
    "historique": {
        "label": "Historique",
        "focus": "archives, anciennes versions, documents dates, presse ancienne",
        "checks": ["Archives web", "Anciennes versions", "Documents dates", "Presse ancienne"],
        "seed": ["{subject} archives anciennes", "{subject} premiere version",
                 "{subject} evolution presse historique"],
    },
    "decision": {
        "label": "Decision / achat",
        "focus": "specs, benchmarks, prix, retours, biais, alternatives",
        "checks": ["Specs et benchmarks", "Prix", "Retours utilisateurs", "Biais et alternatives"],
        "seed": ["{subject} comparatif benchmark", "{subject} prix avis utilisateurs",
                 "{subject} alternatives defauts"],
    },
}

# Indices de classification heuristique (texte plie : ni accents, ni apostrophes).
_MISSION_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("fraude", ("arnaque", "scam", "fraude", "frauduleux", "usurpation", "escroc",
                "escroquerie", "pege", "fake shop", "boutique douteuse", "trop beau pour etre vrai",
                "remboursement bloque", "victime de")),
    ("media", ("photo", "image", "video", "capture d ecran", "photomontage", "deepfake",
               "montage video", "cette image", "cette photo")),
    ("affirmation", ("vrai ou faux", "est ce vrai", "est ce que c est vrai", "rumeur",
                     "desinformation", "fake news", "verifier", "citation de",
                     "fausse information", "true or false", "c est vrai")),
    ("site", ("whois", "domaine", "ce site", "ce site web", "url", "http://", "https://",
              "hebergeur", "sous domaine", "proprietaire du site", "site internet")),
    ("entreprise", ("entreprise", "societe", "sarl", "dirigeant", "registre du commerce",
                    "sirene", "siren", "actionnaires", "est elle fiable", "filiales",
                    "societe anonyme", "mentions legales")),
    ("personne", ("qui est", "identite de", "profil de", "pseudonyme", "parcours de",
                  "cette personne", "quel est son")),
    ("reseau", ("reseau d influence", "lobby", "propagande", "financement", "amplification",
                "coordination des comptes", "qui pousse", "narratif", "communautes de")),
    ("historique", ("chronologie", "evolue", "evolution de", "histoire de", "avant apres",
                    "archives de", "depuis quand", "premiere version", "ancienne version")),
    ("decision", ("meilleur", "mieux vaut", "quel acheter", "comparatif", "alternative",
                  "choisir entre", " vs ", "prix", "qualite prix")),
    ("evenement", ("qu est ce qui s est passe", "s est passe", "s est il passe", "passe le",
                   "evenement", "incident", "attentat", "manifestation", "circonstances",
                   "ou et quand")),
)

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_TLDS = ("com|net|org|io|co|fr|dz|ma|tn|eg|ly|sy|iq|ps|sa|ae|qa|kw|om|jo|lb|de|uk|us|it|es|pt|"
         "be|ch|nl|eu|gov|edu|info|biz|xyz|site|online|shop|store|pro|me|ai|app|dev|cloud|tv|"
         "news|media|agency|group|blog|club|live|tech|digital|world|today|reviews|finance|"
         "capital|world|xyz").split("|")
_DOMAIN_RE = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:" + "|".join(sorted(set(_TLDS), key=len,
                                                                          reverse=True)) + r")(?![a-z0-9-])",
    re.I,
)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[a-z]{2,}\b", re.I)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HANDLE_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_.]{2,40})\b")
_PHONE_RE = re.compile(r"\+\d[\d\s.\-()]{7,17}\d")
_SIREN_RE = re.compile(r"(?<!\d)\d{3} \d{3} \d{3}(?!\d)|(?<!\d)\d{14}(?!\d)")

# Actions de la bibliotheque (les outils reseau vivent dans osint_tools).
_TURN_TOOLS = ("web_search", "read_page", "wayback_lookup", "whois_lookup", "dns_lookup",
               "tls_lookup", "ip_lookup", "report")
TOOL_LABELS = {
    "web_search": "🔎 Recherche web",
    "read_page": "📄 Lecture de page",
    "wayback_lookup": "🕰️ Archives (Wayback)",
    "whois_lookup": "🏛️ WHOIS / RDAP",
    "dns_lookup": "📡 DNS",
    "tls_lookup": "🔒 Certificat TLS",
    "ip_lookup": "🌍 IP / ASN",
    "report": "📝 Redaction du dossier",
}
_VERDICT_LABELS = (
    ("non confirme", "Non confirmé"), ("hors contexte", "Hors contexte"),
    ("contradictoire", "Contradictoire"), ("confirme", "Confirmé"),
    ("probable", "Probable"), ("possible", "Possible"), ("obsolete", "Obsolète"),
    ("faux", "Faux"),
)
_DATE_RE2 = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DATE_RE1 = re.compile(r"(\d{4})-(\d{2})")
_DATE_RE0 = re.compile(r"\b((?:19|20)\d{2})\b")


def classify_mission(query: str) -> str:
    """Classe la demande en type de mission (repli heuristique du LLM)."""
    text = _fold(query)
    for old, new in (("'", " "), ("’", " "), ("-", " ")):
        text = text.replace(old, new)
    text = re.sub(r"\s+", " ", text)
    for mission, hints in _MISSION_HINTS:
        if any(hint in text for hint in hints):
            return mission
    return "affirmation"


def extract_identifiers(query: str) -> dict[str, str]:
    """Identifiants corrélables d'une requete : URL, domaine, email, IP, pseudo..."""
    text = str(query or "")
    out: dict[str, str] = {}
    match = _URL_RE.search(text)
    if match:
        url = match.group(0).rstrip(".,;:!?)]} ")
        out["url"] = url[:200]
        host = osint_tools._host(url)
        if host:
            out["domain"] = host
    if "domain" not in out:
        match = _DOMAIN_RE.search(text)
        if match:
            host = osint_tools._host(match.group(0))
            if host:
                out["domain"] = host
    match = _EMAIL_RE.search(text)
    if match:
        out["email"] = match.group(0)[:120]
    match = _IP_RE.search(text)
    if match:
        try:
            if ipaddress.ip_address(match.group(0)).is_global:
                out["ip"] = match.group(0)
        except ValueError:
            pass
    match = _HANDLE_RE.search(text)
    if match:
        out["handle"] = match.group(1)[:40]
    match = _PHONE_RE.search(text)
    if match:
        out["phone"] = re.sub(r"\D", "", match.group(0))[:16]
    match = _SIREN_RE.search(text)
    if match:
        out["siren"] = re.sub(r"\D", "", match.group(0))
    return out


def normalize_verdict(value: Any) -> str:
    """Ramene une mention de confiance a l'un des 8 niveaux de la methodologie."""
    folded = _fold(value)
    if not folded:
        return ""
    for key, label in _VERDICT_LABELS:
        if key in folded:
            return label
    return ""


def _near(a: str, b: str) -> bool:
    """Deux mots quasi identiques (faute de frappe, traduction du modele)."""
    left, right = _fold(a), _fold(b)
    if not left or not right or left == right:
        return False
    if abs(len(left) - len(right)) > 2 or min(len(left), len(right)) < 5:
        return False
    return difflib.SequenceMatcher(None, left, right).ratio() >= 0.78


def _repair_canon(identifiers: dict[str, Any]) -> str:
    """Identifiant textuel a reutiliser pour corriger les sorties du modele."""
    domain = str(identifiers.get("domain") or "").strip()
    if domain:
        return domain
    host = osint_tools._host(identifiers.get("url") or "")
    if host:
        return host
    for key in ("email", "handle"):
        value = str(identifiers.get(key) or "").strip()
        if value:
            return value
    return ""


def repair_subject(text: str, canon: str) -> str:
    """Remplace dans `text` les jetons proches de l'identifiant canonique.

    Petit modele : « example.com » devient « exemple.com » (ou « exemple ») et
    les requetes partent hors sujet. On remplace le jeton par l'identifiant reel
    extrait de la question de l'utilisateur, sans toucher aux autres mots.
    """
    if not text or not canon:
        return text or ""
    base = canon.split(".", 1)[0] if "." in canon else canon
    if len(base) < 5:
        return text
    out = text
    for token in re.findall(r"[A-Za-z0-9_.@-]+", text):
        if _fold(token) in (_fold(canon), _fold(base)):
            continue
        if _near(token, canon) or _near(token, base):
            out = re.sub(rf"(?<![A-Za-z0-9_.@-]){re.escape(token)}(?![A-Za-z0-9_.@-])",
                         canon, out)
    return out


def _shares_word(candidate: str, reference: str, minimum: int = 2) -> bool:
    """Le modele a-t-il reformule (au moins `minimum` mots communs) ou perdu le sujet ?"""
    left = {w for w in re.findall(r"[a-z0-9]+", _fold(candidate)) if len(w) >= 4}
    right = {w for w in re.findall(r"[a-z0-9]+", _fold(reference)) if len(w) >= 4}
    if len(right) < minimum:  # question de l'utilisateur tres courte
        return bool(left & right)
    return len(left & right) >= minimum


def _clean_date(value: Any) -> str:
    text = str(value or "")
    match = _DATE_RE2.search(text)
    if match:
        return match.group(0)
    match = _DATE_RE1.search(text)
    if match:
        return match.group(0)
    match = _DATE_RE0.search(text)
    return match.group(0) if match else ""


def _valid_web_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _short_args(args: Any) -> dict[str, str]:
    if not isinstance(args, dict):
        return {}
    return {str(k): web_search._squash(v, 80) for k, v in list(args.items())[:4]}


# --------------------------------------------------------------------------- #
# Prompts de l'agent d'enquete
# --------------------------------------------------------------------------- #
_MISSION_PROMPT = """Tu es le chef d'une enquete OSINT : verifier des informations publiques avant de conclure.
Question de l'utilisateur :
---
{query}
---
Identifiants detectes automatiquement : {identifiers}
Reponds UNIQUEMENT par un objet JSON :
{{"mission": "personne|entreprise|site|evenement|media|affirmation|fraude|reseau|historique|decision",
 "subject": "sujet de l'enquete en 5 mots maximum",
 "question": "question formulee avec perimetre, periode, pays/langues",
 "queries": ["requete mots-cles 1", "requete 2", "requete 3", "requete 4"],
 "identifiers": {{"domain": "exemple.com"}},
 "success": "condition de preuve pour conclure (ex : 2 sources primaires independantes)"}}
Regles : 2 a 8 mots-cles par requete (jamais une question), varie les langues pertinentes
(Algerie -> arabe, technique -> anglais), couvre plusieurs angles (definition, sources
officielles, avis, actualites, archives)."""

_TURN_PROMPT = """Tu es le chef d'une enquete OSINT (mission : {mission}).
Perimetre : {question}
Sujet : {subject} | Identifiants : {identifiers}
Faits deja etablis ({notes_count} notes) :
{notes}
Elements extraits (entites, chronologie, alertes) :
{state}
Actions deja effectuees : {actions}
Derniere action : {last_action}
Resultat de la derniere action :
{digest}
Sources numeroes pour citer [n] : {sources}
Outils disponibles :
{catalog}
Reponds UNIQUEMENT par un objet JSON :
{{"verdict": "confirme|probable|possible|non confirme|contradictoire|hors contexte|obsolete|faux",
 "notes": [{{"text": "fait verifiable en une phrase (10 a 25 mots)", "sources": [1], "confidence": "haute|moyenne|basse"}}],
 "entities": [{{"a": "X", "relation": "travaille chez", "b": "Y"}}],
 "timeline": [{{"date": "2024-05-01", "event": "evenement date", "source": 1}}],
 "contradictions": ["source A dit X, source B dit Y"],
 "warnings": ["signal d'alerte ou incoherence"],
 "unknowns": ["question sans reponse pour l'instant"],
 "next": {{"tool": "web_search", "args": {{"query": "requete 2 a 8 mots-cles"}}, "reason": "l'information la plus decisive si je la trouvais"}}}}
Regles : 1 a 4 notes, uniquement des faits presents dans le resultat, aucune opinion;
sources = numeros entiers de la liste; ne relance pas un outil d'infrastructure deja
execute sur la meme cible; utilise "report" quand les preuves suffisent pour le dossier."""

_DOSSIER_PROMPT = """Tu rediges le dossier d'enquete final (rapport d'enquete) d'une enquete OSINT.
Question initiale : {question}
Mission : {mission} | Sujet : {subject} | Critere de preuve : {success}
Niveau de confiance retenu : {verdict}
Elements collectes :
{state}
Sources numeroes :
{sources}
Redige le dossier en Markdown, en francais, avec exactement ces rubriques :
# Dossier d'enquete : {subject}
## Verdict
## Question initiale
## Faits etablis
## Chronologie
## Entites et relations
## Contradictions
## Signaux d'alerte
## Ce qui reste inconnu
## Sources
Verdict impose parmi : Confirme / Probable / Possible / Non confirme / Contradictoire /
Hors contexte / Obsolète / Faux.
Chaque fait cite ses sources [n] et son niveau de confiance (elevee/moyenne/basse).
Si deux sources fiables se contredisent, dis-le dans Contradictions.
N'ecris rien qui ne figure pas dans les elements fournis.
Termine en 300 a 450 mots, rubrique par rubrique (au-dela le dossier est tronque)."""

_FINAL_PROMPT = """Tu extrais les elements structures d'un dossier d'enquete OSINT.
Question : {question} | Sujet : {subject} | Mission : {mission}
Faits et sources collectes :
{state}
Sources numeroes pour citer [n] :
{sources}
Reponds UNIQUEMENT par un objet JSON :
{{"verdict": "confirme|probable|possible|non confirme|contradictoire|hors contexte|obsolete|faux",
 "entities": [{{"a": "X", "relation": "relation courte", "b": "Y"}}],
 "timeline": [{{"date": "2024-05-01", "event": "evenement date", "source": 1}}],
 "contradictions": ["source A dit X, source B dit Y"],
 "warnings": ["signal d'alerte ou incoherence"],
 "unknowns": ["question sans reponse"]}}
Regles : uniquement des elements presents dans les faits, dates au format AAAA-MM-JJ,
sources = numeros entiers ; 2 a 6 entites et 0 a 6 dates, tableau vide sinon.
Reponds en moins de 150 mots."""


# --------------------------------------------------------------------------- #
# Replis sans modele (dossier, notes, actions)
# --------------------------------------------------------------------------- #
def _note_confidence(note: dict[str, Any]) -> str:
    confidence = _fold(str(note.get("confidence") or ""))
    if "haute" in confidence or "eleve" in confidence:
        return "élevée"
    if "basse" in confidence or "faible" in confidence:
        return "basse"
    if note.get("confirmed"):
        return "élevée"
    return "moyenne"


def _sections(text: str) -> dict[str, str]:
    """Decoupe un dossier en {titre ## : contenu}."""
    out: dict[str, str] = {}
    heading, buf = "", []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("##"):
            if heading:
                out[heading] = "\n".join(buf).strip()
            heading, buf = stripped, []
        elif heading:
            buf.append(line)
    if heading:
        out[heading] = "\n".join(buf).strip()
    return out


def complete_dossier(report: str, fallback: str) -> str:
    """Ajoute a un dossier (souvent tronque par le modele) ses rubriques manquantes."""
    if not report:
        return fallback
    if not fallback:
        return report
    folded = _fold(report)
    missing = [f"{heading}\n\n{body}"
               for heading, body in _sections(fallback).items()
               if body and _fold(heading) not in folded]
    if not missing:
        return report
    return str(report).rstrip() + "\n\n" + "\n\n".join(missing)


def _fallback_dossier(question: str, subject: str, verdict: str, notes: list[dict[str, Any]],
                      sources: list[dict[str, Any]], entities: list[dict[str, Any]],
                      timeline: list[dict[str, Any]], contradictions: list[str],
                      warnings: list[str], unknowns: list[str]) -> str:
    """Dossier structure genere sans modele (toujours la meme trame)."""
    title = str(subject or question or "sujet inconnu")[:120]
    lines = [f"# Dossier d'enquête : {title}", "",
             "## Verdict", "", f"**{verdict or 'Non confirmé'}**", "",
             "## Question initiale", "", str(question or "-"), "",
             "## Faits établis", ""]
    if notes:
        for note in notes:
            refs = ", ".join(str(n) for n in note.get("sources") or [])
            lines.append(f"- {note.get('text')} — sources [{refs or 'n/a'}] — "
                         f"confiance : {_note_confidence(note)}")
    else:
        lines.append("- Aucun fait solidement etabli.")
    lines += ["", "## Chronologie", ""]
    if timeline:
        for item in timeline:
            refs = ", ".join(str(n) for n in (item.get("sources") or [item.get("source")])
                             if isinstance(n, int) and n)
            lines.append(f"- {item.get('date') or 'date inconnue'} — {item.get('event')} "
                         f"— sources [{refs or 'n/a'}]")
    else:
        lines.append("- Aucune date etablie.")
    lines += ["", "## Entités et relations", ""]
    if entities:
        for entity in entities:
            lines.append(f"- {entity.get('a')} — {entity.get('relation')} — {entity.get('b')}")
    else:
        lines.append("- Aucune entite extraite.")
    lines += ["", "## Contradictions", ""]
    if contradictions:
        lines.extend(f"- {text}" for text in contradictions)
    else:
        lines.append("- Aucune contradiction nette detectee entre les sources.")
    lines += ["", "## Signaux d'alerte", ""]
    if warnings:
        lines.extend(f"- {text}" for text in warnings)
    else:
        lines.append("- Aucun signal d'alerte particulier.")
    lines += ["", "## Ce qui reste inconnu", ""]
    if unknowns:
        lines.extend(f"- {text}" for text in unknowns)
    else:
        lines.append("- Toutes les questions initiales ont une reponse dans les sources.")
    lines += ["", "## Sources", ""]
    for index, source in enumerate(sources):
        date = f" — {source.get('date')}" if source.get("date") else ""
        lines.append(f"{index + 1}. {source.get('title') or source.get('domain')} — "
                     f"{source.get('url')}{date}")
    if not sources:
        lines.append("- Aucune source.")
    return "\n".join(lines)


def extract_verdict(report: str) -> str:
    """Recupere le verdict d'un dossier (LLM ou repli)."""
    lines = str(report or "").splitlines()
    for index, line in enumerate(lines):
        if _fold(line).strip().startswith("## verdict"):
            for candidate in lines[index + 1:index + 6]:
                if candidate.strip():
                    verdict = normalize_verdict(candidate)
                    if verdict:
                        return verdict
                    break
            return ""
    return ""


def has_verdict_section(report: str) -> bool:
    """Un dossier exploitable doit contenir la rubrique ## Verdict."""
    return any(_fold(line).strip().startswith("## verdict")
               for line in str(report or "").splitlines())


# =========================================================================== #
# L'agent d'enquete : classification -> boucle d'outils -> dossier
# =========================================================================== #
class Investigation:
    """Enquete dirigee par le modele local : il choisit chaque action (bibliotheque
    d'outils), interprete le resultat, puis arrete quand les preuves saturment.

    Boucle : mission -> actions (recherche, lecture, WHOIS, DNS, TLS, IP, archives)
    -> consolidation (notes, entites, chronologie, contradictions) -> dossier.
    Sans modele, la meme boucle tourne en mode heuristique (plan d'actions fixe).
    """

    def __init__(self, query: str, *, llm: LLM | None, mission: str = "auto",
                 searxng_url: str = "", use_relay: bool = True, timeout: float = 8.0,
                 max_rounds: int = 4, budget: float = BUDGET_DEFAULT) -> None:
        self.id = f"inv-{int(time.time() * 1000)}"
        self.query = str(query or "").strip()[:600]
        self.llm = llm
        self.mission_arg = str(mission or "auto").strip().lower()
        self.searxng_url = str(searxng_url or "")
        self.use_relay = bool(use_relay)
        self.timeout = max(3.0, min(20.0, float(timeout)))
        self.max_rounds = max(1, min(6, int(max_rounds)))
        self.budget = max(60.0, min(900.0, float(budget)))
        self.max_actions = max(6, min(18, int(self.max_rounds) * 3))
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {
            "id": self.id,
            "query": self.query,
            "question": "",
            "status": "pending",
            "round": 0,
            "partial": False,
            "notes": [],
            "sources": [],
            "report": "",
            "plan": "enquete",
            "error": "",
            "mission": "",
            "mission_label": "",
            "subject": "",
            "success": "",
            "identifiers": {},
            "verdict": "",
            "actions": [],
            "entities": [],
            "timeline": [],
            "contradictions": [],
            "warnings": [],
            "unknowns": [],
            "started": datetime.now(timezone.utc).isoformat(),
            "elapsed": 0.0,
        }
        self._started = time.monotonic()
        self._seen_urls: set[str] = set()
        self._sources: list[dict[str, Any]] = []
        self._notes: list[dict[str, Any]] = []
        self._queue: list[str] = []
        self._used_queries: set[str] = set()
        self._done: set[str] = set()
        self._read_urls: set[str] = set()
        self._actions_log: list[dict[str, Any]] = []
        self._entities: list[dict[str, Any]] = []
        self._timeline: list[dict[str, Any]] = []
        self._contradictions: list[str] = []
        self._warnings: list[str] = []
        self._unknowns: list[str] = []
        self._searches = 0
        self._actions = 0
        self._turn_failures = 0
        self._auto_mode = False
        self._last_digest = ""

    # -- etat --------------------------------------------------------------- #
    def emit(self, kind: str, **payload: Any) -> None:
        event = {"type": kind, "at": datetime.now(timezone.utc).isoformat(), **payload}
        with self.lock:
            self.events.append(event)
            if len(self.events) > 300:
                del self.events[:100]

    def checkpoint(self) -> None:
        if self.cancel.is_set():
            raise _Stop("cancelled")
        if time.monotonic() - self._started > self.budget:
            raise _Stop("budget")

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            state = dict(self.state)
            state["events"] = list(self.events)
            state["elapsed"] = round(time.monotonic() - self._started, 1)
            state["sources_count"] = len(self._sources)
            state["notes_count"] = len(self._notes)
            state["actions_count"] = len(self._actions_log)
            return state

    # -- etape 1 : mission, identifiants, plan ------------------------------ #
    def _classify(self) -> None:
        self.checkpoint()
        self.emit("step", label="Mission, identifiants et plan d'enquete")
        identifiers = extract_identifiers(self.query)
        data = _llm_json(
            self.llm,
            _MISSION_PROMPT.format(
                query=self.query,
                identifiers=json.dumps(identifiers, ensure_ascii=False) or "(aucun)",
            ),
            min(max(self.timeout, 15.0), 30.0) if self.llm else 0.0,
        )
        extra = data.get("identifiers")
        if isinstance(extra, dict):
            for key, value in extra.items():
                key = str(key).strip().lower()
                value = str(value or "").strip()[:160]
                if key in ("domain", "email", "ip", "handle", "url", "phone") and value:
                    identifiers.setdefault(key, value)
        if "domain" not in identifiers and identifiers.get("url"):
            identifiers["domain"] = osint_tools._host(identifiers["url"])
        if identifiers.get("domain"):
            host = osint_tools._host(identifiers["domain"])
            if host:
                identifiers["domain"] = host
            else:
                identifiers.pop("domain", None)

        mission = str(data.get("mission") or "").strip().lower()
        if self.mission_arg in MISSIONS:
            mission = self.mission_arg
        if mission not in MISSIONS:
            mission = classify_mission(self.query)
        info = MISSIONS[mission]

        canon = _repair_canon(identifiers)
        question = str(data.get("question") or "").strip()[:400]
        if not _shares_word(question, self.query):
            question = self.query  # reformulation hors sujet : on garde la question de l'utilisateur
        subject_raw = str(data.get("subject") or "").strip()[:120]
        subject = (repair_subject(subject_raw, canon) or subject_raw or canon
                   or self.query[:80])
        success = str(data.get("success") or "").strip()[:300]
        queries = _clean_queries(data.get("queries"), 6)
        if canon:
            # le petit modele traduit les noms propres : on remet l'identifiant reel
            queries = list(dict.fromkeys(repair_subject(q, canon)
                                         for q in queries))[:6]
        plan = "llm" if (data.get("mission") or queries) else "heuristique"
        if not queries:
            queries, plan = web_search.plan_queries(self.query, 6, llm=self.llm,
                                                     timeout=min(self.timeout, 8.0))
        seeds = [str(template).replace("{subject}", subject)
                 for template in info.get("seed") or []]
        self._queue = list(dict.fromkeys([*queries, *seeds]))[:8]
        if not self._queue:
            self._queue = [self.query[:150]]

        self.state.update({
            "question": question,
            "subject": subject,
            "success": success,
            "mission": mission,
            "mission_label": info["label"],
            "identifiers": identifiers,
            "plan": plan,
        })
        self.emit("mission", mission=mission, label=info["label"], subject=subject,
                  checks=info.get("checks") or [], focus=info.get("focus", ""),
                  success=success, identifiers=identifiers, plan=plan)
        self.emit("brief", question=question, queries=self._queue[:6], plan=plan)

    # -- actions ------------------------------------------------------------ #
    @staticmethod
    def _action_key(tool: str, args: dict[str, Any]) -> str:
        if tool in ("whois_lookup", "dns_lookup", "tls_lookup"):
            host = osint_tools._host(args.get("domain") or args.get("host") or args.get("url"))
            return f"{tool}:{host}"
        if tool == "ip_lookup":
            return f"{tool}:{str(args.get('ip') or '').strip().lower()}"
        if tool in ("wayback_lookup", "read_page"):
            value = str(args.get("url") or args.get("domain") or args.get("host") or "").strip()
            if value and "://" not in value:
                value = "https://" + value
            return f"{tool}:{web_search._canon_url(value)}"
        return f"{tool}:{str(args.get('query') or '').strip().lower()}"

    def _execute(self, action: dict[str, Any]) -> tuple[str, int]:
        """Execute une action -> (digest pour le modele, indice de source 0 = aucune)."""
        tool = str(action.get("tool") or "")
        args = action.get("args") if isinstance(action.get("args"), dict) else {}
        self._done.add(self._action_key(tool, args))
        label = TOOL_LABELS.get(tool, tool)
        self.emit("step", label=label)
        if tool == "web_search":
            return self._execute_search(str(args.get("query") or ""))
        if tool == "read_page":
            url = str(args.get("url") or "").strip()
            page = osint_tools.run("read_page", {"url": url},
                                   timeout=min(self.timeout, 12.0),
                                   use_relay=self.use_relay)
            if page.get("error") and len(page) <= 2:
                return f"ECHEC : {page['error']}", 0
            index = self._register_page(url, page)
            self._read_urls.add(web_search._canon_url(url))
            return osint_tools.digest(page), index
        result = osint_tools.run(tool, args, timeout=min(self.timeout, 12.0),
                                 use_relay=self.use_relay)
        digest = osint_tools.digest(result)
        if result.get("error") and len(result) <= 2:
            return digest, 0  # echec total : rien de citable
        return digest, self._register_tool(tool, args, result)

    def _execute_search(self, query: str) -> tuple[str, int]:
        query = web_search._squash(query, 300)
        self._used_queries.add(query)
        self._searches += 1
        try:
            payload = web_search.search(
                query,
                searxng_url=self.searxng_url,
                max_results=6,
                pages=3,
                timeout=self.timeout,
                use_relay=self.use_relay,
                depth=2,
                budget=min(45.0, max(20.0, self.budget / max(1, self.max_actions))),
            )
        except Exception as exc:
            return f"ECHEC : {web_search._error_text(exc)}", 0
        for error in (payload.get("errors") or [])[:2]:
            self.emit("warn", message=str(error)[:200])
        start = len(self._sources)
        for source in payload.get("sources") or []:
            if len(self._sources) >= MAX_SOURCES + 16:
                break  # saturation : les indices des notes deja posees restent valides
            key = web_search._canon_url(source.get("url") or "")
            if not key or key in self._seen_urls:
                continue
            self._seen_urls.add(key)
            source["domain"] = source.get("domain") or _domain(key)
            self._sources.append(source)
        new = len(self._sources) - start
        if new <= 0:
            reason = str(payload.get("error") or "aucune nouvelle source pour cette requete")
            return f"ECHEC : {reason}", 0
        return _digest(self._sources, start), len(self._sources)

    def _register_tool(self, tool: str, args: dict[str, Any], result: dict[str, Any]) -> int:
        """Chaque resultat d'outil devient une source citable (avec URL publique)."""
        host = osint_tools._host(args.get("domain") or args.get("host") or args.get("url"))
        ip = str(args.get("ip") or "").strip()
        url = str(args.get("url") or "").strip()
        if tool == "whois_lookup":
            title, link, domain = f"WHOIS/RDAP : {host}", f"https://rdap.org/domain/{host}", "rdap.org"
            date = str(result.get("created") or "")
        elif tool == "dns_lookup":
            title = f"DNS : {host}"
            link, domain, date = f"https://dns.google/resolve?name={host}", "dns.google", ""
        elif tool == "tls_lookup":
            title = f"Certificat TLS : {host}"
            link, domain = f"https://crt.sh/?q={host}", "crt.sh"
            date = str(result.get("not_before") or "")
        elif tool == "ip_lookup":
            title, link = f"IP / ASN : {ip}", f"https://rdap.arin.net/registry/ip/{ip}"
            domain, date = "rdap", ""
        elif tool == "wayback_lookup":
            link = str(result.get("first_snapshot") or url)
            title, domain = f"Wayback : {host or url}", "web.archive.org"
            date = str(result.get("first") or "")[:10]
        else:
            title, link, domain, date = f"{tool} : {host or url}", url, _domain(url), ""
        text = osint_tools.digest(result, 2000)
        passages = [text[i:i + 600] for i in range(0, min(len(text), 1800), 600)] or [text]
        source = {
            "title": title,
            "url": link,
            "domain": domain,
            "snippet": text[:300],
            "text": text[:4000],
            "excerpt": text[:1200],
            "passages": passages,
            "date": date,
            "tool": tool,
            "fetched": True,
            "score": 0.0,
            "provider": "osint",
        }
        self._sources.append(source)
        return len(self._sources)

    def _register_page(self, url: str, page: dict[str, Any]) -> int:
        key = web_search._canon_url(url)
        text = str(page.get("text") or "")
        passages = [p for p in (page.get("passages") or []) if p][:6]
        for index, source in enumerate(self._sources):
            if web_search._canon_url(str(source.get("url") or "")) == key:
                if text:
                    source["text"] = text[:4000]
                    source["excerpt"] = text[:1200]
                if passages:
                    source["passages"] = passages
                if page.get("date"):
                    source["date"] = str(page["date"])
                return index + 1
        self._seen_urls.add(key)
        self._sources.append({
            "title": str(page.get("title") or url),
            "url": url,
            "domain": _domain(url),
            "snippet": text[:300],
            "text": text[:4000],
            "excerpt": text[:1200],
            "passages": passages or ([text[:600]] if text else []),
            "date": str(page.get("date") or ""),
            "fetched": True,
            "score": 0.0,
            "provider": "lecture",
        })
        return len(self._sources)

    # -- actions : validation et choix -------------------------------------- #
    def _valid_action(self, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        tool = str(raw.get("tool") or "").strip()
        reason = str(raw.get("reason") or "").strip()[:200]
        if tool == "report":
            return {"tool": "report", "args": {}, "reason": reason}
        if tool not in _TURN_TOOLS:
            return None
        args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
        if tool == "web_search":
            query = _clean_queries([args.get("query")], 1)
            if not query or query[0] in self._used_queries:
                return None
            return {"tool": tool, "args": {"query": query[0]}, "reason": reason}
        if tool == "read_page":
            url = str(args.get("url") or "").strip()[:300]
            if not url or not _valid_web_url(url):
                return None
            if web_search._canon_url(url) in self._read_urls:
                return None
            return {"tool": tool, "args": {"url": url}, "reason": reason}
        if tool in ("whois_lookup", "dns_lookup", "tls_lookup"):
            host = osint_tools._host(args.get("domain") or args.get("host") or args.get("url"))
            if not host or self._action_key(tool, {"domain": host}) in self._done:
                return None
            return {"tool": tool, "args": {"domain": host}, "reason": reason}
        if tool == "ip_lookup":
            value = str(args.get("ip") or args.get("address") or "").strip()
            try:
                if not ipaddress.ip_address(value).is_global:
                    return None
            except ValueError:
                return None
            if self._action_key(tool, {"ip": value}) in self._done:
                return None
            return {"tool": tool, "args": {"ip": value}, "reason": reason}
        if tool == "wayback_lookup":
            url = str(args.get("url") or args.get("domain") or "").strip()[:300]
            if not url:
                return None
            if "://" not in url:
                url = "https://" + url
            if not _valid_web_url(url):
                return None
            if self._action_key(tool, {"url": url}) in self._done:
                return None
            return {"tool": tool, "args": {"url": url}, "reason": reason}
        return None

    def _fallback_action(self) -> dict[str, Any]:
        """Plan deterministe utilise sans modele (ou quand le modele derivaille)."""
        identifiers = self.state.get("identifiers") or {}
        while self._queue and self._searches < 5:
            query = self._queue.pop(0)
            if query in self._used_queries:
                continue
            return {"tool": "web_search", "args": {"query": query},
                    "reason": "requete du plan initial"}
        if not self._sources and self._searches < 7:
            return {"tool": "web_search", "args": {"query": self.query[:150]},
                    "reason": "aucune source : recherche large d'abord"}
        domain = str(identifiers.get("domain") or "")
        if domain:
            for tool in ("whois_lookup", "dns_lookup", "tls_lookup", "wayback_lookup"):
                if self._action_key(tool, {"domain": domain}) not in self._done:
                    args = {"url": f"https://{domain}"} if tool == "wayback_lookup" else {"domain": domain}
                    return {"tool": tool, "args": args,
                            "reason": "investigation d'infrastructure du domaine"}
        ip = str(identifiers.get("ip") or "")
        if ip and self._action_key("ip_lookup", {"ip": ip}) not in self._done:
            return {"tool": "ip_lookup", "args": {"ip": ip},
                    "reason": "identification de l'operateur"}
        for source in self._sources:
            url = str(source.get("url") or "")
            if url and not source.get("tool") and web_search._canon_url(url) not in self._read_urls:
                return {"tool": "read_page", "args": {"url": url},
                        "reason": "lecture de la source la plus pertinente"}
        if self._searches < 7:
            pages = {str(s.get("url")): {"passages": s.get("passages") or []}
                     for s in self._sources}
            for query in web_search._followup_queries(self.query, pages, 3):
                if query not in self._used_queries:
                    return {"tool": "web_search", "args": {"query": query},
                            "reason": "lacune detectee dans les notes"}
        return {"tool": "report", "args": {}, "reason": "saturation de l'enquete"}

    def _log_action(self, action: dict[str, Any], digest_text: str, source: int) -> None:
        tool = str(action.get("tool") or "")
        entry = {
            "n": len(self._actions_log) + 1,
            "tool": tool,
            "label": TOOL_LABELS.get(tool, tool),
            "args": _short_args(action.get("args")),
            "reason": str(action.get("reason") or "")[:200],
            "ok": not str(digest_text).startswith("ECHEC"),
            "summary": web_search._squash(digest_text, 240),
            "source": source,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        self._actions_log.append(entry)
        self.emit("action", n=entry["n"], tool=tool, label=entry["label"],
                  reason=entry["reason"], ok=entry["ok"], summary=entry["summary"],
                  source=source)

    # -- consolidation ------------------------------------------------------- #
    def _state_digest(self) -> str:
        lines: list[str] = []
        for entity in self._entities[-8:]:
            lines.append(f"- entite : {entity.get('a')} {entity.get('relation')} {entity.get('b')}")
        for item in self._timeline[-8:]:
            refs = ", ".join(str(n) for n in (item.get("sources") or []) if n)
            lines.append(f"- chronologie : {item.get('date')} {item.get('event')} [{refs}]")
        lines.extend(f"- contradiction : {text}" for text in self._contradictions[-5:])
        lines.extend(f"- alerte : {text}" for text in self._warnings[-5:])
        lines.extend(f"- inconnu : {text}" for text in self._unknowns[-5:])
        return "\n".join(lines) or "(aucun element extrait pour l'instant)"

    def _actions_digest(self) -> str:
        parts = []
        for entry in self._actions_log[-10:]:
            parts.append(f"{entry['n']}. {entry['tool']} ({'ok' if entry['ok'] else 'echec'})")
        return ", ".join(parts) or "(aucune)"

    def _notes_digest(self) -> str:
        lines = []
        for note in self._notes[-14:]:
            refs = ",".join(str(n) for n in note.get("sources") or []) or "-"
            lines.append(f"- {note['text']} [{refs}]")
        return "\n".join(lines) or "(aucune)"

    def _auto_note(self, action: dict[str, Any], digest_text: str, source: int) -> None:
        """Repli sans modele : le resultat de l'action devient une note citable."""
        text = str(digest_text or "").strip()
        if text.startswith("ECHEC") or len(text) < 20 or len(self._notes) >= MAX_NOTES:
            return
        first = text.splitlines()[0]
        note = {
            "text": web_search._squash(first, 300),
            "sources": [source] if source else [],
            "type": str(action.get("tool") or "constat"),
            "round": self._actions,
            "confidence": "moyenne",
            "confirmed": False,
        }
        if source:
            domains = {_fold(note_domain(self._sources, source))}
            note["confirmed"] = len(domains) >= 2
        self._notes.append(note)

    def _apply_turn(self, data: dict[str, Any], source: int,
                    auto_note: bool = True) -> None:
        verdict = normalize_verdict(data.get("verdict"))
        if verdict:
            self.state["verdict"] = verdict
        added = 0
        for item in data.get("notes") or []:
            if not isinstance(item, dict) or len(self._notes) >= MAX_NOTES:
                continue
            text = web_search._squash(item.get("text"), 400)
            if not 15 <= len(text) <= 400:
                continue
            refs = []
            for number in item.get("sources") or []:
                if isinstance(number, int) and 1 <= number <= len(self._sources):
                    refs.append(number)
            confidence = str(item.get("confidence") or "").strip().lower()[:20]
            domains = {_fold(note_domain(self._sources, number)) for number in refs}
            domains.discard("")
            self._notes.append({
                "text": text,
                "sources": refs,
                "type": str(item.get("type") or "fait")[:40],
                "round": self._actions,
                "confidence": confidence,
                "confirmed": len(domains) >= 2 or confidence in ("haute", "elevee", "élevée"),
            })
            added += 1
        if not added and auto_note:
            self._auto_note({"tool": "constat"}, self._last_digest, source)
        for item in data.get("entities") or []:
            if not isinstance(item, dict) or len(self._entities) >= 40:
                continue
            a = web_search._squash(item.get("a"), 80)
            relation = web_search._squash(item.get("relation"), 50)
            b = web_search._squash(item.get("b"), 80)
            if not a or not relation or not b:
                continue
            entry = {"a": a, "relation": relation, "b": b}
            if entry not in self._entities:
                self._entities.append(entry)
        for item in data.get("timeline") or []:
            if not isinstance(item, dict) or len(self._timeline) >= 30:
                continue
            date = _clean_date(item.get("date"))
            event = web_search._squash(item.get("event"), 220)
            if not date or len(event) < 8:
                continue
            refs = [n for n in (item.get("sources") or [item.get("source")])
                    if isinstance(n, int) and 1 <= n <= len(self._sources)]
            entry = {"date": date, "event": event, "sources": refs}
            if entry not in self._timeline:
                self._timeline.append(entry)
        for key, target, cap in (("contradictions", self._contradictions, 8),
                                 ("warnings", self._warnings, 10),
                                 ("unknowns", self._unknowns, 10)):
            for item in data.get(key) or []:
                text = web_search._squash(item, 220)
                if len(text) < 8 or text in target or len(target) >= cap:
                    continue
                target.append(text)

    def _next_after(self, action: dict[str, Any], digest_text: str,
                    source: int) -> dict[str, Any]:
        """Consolide le resultat (1 appel LLM) puis choisit l'action suivante."""
        self._last_digest = digest_text
        applied = False
        if not self._auto_mode and self.llm:
            data = _llm_json(
                self.llm,
                self._turn_prompt(action, digest_text, source),
                min(max(self.timeout, 15.0), 30.0),
            )
            if data and (data.get("notes") is not None or data.get("next")):
                self._turn_failures = 0
                self.state["plan"] = "llm"
                self._apply_turn(data, source)
                applied = True
                nxt = self._valid_action(data.get("next"))
                if nxt:
                    return nxt
            else:
                self._turn_failures += 1
                if self._turn_failures >= 2:
                    self._auto_mode = True
                    self.emit("warn",
                              message="Sortie du modele inutilisable : actions en mode "
                                      "heuristique jusqu'au dossier.")
        if not applied:
            self._auto_note(action, digest_text, source)
        return self._fallback_action()

    def _turn_prompt(self, action: dict[str, Any], digest_text: str, source: int) -> str:
        mission = self.state.get("mission") or "affirmation"
        info = MISSIONS.get(mission) or {}
        identifiers = json.dumps(self.state.get("identifiers") or {}, ensure_ascii=False)
        sources_list = ", ".join(
            f"[{i + 1}]{s.get('title') or s.get('domain')}"
            for i, s in enumerate(self._sources[-16:])
        ) or "(aucune)"
        if source and source > len(self._sources) - 16:
            sources_list = ", ".join(
                f"[{i + 1}]{s.get('title') or s.get('domain')}"
                for i, s in enumerate(self._sources)
                if i + 1 >= max(1, source - 15)
            )
        return _TURN_PROMPT.format(
            mission=info.get("label", mission),
            question=self.state.get("question") or self.query,
            subject=self.state.get("subject") or "",
            identifiers=identifiers,
            notes_count=len(self._notes),
            notes=self._notes_digest() or "(aucune)",
            state=self._state_digest(),
            actions=self._actions_digest(),
            last_action=f"{action.get('tool')} {json.dumps(_short_args(action.get('args')),
                                                            ensure_ascii=False)}",
            digest=web_search._cut(digest_text, 1600),
            sources=sources_list,
            catalog=osint_tools.catalog() + "\n- report() : rediger le dossier d'enquete",
        )

    # -- etape finale : dossier --------------------------------------------- #
    def _state_report_digest(self) -> str:
        lines: list[str] = []
        for note in self._notes[-24:]:
            refs = ", ".join(str(n) for n in note.get("sources") or []) or "n/a"
            lines.append(f"- {note['text']} (sources {refs}, confiance "
                         f"{_note_confidence(note)})")
        lines.extend(f"- entite : {e.get('a')} {e.get('relation')} {e.get('b')}"
                     for e in self._entities[-10:])
        for item in self._timeline[-10:]:
            refs = ", ".join(str(n) for n in (item.get("sources") or []) if n) or "n/a"
            lines.append(f"- date {item.get('date')} : {item.get('event')} (sources {refs})")
        lines.extend(f"- contradiction : {t}" for t in self._contradictions)
        lines.extend(f"- signal d'alerte : {t}" for t in self._warnings)
        lines.extend(f"- inconnu : {t}" for t in self._unknowns)
        return web_search._cut("\n".join(lines), 7000) or "(aucun element)"

    def _sources_prompt(self, limit: int = 4000) -> str:
        text = "\n".join(
            f"[{i + 1}] {s.get('title') or s.get('domain')} — {s.get('url')} "
            f"({s.get('date') or 'date inconnue'})"
            for i, s in enumerate(self._sources))
        return text[:limit] or "(aucune)"

    def _final_extract(self) -> None:
        """Dernier appel LLM : entites, chronologie, alertes et verdict.

        Si la boucle d'actions est tombee en mode heuristique (sortie du petit
        modele inutilisable), ces elements resteraient vides au dossier.
        """
        if not self.llm or not (self._notes or self._sources):
            return
        if self._entities and self._timeline and self.state.get("verdict"):
            return
        data = _llm_json(
            self.llm,
            _FINAL_PROMPT.format(
                question=self.state.get("question") or self.query,
                subject=self.state.get("subject") or "",
                mission=self.state.get("mission_label") or "",
                state=self._state_report_digest(),
                sources=self._sources_prompt(2500),
            ),
            min(max(self.timeout, 40.0), 75.0),
        )
        if data:
            self._apply_turn(data, 0, auto_note=False)

    def _dossier(self, force: bool = False) -> None:
        if not force:
            self.checkpoint()
        self.emit("step", label="Redaction du dossier d'enquete")
        if not self._notes:
            for source in self._sources[:8]:
                index = self._sources.index(source) + 1
                passage = (source.get("passages") or [source.get("excerpt") or ""])[0]
                passage = web_search._squash(passage, 300)
                if len(passage) >= 40:
                    self._auto_note({"tool": "repli"}, passage, index)
        if not force:
            self._final_extract()  # budget epuise : on va vite au dossier
        verdict = self.state.get("verdict") or "Non confirmé"
        report = ""
        if self.llm and (self._notes or self._sources):
            try:
                raw = self.llm(
                    _DOSSIER_PROMPT.format(
                        question=self.state.get("question") or self.query,
                        mission=self.state.get("mission_label") or "",
                        subject=self.state.get("subject") or self.query[:60],
                        success=self.state.get("success") or "(non definie)",
                        verdict=verdict,
                        state=self._state_report_digest(),
                        sources=self._sources_prompt(),
                    ),
                    # budget epuise : consolidation rapide, sinon temps de generation
                    (min(max(self.timeout, 45.0), 60.0) if force
                     else min(max(self.timeout, 90.0), 150.0)),
                )
                report = str(raw or "").strip()
            except Exception as exc:
                self.emit("error", message=web_search._error_text(exc))
        fallback = _fallback_dossier(
            self.state.get("question") or self.query,
            self.state.get("subject") or "",
            verdict,
            self._notes, self._sources, self._entities, self._timeline,
            self._contradictions, self._warnings, self._unknowns,
        )
        if report and has_verdict_section(report):
            # le modele tronque souvent son dossier : on complete les rubriques manquantes
            report = complete_dossier(report, fallback)
        else:
            report = fallback  # dossier sans rubrique Verdict : repli integral
        self.state["report"] = report
        final_verdict = extract_verdict(report) or verdict
        self.state["verdict"] = final_verdict
        self.emit("verdict", verdict=final_verdict,
                  mission=self.state.get("mission_label") or "",
                  notes=len(self._notes), sources=len(self._sources))

    # -- boucle -------------------------------------------------------------- #
    def run(self) -> dict[str, Any]:
        self.state["status"] = "running"
        try:
            try:
                self._classify()
                self.checkpoint()
                action = self._fallback_action()
                while action and action.get("tool") != "report":
                    self.checkpoint()
                    if self._actions >= self.max_actions:
                        self.emit("step",
                                  label="Nombre maximum d'actions atteint : redaction du dossier")
                        break
                    self._actions += 1
                    self.state["round"] = self._actions
                    digest_text, source = self._execute(action)
                    self._log_action(action, digest_text, source)
                    action = self._next_after(action, digest_text, source)
                self.checkpoint()
                if not self._sources:
                    raise RuntimeError("Aucune source web disponible pour cette question.")
            except _Stop as stop:
                if stop.reason == "budget" and self._sources:
                    self.state["partial"] = True
                    self.emit("step", label="Budget epuise : redaction du dossier partiel")
                elif stop.reason == "budget":
                    raise RuntimeError("Budget de temps epuise avant de trouver des sources.") from None
                else:
                    raise
            self._dossier(force=bool(self.state.get("partial")))
            self.state["status"] = "done"
            self.emit("done", notes=len(self._notes), sources=len(self._sources),
                      actions=len(self._actions_log), verdict=self.state.get("verdict") or "",
                      partial=bool(self.state.get("partial")))
        except _Stop:
            self.state["status"] = "cancelled"
            self.emit("cancelled")
        except Exception as exc:
            self.state["status"] = "error"
            self.state["error"] = web_search._error_text(exc)
            self.emit("error", message=self.state["error"])
        self.state["notes"] = list(self._notes)
        self.state["entities"] = list(self._entities)
        self.state["timeline"] = list(self._timeline)
        self.state["contradictions"] = list(self._contradictions)
        self.state["warnings"] = list(self._warnings)
        self.state["unknowns"] = list(self._unknowns)
        self.state["actions"] = list(self._actions_log)
        self.state["sources"] = [
            {"n": i + 1, "title": s.get("title") or "", "url": s.get("url") or "",
             "domain": s.get("domain") or "", "date": s.get("date") or ""}
            for i, s in enumerate(self._sources)
        ]
        self.state["elapsed"] = round(time.monotonic() - self._started, 1)
        return self.snapshot()
