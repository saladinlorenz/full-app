"""Smoke tests (<=15, <2 min) : les garde-fous qui ne doivent jamais casser.

Chaque test est isolé : bases temporaires, aucun envoi réel, aucune identité
réelle modifiée. Lancer : python -m pytest smoke -q
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def gateway_url() -> str:
    return "http://127.0.0.1:8000"


@pytest.fixture()
def workdir():
    base = ROOT / "runtime" / "smoke"
    base.mkdir(parents=True, exist_ok=True)
    path = Path(tempfile.mkdtemp(prefix="t-", dir=base))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def ensure_gateway():
    url = gateway_url() + "/healthz"
    try:
        if requests.get(url, timeout=3).status_code == 200:
            yield
            return
    except requests.RequestException:
        pass
    proc = subprocess.Popen([sys.executable, "launcher.py", "start", "--only", "gateway",
                             "--no-supervisor"], cwd=ROOT,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 90
    while time.time() < deadline:
        try:
            if requests.get(url, timeout=2).status_code == 200:
                break
        except requests.RequestException:
            time.sleep(1)
    yield
    # On ne stoppe pas une gateway qui tournait déjà : le test ne possède pas l'état.


def test_01_gateway_health():
    response = requests.get(gateway_url() + "/healthz", timeout=5)
    assert response.status_code == 200
    body = response.json()
    assert body.get("status") == "ok" and body.get("pid")


def test_02_policy_refuses_level3(monkeypatch):
    from gateway.agent import policy_engine
    monkeypatch.setenv("NIVEAU_POLITIQUE", "3")
    autorise, raison = policy_engine.verifier_politique("paiement", canal="smoke")
    assert autorise is False
    assert "Niveau 3" in raison
    # Une action non listée reste possible : le niveau 3 n'est pas un arrêt total.
    autorise, _ = policy_engine.verifier_politique("lecture_fichier", canal="smoke")
    assert autorise is True


def test_03_circuit_breaker_stop_is_persistent(monkeypatch, workdir):
    from gateway.agent import coupe_circuit
    stop = workdir / "stop.txt"
    monkeypatch.setattr(coupe_circuit, "STOP_FILE", stop)
    coupe_circuit.demarrer_moteur()
    assert coupe_circuit.verifier_stop() is False
    coupe_circuit.activer_stop()
    assert stop.exists()
    assert coupe_circuit.verifier_stop() is True
    # Persistant : une seconde lecture ne consomme pas le STOP.
    assert coupe_circuit.verifier_stop() is True
    coupe_circuit.vider_stop()
    assert coupe_circuit.verifier_stop() is False


def test_04_vault_captures_and_masks(monkeypatch, workdir):
    from gateway.agent import vault
    monkeypatch.setattr(vault, "VAULT_DIR", workdir / "vault")
    monkeypatch.setattr(vault, "VAULT_DB", workdir / "vault" / "vault.db")
    secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    masked, refs = vault.capture_text("voici ma cle " + secret, origin="smoke")
    assert refs, "le secret doit être capturé"
    assert secret not in masked
    assert "{{secret:" in masked
    # Aucune valeur en clair dans les métadonnées listées.
    listed = json.dumps(vault.list_secrets(), ensure_ascii=False)
    assert secret not in listed


def test_05_path_traversal_blocked():
    # Le proxy systeme peut ajouter plusieurs secondes sur 127.0.0.1.
    no_proxy = {"http": None, "https": None}
    traversal = requests.get(gateway_url() + "/files/download",
                             params={"path": "../../Windows/win.ini"},
                             timeout=10, proxies=no_proxy)
    assert traversal.status_code == 400
    env = requests.get(gateway_url() + "/files/download", params={"path": ".env"},
                       timeout=10, proxies=no_proxy)
    assert env.status_code == 400


def test_06_sensitive_never_goes_cloud():
    from gateway.agent.roles import RoleClient
    import yaml
    config = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    client = RoleClient(config, free_providers_path=ROOT / "freellmapi" / "free_providers.yaml")
    status, body, error = asyncio.run(client.chat_cloud_only(
        {"messages": [{"role": "user", "content": "x"}], "_sensitive": True}))
    assert status == 0 and body == {}
    assert "sensible" in error.lower()


def test_07_rag_index_and_hybrid_search(workdir):
    from gateway import rag_daemon
    source = workdir / "notes"
    source.mkdir()
    token = "CANARI-RAG-7f3a91"
    (source / "note.md").write_text(
        "# Procedure\n\nLe mot canonique est " + token + ".\n\n"
        "La politique de suppression exige une sauvegarde avant toute suppression.",
        encoding="utf-8")
    config = {"rag": {"db_path": str(workdir / "index.db"), "sources": [str(source)],
                      "chunk_chars": 400, "overlap_chars": 50,
                      "embedding_model": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"}}
    index = rag_daemon.RagIndex(config)
    counts = index.scan()
    assert counts["indexed"] == 1 and counts["chunks"] >= 1
    results = index.search("politique de suppression", limit=5)
    assert results, "la recherche doit renvoyer au moins un résultat"
    assert any(token in item["text"] for item in results)
    assert all({"path", "origin", "confidence", "score"} <= set(item) for item in results)


def test_08_identity_red_lines_cannot_be_removed():
    from gateway.agent import id_identite
    current = id_identite.lire()
    assert current is not None, "identité absente"
    identity = dict(current)
    identity["lignes_rouges"] = []
    errors = id_identite.valider_lignes_rouges(identity)
    assert errors, "retirer toutes les lignes rouges doit être refusé"


def test_09_tool_output_is_never_raw_json():
    """Le chat ne doit jamais afficher un bloc JSON brut (bug constaté 2026-11-28)."""
    from gateway.agent.chef import digest_output
    cas = [
        '{"running": false, "ready": false, "model": "", "pid": null, "engine_port": 8900}',
        'Agent de code (coderr) : {"tool": "run_shell", "args": {"command": "python x.py"}}',
        '{"ok": false, "error": "port 5100 refuse la connexion"}',
    ]
    for brut in cas:
        phrase = digest_output(brut)
        assert "{" not in phrase and "}" not in phrase, f"JSON restant : {phrase}"
        assert phrase.strip(), "digest vide interdit"
    # Une sortie qui EST du code reste du code (ne pas la masquer).
    assert digest_output('print("bonjour")') == 'print("bonjour")'


def test_10_background_snapshot_is_serialisable():
    """GET /agent/background : données réelles, aucun champ inventé."""
    from gateway.agent import background
    etat = background.etat_global(
        workflows=[{"id": "wf_1", "status": "running", "request": "test"}],
        agent={"state": "idle", "running": False, "progress": {}},
        switches={"local": True, "cloud": False}, routing={"mode": "auto"},
        engine={"ready": True, "model": "Qwen.gguf", "slots": 1},
        rag={"documents": 3}, decision={"action": "rien", "raison": "veille"})
    assert etat["state"] == "workflow"
    assert etat["llm"]["degrade"] is True and etat["llm"]["mode"] == "local seul"
    json.dumps(etat, ensure_ascii=False)
    assert "{" not in background.phrase_etat(etat)
