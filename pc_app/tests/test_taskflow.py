"""Tests de l'orchestrateur de taches (taskflow).

Hernetiques : aucun reseau, aucun modele reel. Le LLM est simule par une
fonction qui repond selon l'etape (plan / execution / revision / synthese).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import taskflow
from taskflow import TaskFlow
from deep_research import _Stop


def make_llm(plan=None, exec_text="Resultat de la sous-tache.", revise=None,
             final="# Synthese finale\n\nTout est fait."):
    """LLM simule : repond selon l'etape detectee dans le prompt."""
    revise_calls = {"n": 0}

    def llm(prompt, timeout):
        if "orchestrateur" in prompt:
            return plan if plan is not None else ""
        if "Redige la synthese" in prompt:
            return final
        if "Tu orchestres" in prompt:
            revise_calls["n"] += 1
            if revise is None:
                return '{"note": "ok", "ajouter": [], "ignorer": []}'
            if callable(revise):
                return revise(revise_calls["n"])
            return revise
        return exec_text

    return llm


def make_web(hits=2):
    def web(query):
        return {
            "query": query,
            "sources": [
                {
                    "title": f"Doc {i}",
                    "url": f"https://a.test/{i}",
                    "domain": "a.test",
                    "text": f"Extrait utile numero {i} sur le sujet.",
                }
                for i in range(1, hits + 1)
            ],
            "errors": [],
        }

    return web


# --------------------------------------------------------------------------- #
# Plan : repli direct sans modele, decomposition par le modele
# --------------------------------------------------------------------------- #
def test_taskflow_direct_fallback_without_llm():
    run = TaskFlow("Resume la situation en deux lignes.", llm=None)
    state = run.run()
    assert state["status"] == "done"
    assert state["mode"] == "direct"
    assert len(state["tasks"]) == 1
    assert state["tasks"][0]["status"] == "done"
    assert state["report"]
    kinds = {e["type"] for e in state["events"]}
    assert {"step", "plan", "task_start", "task_done", "done"} <= kinds


def test_taskflow_llm_decomposes_and_executes():
    plan = (
        '{"decompose": true, "titre": "Dossier LLM locaux", "objectif": "un dossier complet",'
        ' "taches": ['
        '{"titre": "Lister les acteurs", "detail": "qui publie des modeles", "type": "generer"},'
        '{"titre": "Voir les benchmarks", "detail": "comparatifs recents", "type": "rechercher"}'
        "]}"
    )
    run = TaskFlow(
        "Prepare un dossier sur les LLM locaux",
        llm=make_llm(plan=plan, exec_text="Contenu factuel de la sous-tache.",
                     final="# Dossier\n\n## Resultat final\n\nSynthese."),
        web=make_web(hits=2),
    )
    state = run.run()
    assert state["status"] == "done"
    assert state["mode"] == "planifie"
    assert state["titre"] == "Dossier LLM locaux"
    assert len(state["tasks"]) == 2
    assert [t["type"] for t in state["tasks"]] == ["generer", "rechercher"]
    assert all(t["status"] == "done" for t in state["tasks"])
    assert state["done_count"] == 2
    assert state["report"] == "# Dossier\n\n## Resultat final\n\nSynthese."
    # la sous-tache "rechercher" a appele le moteur web et dispose de sources
    web_task = state["tasks"][1]
    assert len(web_task["sources"]) == 2
    web_events = [e for e in state["events"] if e["type"] == "web"]
    assert web_events and web_events[0]["sources"] == 2


def test_taskflow_context_feeds_next_task():
    seen = []

    def llm(prompt, timeout):
        if "orchestrateur" in prompt:
            return ('{"decompose": true, "titre": "T", "objectif": "o", "taches": ['
                    '{"titre": "Premiere", "detail": "", "type": "generer"},'
                    '{"titre": "Seconde", "detail": "", "type": "generer"}]}')
        if "Redige la synthese" in prompt:
            seen.append(prompt)
            return "# Synthese"
        if "Tu orchestres" in prompt:
            return '{"note": "ok", "ajouter": [], "ignorer": []}'
        seen.append(prompt)
        return "Resultat."

    run = TaskFlow("grande tache", llm=llm)
    run.run()
    exec_prompts = [p for p in seen if "Tu realises" in p]
    # le deuxieme exec connait le resultat du premier
    assert "Premiere" in exec_prompts[1] and "Resultat." in exec_prompts[1]


# --------------------------------------------------------------------------- #
# Plan vivant : ajout / abandon de sous-taches
# --------------------------------------------------------------------------- #
def test_taskflow_revise_adds_task():
    plan = ('{"decompose": true, "titre": "T", "objectif": "o", "taches": ['
            '{"titre": "Sous-tache initiale", "detail": "", "type": "generer"}]}')

    def revise(call):
        if call == 1:
            return '{"note": "il manque une etape", "ajouter": ["Verifier les chiffres"], "ignorer": []}'
        return '{"note": "ok", "ajouter": [], "ignorer": []}'

    run = TaskFlow("grande tache", llm=make_llm(plan=plan, revise=revise))
    state = run.run()
    assert state["status"] == "done"
    assert len(state["tasks"]) == 2
    assert state["tasks"][1]["title"] == "Verifier les chiffres"
    assert state["done_count"] == 2
    revised = [e for e in state["events"] if e["type"] == "revised"]
    assert revised and revised[0]["added"] == 1


def test_taskflow_revise_skips_task():
    plan = ('{"decompose": true, "titre": "T", "objectif": "o", "taches": ['
            '{"titre": "Utile", "detail": "", "type": "generer"},'
            '{"titre": "Piste inutile", "detail": "", "type": "generer"}]}')

    def revise(call):
        if call == 1:
            return '{"note": "piste inutile", "ajouter": [], "ignorer": [2]}'
        return '{"note": "ok", "ajouter": [], "ignorer": []}'

    run = TaskFlow("grande tache", llm=make_llm(plan=plan, revise=revise))
    state = run.run()
    assert state["tasks"][1]["status"] == "skip"
    assert state["done_count"] == 1
    assert len([e for e in state["events"] if e["type"] == "revised" and e.get("skipped")]) == 1


def test_taskflow_respects_max_tasks():
    many = ",".join(f'{{"titre": "Tache {i}", "detail": "", "type": "generer"}}' for i in range(1, 8))
    plan = '{"decompose": true, "titre": "T", "objectif": "o", "taches": [' + many + "]}"

    def revise(call):
        return '{"note": "", "ajouter": ["Encore une"], "ignorer": []}'

    run = TaskFlow("grande tache", llm=make_llm(plan=plan, revise=revise), max_tasks=3)
    state = run.run()
    assert len(state["tasks"]) <= 3


# --------------------------------------------------------------------------- #
# Arret : annulation et budget epuise
# --------------------------------------------------------------------------- #
def test_taskflow_cancel():
    run = TaskFlow("grande tache", llm=None)
    run.cancel.set()
    state = run.run()
    assert state["status"] == "cancelled"


def test_taskflow_budget_partial_report():
    plan = ('{"decompose": true, "titre": "T", "objectif": "o", "taches": ['
            '{"titre": "Premiere", "detail": "", "type": "generer"},'
            '{"titre": "Seconde", "detail": "", "type": "generer"}]}')
    run = TaskFlow("grande tache", llm=make_llm(plan=plan), budget=60)
    original = run._execute
    calls = {"n": 0}

    def wrapped(task, index, total):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise _Stop("budget")
        return original(task, index, total)

    run._execute = wrapped
    state = run.run()
    assert state["status"] == "done"
    assert state["partial"] is True
    assert state["done_count"] == 1
    assert state["report"]
    assert any(e["type"] == "done" and e.get("partial") for e in state["events"])


def test_taskflow_public_state_truncates_results():
    run = TaskFlow("grande tache", llm=None)
    run.tasks = [{"id": 1, "title": "T", "detail": "", "type": "generer", "status": "done",
                  "result": "x" * 5000}]
    state = taskflow.public_state(run.snapshot())
    assert len(state["tasks"][0]["result"]) == 600
