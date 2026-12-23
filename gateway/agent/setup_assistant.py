"""Assistant de configuration : diagnostic guidé, sans jamais lire un secret.

Chaque composant est testé par un appel réel et peu coûteux. Les valeurs de
clés ne sortent jamais : seuls les NOMS de références du coffre et la présence
de variables d'environnement sont rapportés.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

import requests

ROOT = Path(__file__).resolve().parent.parent.parent


def _vault_names() -> List[Dict[str, str]]:
    try:
        from gateway.agent import vault
        return [{"name": s.get("name", ""), "kind": s.get("kind", "")}
                for s in vault.list_secrets()]
    except Exception:
        return []


def _has_secret(names: List[Dict[str, str]], *needles: str) -> bool:
    for item in names:
        label = (item.get("name") or "").lower()
        if any(n in label for n in needles):
            return True
    return False


def _http(url: str, timeout: float = 4.0) -> Dict[str, Any]:
    try:
        r = requests.get(url, timeout=timeout)
        return {"ok": 200 <= r.status_code < 400, "http": r.status_code}
    except requests.RequestException as exc:
        return {"ok": False, "http": 0, "error": type(exc).__name__}


def _freellmapi(names: List[Dict[str, str]]) -> Dict[str, Any]:
    live = _http("http://127.0.0.1:3001/livez", 3)
    db = ROOT / "freellmapi" / "data" / "freeapi.db"
    providers: List[str] = []
    db_error = ""
    if db.exists():
        try:
            with sqlite3.connect(str(db), timeout=5) as conn:
                providers = [str(r[0]) for r in conn.execute(
                    "SELECT DISTINCT platform FROM api_keys WHERE enabled=1")]
        except Exception as exc:  # noqa: BLE001
            db_error = type(exc).__name__
    ready = bool(live["ok"] and providers)
    return {
        "id": "freellmapi", "label": "FreeLLMAPI (agrégateur cloud)",
        "state": "ready" if ready else ("partial" if live["ok"] else "offline"),
        "checks": [
            {"name": "service /livez", "ok": bool(live["ok"]), "detail": live},
            {"name": "fournisseurs activés", "ok": bool(providers),
             "detail": {"count": len(providers), "platforms": providers,
                        "error": db_error}},
        ],
        "next_steps": [] if ready else [
            "Démarrer FreeLLMAPI : python launcher.py start --only freellmapi",
            "Ajouter une clé provider dans FreeLLMAPI (:3001) ; la clé est chiffrée hors dépôt.",
        ],
    }


def _postiz(names: List[Dict[str, str]]) -> Dict[str, Any]:
    live = _http("http://127.0.0.1:8002/api/health", 3)
    env_creds = bool(os.environ.get("POSTIZ_EMAIL") and os.environ.get("POSTIZ_PASSWORD"))
    vault_creds = _has_secret(names, "postiz")
    creds = env_creds or vault_creds
    return {
        "id": "postiz", "label": "Postiz (publication sociale)",
        "state": "ready" if (live["ok"] and creds) else ("partial" if live["ok"] else "offline"),
        "checks": [
            {"name": "service /api/health", "ok": bool(live["ok"]), "detail": live},
            {"name": "identifiants", "ok": creds,
             "detail": {"env": env_creds, "vault_ref": vault_creds,
                        "values_exposed": False}},
        ],
        "next_steps": [] if (live["ok"] and creds) else [
            "Démarrer Postiz : python launcher.py start --only postiz",
            "Définir POSTIZ_EMAIL / POSTIZ_PASSWORD dans .env (hors git), ou saisir les clés dans le chat pour capture automatique.",
        ],
    }


def _email(names: List[Dict[str, str]]) -> Dict[str, Any]:
    env_imap = any(os.environ.get(k) for k in ("IMAP_HOST", "SMTP_HOST", "EMAIL_HOST"))
    vault_mail = _has_secret(names, "imap", "smtp", "email")
    # Aucun connecteur email n'est encore livré : ne jamais prétendre le contraire.
    return {
        "id": "email", "label": "Email (IMAP/SMTP)",
        "state": "not_configured",
        "checks": [
            {"name": "variables IMAP/SMTP", "ok": env_imap,
             "detail": {"values_exposed": False}},
            {"name": "références coffre", "ok": vault_mail,
             "detail": {"vault_ref": vault_mail}},
            {"name": "connecteur livré", "ok": False,
             "detail": "lecture/envoi email non implémentés dans cette version"},
        ],
        "next_steps": [
            "Le connecteur email n'est pas encore livré : ne pas annoncer l'envoi.",
            "Préparer IMAP_HOST/IMAP_USER/IMAP_PASSWORD et SMTP_HOST/SMTP_USER/SMTP_PASSWORD dans .env.",
        ],
    }


def _llm(names: List[Dict[str, str]]) -> Dict[str, Any]:
    engine = _http("http://127.0.0.1:8900/health", 3)
    free = _http("http://127.0.0.1:3001/livez", 3)
    ready = bool(engine["ok"] or free["ok"])
    return {
        "id": "llm", "label": "Moteurs LLM (local + cloud)",
        "state": "ready" if ready else "offline",
        "checks": [
            {"name": "llama.cpp local :8900", "ok": bool(engine["ok"]), "detail": engine},
            {"name": "FreeLLMAPI :3001", "ok": bool(free["ok"]), "detail": free},
        ],
        "next_steps": [] if ready else ["Démarrer la pile : start.bat"],
    }


def status() -> Dict[str, Any]:
    names = _vault_names()
    components = [_llm(names), _freellmapi(names), _postiz(names), _email(names)]
    for comp in components:
        comp["ok"] = comp["state"] == "ready"
    return {
        "ok": all(c["ok"] for c in components if c["id"] != "email"),
        "components": components,
        "vault_refs": len(names),
        "values_exposed": False,
        "usage": ("GET /setup/status pour le diagnostic ; POST /setup/check "
                  "pour relancer. Les valeurs de secrets ne sont jamais renvoyées."),
    }
