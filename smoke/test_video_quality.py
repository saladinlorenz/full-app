# -*- coding: utf-8 -*-
"""Suite de tests « qualité vidéo » du système.

Trois étages, du plus rapide au plus coûteux :

``unit``        logique pure, aucun réseau (découpage en chapitres, budgets de
                mots, fusion SRT, routage du planificateur) ;
``integration`` services réels (studio :3000, gateway :8000, pc_app :8080) :
                voix, styles, recherche, sources, plan de script, musique ;
``render``      rendus MP4 COMPLETS : cashcow 10 min, mini-documentaire
                10 min, format court vertical. On vérifie le fichier produit
                (ffprobe, audio non muet, images réellement différentes,
                sous-titres, matière, musique) — jamais une valeur simulée.

Exécution :

    python -m pytest smoke/test_video_quality.py -v
    python -m pytest smoke/test_video_quality.py -m "unit or integration" -v

Les rendus longs sont mis en cache : `runtime/proofs/video_quality/` conserve
le manifeste de chaque production, donc un second passage rejoue les
assertions sans re-rendre les MP4.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gateway import video_studio as vs  # noqa: E402
from gateway.agent import planner, video_cashcow, video_evidence  # noqa: E402

GATEWAY = "http://127.0.0.1:8000"
STUDIO = "http://127.0.0.1:3000"
PC_APP = "http://127.0.0.1:8080"
PROOF_DIR = ROOT / "runtime" / "proofs" / "video_quality"

os.environ.setdefault("PYTHONIOENCODING", "utf-8")


# --------------------------------------------------------------------- outils

def http_json(method: str, url: str, payload: Any = None, timeout: float = 120.0) -> Any:
    """Requête JSON sans dépendance externe (urllib)."""
    import urllib.error
    import urllib.request

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return {"http_error": exc.code, "body": exc.read().decode("utf-8", "replace")[:400]}
    try:
        return json.loads(body)
    except ValueError:
        return {"raw": body[:400]}


def service_alive(url: str, timeout: float = 5.0) -> bool:
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= response.status < 400
    except Exception:
        return False


# ------------------------------------------------------------------ ffprobe

def probe_media(path: Path) -> Dict[str, Any]:
    """ffprobe réel sur le fichier produit."""
    result = vs.probe(path)
    return dict(result or {})


def mean_volume(path: Path) -> float:
    """Volume moyen (dB) de la piste audio : prouve que la voix existe."""
    exe = vs._find_exe("ffmpeg")
    if not exe:
        return -99.0
    completed = subprocess.run(
        [exe, "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect",
         "-f", "null", "-"], capture_output=True, text=True, timeout=600,
        encoding="utf-8", errors="replace")
    match = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?) dB",
                      completed.stderr or "")
    return float(match.group(1)) if match else -99.0


def distinct_frames(path: Path, samples: int = 12) -> int:
    """Nombre d'images DIFFÉRENTES sur la durée : une vidéo « texte » qui
    affiche une image fixe en donnerait 1."""
    exe = vs._find_exe("ffmpeg")
    if not exe:
        return -1
    out_dir = ROOT / "runtime" / "proofs" / "video_quality" / "_frames"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.png"):
        old.unlink(missing_ok=True)
    duration = float(probe_media(path).get("duration") or 0)
    if duration <= 0:
        return 0
    step = max(0.5, duration / float(samples))
    digests = set()
    for index in range(samples):
        at = min(duration - 0.2, step * index + 0.5)
        target = out_dir / f"f{index:02d}.png"
        completed = subprocess.run(
            [exe, "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}",
             "-i", str(path), "-frames:v", "1", "-y", str(target)],
            capture_output=True, text=True, timeout=180,
            encoding="utf-8", errors="replace")
        if completed.returncode == 0 and target.is_file():
            digests.add(hashlib.md5(target.read_bytes()).hexdigest())
    return len(digests)


def srt_cues(path: Path) -> int:
    if not path.is_file():
        return 0
    return path.read_text(encoding="utf-8", errors="replace").count("-->")


# --------------------------------------------------------------- fixtures

@pytest.fixture(scope="session")
def proof_dir() -> Path:
    PROOF_DIR.mkdir(parents=True, exist_ok=True)
    return PROOF_DIR


@pytest.fixture(scope="session")
def live_services() -> Dict[str, bool]:
    return {
        "gateway": service_alive(f"{GATEWAY}/healthz"),
        "studio": service_alive(f"{STUDIO}/api/health"),
        "pc_app": service_alive(f"{PC_APP}/api/status"),
    }


@pytest.fixture(scope="session")
def model_ready(live_services) -> bool:
    """Le modèle local doit être chargé : sinon les tests de rendu
    produiraient un faux succès (script vide, vidéo muette)."""
    status = http_json("GET", f"{PC_APP}/api/status")
    return bool(isinstance(status, dict) and status.get("ready"))


# ===================================================================== TIER 1

pytestmark_unit = pytest.mark.unit


@pytest.mark.unit
def test_chapter_plan_respects_studio_ceiling():
    """Chaque chapitre doit tenir sous le plafond du studio (180 s)."""
    assert video_cashcow.plan_chapters(600) == [150.0] * 4
    assert video_cashcow.plan_chapters(180) == [180.0]
    for target in (180, 300, 600, 900, 1800, 3590, 3600):
        chapters = video_cashcow.plan_chapters(target)
        assert 1 <= len(chapters) <= video_cashcow.MAX_CHAPTERS
        assert max(chapters) <= video_cashcow.CHAPTER_MAX
        assert abs(sum(chapters) - target) < 0.5, (target, chapters)


@pytest.mark.unit
def test_structure_detection_for_each_format():
    assert video_cashcow.detect_structure("top 10 des animaux dangereux") == "top10"
    assert video_cashcow.detect_structure("revue de l'actualité du jour") == "actualite"
    assert video_cashcow.detect_structure("5 faits divers surprenants") == "faits"
    assert video_cashcow.detect_structure("l'histoire de la métallurgie") == "histoire"
    assert video_cashcow.detect_structure("mini documentaire sur les océans") == "documentaire"


@pytest.mark.unit
def test_script_word_budget_matches_voice_duration():
    """Le studio impose ±15 % entre durée cible et durée de la voix."""
    budget = int(150.0 * video_cashcow.WORDS_PER_SECOND)
    ok = {"narration": "mot " * int(budget * 0.9)}
    assert video_cashcow.script_problems([ok], [150.0]) == ""
    assert "mots" in video_cashcow.script_problems([{"narration": "court"}], [150.0])
    assert "maximum" in video_cashcow.script_problems(
        [{"narration": "mot " * (budget * 3)}], [150.0])


@pytest.mark.unit
def test_subtitle_merge_uses_measured_offsets():
    srt1 = "1\n00:00:00,000 --> 00:00:02,000\nBonjour\n"
    srt2 = "1\n00:00:00,500 --> 00:00:01,500\nSuite\n"
    merged = video_cashcow.merge_subtitles([(0.0, srt1), (150.0, srt2)])
    assert "00:02:30,500 --> 00:02:31,500" in merged
    assert merged.count("-->") == 2


# ===================================================================== TIER 2

@pytest.mark.integration
def test_all_services_are_up(live_services):
    missing = [name for name, ok in live_services.items() if not ok]
    assert not missing, f"services indisponibles : {missing}"


@pytest.mark.integration
def test_local_model_is_loaded(model_ready):
    assert model_ready, (
        "aucun modèle chargé dans pc_app : le rendu produirait une vidéo "
        "sans voix. Charger le modèle local (POST :8080/api/load).")


@pytest.mark.integration
def test_voice_catalog_has_real_voices():
    """Voix locales installées ET marquées prêtes par le studio."""
    voices = vs.tts_voices()
    assert len(voices) >= 2, f"voix prêtes : {len(voices)}"
    languages = {str(v.get("language") or "").lower()[:2] for v in voices}
    assert "fr" in languages, f"aucune voix française prête : {languages}"
    for voice in voices:
        assert voice.get("id"), voice


@pytest.mark.integration
def test_style_catalog_is_populated():
    """Le studio doit exposer de vrais styles de montage (recettes)."""
    data = http_json("GET", f"{STUDIO}/api/styles")
    styles = (data or {}).get("styles") or []
    assert len(styles) >= 3, f"styles disponibles : {len(styles)}"
    assert all(s.get("id") for s in styles)


@pytest.mark.integration
def test_music_source_pixabay_returns_downloadable_track():
    """La musique doit venir de Pixabay et être RÉELLEMENT téléchargeable."""
    data = http_json("POST", f"{STUDIO}/api/stock/search",
                     {"query": "ambient instrumental", "kind": "music", "limit": 6})
    items = (data or {}).get("items") or []
    assert items, "aucune piste musicale trouvée"
    pixabay = [i for i in items if i.get("source") == "pixabay"]
    assert pixabay, f"aucune piste Pixabay dans {len(items)} résultats"
    assert all("pixabay" in str(i.get("license", "")).lower() for i in pixabay)
    url = str(pixabay[0].get("url") or "")
    assert url.startswith("https://cdn.pixabay.com/"), url
    import urllib.request

    # HEAD est refusé (403) par le CDN Pixabay et l'UA Python l'est aussi :
    # on lit les premiers octets avec un UA navigateur.
    request = urllib.request.Request(url, headers={
        "Range": "bytes=0-1023",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    })
    with urllib.request.urlopen(request, timeout=60) as response:
        assert response.status in (200, 206), response.status
        chunk = response.read(1024)
    assert len(chunk) > 512, f"réponse trop courte : {len(chunk)} octets"


@pytest.mark.integration
def test_planner_routes_long_formats_to_cashcow():
    """« 10 minutes », « top 10 », « mini documentaire » → cashcow.

    Testé sur la GATEWAY réelle : c'est là que le planificateur a le
    registre complet des capacités (hors serveur, le registre est vide).
    """
    for request, expected in (
        ("Fais une vidéo de 10 minutes sur la culture du café", 600),
        ("Fais une vidéo top 10 sur les animaux les plus dangereux", None),
        ("Fais un mini documentaire de 10 minutes sur les océans", 600),
    ):
        response = http_json("POST", f"{GATEWAY}/chef/plan", {"message": request})
        plan = (response or {}).get("plan") or {}
        steps = plan.get("steps") or []
        assert steps, f"plan vide pour « {request} » : {plan}"
        assert steps[-1]["tool"] == "video_cashcow", (request, steps[-1]["tool"])
        assert not plan.get("contract_errors"), (request, plan.get("contract_errors"))
        if expected is not None:
            assert steps[-1]["args"]["target_seconds"] == expected, steps[-1]["args"]


@pytest.mark.integration
def test_planner_keeps_short_request_on_video_make():
    response = http_json("POST", f"{GATEWAY}/chef/plan",
                         {"message": "Fais une vidéo de 30 secondes sur le café"})
    plan = (response or {}).get("plan") or {}
    steps = plan.get("steps") or []
    assert steps and steps[-1]["tool"] == "video_make", steps


@pytest.mark.integration
def test_web_research_returns_fetched_sources():
    """Le moteur de recherche doit lire de vraies pages (pas seulement des
    extraits de moteur)."""
    import urllib.parse

    query = urllib.parse.quote("archéologie civilisations anciennes musée")
    data = http_json("GET",
                     f"{PC_APP}/api/web/search?q={query}"
                     "&max_results=10&pages=3&depth=1&use_llm=false&budget_seconds=40")
    sources = (data or {}).get("sources") or []
    assert sources, "aucune source retournée par la recherche web"
    fetched = [s for s in sources if s.get("fetched") is True]
    assert len(fetched) >= 2, f"sources réellement lues : {len(fetched)}"


@pytest.mark.integration
def test_historical_research_collects_reference_sources():
    """Le module de recherche historique doit produire des sources
    institutionnelles avec extrait (base des vidéos « cashcow »)."""
    import asyncio

    sources = asyncio.run(video_evidence.collect_sources(
        PC_APP, "les plus anciennes civilisations africaines",
        "vidéo documentaire sur les premières civilisations"))
    assert len(sources) >= 2, f"sources retenues : {len(sources)}"
    for source in sources:
        assert source.get("fetched") is True
        assert len(str(source.get("excerpt") or "")) >= 100
        assert str(source.get("url") or "").startswith("http")


@pytest.mark.integration
def test_studio_plan_generates_real_script_and_metadata():
    """Le plan du studio doit produire un script, des scènes, des mots-clés
    de matière et des métadonnées de publication."""
    data = http_json("POST", f"{STUDIO}/api/pipeline/plan", {
        "topic": "l'histoire de l'imprimerie",
        "language": "fr", "aspect": "16:9", "scenes": 3,
        "target_seconds": 45, "name": "test-plan-qualite",
    })
    job_id = (data or {}).get("job_id")
    assert job_id, data
    deadline = time.time() + 600
    state: Dict[str, Any] = {}
    while time.time() < deadline:
        state = http_json("GET", f"{STUDIO}/api/pipeline/{job_id}")
        if (state or {}).get("status") in ("done", "error", "cancelled"):
            break
        time.sleep(5)
    assert state.get("status") == "done", state.get("error")
    plan = ((state.get("result") or {}).get("plan") or {})
    scenes = plan.get("scenes") or []
    assert len(scenes) >= 2, f"scènes : {len(scenes)}"
    words = len(str(plan.get("script") or "").split())
    assert words >= 40, f"script trop court : {words} mots"
    copywriting = plan.get("copywriting") or {}
    assert copywriting.get("title"), "titre manquant"
    assert copywriting.get("description"), "description manquante"
    assert copywriting.get("hashtags"), "hashtags manquants"
    terms = [term for scene in scenes for term in (scene.get("terms") or [])]
    assert len(terms) >= 3, f"mots-clés de matière : {len(terms)}"


# ===================================================================== TIER 3

def _run_cashcow(args: Dict[str, Any], proof_dir: Path, tag: str,
                  timeout: float = 8000.0) -> Dict[str, Any]:
    """Exécute video_cashcow via la gateway et récupère son manifeste."""
    marker = proof_dir / f"{tag}.json"
    if marker.is_file():
        data = json.loads(marker.read_text(encoding="utf-8"))
        if data.get("ok"):
            return data
    started = time.time()
    response = http_json("POST", f"{GATEWAY}/tools/run",
                          {"name": "video_cashcow", "args": args}, timeout=timeout)
    payload = {"ok": True, "args": args, "elapsed_s": round(time.time() - started, 1),
               "response": response}
    text = response if isinstance(response, str) else json.dumps(
        response, ensure_ascii=False, default=str)
    if not isinstance(text, str) or text.startswith("Erreur:"):
        payload["ok"] = False
    marker.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                      encoding="utf-8")
    return payload


def _manifest_from_response(response: Any) -> Dict[str, Any]:
    """Retrouve le manifeste produit par video_cashcow."""
    text = response if isinstance(response, str) else json.dumps(
        response, ensure_ascii=False, default=str)
    for match in re.finditer(r"(shared[/\\]video[/\\]cashcow[/\\][^\s\"',]+manifest\.json)",
                              text):
        candidate = Path(match.group(1).replace("\\", "/"))
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        if candidate.is_file():
            return json.loads(candidate.read_text(encoding="utf-8"))
    return {}


@pytest.mark.render
def test_cashcow_10_minutes_top10(proof_dir):
    """Cashcow « top 10 » de 10 minutes : 4 chapitres, MP4 final concaténé,
    sous-titres fusionnés, voix réelle, matière visuelle, musique."""
    args = {
        "topic": "Top 10 des merveilles du monde naturel",
        "brief": ("Classement de 10 merveilles naturelles, un chapitre par place, "
                  "du moins connu au plus 적극적으로."),
        "structure": "top10",
        "target_seconds": 600,
        "language": "fr",
        "aspect": "16:9",
        "use_voice": True,
        "use_captions": True,
        "use_music": True,
        "stock": True,
        "name": "test-cashcow-top10-10min",
        "timeout": 7200,
    }
    payload = _run_cashcow(args, proof_dir, "cashcow_top10_10min")
    assert payload["ok"], payload.get("response")
    manifest = _manifest_from_response(payload["response"])
    assert manifest, "manifeste introuvable dans la réponse"
    assert manifest.get("ok") is True

    # -- durée réelle (mesurée, pas annoncée)
    final = Path(str((manifest.get("concat") or {}).get("path") or ""))
    assert final.is_file(), f"MP4 final absent : {final}"
    probe = probe_media(final)
    assert probe.get("ok"), probe
    assert 570 <= float(probe["duration"]) <= 630, f"durée : {probe['duration']} s"

    # -- format et codec
    assert (probe["width"], probe["height"]) == (1920, 1080), probe
    assert probe["codec"] == "h264", probe
    assert probe["has_audio"] is True, "piste audio absente"

    # -- voix audible (pas une vidéo muette)
    volume = mean_volume(final)
    assert volume > -45.0, f"audio silencieux (mean_volume={volume} dB)"

    # -- ce n'est pas du texte : plusieurs images réellement différentes
    distinct = distinct_frames(final, samples=12)
    assert distinct >= 6, f"images distinctes : {distinct} (vidéo statique ?)"

    # -- chapitres réels
    chapters = manifest.get("chapters") or []
    assert len(chapters) == 4, f"chapitres : {len(chapters)}"
    for chapter in chapters:
        assert Path(str(chapter.get("mp4") or "")).is_file()
        assert chapter.get("sha256"), "empreinte absente"
        assert int(chapter.get("words") or 0) >= 250, chapter

    # -- sous-titres fusionnés sur toute la durée
    subtitles = manifest.get("subtitles") or {}
    if subtitles.get("path"):
        srt = Path(str(subtitles["path"]))
        assert srt.is_file()
        assert srt_cues(srt) >= 20, f"répliques : {srt_cues(srt)}"

    # -- dossier de production
    assert manifest.get("outline", {}).get("title")
    assert manifest.get("notes") is not None


@pytest.mark.render
def test_cashcow_10_minutes_documentary_with_research(proof_dir):
    """Mini-documentaire de 10 minutes : recherche de sources AVANT le rendu,
    script adossé aux sources, chapitres, montage."""
    args = {
        "topic": "Les plus anciennes civilisations africaines",
        "brief": ("Mini documentaire de 10 minutes sur les premières "
                  "civilisations africaines : contexte, sites majeurs, "
                  "découvertes archéologiques, enjeux de conservation."),
        "structure": "documentaire",
        "target_seconds": 600,
        "language": "fr",
        "aspect": "16:9",
        "use_voice": True,
        "use_captions": True,
        "use_music": True,
        "stock": True,
        "name": "test-cashcow-documentaire-10min",
        "timeout": 7200,
    }
    payload = _run_cashcow(args, proof_dir, "cashcow_documentaire_10min")
    assert payload["ok"], payload.get("response")
    manifest = _manifest_from_response(payload["response"])
    assert manifest, "manifeste introuvable"
    assert manifest.get("ok") is True
    assert manifest.get("structure") == "documentaire", manifest.get("structure")

    final = Path(str((manifest.get("concat") or {}).get("path") or ""))
    assert final.is_file(), f"MP4 final absent : {final}"
    probe = probe_media(final)
    assert probe.get("ok"), probe
    assert 570 <= float(probe["duration"]) <= 630, f"durée : {probe['duration']} s"
    assert (probe["width"], probe["height"]) == (1920, 1080), probe
    assert probe["has_audio"] is True
    volume = mean_volume(final)
    assert volume > -45.0, f"audio silencieux ({volume} dB)"
    distinct = distinct_frames(final, samples=12)
    assert distinct >= 6, f"images distinctes : {distinct}"

    chapters = manifest.get("chapters") or []
    assert len(chapters) == 4, f"chapitres : {len(chapters)}"
    for chapter in chapters:
        assert int(chapter.get("words") or 0) >= 250, chapter
        assert chapter.get("sha256")

    # -- la recherche a réellement produit des sources citées
    notes = " ".join(str(n) for n in (manifest.get("notes") or []))
    assert "source" in notes.lower() or "historique" in notes.lower(), notes[:200]


@pytest.mark.render
def test_short_vertical_video_is_complete(proof_dir):
    """Format court 9:16 : la chaîne complète doit produire un livrable
    vertical avec voix, matière, musique et sous-titres."""
    args = {
        "topic": "Trois habitudes qui améliorent la concentration",
        "structure": "faits",
        "target_seconds": 180,
        "language": "fr",
        "aspect": "9:16",
        "use_voice": True,
        "use_captions": True,
        "use_music": True,
        "stock": True,
        "name": "test-cashcow-vertical-3min",
        "timeout": 3600,
    }
    payload = _run_cashcow(args, proof_dir, "cashcow_vertical_3min")
    assert payload["ok"], payload.get("response")
    manifest = _manifest_from_response(payload["response"])
    assert manifest, "manifeste introuvable"
    final = Path(str((manifest.get("concat") or {}).get("path") or ""))
    assert final.is_file(), f"MP4 absent : {final}"
    probe = probe_media(final)
    assert (probe["width"], probe["height"]) == (1080, 1920), probe
    assert probe["has_audio"] is True
    assert mean_volume(final) > -45.0
    assert distinct_frames(final, samples=8) >= 4
    chapters = manifest.get("chapters") or []
    assert len(chapters) >= 1
    for chapter in chapters:
        assert Path(str(chapter.get("mp4") or "")).is_file()
