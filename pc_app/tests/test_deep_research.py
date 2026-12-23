"""Tests de l'agent d'enquete du module deep_research (module Deep Search).

Hermetiques : aucun reseau, aucun modele reel. web_search.search et
osint_tools.run sont remplaces par des fonctions factices, le LLM est simule
par une fonction qui repond selon l'etape (mission / tour / dossier).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deep_research
import osint_tools
import web_search
from deep_research import Investigation, _Stop, classify_mission, extract_identifiers
from deep_research import normalize_verdict

MISSION_JSON = json.dumps({
    "mission": "fraude",
    "subject": "Boutique Shop-Example",
    "question": "Cette boutique en ligne est-elle une arnaque ? (periode 2024-2026)",
    "queries": ["shop example arnaque avis", "shop example retour victimes"],
    "identifiers": {"domain": "shop-example.com"},
    "success": "2 sources independantes + infrastructure du domaine verifiee",
})

DOSSIER_MD = "\n".join([
    "# Dossier d'enquête : Boutique Shop-Example",
    "",
    "## Verdict",
    "",
    "**Probable** — signaux d'infrastructure coherents, pas de plainte formelle.",
    "",
    "## Question initiale",
    "",
    "Cette boutique en ligne est-elle une arnaque ?",
    "",
    "## Faits établis",
    "",
    "- Domaine cree recemment — sources [1] — confiance : moyenne",
    "",
    "## Chronologie",
    "",
    "- 2024-05-01 — creation du domaine — sources [1]",
    "",
    "## Entités et relations",
    "",
    "- shop-example.com — appartient à — Shop Example Ltd",
    "",
    "## Contradictions",
    "",
    "- Aucune contradiction nette.",
    "",
    "## Signaux d'alerte",
    "",
    "- Domaine recent",
    "",
    "## Ce qui reste inconnu",
    "",
    "- Identite reel du proprietaire",
    "",
    "## Sources",
    "",
    "1. WHOIS/RDAP : shop-example.com — https://rdap.org/domain/shop-example.com",
])

TURN_1 = json.dumps({
    "verdict": "possible",
    "notes": [{"text": "Le domaine shop-example.com ressort dans les avis clients.",
               "sources": [1], "confidence": "moyenne"}],
    "entities": [{"a": "shop-example.com", "relation": "est heberge par", "b": "Registrar Test"}],
    "timeline": [{"date": "2024-05-01", "event": "Creation du domaine shop-example.com",
                  "source": 1}],
    "contradictions": [],
    "warnings": ["Domaine cree recemment"],
    "unknowns": ["Identite du proprietaire"],
    "next": {"tool": "dns_lookup", "args": {"domain": "shop-example.com"},
             "reason": "verifier l'infrastructure du domaine"},
})

TURN_2 = json.dumps({
    "verdict": "probable",
    "notes": [{"text": "Les serveurs de messagerie du domaine repondent normalement.",
               "sources": [3], "confidence": "haute"}],
    "entities": [],
    "timeline": [],
    "contradictions": [],
    "warnings": ["Aucun SPF strict publie"],
    "unknowns": [],
    "next": {"tool": "report", "args": {}, "reason": "preuves suffisantes pour le dossier"},
})


# --------------------------------------------------------------------------- #
# Fakes reseau / modele
# --------------------------------------------------------------------------- #
def make_search():
    counter = {"n": 0}

    def search(query, **kwargs):
        counter["n"] += 1
        slug = "".join(ch if ch.isalnum() else "-" for ch in query)[:24].strip("-") or "q"
        return {
            "query": query,
            "errors": [],
            "sources": [
                {
                    "title": f"Resultat {i} pour {query}",
                    "url": f"https://a.test/{slug}/{i}",
                    "domain": "a.test",
                    "date": "2025-06-01",
                    "passages": [f"Information utile numero {i} concernant {query}, factuelle "
                                 f"et datee par la source."],
                    "excerpt": f"Extrait numero {i}",
                    "snippet": "",
                    "text": f"Extrait numero {i}",
                }
                for i in (1, 2)
            ],
        }

    return search


def make_osint_run():
    def run(name, args=None, timeout=8.0, use_relay=True):
        args = args if isinstance(args, dict) else {}
        domain = str(args.get("domain") or args.get("url") or "")
        if name == "whois_lookup":
            return {"domain": domain, "source": "rdap.org", "registrar": "Registrar Test",
                    "created": "2024-05-01T00:00:00Z", "expires": "2026-05-01T00:00:00Z",
                    "status": ["client transfer prohibited"], "nameservers": ["ns1.example.net"]}
        if name == "dns_lookup":
            return {"domain": domain, "resolver": "1.1.1.1",
                    "records": {"A": ["203.0.113.10"], "MX": [f"10 mail.{domain}"]}}
        if name == "tls_lookup":
            return {"host": domain, "protocol": "TLSv1.3", "issuer": "Let's Encrypt",
                    "not_before": "2024-05-02", "not_after": "2024-08-01",
                    "subdomains": [f"www.{domain}"], "ct_source": "crt.sh"}
        if name == "wayback_lookup":
            return {"url": domain if "://" in domain else f"https://{domain}", "captures": 3,
                    "first": "20240502120000", "last": "20250101120000",
                    "first_snapshot": "https://web.archive.org/web/20240502120000/https://x/",
                    "years": {"2024": 2, "2025": 1}}
        if name == "ip_lookup":
            return {"ip": str(args.get("ip") or ""), "asn": "AS64500", "org": "Example Host",
                    "country": "FR", "sources": ["ipapi.co"]}
        if name == "read_page":
            return {"url": str(args.get("url") or ""), "title": "Page lue", "date": "2025-01-01",
                    "text": "Contenu de la page lue avec des faits utiles a l'enquete. " * 8,
                    "passages": ["Contenu de la page lue avec des faits utiles a l'enquete."]}
        return {"error": f"outil inconnu : {name}"}

    return run


def make_llm(turns, mission=MISSION_JSON, dossier=DOSSIER_MD):
    calls = {"turn": 0}

    def llm(prompt, timeout):
        if "Identifiants detectes automatiquement" in prompt:
            return mission
        if "Actions deja effectuees" in prompt:
            index = min(calls["turn"], len(turns) - 1)
            calls["turn"] += 1
            return turns[index]
        if "Redige le dossier en Markdown" in prompt:
            return dossier
        return ""

    return llm


# --------------------------------------------------------------------------- #
# Classification de mission et identifiants
# --------------------------------------------------------------------------- #
def test_classify_mission_heuristics():
    cases = {
        "Cette boutique en ligne est-elle une arnaque ?": "fraude",
        "Est-ce une arnaque ?": "fraude",
        "Qui est cette personne ?": "personne",
        "Cette société est-elle fiable ?": "entreprise",
        "Qui possède ce site internet ?": "site",
        "https://shop.example.com est-il legitime ?": "site",
        "Cette photo est-elle authentique ?": "media",
        "Est-ce vrai ou faux cette rumeur ?": "affirmation",
        "Qui pousse ce narratif ?": "reseau",
        "Comment ce sujet a-t-il évolué ?": "historique",
        "Quel est le meilleur choix entre A et B ?": "decision",
        "Qu'est-ce qui s'est passé le 12 mars à Paris ?": "evenement",
        "Explique le protocole HTTP": "affirmation",
    }
    for query, expected in cases.items():
        assert classify_mission(query) == expected, f"{query!r} -> {classify_mission(query)}"


def test_all_missions_declared():
    assert len(deep_research.MISSIONS) == 10
    for key, info in deep_research.MISSIONS.items():
        assert info["label"] and info["focus"] and info["checks"] and info["seed"]


def test_extract_identifiers():
    ids = extract_identifiers(
        "Contact : jean@shop-example.com, site https://www.shop-example.com/promo, "
        "@jean_dupont, IP 8.8.8.8, tel +33 1 23 45 67 89"
    )
    assert ids["domain"] == "shop-example.com"
    assert ids["url"].startswith("https://www.shop-example.com")
    assert ids["email"] == "jean@shop-example.com"
    assert ids["handle"] == "jean_dupont"
    assert ids["ip"] == "8.8.8.8"
    assert ids["phone"].startswith("33")
    assert extract_identifiers("verifie example.org s'il vous plait")["domain"] == "example.org"
    assert extract_identifiers("aucun identifiant ici") == {}


def test_normalize_verdict():
    assert normalize_verdict("Confirmé par 3 sources") == "Confirmé"
    assert normalize_verdict("NON CONFIRME") == "Non confirmé"
    assert normalize_verdict("c'est faux") == "Faux"
    assert normalize_verdict("niveau : probable") == "Probable"
    assert normalize_verdict("hors contexte") == "Hors contexte"
    assert normalize_verdict("") == ""


# --------------------------------------------------------------------------- #
# Validation des actions et plan de repli
# --------------------------------------------------------------------------- #
def test_valid_action_filters_bad_arguments():
    run = Investigation("question d'enquete", llm=None)
    assert run._valid_action({"tool": "inconnu", "args": {}}) is None
    assert run._valid_action(None) is None

    first = run._valid_action({"tool": "web_search", "args": {"query": "requete alpha"},
                               "reason": "x"})
    assert first and first["args"]["query"] == "requete alpha"
    run._used_queries.add("requete alpha")
    assert run._valid_action({"tool": "web_search", "args": {"query": "requete alpha"}}) is None

    dns = run._valid_action({"tool": "dns_lookup", "args": {"domain": "example.com"}})
    assert dns and dns["args"]["domain"] == "example.com"
    run._done.add(run._action_key("dns_lookup", {"domain": "example.com"}))
    assert run._valid_action({"tool": "dns_lookup", "args": {"domain": "example.com"}}) is None

    assert run._valid_action({"tool": "ip_lookup", "args": {"ip": "10.0.0.1"}}) is None
    assert run._valid_action({"tool": "read_page",
                              "args": {"url": "http://localhost/x"}}) is None
    assert run._valid_action({"tool": "report", "args": {}})["tool"] == "report"


def test_fallback_action_sequence_and_saturation():
    run = Investigation("achete sur https://shop.example.com ?", llm=None, max_rounds=6)
    run._classify()
    assert run.state["identifiers"]["domain"] == "shop.example.com"
    assert run.state["mission"] in deep_research.MISSIONS

    # plan epuise, sources deja recoltees : on attend la suite infrastructure
    run._queue = []
    run._searches = 5
    run._sources = [{"title": "Avis", "url": "https://reviews.test/x", "domain": "reviews.test",
                     "passages": ["Avis clients detailles sur la boutique."], "tool": ""}]
    seen: list[str] = []
    for _ in range(8):
        action = run._fallback_action()
        if action["tool"] == "report":
            break
        seen.append(action["tool"])
        run._done.add(run._action_key(action["tool"], action["args"]))
        if action["tool"] == "web_search":
            run._used_queries.add(action["args"]["query"])
        if action["tool"] == "read_page":
            run._read_urls.add(web_search._canon_url(action["args"]["url"]))
    assert seen[:4] == ["whois_lookup", "dns_lookup", "tls_lookup", "wayback_lookup"]
    assert "read_page" in seen
    assert run._fallback_action()["tool"] == "report"


# --------------------------------------------------------------------------- #
# Boucle complete
# --------------------------------------------------------------------------- #
def test_investigation_with_llm_drives_tool_loop(monkeypatch):
    monkeypatch.setattr(web_search, "search", make_search())
    monkeypatch.setattr(osint_tools, "run", make_osint_run())

    run = Investigation("Cette boutique en ligne est-elle une arnaque ?",
                        llm=make_llm([TURN_1, TURN_2]), max_rounds=4, budget=120)
    state = run.run()

    assert state["status"] == "done"
    assert state["mission"] == "fraude"
    assert state["mission_label"] == "Fraude / arnaque"
    assert state["plan"] == "llm"
    assert [a["tool"] for a in state["actions"]] == ["web_search", "dns_lookup"]
    assert all(a["ok"] for a in state["actions"])
    titles = [s["title"] for s in state["sources"]]
    assert any(title.startswith("DNS :") for title in titles)
    assert any(title.startswith("Resultat") for title in titles)
    assert state["verdict"] == "Probable"
    assert state["report"] == DOSSIER_MD
    assert state["notes"] and state["entities"] and state["timeline"]
    assert state["unknowns"] == ["Identite du proprietaire"]
    kinds = {e["type"] for e in state["events"]}
    assert {"step", "mission", "brief", "action", "verdict", "done"} <= kinds


def test_investigation_garbage_llm_falls_back_to_heuristic(monkeypatch):
    monkeypatch.setattr(web_search, "search", make_search())
    monkeypatch.setattr(osint_tools, "run", make_osint_run())

    run = Investigation("Cette boutique en ligne est-elle une arnaque ?",
                        llm=make_llm(["pas de json du tout", "encore du texte inutilisable"],
                                     dossier=""),
                        max_rounds=4, budget=120)
    state = run.run()

    assert state["status"] == "done"
    warns = [e for e in state["events"] if e["type"] == "warn"]
    assert any("heuristique" in str(e.get("message", "")) for e in warns)
    tools = [a["tool"] for a in state["actions"]]
    assert "web_search" in tools
    assert any(tool in tools for tool in ("whois_lookup", "dns_lookup"))
    assert state["report"].startswith("# Dossier d'enquête")
    assert "## Verdict" in state["report"]
    assert state["notes"]


def test_investigation_without_llm(monkeypatch):
    monkeypatch.setattr(web_search, "search", make_search())
    monkeypatch.setattr(osint_tools, "run", make_osint_run())

    run = Investigation("explique le protocole HTTP", llm=None, max_rounds=3, budget=60)
    state = run.run()

    assert state["status"] == "done"
    assert state["plan"] == "heuristique"
    assert state["mission"] in deep_research.MISSIONS
    assert state["report"].startswith("# Dossier d'enquête")
    assert "## Sources" in state["report"]
    assert state["sources"] and state["notes"] and state["actions"]
    assert state["verdict"]


def test_investigation_cancel(monkeypatch):
    run = Investigation("question", llm=None)
    run.cancel.set()
    state = run.run()
    assert state["status"] == "cancelled"


def test_investigation_budget_partial_dossier(monkeypatch):
    monkeypatch.setattr(web_search, "search", make_search())
    monkeypatch.setattr(osint_tools, "run", make_osint_run())

    run = Investigation("question d'enquete sur une arnaque", llm=None, max_rounds=4, budget=60)
    original = run._next_after

    def next_then_budget(action, digest_text, source):
        original(action, digest_text, source)
        raise _Stop("budget")

    monkeypatch.setattr(run, "_next_after", next_then_budget)
    state = run.run()

    assert state["status"] == "done"
    assert state["partial"] is True
    assert state["report"].startswith("# Dossier d'enquête")
    assert any(e["type"] == "done" and e.get("partial") for e in state["events"])


def test_mission_argument_overrides_classification(monkeypatch):
    monkeypatch.setattr(web_search, "search", make_search())
    monkeypatch.setattr(osint_tools, "run", make_osint_run())

    run = Investigation("Qui est cette personne ?", llm=None, mission="reseau",
                        max_rounds=2, budget=60)
    state = run.run()
    assert state["mission"] == "reseau"
    assert state["mission_label"] == "Reseau / influence"


# --------------------------------------------------------------------------- #
# Dossier et etat public
# --------------------------------------------------------------------------- #
def test_fallback_dossier_has_all_sections():
    text = deep_research._fallback_dossier(
        "Question ?", "Sujet", "Probable",
        [{"text": "Fait A", "sources": [1], "confirmed": True}],
        [{"title": "Src", "url": "https://s.test/", "domain": "s.test", "date": "2025-01-01"}],
        [{"a": "X", "relation": "travaille chez", "b": "Y"}],
        [{"date": "2024-05-01", "event": "Evenement", "sources": [1]}],
        ["Source A et B se contredisent"], ["Alerte"], ["Inconnu"],
    )
    for heading in ("# Dossier d'enquête", "## Verdict", "## Question initiale",
                    "## Faits établis", "## Chronologie", "## Entités et relations",
                    "## Contradictions", "## Signaux d'alerte", "## Ce qui reste inconnu",
                    "## Sources"):
        assert heading in text, heading
    assert deep_research.extract_verdict(text) == "Probable"
    assert deep_research.has_verdict_section(text)
    assert "https://s.test/" in text
    assert "confiance : élevée" in text


def test_public_state_truncates_actions_and_notes():
    state = {
        "notes": [{"text": "x" * 500, "sources": [1]}],
        "actions": [{"n": 1, "tool": "web_search", "reason": "r" * 400, "summary": "s" * 500}],
        "events": [{"type": "action"}],
        "report": "dossier",
    }
    public = deep_research.public_state(state)
    assert len(public["notes"][0]["text"]) <= 400
    assert len(public["actions"][0]["reason"]) <= 180
    assert len(public["actions"][0]["summary"]) <= 240
    assert public["events"] and public["report"] == "dossier"


# --------------------------------------------------------------------------- #
# Robustesse du petit modele : sujet deforme, elements finaux manquants
# --------------------------------------------------------------------------- #
def test_repair_subject_keeps_canonical_identifier():
    assert deep_research.repair_subject("exemple.com", "example.com") == "example.com"
    assert deep_research.repair_subject("exemple", "example.com") == "example.com"
    # un libelle legitime ou un sujet different ne sont pas touches
    assert deep_research.repair_subject("Boutique Shop-Example",
                                        "shop-example.com") == "Boutique Shop-Example"
    assert deep_research.repair_subject("la photo du 12 mars",
                                        "twitter.com") == "la photo du 12 mars"
    assert deep_research.repair_subject("", "example.com") == ""  # repli par _classify
    assert deep_research.repair_subject("sujet", "") == "sujet"


def test_classify_recovers_garbled_subject_and_queries():
    garbled = json.dumps({
        "mission": "site",
        "subject": "exemple.com",
        "question": "exemple",
        "queries": ["exemple.com infrastructure", "exemple archives anciennes"],
        "identifiers": {},
        "success": "2 sources independantes",
    })
    query = "Analyse le domaine example.com : qui le detient ?"
    run = Investigation(query, llm=make_llm([], mission=garbled))
    run._classify()
    assert run.state["subject"] == "example.com"
    assert run.state["question"] == query  # reformulation hors sujet : ignoree
    assert run._queue[0] == "example.com infrastructure"
    assert run._queue[1] == "example.com archives anciennes"
    assert all("example.com" in q for q in run._queue[2:])  # graines du plan


def test_complete_dossier_fills_truncated_sections():
    truncated = "\n".join([
        "# Dossier d'enquête : example.com", "",
        "## Verdict  ", "", "**Confirmé**", "",
        "## Question initiale", "", "Analyse le domaine example.com", "",
        "## Faits établis", "", "- Domaine ancien — sources [1] — confiance : moyenne",
    ])
    full = "\n".join([
        "# Dossier d'enquete : example.com", "",
        "## Verdict", "", "**Confirmé**", "",
        "## Question initiale", "", "Analyse le domaine example.com", "",
        "## Faits établis", "", "- Domaine ancien — sources [1]", "",
        "## Chronologie", "", "- 1995-08-14 — enregistrement — sources [2]", "",
        "## Entités et relations", "", "- example.com — heberge par — IANA", "",
        "## Contradictions", "", "- Aucune contradiction nette.", "",
        "## Signaux d'alerte", "", "- Aucun signal d'alerte particulier.", "",
        "## Ce qui reste inconnu", "", "- Identite du proprietaire reel.", "",
        "## Sources", "", "1. WHOIS — https://rdap.org/domain/example.com",
    ])
    out = deep_research.complete_dossier(truncated, full)
    for heading in ("## Chronologie", "## Entités et relations", "## Contradictions",
                    "## Signaux d'alerte", "## Ce qui reste inconnu", "## Sources"):
        assert heading in out, heading
    assert out.count("## Verdict") == 1  # pas de doublon
    # un dossier deja complet n'est pas touche
    assert deep_research.complete_dossier(full, full) == full
    assert deep_research.complete_dossier("", full) == full


def test_final_extract_fills_missing_elements():
    run = Investigation("question d'enquete", llm=None)
    run._notes = [{"text": "Domaine cree en 2024, aucune plainte publique.",
                   "sources": [1], "type": "fait", "round": 1,
                   "confidence": "moyenne", "confirmed": False}]
    run._sources = [{"title": "Avis", "url": "https://s.test/x", "domain": "s.test",
                     "date": "2024-05-01", "passages": ["avis detailles"]}]
    payload = json.dumps({
        "verdict": "probable",
        "entities": [{"a": "example.com", "relation": "appartient a", "b": "IANA"}],
        "timeline": [{"date": "1995-08-14", "event": "enregistrement du domaine",
                      "source": 1}],
        "warnings": ["registre masque"],
    })
    calls: list[str] = []
    run.llm = lambda prompt, timeout: calls.append(prompt) or payload

    run._final_extract()
    assert len(calls) == 1
    assert run.state["verdict"] == "Probable"
    assert run._entities[0]["a"] == "example.com"
    assert run._timeline[0]["date"] == "1995-08-14"
    assert run._warnings == ["registre masque"]

    run._final_extract()  # elements complets : aucun nouvel appel
    assert len(calls) == 1
