"""Offline tests for video_cashcow : no network, no LLM, no MP4 render.

Couvre le découpage en chapitres (≤180 s), la détection de structure, le
découpage d'un script fourni, les bornes de mots, la fusion SRT, les refus
explicites (<180 s, >3600 s) et le routage du planificateur.
"""
import asyncio
import socket

import pytest

from gateway.agent import planner, video_cashcow, video_pro_tools
from gateway.agent.capabilities import CapabilityRegistry
from gateway.agent.video_evidence import requested_seconds


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    # Windows asyncio crée un socketpair local à la construction d'une boucle :
    # la boucle est donc créée AVANT le blocage réseau, puis utilisée par les
    # tests asynchrones (asyncio.run en créerait une autre).
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def no_network(*args, **kwargs):
        raise AssertionError("Network forbidden in cashcow tests")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    registry = CapabilityRegistry()
    for name in ("video_cashcow", "video_make", "video_research", "video_pipeline",
                 "video_produce", "video_montage", "video_styles", "video_faceless",
                 "pdf_extract_text", "web_search", "document_write", "report_write"):
        registry.register_tool(name, {"properties": {}, "required": []}, "test")
    monkeypatch.setattr(planner, "REGISTRY", registry)
    monkeypatch.setattr(planner, "_preselect_action_detail", lambda *a, **k: (None, {}))
    yield loop
    loop.close()
    asyncio.set_event_loop(None)


# --------------------------------------------------------------------- registre

def test_schema_is_handled_by_video_pro_tools():
    assert "video_cashcow" in video_pro_tools.HANDLED
    schema = next(s for s in video_pro_tools.SCHEMAS
                  if s["function"]["name"] == "video_cashcow")
    props = schema["function"]["parameters"]["properties"]
    assert "target_seconds" not in props or props["target_seconds"]["type"] == "number"
    assert props["structure"]["enum"] == ["auto", "top10", "actualite", "faits",
                                          "histoire", "documentaire"]
    assert "publish" not in props  # jamais de publication automatique


# ------------------------------------------------------------------ chapitres

def test_plan_chapters_respects_studio_ceiling():
    assert video_cashcow.plan_chapters(600) == [150.0] * 4
    assert video_cashcow.plan_chapters(180) == [180.0]
    for target in (181, 300, 600, 900, 1800, 3590, 3600):
        chapters = video_cashcow.plan_chapters(target)
        assert 1 <= len(chapters) <= video_cashcow.MAX_CHAPTERS
        assert max(chapters) <= video_cashcow.CHAPTER_MAX
        assert abs(sum(chapters) - target) < 0.5, (target, chapters)


# ---------------------------------------------------------------- structure

def test_detect_structure():
    assert video_cashcow.detect_structure("top 10 des animaux dangereux") == "top10"
    assert video_cashcow.detect_structure("revue de l'actualité du jour") == "actualite"
    assert video_cashcow.detect_structure("5 faits divers surprenants") == "faits"
    assert video_cashcow.detect_structure("l'histoire de la métallurgie") == "histoire"
    assert video_cashcow.detect_structure("documentaire sur les océans") == "documentaire"
    assert video_cashcow.detect_structure("sujet au hasard sans signal") == "documentaire"


def test_trigger_matches_planner_normalization():
    norm = planner.normalize
    assert video_cashcow.TRIGGER_RE.search(norm("Fais un top 10 des animaux"))
    assert video_cashcow.TRIGGER_RE.search(norm("Une vidéo d'actualité sur le marché"))
    assert video_cashcow.TRIGGER_RE.search(norm("un documentaire sur les océans"))
    assert video_cashcow.TRIGGER_RE.search(norm("classement des meilleures villes 10"))
    assert not video_cashcow.TRIGGER_RE.search(norm("Fais une vidéo sur le café"))
    assert not video_cashcow.TRIGGER_RE.search(norm("make a short video about coffee"))


# ------------------------------------------------------------------ script

def test_split_script_covers_every_paragraph():
    durations = [150.0, 150.0]
    script = "\n\n".join(
        f"Paragraphe {i}. " + "contenu factuel. " * 45 for i in range(4))
    blocks = video_cashcow.split_script(script, durations)
    assert len(blocks) == 2
    assert all(b.strip() for b in blocks)
    joined = " ".join(blocks)
    for i in range(4):
        assert f"Paragraphe {i}." in joined


def test_split_script_single_paragraph_uses_sentences():
    blocks = video_cashcow.split_script("Première phrase. Deuxième phrase. Troisième phrase.",
                                        [150.0])
    assert len(blocks) == 1
    assert "Première phrase." in blocks[0]


def test_script_problems_word_bounds():
    budget_words = int(150.0 * video_cashcow.WORDS_PER_SECOND)  # 375
    ok = {"narration": "mot " * int(budget_words * 0.8)}
    assert video_cashcow.script_problems([ok], [150.0]) == ""
    short = video_cashcow.script_problems([{"narration": "trop court"}], [150.0])
    assert "mots" in short
    too_long = video_cashcow.script_problems([{"narration": "mot " * (budget_words * 3)}],
                                             [150.0])
    assert "maximum" in too_long
    assert video_cashcow.script_problems([{"narration": ""}], [150.0])
    assert video_cashcow.script_problems([ok], [150.0, 150.0])  # nombre différent


def test_requested_seconds_reads_hours():
    assert requested_seconds("une vidéo d'une heure sur les océans") == 3600
    assert requested_seconds("vidéo de 2 heures sur le café") == 7200
    assert requested_seconds("Fais une vidéo de 10 minutes sur le café") == 600
    assert requested_seconds("Fais un top 10 des animaux") is None


# ---------------------------------------------------------------------- SRT

def test_merge_subtitles_offsets_and_numbering():
    srt1 = "1\n00:00:00,000 --> 00:00:02,000\nBonjour tout le monde\n"
    srt2 = "1\n00:00:00,500 --> 00:00:01,500\nSuite du chapitre\n"
    merged = video_cashcow.merge_subtitles([(0.0, srt1), (150.0, srt2)])
    assert "1\n00:00:00,000 --> 00:00:02,000\nBonjour tout le monde" in merged
    assert "2\n00:02:30,500 --> 00:02:31,500\nSuite du chapitre" in merged
    assert merged.count("-->") == 2


def test_merge_subtitles_empty_input():
    assert video_cashcow.merge_subtitles([]) == ""
    assert video_cashcow.merge_subtitles([(0.0, "")]) == ""


# --------------------------------------------------------------- refus honnêtes

def test_execute_refuses_short_missing_and_too_long(isolated):
    loop = isolated
    short = loop.run_until_complete(video_cashcow.execute(
        {"topic": "le café", "target_seconds": 60}))
    assert short.startswith("Erreur:") and "video_make" in short
    missing = loop.run_until_complete(video_cashcow.execute({}))
    assert missing.startswith("Erreur:")
    too_long = loop.run_until_complete(video_cashcow.execute(
        {"topic": "le café", "target_seconds": 4000}))
    assert too_long.startswith("Erreur:") and "3600" in too_long
    bad_structure = loop.run_until_complete(video_cashcow.execute(
        {"topic": "le café", "structure": "vlog"}))
    assert bad_structure.startswith("Erreur:")


# ------------------------------------------------------------- planificateur

def test_planner_routes_explicit_long_duration_to_cashcow():
    plan = planner.plan("Fais une vidéo de 10 minutes sur la culture du café")
    assert not plan.get("contract_errors"), plan.get("contract_errors")
    assert plan["steps"][-1]["tool"] == "video_cashcow"
    args = plan["steps"][-1]["args"]
    assert args["target_seconds"] == 600
    assert args["structure"] in video_cashcow.STRUCTURES
    assert args["language"] == "fr"


def test_planner_routes_trigger_without_duration_to_cashcow():
    plan = planner.plan("Fais une vidéo top 10 sur les animaux les plus dangereux")
    assert not plan.get("contract_errors"), plan.get("contract_errors")
    assert plan["steps"][-1]["tool"] == "video_cashcow"
    assert "target_seconds" not in plan["steps"][-1]["args"]  # défaut 600 dans le module


def test_planner_keeps_short_requests_on_video_make():
    plan = planner.plan("Fais une vidéo de 30 secondes sur le café")
    assert plan["steps"][-1]["tool"] == "video_make"
    assert plan["steps"][-1]["args"]["target_seconds"] == 30


def test_planner_ignores_trigger_for_short_format():
    plan = planner.plan("Fais une vidéo TikTok top 10 sur le café")
    assert plan["steps"][-1]["tool"] != "video_cashcow"


def test_planner_falls_back_when_cashcow_absent(monkeypatch):
    registry = CapabilityRegistry()
    for name in ("video_make", "video_research"):
        registry.register_tool(name, {"properties": {}, "required": []}, "test")
    monkeypatch.setattr(planner, "REGISTRY", registry)
    plan = planner.plan("Fais une vidéo de 10 minutes sur la culture du café")
    assert plan["steps"][-1]["tool"] == "video_make"
