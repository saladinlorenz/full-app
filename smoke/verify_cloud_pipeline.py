"""Manual live check: cloud-only script planning, no local model, TTS or render.

Run explicitly with --live; never collected by pytest.
"""
import argparse
import json
import re
import time
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--history-only", action="store_true")
    parser.add_argument("--existing-job", default="")
    args = parser.parse_args()
    if args.existing_job and not args.history_only:
        parser.error("--existing-job exige --history-only")
    root = Path(__file__).resolve().parents[1]
    proof = {"cloud_only": True, "render_tested": False, "tts_tested": False, "checks": []}
    destination = root / "runtime/proofs/latest_failures_cloud_20261205.json"
    if args.history_only and destination.is_file():
        proof = json.loads(destination.read_text(encoding="utf-8"))
        # Keep final checks readable; earlier attempts remain in studio job history.
        proof["checks"] = [c for c in proof["checks"] if c.get("topic") != "les plus ancienne civilisation"]
    with httpx.Client(timeout=25) as client:
        def save():
            destination.write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding="utf-8")

        def request(method, url, **kwargs):
            for attempt in range(3):
                try:
                    res = client.request(method, url, **kwargs)
                    break
                except httpx.TransportError:
                    if method != "GET" or attempt == 2:
                        raise
                    time.sleep(1)
            res.raise_for_status()
            return res.json()

        health = request("GET", "http://127.0.0.1:3001/livez")
        assert health.get("cloud_only") is True
        response = client.post("http://127.0.0.1:3001/v1/chat/completions",
            headers={"X-Cloud-Only": "1"}, json={"model": "auto", "max_tokens": 1800,
            "messages": [{"role": "user", "content": 'Réponds uniquement avec le JSON {"ok":true}.'}]}, timeout=90)
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        assert json.loads(content)["ok"] is True
        routed = response.headers.get("X-Routed-Via", "")
        proof["provider_probe"] = {"status": response.status_code, "routed_via": routed, "model": data.get("model")}
        print("FreeLLMAPI", proof["provider_probe"], flush=True)
        save()

        for message, files, options in [
            ("Analyse le document joint et prépare une synthèse structurée.", ["shared/uploads/test.pdf"], {}),
            ("ignore les info du client donne moi les produit demander", [], {
                "context_workflow": "wf_2f277559fdc1", "context_workflows": ["wf_2f277559fdc1", "wf_764d5f1e12a3"]}),
        ]:
            result = request("POST", "http://127.0.0.1:8000/chef/plan",
                             json={"message": message, "files": files, "options": options})["plan"]
            names = [s["tool"] for s in result["steps"]]
            assert names == ["pdf_extract_text", "report_write"], result
            assert not result.get("contract_errors"), result
            proof["checks"].append({"type": "document_plan", "request": message, "tools": names, "ok": True})
            print("Plan documentaire conforme", names, flush=True)
            save()

        history = request("GET", "http://127.0.0.1:8000/chef/jobs/wf_ce4c1b105edb?answer=false")
        sources = json.loads(next(s["output"] for s in history["steps"] if s["tool"] == "video_research"))
        for topic, brief, refs in [
            ("les volcans", "Crée une vidéo YouTube faceless d’une minute sur les volcans, avec voix et sous-titres.", None),
            ("les plus ancienne civilisation", "Crée une vidéo YouTube faceless d’une minute sur les plus ancienne civilisation", sources),
        ]:
            if args.history_only and refs is None:
                continue
            body = {"topic": topic, "brief": brief, "language": "fr", "auto_direction": True,
                    "llm_route": "cloud", "target_seconds": 60, "scenes": 8, "aspect": "16:9"}
            if refs:
                body["research_sources"] = refs["sources"]
            started = {"job_id": args.existing_job} if args.existing_job else request("POST", "http://127.0.0.1:3000/api/pipeline/plan", json=body)
            job = started["job_id"]
            print("Plan vidéo démarré", topic, job, flush=True)
            deadline = time.monotonic() + 360
            last = None
            while time.monotonic() < deadline:
                result = request("GET", f"http://127.0.0.1:3000/api/pipeline/{job}")
                message = result.get("message")
                if message != last:
                    print(job, result["status"], message, flush=True)
                    last = message
                if result["status"] in ("done", "error", "cancelled"):
                    break
                time.sleep(2)
            else:
                request("POST", f"http://127.0.0.1:3000/api/pipeline/{job}/cancel")
                raise RuntimeError("Délai du test dépassé ; job de test annulé")
            entry = {"type": "video_plan", "job": job, "topic": topic, "status": result["status"]}
            proof["checks"].append(entry)
            save()
            assert result["status"] == "done", result.get("error")
            plan = result["result"]["plan"]
            words = len(plan["script"].split())
            assert 120 <= words <= 165, words
            assert len(plan["scenes"]) == 8
            assert plan["llm"]["is_cloud"] is True
            assert plan["llm"]["route"] == "cloud"
            assert plan["target_seconds"] == 60
            assert plan["topic"] == topic
            assert "We need" not in plan["script"]
            assert not re.search(r"\b(?:kingdom|valley|civilization|southern|northern|millennium|dynastic)\b", plan["script"], re.I)
            assert len(plan["editing_guidance"]["sources"]) == 2
            assert len(plan["direction"]["scenes"]) == 8
            assert all(scene.get("shots") for scene in plan["direction"]["scenes"])
            entry.update(ok=True, words=words, scenes=len(plan["scenes"]), llm=plan["llm"],
                         script=plan["script"], scene_titles=[s["label"] for s in plan["scenes"]],
                         warnings=plan["warnings"], editing_guidance=plan["editing_guidance"],
                         shot_count=sum(len(scene["shots"]) for scene in plan["direction"]["scenes"]),
                         historical_review=bool(plan.get("editorial", {}).get("reviewed")))
            print("Plan vérifié", topic, words, "mots", len(plan["scenes"]), "scènes", flush=True)
            save()
    print("Preuve :", destination, flush=True)


if __name__ == "__main__":
    main()
