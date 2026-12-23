# -*- coding: utf-8 -*-
"""keylife — cycle de vie des clés API : valide / dormante / morte / locale.

Vérification quotidienne par sondes BON MARCHÉ : uniquement des endpoints
GET gratuits (listes de modèles, compte) — jamais d'inférence ni de génération
pour savoir si une clé vit. Les sondes qui consomment un quota (pexels,
unsplash, nasa, owm) sont 1 appel/jour maximum.

États :
  valide    -> la sonde répond 2xx ;
  dormante  -> la clé est bonne mais le COMPTE/PROJET n'a pas la fonction
               activée (401/403/402 côté fournisseur : subscribe, billing,
               OAuth grant, modèle non ouvert) → action humaine listée ;
  morte     -> authentication_error persistante sans équivoque (401 invalid) ;
               un timeout/DNS (HTTP 0) n'est JAMAIS une clé morte : il reste
               « dormante » avec la note réseau ;
  locale    -> rien à sonder hors ligne (moteur, Postiz, coffre unifié).

La liste des actions qui n'appartiennent qu'à l'humain est écrite dans
KEYS_TODO.md (généré, sans secrets) et retransmise à l'agent par l'outil
`keys_status`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

ROOT = Path(__file__).resolve().parent.parent.parent
STATE_DB = ROOT / "gateway" / "capacity.db"
TODO_MD = ROOT / "KEYS_TODO.md"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36"}


def _env(path: Path) -> Dict[str, str]:
    d: Dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return d


ENV = _env(ROOT / ".env")
STUDIO = _env(ROOT / "youtube" / "youtube_clipper" / ".env")


def _vault_keys(platform: str) -> List[str]:
    dbp = Path(os.environ.get("FREEAPI_DB_PATH", str(ROOT / "freellmapi" / "data" / "freeapi.db")))
    if not dbp.exists():
        return []
    with closing(sqlite3.connect(dbp)) as db:
        rows = db.execute("SELECT encrypted_key FROM api_keys WHERE platform=? AND enabled=1",
                          (platform,)).fetchall()
    return [r[0][6:] for r in rows if r[0].startswith("PLAIN:")]


def _state_table() -> sqlite3.Connection:
    c = sqlite3.connect(STATE_DB, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS key_status("
              "name TEXT PRIMARY KEY, state TEXT, http INT, note TEXT, checked_at REAL)")
    return c


SOURCES: Dict[str, Any] = {
    # nom sonde -> (clé ou liste de clés, fonction probe -> (ok, http, note))
}


def _probe_get(url, headers=None, params=None, timeout=20):
    def f():
        try:
            r = requests.get(url, headers=headers, params=params, timeout=timeout)
            return r.status_code, r.text[:120]
        except requests.RequestException as exc:
            return 0, f"{type(exc).__name__}"
    return f


def build_probes() -> List[Dict[str, Any]]:
    P: List[Dict[str, Any]] = []

    def add(name, kind, status, http=0, note=""):
        P.append({"name": name, "kind": kind, "status": status, "http": http, "note": note})

    # --- LLM coffre : une sonde GET gratuite par compte ---
    for plat, url, hdr in (("google", "https://generativelanguage.googleapis.com/v1beta/models", None),
                           ("groq", "https://api.groq.com/openai/v1/models", "bearer"),
                           ("openrouter", "https://openrouter.ai/api/v1/models", "bearer"),
                           ("zhipu", "https://api.z.ai/api/paas/v4/models", "bearer"),
                           ("custom", "https://api.moondream.ai/v1/models", "bearer")):
        keys = _vault_keys(plat)
        for i, k in enumerate(keys, 1):
            if plat == "custom" and k == "no-key":
                add(f"llama-local", "locale", "locale")
                continue
            h = dict(UA)
            if hdr == "bearer":
                h["Authorization"] = f"Bearer {k}"
            u = url + (f"?key={k}" if plat == "google" else "")
            code, body = _probe_get(u, h, timeout=25)()
            if 200 <= code < 300:
                st = "valide"
            elif code in (401, 402, 403):
                st = "morte" if code == 401 and "invalid" in body.lower() else "dormante"
            else:
                st = "dormante"
            add(f"{plat}-sonde-{i}", "llm", st, code, body[:80].replace("\n", " "))
    # --- services non-LLM (.env) ---
    jina = ENV.get("JINA_API_KEY", "")
    code, body = _probe_get("https://api.jina.ai/v1/models", {**UA, "Authorization": f"Bearer {jina}"})()
    add("jina", "media", "valide" if code == 200 else "dormante", code, body[:60])
    code, body = _probe_get("https://api.elevenlabs.io/v1/user", {"xi-api-key": ENV.get("ELEVENLABS_API_KEY", "")})()
    add("elevenlabs", "media", "valide" if code == 200 else "morte" if code == 401 else "dormante",
        code, "abonnement requis" if code == 402 else body[:60])
    code, body = _probe_get("https://api.stability.ai/v1/user/account",
                            {"Authorization": f"Bearer {STUDIO.get('STABILITY_API_KEY', '')}"})()
    add("stability", "media", "valide" if code == 200 else "morte" if code == 401 else "dormante", code, body[:60])
    code, body = _probe_get("https://api.replicate.com/v1/account",
                            {"Authorization": f"Bearer {STUDIO.get('REPLICATE_API_KEY', '')}"})()
    add("replicate", "media", "valide" if code == 200 else "morte" if code == 401 else "dormante", code, body[:60])
    code, body = _probe_get("https://newsapi.org/v2/top-headlines?pageSize=1&country=fr",
                            params={"apiKey": ENV.get("NEWSAPI_KEY", "")})()
    add("newsapi", "data", "valide" if code == 200 else "dormante", code, body[:60])
    code, body = _probe_get("https://maps.googleapis.com/maps/api/geocode/json",
                            params={"address": "Kinshasa", "key": ENV.get("GOOGLE_MAPS_KEY", "")})()
    st = "valide" if code == 200 and '"OK"' in body else "dormante"
    add("google_maps", "data", st, code, "Geocoding API à activer sur le projet" if st == "dormante" else "")
    code, body = _probe_get("https://api.openweathermap.org/data/2.5/weather",
                            params={"q": "Kinshasa", "appid": ENV.get("OPENWEATHERMAP_API_KEY", "")})()
    add("openweathermap", "data", "valide" if code == 200 else "dormante",
        code, "Subscribe au plan gratuit (home.openweathermap.org/subscriptions)" if code == 401 else "")
    code, body = _probe_get("https://api.pexels.com/videos/search",
                            headers={"Authorization": STUDIO.get("PEXELS_API_KEY", "")},
                            params={"query": "a", "per_page": 1})()
    add("pexels", "media", "valide" if code == 200 else "morte" if code == 401 else "dormante", code, body[:60])
    code, body = _probe_get("https://api.unsplash.com/search/photos",
                            headers={"Authorization": "Client-ID " + STUDIO.get("UNSPLASH_ACCESS_KEY", "")},
                            params={"query": "a", "per_page": 1})()
    add("unsplash", "media", "valide" if code == 200 else "morte" if code == 401 else "dormante", code, body[:60])
    code, body = _probe_get("https://api.nasa.gov/planetary/apod",
                            params={"api_key": STUDIO.get("NASA_API_KEY", "")})()
    add("nasa", "media", "valide" if code == 200 else "dormante", code, body[:60])
    code, body = _probe_get("https://api.coverr.co/videos",
                            headers={"Authorization": STUDIO.get("COVERR_API_KEY", "")},
                            params={"query": "a", "per_page": 1})()
    add("coverr", "media", "valide" if code == 200 else "morte" if code == 401 else "dormante", code, body[:60])
    try:
        r = requests.post("https://freesound.org/apiv2/oauth2/access_token/",
                         data={"grant_type": "client_credentials",
                               "client_id": STUDIO.get("FREESOUND_CLIENT_ID", ""),
                               "client_secret": STUDIO.get("FREESOUND_CLIENT_SECRET", "")}, timeout=25)
        add("freesound", "media", "valide" if r.ok else "dormante", r.status_code,
            "grant client_credentials à activer sur l'app Freesound" if not r.ok else "")
    except requests.RequestException as exc:
        add("freesound", "media", "dormante", 0, str(exc)[:60])
    # llamaparse : pas d'endpoint GET gratuit — sonde = job status connu (léger)
    code, body = _probe_get("https://api.cloud.llamaindex.ai/api/v2/parse",
                            headers={"Authorization": f"Bearer {ENV.get('LLAMAPARSE_API_KEY', '')}", **UA},
                            params={"p": 1})()
    add("llamaparse", "data", "valide" if code == 200 else "dormante", code, body[:60])
    # locaux
    try:
        ok = requests.get("http://localhost:3001/livez", timeout=3).status_code == 200
    except requests.RequestException:
        ok = False
    add("freellmapi", "locale", "locale" if ok else "hors ligne", 0, "")
    try:
        ok = requests.get("http://127.0.0.1:8002/api/health", timeout=3).status_code == 200
    except requests.RequestException:
        ok = False
    add("postiz", "locale", "locale" if ok else "hors ligne", 0, "")
    return P


HUMAN_ACTIONS = {
    "openweathermap": "Ouvrir home.openweathermap.org/subscriptions → « Subscribe » au plan Current & Forecast GRATUIT (0 $)",
    "google_maps": "Console Google Cloud du projet de la clé → APIs & Services → activer « Geocoding API »",
    "elevenlabs": "elevenlabs.io → souscrire un plan (actuel: payment_required) ou assumer le TTS Gemini/Piper",
    "freesound": "freesound.org → Manage apps → cocher le grant « client_credentials / OAuth2 for non-API key applications »",
    "zhipu": "Sur api.z.ai/open.bigmodel.cn : vérifier les modèles ouverts au compte (glm-4v-flash et cogview-3-flash = Unknown Model)",
}


def run(force: bool = False) -> Dict[str, Any]:
    """Audit complet (1×/jour max sauf force). Retourne le résumé."""
    with closing(_state_table()) as c:
        row = c.execute("SELECT MAX(checked_at) FROM key_status").fetchone()
        last = float(row[0] or 0)
    if not force and time.time() - last < 20 * 3600:
        return {"skipped": True, "last_check_age_h": round((time.time() - last) / 3600, 1)}
    probes = build_probes()
    with closing(_state_table()) as c, c:
        for p in probes:
            c.execute("INSERT INTO key_status(name,state,http,note,checked_at) VALUES(?,?,?,?,?) "
                      "ON CONFLICT(name) DO UPDATE SET state=excluded.state, http=excluded.http, "
                      "note=excluded.note, checked_at=excluded.checked_at",
                      (p["name"], p["status"], p["http"], p["note"], time.time()))
    # KEYS_TODO.md — actions humaines uniquement
    dead = [p for p in probes if p["status"] in ("dormante", "morte")]
    lines = ["# KEYS_TODO — ce que seul l'humain peut faire", "",
             f"Généré par keylife.py le {time.strftime('%Y-%m-%d %H:%M')}. "
             "Les sondes sont gratuites (GET), tournent 1×/jour.", "",
             "| clé | état | action humaine |", "|---|---|---|"]
    for p in sorted(dead, key=lambda x: (x["status"], x["name"])):
        act = next((a for k, a in HUMAN_ACTIONS.items() if k in p["name"]), f"vérifier le compte ({p['note'][:60]})")
        lines.append(f"| {p['name']} | {p['status']} ({p['http']}) | {act} |")
    if not dead:
        lines.append("| — | tout vivant | aucune action |")
    TODO_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"skipped": False, "total": len(probes),
            "valide": sum(1 for p in probes if p["status"] == "valide"),
            "dormant": sum(1 for p in probes if p["status"] == "dormante"),
            "morts": sum(1 for p in probes if p["status"] == "morte"),
            "todo": str(TODO_MD)}


def status_text() -> str:
    with closing(_state_table()) as c:
        rows = c.execute("SELECT name,state,http,note,checked_at FROM key_status ORDER BY state, name").fetchall()
    if not rows:
        return "Aucun audit de clés encore exécuté (keys_audit quotidien planifié)."
    groups: Dict[str, List[str]] = {}
    for name, state, http, note, ts in rows:
        age_h = (time.time() - ts) / 3600
        groups.setdefault(state, []).append(f"{name} [{http or '-'}] {note[:50]}")
    out = [f"CYCLE DE VIE DES CLÉS (dernier audit {'ok' if groups else '-'}) :"]
    for st in ("valide", "locale", "dormante", "morte", "hors ligne"):
        if st in groups:
            out.append(f"  {st.upper()} ({len(groups[st])}) : " + "; ".join(groups[st]))
    if groups.get("dormante") or groups.get("morte"):
        out.append("  → actions humaines listées dans KEYS_TODO.md")
    return "\n".join(out)
