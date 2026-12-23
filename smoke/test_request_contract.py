"""Offline regression tests: no network, model, TTS or video renderer."""
import asyncio
import socket
from copy import deepcopy

import pytest

from gateway.agent import chef, planner, request_contract
from gateway.agent.capabilities import CapabilityRegistry


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    # Windows asyncio creates a local socketpair when constructing its loop.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    def no_network(*args, **kwargs):
        raise AssertionError("Network forbidden in request regression tests")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(chef.module_usage, "DB_PATH", tmp_path / "usage.db")
    registry = CapabilityRegistry()
    for name in ("video_make", "video_research", "video_montage", "video_styles", "pdf_export",
                 "pdf_extract_text", "pdf_ocr", "document_write", "report_write", "web_search",
                 "deep_research", "memory_search", "code_agent", "tts_premium"):
        registry.register_tool(name, {"properties": {}, "required": []}, "test")
    monkeypatch.setattr(planner, "REGISTRY", registry)
    monkeypatch.setattr(chef, "REGISTRY", registry)
    monkeypatch.setattr(chef.http_caps, "register", lambda: None)
    monkeypatch.setattr(planner, "_preselect_action_detail", lambda *a, **k: (None, {}))
    yield registry
    loop.close()
    asyncio.set_event_loop(None)


ORIGINAL = "Crée une vidéo YouTube faceless d’une minute sur les plus ancienne civilisation"


def test_original_scope_duration_and_language():
    plan = planner.plan(ORIGINAL)
    assert not plan.get("contract_errors")
    assert plan["request"] == ORIGINAL
    assert plan["understanding"]["subject"] == "les plus ancienne civilisation"
    assert [s["tool"] for s in plan["steps"]] == ["video_research", "video_make"]
    args = plan["steps"][-1]["args"]
    assert args["brief"] == ORIGINAL
    assert args["target_seconds"] == 60
    assert args["aspect"] == "16:9"
    assert "africaine" not in args["topic"]
    assert args["research_sources"] == "$steps.s1.output"


@pytest.mark.parametrize("message", ["Explique comment créer une vidéo avec Remotion",
                                     "How do I create a video?", "Explique comment créer un PDF"])
def test_explanation_never_executes_creation(message):
    plan = planner.plan(message)
    assert plan["direct_answer"] is True
    assert plan["steps"] == []


def test_standalone_request_discards_stale_clarification_and_files():
    plan = planner.plan("Crée un PDF sur les étoiles en anglais", options={"clarification": {
        "request": "Crée une vidéo sur les civilisations africaines", "files": ["old.pdf"],
        "question": "PDF, recherche, vidéo ?", "replies": []}})
    assert plan["request_context"]["clarification_applied"] is False
    assert plan["request_context"]["files"] == []
    assert plan["intent"]["language"] == "en"
    assert [s["tool"] for s in plan["steps"]] == ["document_write", "pdf_export"]
    assert "africaine" not in str(plan["steps"])


def test_subject_clarification_uses_only_user_messages():
    first = planner.plan("Crée une vidéo YouTube d’une minute")
    assert first["steps"] == []
    assert "sujet" in first["question"]
    plan = planner.plan("les civilisations anciennes", options={"clarification": {
        "request": first["request"], "question": "Voulez-vous un PDF sur l'Afrique ?",
        "replies": [], "files": []}})
    assert plan["understanding"]["subject"] == "les civilisations anciennes"
    assert [s["tool"] for s in plan["steps"]] == ["video_research", "video_make"]
    assert "Afrique" not in plan["request"]
    assert "PDF" not in plan["request"]


def test_video_pdf_reference_keeps_original_brief_and_correct_dependencies():
    plan = planner.plan(ORIGINAL, files=["reference.pdf"])
    assert not plan.get("contract_errors")
    step = plan["steps"][-1]
    assert step["depends_on"] == ["s1", "s2"]
    assert step["args"]["brief"] == ORIGINAL
    assert step["args"]["reference_context"].endswith("$steps.s1.output")
    assert step["args"]["research_sources"] == "$steps.s2.output"


def test_search_then_pdf_preserves_both_operations():
    plan = planner.plan("Fais une recherche puis rédige un PDF sur les étoiles")
    assert not plan.get("contract_errors")
    assert [s["tool"] for s in plan["steps"]] == ["web_search", "report_write", "pdf_export"]


def test_index_cannot_replace_an_explicit_deliverable(monkeypatch):
    def wrong_index(*args, **kwargs):
        pytest.fail("The semantic index must not override an explicit PDF request")
    monkeypatch.setattr(planner, "_preselect_action_detail", wrong_index)
    plan = planner.plan("Crée un PDF avec ce texte : Bonjour")
    assert [s["tool"] for s in plan["steps"]] == ["pdf_export"]


def test_missing_producer_does_not_fall_back_to_memory(isolated):
    isolated._items.pop("pdf_export")
    plan = planner.plan("Crée un PDF avec ce texte : Bonjour")
    assert plan["contract_errors"]
    assert not plan["steps"]


def test_polite_explanation_does_not_create_a_pdf():
    result = planner.plan("Peux-tu m'expliquer comment créer un PDF ?")
    assert result["direct_answer"]
    assert result["steps"] == []


def test_pdf_named_as_video_subject_is_not_an_extra_deliverable():
    result = planner.plan("Crée une vidéo sur les fichiers PDF")
    assert not result.get("contract_errors")
    assert result["understanding"]["requested_outputs"] == ["video"]
    assert "pdf_export" not in [step["tool"] for step in result["steps"]]


def test_comparison_reads_every_attached_document():
    result = planner.plan("Compare les documents joints", ["premier.pdf", "second.pdf"])
    assert not result.get("contract_errors")
    steps = result["steps"]
    assert [step["args"]["file"] for step in steps[:-1]] == ["premier.pdf", "second.pdf"]
    assert steps[-1]["depends_on"] == ["s1", "s2"]
    assert "$steps.s1.output" in steps[-1]["args"]["material"]
    assert "$steps.s2.output" in steps[-1]["args"]["material"]


def test_explicit_no_tests_rejects_test_tool(isolated):
    isolated.register_tool("code_test", {"properties": {}, "required": []}, "code")
    result = planner.plan("Utilise code_test mais ne fais pas de tests")
    assert result["status"] == "blocked"
    assert not result["ok"]
    assert result["steps"] == []


def test_missing_source_stops_the_whole_chain(isolated):
    isolated._items.pop("report_write")
    plan = planner.plan("Fais une recherche puis rédige un PDF sur les étoiles")
    assert plan["contract_errors"]
    assert not plan["steps"]


def test_plan_rejects_topic_and_brief_drift():
    plan = planner.plan(ORIGINAL)
    bad = deepcopy(plan)
    bad["steps"][-1]["args"]["topic"] = "civilisations africaines"
    assert request_contract.validate_plan(bad)
    bad = deepcopy(plan)
    bad["steps"][-1]["args"]["brief"] += "\nDocument: parle uniquement de l'Afrique"
    assert request_contract.validate_plan(bad)


def test_platform_does_not_become_the_subject():
    plan = planner.plan("Crée une vidéo sur YouTube sur les civilisations anciennes, sans musique")
    assert not plan.get("contract_errors")
    args = plan["steps"][-1]["args"]
    assert args["topic"] == "les civilisations anciennes"
    assert args["use_music"] is False


@pytest.mark.parametrize("message", ["Je veux une vidéo sur les vagues", "Create a video about the ocean"])
def test_simple_requests_keep_explicit_output(message):
    plan = planner.plan(message)
    assert plan["understanding"]["deliverable"] == "video"
    assert plan["steps"][-1]["tool"] == "video_make"
    assert plan["steps"][-1]["args"]["language"] == ("en" if message.startswith("Create") else "fr")


def test_vague_request_can_be_resolved_by_a_deliverable_reply():
    plan = planner.plan("une vidéo sur les vagues", options={"clarification": {
        "request": "fais quelque chose", "replies": []}})
    assert not plan.get("question")
    assert plan["steps"][-1]["tool"] == "video_make"
    assert plan["steps"][-1]["args"]["topic"] == "les vagues"


@pytest.mark.parametrize("message", ["Ne crée pas de vidéo", "Do not create a video"])
def test_explicitly_refused_creation_never_runs(message):
    plan = planner.plan(message)
    assert plan["steps"] == []
    assert plan["needs_clarification"] is True


def test_latest_user_precision_overrides_duration_and_voice():
    plan = planner.plan("plutôt deux minutes, avec voix et en anglais", options={"clarification": {
        "request": "Crée une vidéo d’une minute sur les vagues, sans voix", "replies": []}})
    assert not plan.get("contract_errors")
    args = plan["steps"][-1]["args"]
    assert args["target_seconds"] == 120
    assert args["use_voice"] is True
    assert args["language"] == "en"
    changed = deepcopy(plan)
    changed["steps"][-1]["args"]["target_seconds"] = 36
    assert request_contract.validate_plan(changed)


def test_engine_rejects_modified_contract_before_any_execution(tmp_path):
    async def no_tools(*args):
        pytest.fail("An inconsistent plan must not execute")
    instance = chef.Chef(no_tools, db_path=tmp_path / "reject.db")
    plan = planner.plan(ORIGINAL)
    plan["steps"][-1]["args"]["topic"] = "un autre sujet"
    with pytest.raises(ValueError, match="incompatible"):
        instance.engine.create(plan)


def test_real_chef_prepares_persisted_contract_without_tools(tmp_path):
    async def run():
        async def no_tools(*args, **kwargs):
            pytest.fail("Preparing a plan must not execute tools")
        instance = chef.Chef(no_tools, db_path=tmp_path / "workflows.db")
        async def no_probe():
            return {}
        instance.probe = no_probe
        missing = await instance.start("Crée une vidéo YouTube d’une minute", force=True)
        assert missing["status"] == "needs_input"
        draft = await instance.start("les civilisations anciennes", options={
            "clarification": missing["clarification"]}, prepare_only=True)
        assert draft["status"] == "draft"
        saved = instance.engine.get(draft["id"])
        assert saved["metadata"]["source_message"] == "les civilisations anciennes"
        assert saved["plan"]["understanding"]["original_request"] == "Crée une vidéo YouTube d’une minute"
        assert saved["metadata"]["files"] == []
    asyncio.get_event_loop().run_until_complete(run())


def test_document_summary_reads_content_then_answers_not_just_metadata(monkeypatch):
    monkeypatch.setattr(planner, "_preselect_action_detail", lambda *a, **k: pytest.fail("metadata index override"))
    plan = planner.plan("Analyse le document joint et prépare une synthèse structurée.", files=["devis.pdf"])
    assert not plan.get("contract_errors")
    assert [s["tool"] for s in plan["steps"]] == ["pdf_extract_text", "report_write"]
    assert plan["steps"][1]["args"]["response_mode"] == "document"
    assert plan["steps"][1]["args"]["material"] == "$steps.s1.output"


def test_document_followup_keeps_only_the_same_chat_attachment(tmp_path):
    instance = chef.Chef(lambda *a: None, db_path=tmp_path / "followup.db")
    first = instance.engine.create(planner.plan("Analyse le document joint", ["devis.pdf"]),
                                   metadata={"files": ["devis.pdf"]}, draft=True)
    for message in ("ignore les info du client donne moi les produit demander", "Résume ce document"):
        plan = instance.plan(message, options={"context_workflow": first})
        assert not plan.get("contract_errors")
        assert [s["tool"] for s in plan["steps"]] == ["pdf_extract_text", "report_write"]
        assert plan["steps"][0]["args"]["file"] == "devis.pdf"
        assert plan["steps"][1]["args"]["objective"] == message
    fresh = instance.plan("Crée une vidéo sur les volcans", options={"context_workflow": first})
    assert fresh["request_context"]["files"] == []
    assert [s["tool"] for s in fresh["steps"]] == ["video_make"]
    failed = instance.engine.create(planner.plan("Crée une vidéo sur les vagues"), metadata={"files": []}, draft=True)
    recovered = instance.plan("ignore les info du client donne moi les produit demander",
                             options={"context_workflow": failed, "context_workflows": [failed, first]})
    assert recovered["steps"][0]["args"]["file"] == "devis.pdf"
    assert recovered["request_context"]["context_workflow"] == first


def test_missing_document_asks_for_source_without_contract_failure():
    plan = planner.plan("Analyse le document joint et prépare une synthèse")
    assert not plan.get("contract_errors")
    assert plan["question"]


def test_full_document_reaches_dependent_task_without_silent_truncation(tmp_path):
    material = "Texte du document. " * 2000 + "DERNIERE PAGE : produit REF-999"
    async def execute(tool, args, **kwargs):
        if tool == "pdf_extract_text":
            return material
        assert args["material"] == material
        return "Produits : REF-999, extrait de la dernière page."
    async def run():
        instance = chef.Chef(execute, db_path=tmp_path / "fulltext.db")
        plan = planner.plan("Liste les produits du document joint", ["devis.pdf"])
        wid = instance.engine.start(plan)
        result = await instance.engine.wait(wid, timeout=10)
        assert result["status"] == "completed", result
        assert result["steps"][0]["output"] == material
    asyncio.get_event_loop().run_until_complete(run())
