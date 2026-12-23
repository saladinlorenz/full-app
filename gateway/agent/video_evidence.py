"""Sources consultées pour les vidéos historiques."""
from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from urllib.parse import unquote, urlsplit

import httpx
import requests


_HISTORY = re.compile(
    r"\b(?:civilisations?|civilizations?|archeologie|archaeology|archeologiqu\w*|"
    r"prehistoire|prehistory|antiquite|antiquity|dynast(?:ie|y|ies)s?|"
    r"ancien(?:ne)?s? (?:royaumes?|empires?)|ancient (?:history|egypt|kingdom|"
    r"empires?|cities|civilizations?))\b|(?:الحضارات?|الاثار|قبل التاريخ)"
)
_EARLIEST = re.compile(r"\b(?:plus ancien\w*|premieres?|earliest|oldest)\b")
_FICTION = re.compile(r"\b(?:civilisations?|civilizations?) (?:fictives?|imaginaires?|fictional)\b")
_INSTITUTIONS = (
    "unesco.org", "metmuseum.org", "britishmuseum.org", "penn.museum", "louvre.fr",
    "si.edu", "kerma.ch", "cnrs.fr", "inrap.fr", "museedulouvre.fr", "worldhistory.org",
    "smarthistory.org", "ucla.edu", "uchicago.edu", "ashmolean.org", "cambridge.org",
    "oup.com", "persee.fr", "openedition.org", "jstor.org", "pnas.org",
)
# Noyau « civilisations anciennes » dans les deux ordres de mots, tolérant les
# formulations tronquées (« ancienne civilisation afric ») que le fullmatch
# strict ratait, ce qui faisait échouer la recherche du 2026-12-08.
_BROAD_CORE = re.compile(
    r"(?:plus ancien\w*|ancien\w*|ancient|premieres?|earliest|oldest)[\s-]+civili[sz]ations?"
    r"|civili[sz]ations?[\s-]+(?:plus ancien\w*|ancien\w*|ancient|premieres?|earliest|oldest)")
# Périodes ou régions concurrentes : les pages « premières civilisations »
# (Égypte, Kerma, Uruk, Indus) seraient hors sujet. Dans le doute : chercher.
_OTHER_PERIODS = re.compile(
    r"\b(?:aztec\w*|azteques?|mayas?|olmec\w*|incas?|precolombien\w*|"
    r"amerique\w*|american\w*|asie|asiatiques?|chine\w*|chinois\w*|"
    r"japon\w*|japonais?|inde|indien\w*|persan\w*|perses?|grec\w*|"
    r"grece|rome|romain\w*|viking\w*|medieval\w*|feodal\w*|colonial\w*|"
    r"moderne\w*|contemporain\w*|europe\w*|slave|slaves|celt\w*|"
    r"gaulois\w*|moyen[- ]age)\b")
_AFRICA = re.compile(r"\bafric|\bafrique")
# Wikipédia répond 429 « request is automated » en rafale : une reprise après
# ce délai a suffi à passer (constaté le 2026-12-08).
_RATE_LIMIT_WAIT = 2.0
_EGYPT = ("https://www.metmuseum.org/essays/egypt-in-the-old-kingdom-ca-2649-2150-b-c",
          r"egypt|djoser|dynasty")
_EARLY_WORLD = (
    ("https://www.metmuseum.org/essays/uruk-the-first-city", r"uruk|mesopotamia|sumer"),
    _EGYPT,
    ("https://www.metmuseum.org/de/toah/ht/02/ssa.html", r"indus|harapp"),
)
_EARLY_AFRICA = (
    _EGYPT,
    ("https://www.kerma.ch/staticj/www.kerma.ch/index/index-173.html"
     "?Itemid=52&id=11&lang=fr&option=com_content&task=view", r"royaume|civilisation|kerma"),
)


def _fold(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(ch))


def _broad_scope(subject: str) -> str:
    """« Civilisations anciennes » : '', 'africa' ou 'world'.

    Tolère formulations tronquées, inversées ou enveloppées (« ancienne
    civilisation afric », « top 10 des civilisations anciennes du monde ») ;
    une période ou région concurrente écarte les pages de référence, qui
    seraient hors sujet. Dans le doute, on cherche.
    """
    text = _fold(subject).strip(" .,!?")
    if not text or len(text) > 150 or not _BROAD_CORE.search(text):
        return ""
    if _OTHER_PERIODS.search(text):
        return ""
    return "africa" if _AFRICA.search(text) else "world"


_STOPWORDS = {"video", "videos", "youtube", "faceless", "clip", "clips",
              "minute", "minutes", "seconde", "secondes", "avec", "sans"}


def _relevance_stems(topic: str) -> tuple[list[str], list[str]]:
    """Racines du sujet : fortes (6 caractères) puis faibles (4, mots longs).

    « ancien » préfixe aussi « ancient », « civili » aussi « civilization » —
    le sujet est souvent en français et les références en anglais. Les
    racines faibles ne servent que de secours quand les fortes ne remplissent
    pas le quota (voir _relevant).
    """
    words = [w for w in re.findall(r"[a-z]{5,}", _fold(topic)) if w not in _STOPWORDS]
    strong: list[str] = []
    weak: list[str] = []
    for word in words[:8]:
        if word[:6] not in strong:
            strong.append(word[:6])
        if len(word) >= 7 and word[:4] not in strong and word[:4] not in weak:
            weak.append(word[:4])
    return strong, weak


def _relevant(rows: list, topic: str) -> list:
    """Ne garde que les pages dont le titre ou l'extrait reprend le sujet.

    Deux niveaux : les racines fortes suffisent seules dès qu'il y en a ≥2 ;
    sinon les faibles complètent. Les URLs sont retirées du texte comparé
    (une page MetKids contenait « archived.metmuseum.org » et passait pour
    « archéologie »). Sans racines exploitables (sujet non latin), on ne
    filtre pas plutôt que de tout rejeter.
    """
    strong_stems, weak_stems = _relevance_stems(topic)
    if not strong_stems and not weak_stems:
        return rows

    def matches(row: dict, stems: list[str]) -> bool:
        text = re.sub(r"https?://\S+|www\.\S+", " ",
                      _fold(f"{row.get('title') or ''} {row.get('excerpt') or ''}"))
        return any(stem in text for stem in stems)

    strong = [row for row in rows if matches(row, strong_stems)]
    if len(strong) >= 2:
        return strong
    weak = [row for row in rows if row not in strong and matches(row, weak_stems)]
    return strong + weak


def historical_video(topic: str, brief: str = "") -> bool:
    original = _fold(f"{topic} {brief.splitlines()[0] if brief else ''}")
    return bool(_HISTORY.search(original) and not _FICTION.search(original))


def requested_seconds(brief: str) -> float | None:
    text = _fold(brief)
    numbers = {"un": 1, "une": 1, "one": 1, "a": 1, "an": 1,
               "deux": 2, "two": 2, "trois": 3, "three": 3, "quatre": 4, "four": 4,
               "cinq": 5, "five": 5, "dix": 10, "ten": 10, "trente": 30, "thirty": 30}
    match = re.search(r"\b(\d{1,3}(?:[.,]\d{1,2})?|" + "|".join(numbers) + r")[\s-]*"
                      r"(minutes?|min|secondes?|seconds?|sec|s)\b", text)
    if not match:
        if re.search(r"دقيقة واحدة|لمدة دقيقة", text):
            return 60
        # Heures : « une heure », « 2 heures ». Sans cela, une demande longue
        # retomberait sur la durée par défaut du studio (silencieusement courte).
        hours = re.search(r"\b(\d{1,2}(?:[.,]\d{1,2})?|" + "|".join(numbers) + r")[\s-]*heures?\b", text)
        if hours:
            amount = float(hours[1].replace(",", ".")) if hours[1][0].isdigit() else numbers[hours[1]]
            return amount * 3600
        return None
    amount = float(match[1].replace(",", ".")) if match[1][0].isdigit() else numbers[match[1]]
    if not match[2].startswith("min"):
        return amount
    seconds = re.match(r"\s+(?:(?:et|and)\s+)?(\d{1,2})\s*(?:secondes?|seconds?|sec|s)\b",
                       text[match.end():])
    return amount * 60 + (int(seconds[1]) if seconds else 0)


def _source_host(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return ""
        return (parsed.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _is_reference(host: str) -> bool:
    return host.endswith((".edu", ".ac.uk", ".gouv.fr", ".gov")) or any(
        host == domain or host.endswith("." + domain) for domain in _INSTITUTIONS
    )


def clean_sources(payload: object) -> list[dict[str, str | bool]]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    if isinstance(payload, dict):
        payload = payload.get("sources")
    if not isinstance(payload, list):
        return []
    result: list[dict[str, str | bool]] = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, dict) or item.get("fetched") is not True:
            continue
        url = str(item.get("url") or "").strip()
        host = _source_host(url)
        title = " ".join(str(item.get("title") or "").split())[:130]
        excerpt = " ".join(str(item.get("excerpt") or "").split())[:700]
        if not title or not _is_reference(host) or len(excerpt) < 100 or len(url) > 450:
            continue
        if url in seen:
            continue
        seen.add(url)
        result.append({"url": url, "title": title, "excerpt": excerpt, "fetched": True})
        if len(result) >= 5:
            break
    return result


def _queries(topic: str, brief: str) -> list[str]:
    text = _fold(f"{topic} {brief.splitlines()[0] if brief else ''}")
    queries = [topic[:250] + " archéologie histoire musée"]
    if "civilis" in text or "civiliz" in text:
        if _EARLIEST.search(text) or re.search(r"\bancien\w*|\bancient\b", text):
            if _AFRICA.search(text):
                queries.append("ancient African civilizations museum Egypt Kerma Nubia archaeology")
            else:
                queries.append("earliest civilizations Mesopotamia Egypt Indus archaeology museum history")
    return queries


def _read_reference(url: str, terms: str = "") -> dict:
    from gateway.agent.browse import extract
    if not _is_reference(_source_host(url)):
        return {}
    try:
        page = extract(url, schema={"paragraphs": {"selector": "main p, article p, .content p", "all": True}},
                       timeout=8, max_chars=18000)
        paragraphs = (page.get("fields") or {}).get("paragraphs") or str(page.get("text") or "").splitlines()
        selected = [p for p in paragraphs if isinstance(p, str) and len(p) >= 90
                    and (not terms or re.search(terms, p, re.I))]
        return {"url": page.get("url"), "title": page.get("title"),
                "excerpt": " ".join(selected[:3]), "fetched": page.get("ok") is True}
    except Exception:
        return {}


async def collect_sources(pc_app_base: str, topic: str, brief: str, *,
                          diagnostics: list | None = None, query_planner=None) -> list[dict[str, str | bool]]:
    """Bounded recovery using existing search and page extraction capabilities.

    A model may reformulate queries; it can never supply verified facts or URLs.
    The heavy OSINT agent is not started implicitly (it owns the local engine).
    """
    trace = diagnostics if diagnostics is not None else []
    if re.search(r"\b(?:sans internet|sans recherche (?:web|en ligne)|offline)\b", _fold(brief)):
        trace.append({"strategy": "offline", "reason": "recherche exclue par la demande"})
        return []
    verified: list[dict[str, str | bool]] = []
    scope = _broad_scope(topic)
    if scope:
        pages = _EARLY_AFRICA if scope == "africa" else _EARLY_WORLD
        verified = clean_sources(await asyncio.gather(*(asyncio.to_thread(_read_reference, *page) for page in pages)))
        trace.append({"strategy": "reference_pages", "attempted": len(pages), "accepted": len(verified)})
        if len(verified) >= 2:
            return verified
    attempted: set[str] = set()
    discovery_seen: set[str] = set()
    # Toutes les pages réellement lues (pertinentes ou non) : filet final si
    # la pertinence laisse moins de 2 sources — un échec bloquant serait pire.
    pool: list[dict[str, str | bool]] = list(verified)
    async with httpx.AsyncClient(timeout=50, trust_env=False) as client:
        async def lookup(query: str, depth: int) -> list[dict]:
            try:
                response = await client.get(f"{pc_app_base}/api/web/search",
                                            params={"q": query, "max_results": 10, "pages": 3,
                                                    "depth": depth, "use_llm": "false", "budget_seconds": 30})
                response.raise_for_status()
                rows = response.json().get("sources")
                rows = rows if isinstance(rows, list) else []
                clean = clean_sources(rows)
                trace.append({"strategy": "web_search", "query": query, "depth": depth,
                              "candidates": len(rows), "clean": len(clean),
                              "accepted": len(_relevant(clean, topic))})
                return [r for r in rows if isinstance(r, dict)]
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                trace.append({"strategy": "web_search", "query": query, "error": type(exc).__name__})
                return []

        base = _queries(topic, brief)
        waves = [base[:2], [base[-1] + " site:metmuseum.org", base[-1] + " site:unesco.org"]]
        try:
            async with asyncio.timeout(180):
                for wave in range(3):
                    if wave == 2 and len(verified) < 2:
                        # Le moteur local peut renvoyer des résultats hors sujet
                        # ou ignorer « site: » : découverte via l'API MediaWiki,
                        # puis lecture des vraies pages de référence.
                        verified = await _wiki_discovery(topic, brief,
                                                         verified, trace, discovery_seen)
                        if len(verified) >= 2:
                            return verified
                    if wave == 2:
                        if query_planner is None:
                            break
                        try:
                            queries = await asyncio.wait_for(query_planner(topic, brief, list(trace)), timeout=25)
                        except Exception as exc:
                            trace.append({"strategy": "cloud_reformulation", "error": type(exc).__name__})
                            break
                        if not isinstance(queries, list):
                            break
                    else:
                        queries = waves[wave]
                    queries = list(dict.fromkeys(q.strip()[:300] for q in queries
                        if isinstance(q, str) and q.strip() and q.strip() not in attempted))[:2]
                    attempted.update(queries)
                    batches = await asyncio.gather(*(lookup(q, 1 if wave == 0 else 3) for q in queries))
                    rows = [row for batch in batches for row in batch]
                    pool = clean_sources([*pool, *rows])
                    verified = clean_sources([*verified, *_relevant(clean_sources(rows), topic)])
                    # Search snippets are discovery only. Fetch reference pages
                    # that the search service did not manage to read itself.
                    urls = list(dict.fromkeys(str(row.get("url") or "") for row in rows
                        if _is_reference(_source_host(str(row.get("url") or "")))
                        and not clean_sources([row])))[:4]
                    if len(verified) < 2 and urls:
                        fetched = await asyncio.gather(*(asyncio.to_thread(_read_reference, url) for url in urls))
                        pool = clean_sources([*pool, *fetched])
                        verified = clean_sources([*verified, *_relevant(clean_sources(fetched), topic)])
                        trace.append({"strategy": "page_extract", "attempted": len(urls), "accepted_total": len(verified)})
                    if len(verified) < 2:
                        # Encyclopedia results can lead to primary references;
                        # their snippets never become historical evidence here.
                        keywords = set(re.findall(r"[a-z]{4,}", _fold(base[-1]))) - {
                            "museum", "archaeology", "history", "ancient", "civilizations"}
                        discovery = [row for row in rows if _source_host(str(row.get("url") or "")).endswith(".wikipedia.org")
                                     and row.get("url") not in discovery_seen]
                        discovery.sort(key=lambda row: sum(word in _fold(str(row.get("title", "")) + " " + str(row.get("excerpt", "")))
                                                           for word in keywords), reverse=True)
                        discovery = discovery[:2]
                        discovery_seen.update(row["url"] for row in discovery)
                        if discovery:
                            links = await asyncio.gather(*(asyncio.to_thread(_cited_references, row["url"]) for row in discovery))
                            candidates = list(dict.fromkeys(url for batch in links for url in batch))[:4]
                            pages = await asyncio.gather(*(asyncio.to_thread(_read_reference, url) for url in candidates))
                            pool = clean_sources([*pool, *pages])
                            verified = clean_sources([*verified, *_relevant(clean_sources(pages), topic)])
                            trace.append({"strategy": "follow_citations", "discovery_pages": [row["url"] for row in discovery],
                                          "references_read": len(candidates), "accepted_total": len(verified)})
                    if len(verified) >= 2:
                        return verified
        except TimeoutError:
            trace.append({"strategy": "budget", "reason": "budget de recherche épuisé"})
    if len(verified) < 2 and len(pool) >= 2:
        # Sources réelles mais peu pertinentes : les servir en signalant la
        # faiblesse vaut mieux qu'un échec bloquant (règle : jamais de faux
        # succès — le trace le dit).
        trace.append({"strategy": "relevance", "weak": len(pool), "relevant": len(verified)})
        return pool[:5]
    return verified


def _extlinks_from(data: object) -> list[str]:
    """Liens externes d'une réponse action=query&prop=extlinks (v1 et v2)."""
    if not isinstance(data, dict):
        return []
    pages = (data.get("query") or {}).get("pages") or {}
    entries = pages.values() if isinstance(pages, dict) else pages
    links: list[str] = []
    for page in entries:
        if not isinstance(page, dict):
            continue
        for item in page.get("extlinks") or []:
            if not isinstance(item, dict):
                continue
            link = item.get("*") or item.get("url") or ""
            if isinstance(link, str) and link.startswith(("http://", "https://")):
                links.append(link)
    return list(dict.fromkeys(links))


# Wikipédia refuse le transport httpx (403 robot policy) et limite un UA
# navigateur (429) ; requests + User-Agent descriptif passe (constaté le
# 2026-12-08). Même bibliothèque que browse.py, aucune dépendance nouvelle.
_WIKI_UA = "MyFullApp-Gateway/1.0 (recherche documentaire locale)"


def _wiki_request(lang: str, params: dict) -> dict | None:
    """GET l'API MediaWiki (JSON léger) avec une reprise unique sur 429."""
    for attempt in range(2):
        try:
            response = requests.get(f"https://{lang}.wikipedia.org/w/api.php",
                                    params={"format": "json", **params},
                                    headers={"User-Agent": _WIKI_UA},
                                    timeout=15)
            if response.status_code == 429 and attempt == 0:
                time.sleep(_RATE_LIMIT_WAIT)
                continue
            return response.json() if response.status_code == 200 else None
        except Exception:
            if attempt == 0:
                continue
            return None
    return None


def _wiki_extlinks(url: str) -> list[str]:
    """Liens externes d'une page Wikipédia via l'API (JSON léger, pas de HTML)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host.endswith(".wikipedia.org") or "/wiki/" not in parts.path:
        return []
    lang = host.split(".")[0] or "en"
    title = unquote(parts.path.split("/wiki/", 1)[1])
    data = _wiki_request(lang, {"action": "query", "prop": "extlinks",
                                "ellimit": "500", "titles": title})
    return _extlinks_from(data)


def _wiki_html_references(url: str) -> list[str]:
    """Repli : extraction HTML des références, avec reprise sur 429."""
    from gateway.agent.browse import extract
    schema = {"references": {"selector": ".references a.external, .reflist a.external",
                             "attribute": "href", "all": True}}
    for attempt in range(2):
        try:
            page = extract(url, schema=schema, timeout=8, max_chars=1000)
            if page.get("ok") is not True:
                if page.get("status") == 429 and attempt == 0:
                    time.sleep(_RATE_LIMIT_WAIT)
                    continue
                return []
            return list(dict.fromkeys(link for link in
                (page.get("fields") or {}).get("references", []) if isinstance(link, str)))
        except Exception:
            if attempt == 0:
                time.sleep(_RATE_LIMIT_WAIT)
                continue
            return []
    return []


def _cited_references(url: str) -> list[str]:
    """Découverte : les liens externes d'un article encyclopédique (jamais une source)."""
    if not _source_host(url).endswith(".wikipedia.org"):
        return []
    links = _wiki_extlinks(url) or _wiki_html_references(url)
    return [link for link in dict.fromkeys(links)
            if _is_reference(_source_host(link)) and urlsplit(link).path not in ("", "/")][:6]


async def _wiki_discovery(topic: str, brief: str,
                          verified: list, trace: list, seen: set) -> list:
    """Découverte via l'API MediaWiki : indépendante du moteur de recherche.

    Le moteur local peut renvoyer des résultats hors sujet (constaté le
    2026-12-08) : on cherche les articles du sujet, puis on lit leurs liens
    externes réels vers des références (encyclopédie = découverte seulement).
    """
    terms = " ".join(_fold(f"{topic} {brief.splitlines()[0] if brief else ''}").split())[:400]
    if not terms:
        return verified
    found: list[tuple[str, str]] = []
    for lang in ("fr", "en"):
        data = await asyncio.to_thread(_wiki_request, lang,
                                       {"action": "query", "list": "search",
                                        "srsearch": terms, "srlimit": "5",
                                        "srprop": ""})
        rows = ((data or {}).get("query") or {}).get("search") or []
        found += [(lang, row["title"]) for row in rows
                  if isinstance(row, dict) and isinstance(row.get("title"), str)]
        if len(found) >= 6:
            break
    trace.append({"strategy": "wiki_search", "results": len(found)})
    if not found:
        return verified
    candidates: list[str] = []
    for lang in ("fr", "en"):
        titles = [title for code, title in found if code == lang][:3]
        if not titles:
            continue
        data = await asyncio.to_thread(_wiki_request, lang,
                                       {"action": "query", "prop": "extlinks",
                                        "ellimit": "500",
                                        "titles": "|".join(titles)})
        for link in _extlinks_from(data):
            if (_is_reference(_source_host(link))
                    and urlsplit(link).path not in ("", "/") and link not in seen):
                candidates.append(link)
    candidates = list(dict.fromkeys(candidates))[:4]
    seen.update(candidates)
    if not candidates:
        trace.append({"strategy": "wiki_references", "read": 0})
        return verified
    read = await asyncio.gather(*(asyncio.to_thread(_read_reference, url)
                                  for url in candidates))
    verified = clean_sources([*verified, *read])
    trace.append({"strategy": "wiki_references", "read": len(candidates),
                  "accepted_total": len(verified)})
    return verified
