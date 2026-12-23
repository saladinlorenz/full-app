# -*- coding: utf-8 -*-
"""Auto-vérification du bloc 6 : boucle client réelle (RSS/CSV/page, CRM, preuves, qualité)."""
from __future__ import annotations

import http.server
import json
import threading
import time
from pathlib import Path

from gateway.agent import client_loop, selfcheck

_RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Sonde</title>
<item><title>Premier titre</title><link>https://exemple.tld/a</link>
<description>Premier résumé réel.</description><pubDate>Fri, 04 Dec 2026 08:00:00 GMT</pubDate></item>
<item><title>Deuxième titre</title><link>https://exemple.tld/b</link>
<description>Deuxième résumé.</description></item>
</channel></rss>"""

_CSV = "title,url,summary\nLigne CSV,https://exemple.tld/csv,résumé csv\n"

_PAGE = """<!doctype html><html><head><title>Page client</title></head>
<body><h1>Page client</h1><p>Contenu réel de la page de test.</p></body></html>"""

_DOC = """# Note de mission

## Contexte

La boucle client lit des sources publiques et conserve des preuves vérifiables.
Chaque preuve porte une empreinte calculée sur le fichier réel, pas une valeur
déclarée. Les contrôles qualité sont déterministes : ils comptent les mots,
les titres, la répétition et la langue.

## Décision

Nous conservons le contact, la source et la preuve dans la même base locale.
Aucune publication automatique n'est faite : l'humain décide.
"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/feed"):
            body, ctype = _RSS.encode("utf-8"), "application/rss+xml; charset=utf-8"
        elif self.path.startswith("/data.csv"):
            body, ctype = _CSV.encode("utf-8"), "text/csv; charset=utf-8"
        else:
            body, ctype = _PAGE.encode("utf-8"), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *exc):
        return


def _check_client_loop() -> dict:
    started = time.time()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    evidence = {}
    try:
        refused = client_loop.source_add("refus", "rss", base + "/feed", automation_allowed=True)
        rss = client_loop.source_add("sonde rss", "rss", base + "/feed", allow_local=True)
        csv_src = client_loop.source_add("sonde csv", "csv", base + "/data.csv", allow_local=True)
        page = client_loop.source_add("sonde page", "page", base + "/page", allow_local=True)
        sync1 = client_loop.sync(int(rss["id"]))
        sync2 = client_loop.sync(int(rss["id"]))
        sync_csv = client_loop.sync(int(csv_src["id"]))
        sync_page = client_loop.sync(int(page["id"]))
        fetched = client_loop.items(limit=20)
        titles = {str(i.get("title")) for i in fetched.get("items") or []}
        ingest_ok = (sync1.get("new") == 2 and sync2.get("new") == 0
                     and sync2.get("duplicates") == 2
                     and {"Premier titre", "Deuxième titre", "Ligne CSV", "Page client"} <= titles)
        contact = client_loop.client_add("Client Sonde", "sonde@exemple.tld", "Sonde SARL",
                                         "decouverte", "test")
        note = client_loop.client_note(int(contact["id"]), "appel réel de vérification", "appel")
        prove_path = Path("shared/manuals/document_write.md")
        if not (client_loop.ROOT / prove_path).is_file():
            prove_path = Path("STATE.md")
        proof = client_loop.proof_add("preuve sonde bloc 6", str(prove_path), "document",
                                      int(contact["id"]), {"origine": "selfcheck"})
        missing = client_loop.proof_add("preuve absente", "shared/absent-xyz.bin")
        good_doc = client_loop.ROOT / "shared" / "manuals" / "selfcheck_block6.md"
        good_doc.parent.mkdir(parents=True, exist_ok=True)
        good_doc.write_text(_DOC, encoding="utf-8")
        quality_ok = client_loop.quality(str(good_doc), "document", "fr", 50)
        bad_doc = good_doc.with_name("selfcheck_block6_court.md")
        bad_doc.write_text("Trop court.", encoding="utf-8")
        quality_bad = client_loop.quality(str(bad_doc), "document", "fr", 50)
        videos = sorted((client_loop.ROOT / "youtube" / "youtube_clipper" / "exports").glob("*.mp4"),
                        key=lambda p: p.stat().st_mtime, reverse=True)
        video_check = client_loop.quality_video(str(videos[0])) if videos else {"skipped": True}
        # Variantes FR/EN/AR : la détection de langue est réelle, pas déclarative.
        variants = {}
        samples = {
            "fr": ("Le client souhaite un devis pour la rénovation de sa maison ancienne. "
                   "Nous avons visité le chantier mardi et relevé les dimensions des pièces. "
                   "Le devis détaillé sera prêt vendredi, avec un calendrier réaliste et les "
                   "postes de dépense clairement séparés. Une seconde réunion servira à valider "
                   "les choix de matériaux et le planning des travaux avec la famille."),
            "en": ("The client asked for a quote to renovate an older house. We visited the site "
                   "on Tuesday and measured every room. The detailed quote will be ready on "
                   "Friday, with a realistic schedule and clearly separated cost items. A second "
                   "meeting will validate the material choices and the construction timetable "
                   "with the family before any work begins."),
            "ar": ("طلب العميل عرض سعر لترميم منزل قديم. قمنا بزيارة الموقع يوم الثلاثاء وقسنا كل "
                   "الغرف. سيكون العرض المفصل جاهزا يوم الجمعة مع جدول زمني واقعي وبنود تكلفة "
                   "منفصلة بوضوح. وسيخصص الاجتماع الثاني للتحقق من اختيار المواد وجدول الأشغال "
                   "مع العائلة قبل بدء العمل."),
        }
        for lang, sentence in samples.items():
            probe = good_doc.with_name("selfcheck_block6_%s.md" % lang)
            probe.write_text("# Variante\n\n" + sentence, encoding="utf-8")
            variants[lang] = client_loop.quality(str(probe), "document", lang, 40)
            try:
                probe.unlink()
            except OSError:
                pass
        variants_ok = all(bool(v.get("ok")) for v in variants.values())
        crm_ok = bool(contact.get("created") or contact.get("updated")) and bool(note.get("ok"))
        proof_ok = bool(proof.get("ok")) and len(str(proof.get("sha256"))) == 64 \
            and not missing.get("ok")
        quality_ok_flag = bool(quality_ok.get("ok")) and quality_bad.get("ok") is False \
            and "trop court" in " ".join(quality_bad.get("problems") or [])
        video_ok = bool(video_check.get("skipped")) or bool(video_check.get("ok"))
        automation_ok = not refused.get("ok")
        ok = (ingest_ok and crm_ok and proof_ok and quality_ok_flag and video_ok
              and automation_ok and variants_ok)
        evidence.update({
            "ingest": {"first": sync1, "second": sync2, "csv": sync_csv, "page": sync_page,
                       "titles": sorted(titles)},
            "crm": {"contact": contact, "note": note},
            "proof": {"added": proof, "missing_refused": missing},
            "quality": {"ok": quality_ok, "bad": quality_bad, "video": video_check,
                        "variants": {k: {"ok": v.get("ok"),
                                         "language": (v.get("language") or {}).get("language")}
                                     for k, v in variants.items()}},
            "automation_refused": refused,
            "seconds": round(time.time() - started, 2)})
        detail = ("ingestion %s (%s nouveaux, %s doublons), CRM %s, preuve %s, qualité %s, vidéo %s, "
                  "variantes FR/EN/AR %s, automatisation refusée %s"
                  % ("OK" if ingest_ok else "KO", sync1.get("new"), sync2.get("duplicates"),
                     "OK" if crm_ok else "KO", "OK" if proof_ok else "KO",
                     "OK" if quality_ok_flag else "KO",
                     "OK" if video_ok else "KO", "OK" if variants_ok else "KO",
                     "OUI" if automation_ok else "NON"))
        for path in (good_doc, bad_doc):
            try:
                path.unlink()
            except OSError:
                pass
        return {"ok": ok, "detail": detail, "evidence": evidence}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": "exception: " + type(exc).__name__ + ": " + str(exc)[:300],
                "evidence": evidence}
    finally:
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001
            pass


selfcheck.register(
    "client_loop", "Boucle client : sources publiques, CRM, preuves, qualité",
    _check_client_loop,
    usage=("outils client_loop_status / client_add / client_list / client_note / source_add / "
           "source_sync / source_list / source_items / proof_add / proof_list / quality_check ; "
           "base runtime/client_loop.db ; automatisation des plateformes désactivée."),
    timeout_s=240.0)
