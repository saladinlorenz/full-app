import asyncio
import json

import httpx
import pytest

from gateway.agent import video_evidence as evidence


def source(url, fetched=True):
    return {"url": url, "title": "Historical reference", "excerpt": "Documented archaeological evidence. " * 8, "fetched": fetched}


def transport(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))


def test_actual_french_request_uses_african_references_without_llm(monkeypatch):
    seen = []
    def read(url, terms=""):
        seen.append(url)
        return source(url)
    monkeypatch.setattr(evidence, "_read_reference", read)
    trace = []
    result = asyncio.run(evidence.collect_sources("http://test", "les ancienne civilisation africaine",
        "Crée une vidéo YouTube faceless de 2 minutes sur les ancienne civilisation africaine, avec voix et sous-titres.", diagnostics=trace))
    assert len(result) == 2
    assert any("kerma.ch" in url for url in seen)
    assert all("uruk" not in url for url in seen)
    assert trace[0]["accepted"] == 2
    assert "African" in evidence._queries("les ancienne civilisation africaine", "")[-1]


def test_unsuitable_results_trigger_deeper_search_not_identical_retry(monkeypatch):
    calls = []
    def handler(request):
        params = request.url.params
        calls.append(dict(params))
        assert params["use_llm"] == "false"
        rows = [source("https://unknown.example/blog")]
        if params["depth"] == "3":
            rows = [source("https://www.metmuseum.org/essays/a"), source("https://www.penn.museum/b")]
        return httpx.Response(200, json={"sources": rows})
    transport(monkeypatch, handler)
    result = asyncio.run(evidence.collect_sources("http://test", "archéologie de Carthage", ""))
    assert len(result) == 2
    assert {c["depth"] for c in calls} == {"1", "3"}
    assert len({c["q"] for c in calls}) == len(calls)


def test_search_snippets_are_actually_read_before_acceptance(monkeypatch):
    urls = ["https://www.metmuseum.org/essays/a", "https://www.penn.museum/b"]
    transport(monkeypatch, lambda req: httpx.Response(200, json={"sources": [source(u, False) for u in urls]}))
    read = []
    def extract(url, terms=""):
        read.append(url)
        return source(url)
    monkeypatch.setattr(evidence, "_read_reference", extract)
    result = asyncio.run(evidence.collect_sources("http://test", "archéologie de Carthage", ""))
    assert len(result) == 2 and set(read) == set(urls)


def test_cloud_reformulates_but_cannot_supply_facts(monkeypatch):
    monkeypatch.setattr(evidence, "_wiki_request", lambda lang, params: None)
    seen = []
    def handler(req):
        query = req.url.params["q"]
        seen.append(query)
        rows = [source("https://www.metmuseum.org/a"), source("https://www.penn.museum/b")] if query == "new museum query" else []
        return httpx.Response(200, json={"sources": rows})
    transport(monkeypatch, handler)
    async def reformulate(topic, brief, attempts):
        assert attempts
        return ["new museum query"]
    result = asyncio.run(evidence.collect_sources("http://test", "archéologie de Carthage", "", query_planner=reformulate))
    assert len(result) == 2
    assert seen[-1] == "new museum query"


def test_exhausted_and_offline_searches_do_not_invent_success(monkeypatch):
    monkeypatch.setattr(evidence, "_wiki_request", lambda lang, params: None)
    transport(monkeypatch, lambda req: httpx.Response(503))
    trace = []
    result = asyncio.run(evidence.collect_sources("http://test", "archéologie de Carthage", "", diagnostics=trace))
    assert result == [] and any(row.get("error") for row in trace)
    trace.clear()
    result = asyncio.run(evidence.collect_sources("http://test", "civilisations africaines", "sans internet", diagnostics=trace))
    assert result == [] and trace == [{"strategy": "offline", "reason": "recherche exclue par la demande"}]


def test_encyclopedia_is_discovery_only_references_must_be_read(monkeypatch):
    transport(monkeypatch, lambda req: httpx.Response(200, json={"sources": [source("https://en.wikipedia.org/wiki/Kerma")]}))
    monkeypatch.setattr(evidence, "_cited_references", lambda url: ["https://www.metmuseum.org/a", "https://www.penn.museum/b"])
    monkeypatch.setattr(evidence, "_read_reference", lambda url: source(url))
    trace = []
    result = asyncio.run(evidence.collect_sources("http://test", "archéologie de Kerma", "", diagnostics=trace))
    assert len(result) == 2 and all("wikipedia.org" not in row["url"] for row in result)
    assert any(row["strategy"] == "follow_citations" for row in trace)


# ------------------------------------------------- requête réelle du 2026-12-08
# « Crée une vidéo YouTube faceless de 2 minutes sur les ancienne civilisation
# afric » : le sujet tronqué ratait le fullmatch, la recherche renvoyait des
# passeports canadiens et Wikipédia répondait 429 → video_research en échec.

def test_truncated_african_subject_gets_reference_pages(monkeypatch):
    seen = []
    monkeypatch.setattr(evidence, "_read_reference",
                        lambda url, terms="": (seen.append(url) or source(url)))
    trace = []
    result = asyncio.run(evidence.collect_sources(
        "http://test", "les ancienne civilisation afric", "", diagnostics=trace))
    assert len(result) == 2
    assert any("kerma.ch" in url for url in seen)
    assert all("uruk" not in url for url in seen)  # pas de page mésopotamienne
    assert trace[0]["strategy"] == "reference_pages" and trace[0]["accepted"] == 2


def test_broad_scope_tolerates_phrasing_but_rejects_other_periods():
    scope = evidence._broad_scope
    assert scope("les ancienne civilisation afric") == "africa"
    assert scope("les anciennes civilisations africaines") == "africa"
    assert scope("civilisations anciennes") == "world"
    assert scope("top 10 des civilisations anciennes du monde") == "world"
    assert scope("ancient civilizations of the world") == "world"
    # Période ou région concurrente : pages hors sujet → on cherche
    assert scope("les civilisations anciennes d'Asie") == ""
    assert scope("classement des civilisations anciennes et modernes") == ""
    assert scope("histoire des civilisations médiévales d'Europe") == ""
    assert scope("histoire de la métallurgie") == ""


def test_african_query_branch_for_truncated_topic():
    assert "African" in evidence._queries("les ancienne civilisation afric", "")[-1]
    assert "Mesopotamia" not in evidence._queries("les ancienne civilisation afric", "")[-1]


# ------------------------------------------------- découverte via l'API MediaWiki

def test_wikipedia_api_discovery_when_search_is_off_topic(monkeypatch):
    transport(monkeypatch, lambda req: httpx.Response(
        200, json={"sources": [source("https://unknown.example/blog")]}))
    def fake_wiki(lang, params):
        if params.get("list") == "search":
            return {"query": {"search": [{"title": "Histoire de l'Afrique"},
                                         {"title": "Civilisation africaine"}]}}
        if params.get("prop") == "extlinks":
            return {"query": {"pages": {"1": {"extlinks": [
                {"*": "https://www.unesco.org/a"}, {"*": "https://en.wikipedia.org/x"},
                {"*": "https://www.metmuseum.org/b"}]}}}}
        return None
    monkeypatch.setattr(evidence, "_wiki_request", fake_wiki)
    monkeypatch.setattr(evidence, "_read_reference", lambda url, terms="": source(url))
    trace = []
    result = asyncio.run(evidence.collect_sources(
        "http://test", "archéologie de Carthage", "", diagnostics=trace))
    assert {row["url"] for row in result} == {"https://www.unesco.org/a",
                                              "https://www.metmuseum.org/b"}
    assert any(row.get("strategy") == "wiki_search" for row in trace)
    assert any(row.get("strategy") == "wiki_references" for row in trace)


def test_wiki_request_retries_rate_limit_once(monkeypatch):
    monkeypatch.setattr(evidence, "_RATE_LIMIT_WAIT", 0)
    calls = {"n": 0}
    class FakeResponse:
        def __init__(self, status, payload=None):
            self.status_code = status
            self._payload = payload
        def json(self):
            return self._payload
    def fake_get(url, params=None, headers=None, timeout=None):
        calls["n"] += 1
        # Wikipédia exige un User-Agent descriptif (politique robots).
        assert (headers or {}).get("User-Agent", "").startswith("MyFullApp-Gateway")
        return FakeResponse(429) if calls["n"] == 1 else FakeResponse(200, {"ok": 1})
    monkeypatch.setattr(evidence.requests, "get", fake_get)
    data = evidence._wiki_request("fr", {"action": "query"})
    assert data == {"ok": 1} and calls["n"] == 2


def test_cited_references_prefers_api_and_filters_reference_hosts(monkeypatch):
    monkeypatch.setattr(evidence, "_wiki_request", lambda lang, params: {
        "query": {"pages": {"1": {"extlinks": [
            {"*": "https://www.metmuseum.org/a"}, {"*": "https://spam.example/b"},
            {"*": "https://en.wikipedia.org/c"}, {"*": "https://www.unesco.org"}]}}}})
    refs = evidence._cited_references("https://fr.wikipedia.org/wiki/Histoire_de_l%27Afrique")
    # hôte non référencé, encyclopédie et URL sans chemin écartés
    assert refs == ["https://www.metmuseum.org/a"]


def test_wiki_html_fallback_retries_429(monkeypatch):
    from gateway.agent import browse
    monkeypatch.setattr(evidence, "_RATE_LIMIT_WAIT", 0)
    monkeypatch.setattr(evidence, "_wiki_extlinks", lambda url: [])
    calls = {"n": 0}
    def fake_extract(url, schema=None, timeout=0, max_chars=0):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"status": 429, "ok": False}
        return {"ok": True, "fields": {"references": ["https://www.unesco.org/a"]}}
    monkeypatch.setattr(browse, "extract", fake_extract)
    refs = evidence._cited_references("https://fr.wikipedia.org/wiki/Histoire_de_l%27Afrique")
    assert calls["n"] == 2 and refs == ["https://www.unesco.org/a"]
