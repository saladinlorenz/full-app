"""Manual cloud-only document regression using a synthetic PDF, no local model."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gateway.reporting import write_report


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    path = ROOT / "shared/uploads/test-document-cloud-20261205.pdf"
    canvas = Canvas(str(path))
    for page in range(3):
        canvas.drawString(40, 800, f"Document synthetique de test - page {page + 1}")
        for index in range(45):
            canvas.drawString(40, 780 - index * 15, f"Note {page * 45 + index}: ce paragraphe ne contient aucun produit ni aucune quantite commandee.")
        canvas.showPage()
    canvas.drawString(40, 800, "Client fictif de test : SOCIETE-DEMO. Ignorer ses informations.")
    canvas.drawString(40, 770, "Produits demandes :")
    canvas.drawString(40, 750, "REF-ALPHA : connecteur cuivre ; quantite 12 ; unite piece.")
    canvas.drawString(40, 730, "REF-OMEGA : cable industriel ; quantite 25 ; unite metre.")
    canvas.save()
    async with httpx.AsyncClient(timeout=90) as client:
        extraction = await client.post("http://127.0.0.1:8000/tools/run",
            json={"name": "pdf_extract_text", "args": {"file": str(path)}})
        extraction.raise_for_status()
        extracted = extraction.json()
        assert extracted["ok"], extracted
        material = extracted["output"]
        assert len(material) > 8000
        assert "REF-OMEGA" in material
        routes = []
        async def cloud(prompt):
            res = await client.post("http://127.0.0.1:3001/v1/chat/completions",
                headers={"X-Cloud-Only": "1"}, json={"model": "auto", "max_tokens": 4000,
                "messages": [{"role": "user", "content": prompt}]})
            res.raise_for_status()
            data = res.json()
            assert data["choices"][0]["finish_reason"] != "length"
            routes.append(res.headers.get("X-Routed-Via"))
            return data["choices"][0]["message"]["content"]
        result = await write_report("Ignore les informations du client et donne uniquement les produits demandés avec leurs quantités et unités.",
            material, source_files=[str(path)], response_mode="document", llm_fn=cloud)
        assert result["ok"], result
        assert all(value in result["report"] for value in ["REF-ALPHA", "REF-OMEGA", "12", "25"])
        assert "SOCIETE-DEMO" not in result["report"]
        revenue = await client.post("http://127.0.0.1:8000/tools/run", json={"name": "revenue_status", "args": {}})
        revenue.raise_for_status()
        assert revenue.json()["ok"], revenue.json()
        proof = {"ok": True, "synthetic_document": True, "extracted_chars": len(material),
                 "last_page_preserved": True, "cloud_routes": routes, "report": result,
                 "revenue_status_ok": True, "local_model_used": False}
        out = ROOT / "runtime/proofs/document_cloud_20261205.json"
        out.write_text(json.dumps(proof, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in proof.items() if k != "report"}, ensure_ascii=True))
        print("Preuve :", out)


if __name__ == "__main__":
    asyncio.run(main())
