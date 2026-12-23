# -*- coding: utf-8 -*-
"""Présélection d'outils : FTS5 (BM25) + embeddings locaux.

But : ne plus présenter 252 outils à un petit modèle. Pour une demande, on
ramène les 10-15 outils plausibles, puis le modèle choisit sous schéma
contraint (le registre reste l'autorité : un nom absent est refusé).

Deux signaux mesurés, pas de magie :

- **FTS5** (SQLite, ``unicode61 remove_diacritics 2``) sur le nom, la
  description, la catégorie, les synonymes déclarés (``TOOL_META.terms``) et les
  alternatives. Les textes arabes sont normalisés (tashkeel retiré) avant
  indexation et interrogation.
- **Embeddings** locaux (fastembed multilingue, déjà chargé par la gateway pour
  ``/v1/embeddings``) via un appel HTTP local ; si le service est absent, la
  recherche reste FTS5 seule et le dit (``embeddings: false``).

Le score final combine BM25 normalisé et similarité cosinus. Toute panne
retombe sur FTS5 ; aucun résultat n'est inventé.
"""
from __future__ import annotations

import array
import hashlib
import json
import math
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

RUNTIME = Path(__file__).resolve().parent.parent.parent / "runtime"
DB_PATH = RUNTIME / "tool_index.db"
EMBED_URL = "http://127.0.0.1:8000/v1/embeddings"

_TASHKEEL = re.compile(r"[\u0617-\u061A\u064B-\u0652\u0670\u06D6-\u06ED]")

# Mots vides FR/EN : sans eux, « les », « sur », « que » font matcher n'importe
# quel outil et noient le vrai signal (mesuré le 2026-12-04).
_STOP = set("""
le la les un une des du de d au aux et ou mais donc car sur sous dans pour par avec sans
que qui quoi dont quel quelle quels quelles ce cet cette ces son sa ses leur leurs mon ma mes
ton ta tes notre nos votre vos est sont etait ete etre avoir ai as avons avez ont fais fait
faire peux peut pouvoir veux vouloir moi toi lui nous vous ils elles je tu il elle on se
plus peu tres bien tout tous toute toutes aussi comment pourquoi quand combien
the a an of to for in on with and or but is are was were be been do does did make me my
you your it this that these those about from as at by not no if then than so can could would
should will just some any what which how why when where please
""".split())

# Reformulations FR/EN/AR des familles d'outils. Ce sont des synonymes déclarés,
# pas des scores inventés : ils entrent dans le texte indexé et sont donc
# mesurables par le rejeu des cas (routing_cases.py).
_SYNONYMS: Dict[str, str] = {
    "web_search": "chercher rechercher recherche internet web source sources fiable "
                  "information renseigner veille search find look up sources reliable "
                  "بحث ابحث مصادر بحث عن معلومات الانترنت موقع",
    "deep_research": "enquête approfondie dossier recoupé investigation osint rapport "
                     "investigate deep dive dossier research report "
                     "تحقيق معمق بحث مفصل تقرير",
    "news_search": "actualité actualités nouvelles récentes presse info du jour headlines "
                   "latest news breaking أخبار جديد عاجل",
    "page_extract": "lire page article url contenu texte récupérer extract read page content "
                    "اقرأ صفحة مقال محتوى",
    "document_write": "rédiger écrire document article texte rapport livrable note guide "
                      "write document draft article report "
                      "اكتب مقال وثيقة تقرير نص",
    "pdf_export": "pdf créer exporter convertir markdown document imprimable transformer texte "
                  "en pdf depuis un texte écrire pdf export create pdf convert text to pdf",
    "pdf_extract_text": "extraire texte pdf lire contenu extract text pdf "
                        "استخرج نص pdf",
    "pdf_ocr": "ocr scanné scan arabe image reconnaissance caractères reconnaître "
               "scanned arabic ocr image text "
               "استخراج نص صورة ممسوحة ضوئيا عربي",
    "pdf_replace_text": "remplacer modifier corriger texte déjà présent formulaire "
                        "champ existant replace existing text field edit pdf content",
    "pdf_merge": "fusionner joindre combiner pdf merge combine join pdf دمج pdf",
    "document_revise": "réviser raccourcir réduire moitié corriger reformuler résumer "
                       "version courte condensé revise shorten halve edit rewrite proofread "
                       "راجع اختصر عدل صحح",
    "video_make": "vidéo faire créer produire tourner clip court vertical tiktok short "
                  "reel youtube montage voix off sous-titres "
                  "make create video clip vertical "
                  "فيديو اصنع فيديو عمودي مقطع",
    "video_recette": "moteur recettes vidéo tiktok reel citation explicatif faceless documentaire promo "
                     "scènes remotion sous-titres piper mp4 contrôlé recipe video",
    "video_produce": "production vidéo dossier pro vérification qualité render "
                     "video production pro quality dossier إنتاج فيديو",
    "video_pipeline": "pipeline vidéo thème scénario voix matière montage rendu "
                      "video pipeline script scenes render سيناريو فيديو",
    "video_cashcow": "vidéo longue cashcow chapitres top 10 classement actualité faits "
                     "histoire documentaire chaîne youtube long format minutes heures "
                     "classement faits divers revue actualité documentaire فيديو طويل",
    "video_render": "rendu remotion exporter mp4 monter render export mp4 رندر تصدير",
    "social_schedule": "planifier programmer post instagram linkedin twitter facebook "
                       "publication réseau social schedule plan post social media "
                       "جدولة منشور شبكة اجتماعية",
    "social_status": "état publications sociales statut réseaux sociaux social status "
                     "حالة النشر",
    "revenue_report": "revenu revenus encaissé encaissement gagné argent facture chiffre "
                      "income revenue earned invoice money دخل إيرادات مال",
    "revenue_record": "enregistrer encaissement paiement reçu record payment "
                      "سجل دفعة إيراد",
    "opportunity_scan": "mission opportunité offre freelance emploi trouver client "
                        "gig job opportunity freelance find work "
                        "فرصة عمل مشروع عميل بحث",
    "proposal_draft": "proposition devis offre rédiger proposal quote bid عرض سعر مقترح",
    "services_status": "service panne état démarrer arrêter redémarrer unhealthy down "
                       "service status restart حالة الخدمات عطل",
    "supervisor_status": "superviseur relance incident supervision supervisor incidents "
                         "المراقب الحوادث",
    "self_model": "capacités que peux tu faire aide capacités disponibles abilities "
                  "what can you do capabilities "
                  "قدرات ماذا تستطيع",
    "capability_search": "capacité chercher outil disponible catalogue capability search "
                         "tools catalog بحث قدرات",
    "transcribe": "transcrire transcription audio parole voix texte speech to text "
                  "transcribe audio نسخ صوت نص",
    "memory_search": "souvenir mémoire rappel note précédent memory recall remember "
                     "ذاكرة تذكر",
    "mission_create": "mission tâche planifier projet étapes mission task plan project "
                      "مهمة خطة مشروع",
    "blog_post": "écrire rédiger écris ecris publier article blog brouillon nouveau post "
                 "write draft publish article blog article de blog rédiger un article "
                 "مقال مدونة انشر اكتب",
    "blog_posts": "lister liste historique articles déjà publiés existants blog listing "
                  "posts existing قائمة مقالات",
    "client_add": "client contact crm prospect fiche ajouter",
    "source_add": "source rss flux veille flux atom csv json page déclarer abonnement feed",
    "source_sync": "synchroniser lire flux veille articles feed sync",
    "proof_add": "preuve fichier empreinte sha256 livrable dossier",
    "quality_check": "contrôle qualité vérifier document vidéo langue répétition qualité",
    "browse_extract": "extraire tableau sites pages titres liste structurée extract table "
                      "sites pages titles استخرج جدول مواقع عناوين",
    "browser_navigate": "ouvrir navigateur page site aller naviguer browser open navigate "
                        "افتح متصفح موقع",
    "code_agent": "code programme développer corriger bug script develop program fix "
                  "كود برنامج طور",
    "aider_edit": "modifier fichier code éditer edit file code عدل ملف",
    "weather_current": "météo temps température pluie weather forecast طقس حرارة",
    "maps_places": "carte lieu adresse itinéraire map place address خريطة مكان",
    "taskflow": "décomposer tâche complexe étapes sous-tâches decompose task steps "
                "قسّم مهمة خطوات",
}


def _synonyms(name: str) -> str:
    return _SYNONYMS.get(str(name), "")


# Points d'entrée uniques déclarés par l'architecture : quand plusieurs outils
# de la même famille sont proches, c'est celui-ci que l'utilisateur veut. Petit
# bonus additif (jamais un score inventé : le score mesuré reste affiché).
_PREFERRED: Dict[str, float] = {
    "video_make": 0.12,      # point d'entrée vidéo unique (quality=pro|rapide)
    "video_cashcow": 0.06,   # long format chapitré (>180 s) : dessous, video_make
    "web_search": 0.05,      # recherche web par défaut
    "document_write": 0.03,  # livrable versionné par défaut
}



def _norm(text: str) -> str:
    value = unicodedata.normalize("NFKD", str(text or "")).lower()
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = _TASHKEEL.sub("", value)
    value = (value.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
             .replace("ى", "ي").replace("ة", "ه"))
    return re.sub(r"\s+", " ", value).strip()


def _conn() -> sqlite3.Connection:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=20)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS tools(
            name TEXT PRIMARY KEY, category TEXT, grp TEXT, text TEXT, sha TEXT);
        CREATE TABLE IF NOT EXISTS tool_vectors(
            name TEXT PRIMARY KEY, model TEXT, dim INTEGER, vec BLOB, at REAL);
        CREATE TABLE IF NOT EXISTS query_cache(
            q TEXT PRIMARY KEY, model TEXT, dim INTEGER, vec BLOB, at REAL);
        CREATE VIRTUAL TABLE IF NOT EXISTS tools_fts USING fts5(
            name, text, tokenize='unicode61 remove_diacritics 2');
    """)
    return conn


def _cap_text(cap: Any) -> str:
    parts = [str(cap.id).replace("_", " "), str(cap.description or ""),
             str(cap.category or ""), str(cap.terms or ""),
             _synonyms(str(cap.id)),
             " ".join(str(a).replace("_", " ") for a in (cap.alternatives or [])),
             str(cap.limits or "")]
    return _norm(" ".join(p for p in parts if p))


def build(force: bool = False) -> Dict[str, Any]:
    """(Ré)indexe le registre. Incrémental : seules les empreintes changées bougent."""
    from gateway.agent.capabilities import REGISTRY

    started = time.time()
    conn = _conn()
    try:
        rows = {r[0]: (r[1], r[2]) for r in
                conn.execute("SELECT name, sha, category FROM tools")}
        added = updated = removed = 0
        current = set()
        for cap in REGISTRY.all():
            if str(getattr(cap, "kind", "tool")) not in ("tool", "http"):
                continue
            name = str(cap.id)
            text = _cap_text(cap)
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
            current.add(name)
            old = rows.get(name)
            if old and old[0] == sha and not force:
                continue
            conn.execute(
                "INSERT INTO tools(name, category, grp, text, sha) VALUES(?,?,?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET category=excluded.category, "
                "grp=excluded.grp, text=excluded.text, sha=excluded.sha",
                (name, str(cap.category or ""), str(getattr(cap, "group", "")), text, sha))
            conn.execute("DELETE FROM tools_fts WHERE name=?", (name,))
            conn.execute("INSERT INTO tools_fts(name, text) VALUES(?,?)", (name, text))
            conn.execute("DELETE FROM tool_vectors WHERE name=?", (name,))
            if old:
                updated += 1
            else:
                added += 1
        for name in set(rows) - current:
            conn.execute("DELETE FROM tools WHERE name=?", (name,))
            conn.execute("DELETE FROM tools_fts WHERE name=?", (name,))
            conn.execute("DELETE FROM tool_vectors WHERE name=?", (name,))
            removed += 1
        conn.commit()
        emb = _embed_missing(conn)
    finally:
        conn.close()
    total = _conn().execute("SELECT COUNT(*) FROM tools").fetchone()[0]
    return {"ok": True, "tools": int(total), "added": added, "updated": updated,
            "removed": removed, "embeddings": emb,
            "seconds": round(time.time() - started, 2)}


def _vectors(conn: sqlite3.Connection) -> Dict[str, List[float]]:
    out: Dict[str, List[float]] = {}
    for name, vec in conn.execute("SELECT name, vec FROM tool_vectors"):
        arr = array.array("f")
        arr.frombytes(vec)
        out[str(name)] = list(arr)
    return out


def _embed(texts: Sequence[str], timeout: float = 60.0) -> Optional[List[List[float]]]:
    body = json.dumps({"input": list(texts), "model": "local"}).encode("utf-8")
    req = urllib.request.Request(EMBED_URL, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            data = json.loads(res.read())
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    items = data.get("data") or []
    if len(items) != len(texts):
        return None
    vectors = [list(map(float, (it or {}).get("embedding") or [])) for it in items]
    if any(not v for v in vectors):
        return None
    return vectors


def _embed_missing(conn: sqlite3.Connection) -> int:
    missing = [r[0] for r in conn.execute(
        "SELECT t.name FROM tools t LEFT JOIN tool_vectors v ON v.name=t.name "
        "WHERE v.name IS NULL")]
    if not missing:
        return 0
    done = 0
    for start in range(0, len(missing), 32):
        batch = missing[start:start + 32]
        texts = [r[0] for r in conn.execute(
            "SELECT text FROM tools WHERE name IN (%s)"
            % ",".join("?" * len(batch)), batch)]
        vectors = _embed(texts)
        if not vectors:
            return done
        for name, vec in zip(batch, vectors):
            arr = array.array("f", vec)
            conn.execute("INSERT OR REPLACE INTO tool_vectors(name, model, dim, vec, at) "
                         "VALUES(?,?,?,?,?)",
                         (name, "fastembed-multilingual", len(vec), arr.tobytes(),
                          time.time()))
            done += 1
        conn.commit()
    return done


def _query_vector(conn: sqlite3.Connection, query: str) -> Optional[List[float]]:
    key = _norm(query)
    row = conn.execute("SELECT vec FROM query_cache WHERE q=?", (key,)).fetchone()
    if row:
        arr = array.array("f")
        arr.frombytes(row[0])
        return list(arr)
    vectors = _embed([key], timeout=8.0)
    if not vectors:
        return None
    vec = vectors[0]
    conn.execute("INSERT OR REPLACE INTO query_cache(q, model, dim, vec, at) "
                 "VALUES(?,?,?,?,?)",
                 (key, "fastembed-multilingual", len(vec), array.array("f", vec).tobytes(),
                  time.time()))
    conn.commit()
    return vec


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _fts_query(query: str) -> str:
    """Requête FTS5 : mots utiles seulement, en préfixe (« cherche » → « cherch* »)."""
    words = [w for w in re.findall(r"[\w\u0600-\u06FF]{3,}", _norm(query))
             if w not in _STOP][:12]
    return " OR ".join('"%s"*' % w.replace('"', "") for w in words)


def search(query: str, limit: int = 12) -> Dict[str, Any]:
    """Top outils pour une demande ; ``candidates`` = noms seulement."""
    limit = max(1, min(40, int(limit or 12)))
    conn = _conn()
    try:
        count = conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0]
        if not count:
            return {"ok": False, "error": "index vide : appeler build()",
                    "candidates": [], "results": []}
        fts: Dict[str, float] = {}
        match = _fts_query(query)
        if match:
            try:
                for name, rank in conn.execute(
                        "SELECT name, bm25(tools_fts, 6.0, 1.0) FROM tools_fts "
                        "WHERE tools_fts MATCH ? ORDER BY rank LIMIT 80", (match,)):
                    fts[str(name)] = float(rank)
            except sqlite3.OperationalError:
                fts = {}
        vectors = _vectors(conn)
        qvec = _query_vector(conn, query) if vectors else None
        names = set(fts) | (set(vectors) if qvec else set())
        if not names:
            names = {r[0] for r in conn.execute("SELECT name FROM tools LIMIT 400")}
        scored: List[Dict[str, Any]] = []
        categories = dict(conn.execute("SELECT name, category FROM tools").fetchall())
        best_fts = max((abs(v) for v in fts.values()), default=1.0) or 1.0
        for name in names:
            lex = abs(fts.get(name, 0.0)) / best_fts if fts else 0.0
            cos = _cosine(qvec, vectors.get(name) or []) if qvec else 0.0
            cos = max(0.0, cos)
            combined = 0.45 * lex + 0.55 * cos if qvec else lex
            if combined > 0:
                combined += _PREFERRED.get(name, 0.0)
            if combined <= 0:
                continue
            scored.append({"name": name, "score": round(combined, 4),
                           "lexical": round(lex, 4), "semantic": round(cos, 4),
                           "category": categories.get(name, "")})
        scored.sort(key=lambda r: (-r["score"], r["name"]))
        top = scored[:limit]
        return {"ok": True, "query": query, "embeddings": bool(qvec),
                "indexed": int(count), "results": top,
                "candidates": [r["name"] for r in top]}
    finally:
        conn.close()


def select_tools(text: str, limit: int = 14,
                 base: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Présélection prête pour la boucle : top ``limit`` + outils transverses.

    Ne lève jamais : index vide ou service d'embeddings absent -> ``ok: False``
    avec la raison, et l'appelant garde son routage de repli.
    """
    try:
        found = search(text, limit=limit)
    except Exception as exc:  # noqa: BLE001 - jamais bloquant
        return {"ok": False, "error": type(exc).__name__ + ": " + str(exc)[:160],
                "candidates": [], "results": [], "embeddings": False}
    if not found.get("ok"):
        return found
    names = list(found.get("candidates") or [])
    for name in (base or []):
        if name not in names:
            names.append(str(name))
    found["names"] = names
    return found


def stats() -> Dict[str, Any]:
    conn = _conn()
    try:
        total = conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0]
        with_vec = conn.execute("SELECT COUNT(*) FROM tool_vectors").fetchone()[0]
        cats = dict(conn.execute(
            "SELECT category, COUNT(*) FROM tools GROUP BY category ORDER BY 2 DESC"))
        return {"ok": True, "db": str(DB_PATH), "tools": int(total),
                "with_embeddings": int(with_vec), "categories": cats,
                "db_bytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0}
    finally:
        conn.close()
