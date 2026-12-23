# -*- coding: utf-8 -*-
"""Adaptateurs HTTP réels vers les apps locales et les APIs externes.

Chaque capacité expose une route VÉRIFIÉE dans le code de l'app (ou la doc du
fournisseur), avec : validation d'arguments, délai, réessais sur erreurs
transitoires, erreur explicite (jamais de valeur simulée), et pour les fichiers
un aller-retour complet (lecture locale -> app -> téléchargement shared/).

Ce module enregistre lui-même ses capacités dans le registre unique.
"""
from __future__ import annotations

import asyncio
import html.parser
import json
import mimetypes
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

import httpx

from gateway.agent import capacity
from gateway.agent.capabilities import Capability, REGISTRY
from gateway import net_guard
from gateway import postiz_tools
from gateway import tools_pdf as pdf_tools

ROOT = Path(__file__).resolve().parents[2]
SHARED = ROOT / "shared"
DOWNLOADS = SHARED / "downloads"
UPLOADS = SHARED / "uploads"
PDF_OUT = SHARED / "pdf"
for _p in (DOWNLOADS, UPLOADS, PDF_OUT):
    _p.mkdir(parents=True, exist_ok=True)

PROVIDERS: Dict[str, Tuple[str, float]] = {
    "pc_app": (os.environ.get("PC_APP_URL", "http://127.0.0.1:8080"), 60.0),
    "pdfsurgeon": (os.environ.get("PDFSURGEON_URL", "http://127.0.0.1:5100"), 300.0),
    "coderr": (os.environ.get("CODERR_URL", "http://127.0.0.1:8787"), 120.0),
    "postiz": (os.environ.get("POSTIZ_URL", "http://127.0.0.1:8002"), 30.0),
    "newsapi": ("https://newsapi.org/v2", 25.0),
    "jina": ("https://api.jina.ai", 60.0),
    "openweathermap": ("https://api.openweathermap.org", 25.0),
    "google_maps": ("https://maps.googleapis.com", 25.0),
}


class HttpCapError(RuntimeError):
    pass


def _base(provider: str) -> str:
    return PROVIDERS[provider][0].rstrip("/")


async def _request(provider: str, method: str, path: str, *,
                   params: Optional[Dict[str, Any]] = None,
                   json_body: Any = None, content: Any = None,
                   headers: Optional[Dict[str, str]] = None,
                   timeout: Optional[float] = None,
                   raw: bool = False, retries: int = 2) -> Any:
    base, default_timeout = PROVIDERS[provider]
    url = f"{base.rstrip('/')}/{str(path).lstrip('/')}"
    hdrs = {"Accept": "application/json", **(headers or {})}
    tmo = float(timeout or default_timeout)
    last: Optional[Exception] = None
    for attempt in range(max(1, retries + 1)):
        try:
            async with httpx.AsyncClient(timeout=tmo, follow_redirects=True) as client:
                r = await client.request(method, url, params=params, json=json_body,
                                         content=content, headers=hdrs)
            if r.status_code >= 500 and attempt < retries:
                last = HttpCapError(f"HTTP {r.status_code}: {r.text[:160]}")
                await asyncio.sleep(min(4.0, 0.5 * (2 ** attempt)))
                continue
            if r.status_code >= 400:
                detail = r.text[:400]
                try:
                    payload = r.json()
                    detail = str(payload.get("detail") or payload.get("error_message")
                                 or payload.get("error") or payload.get("description")
                                 or payload)[:400]
                except Exception:
                    pass
                raise HttpCapError(f"{provider} {method} {path} -> HTTP {r.status_code} : {detail}")
            if raw:
                return r.content
            try:
                return r.json()
            except Exception:
                return {"text": r.text[:20000]}
        except (httpx.ConnectError, httpx.TimeoutException, httpx.ReadError) as exc:
            last = exc
            if attempt < retries:
                await asyncio.sleep(min(4.0, 0.5 * (2 ** attempt)))
                continue
        except HttpCapError:
            raise
    raise HttpCapError(f"{provider} injoignable après {retries + 1} tentative(s) : "
                       f"{type(last).__name__ if last else 'inconnu'} — {last}")


def _dump(value: Any, limit: int = 30000) -> str:
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, indent=1, default=str)
    else:
        text = str(value)
    if len(text) > limit:
        text = text[:limit] + "\n…(tronqué)"
    return text


def _safe_name(name: str, default: str = "fichier") -> str:
    base = Path(str(name or "")).name
    base = re.sub(r"[^\w.\- ()]+", "_", base, flags=re.UNICODE).strip(" .")
    return base[:120] or default


def _unique(directory: Path, stem: str, suffix: str) -> Path:
    candidate = directory / f"{stem}{suffix}"
    i = 2
    while candidate.exists():
        candidate = directory / f"{stem}_{i}{suffix}"
        i += 1
    return candidate


def _local_file(path: str) -> Optional[Path]:
    raw = str(path or "").strip().strip('"')
    if not raw:
        return None
    p = Path(raw.replace("\\", "/"))
    if p.is_file():
        return p
    for cand in (SHARED / p, UPLOADS / p, PDF_OUT / p, DOWNLOADS / p,
                 Path.cwd() / p):
        if cand.is_file():
            return cand
    return None


# --------------------------------------------------------------------------
# Schémas et enregistrement
# --------------------------------------------------------------------------

_UNSET = object()


def _p(type_: str, desc: str, enum: Optional[Sequence[str]] = None,
       default: Any = _UNSET) -> Dict[str, Any]:
    out: Dict[str, Any] = {"type": type_, "description": desc}
    if enum:
        out["enum"] = list(enum)
    if default is not _UNSET:
        out["default"] = default
    return out


def _schema(props: Dict[str, Any], required: Sequence[str] = (),
            extra: bool = False) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": bool(extra)}


SIMPLE: List[Dict[str, Any]] = []


def _add(name: str, provider: str, method: str, path: str, *,
         description: str, props: Dict[str, Any], required: Sequence[str] = (),
         query: Optional[Dict[str, str]] = None, body: Optional[Dict[str, str]] = None,
         risk: str = "read", category: str = "", group: str = "",
         requires_env: Sequence[str] = (), limits: str = "", cost: str = "",
         alternatives: Sequence[str] = (), terms: str = "", handler: str = "",
         output: str = "", timeout: float = 0.0) -> None:
    cap = Capability(
        id=name, description=description, category=category or "systeme",
        group=group or provider, kind="http", schema=_schema(props, required),
        risk=risk, requires_env=list(requires_env), limits=limits, cost=cost,
        alternatives=list(alternatives), terms=terms, provider=provider,
        method=method, path=path, handler=handler, output=output,
    )
    SIMPLE.append({"cap": cap, "query": query or {}, "body": body or {},
                   "timeout": timeout})


# --------------------------------------------------------------------------
# pc_app (:8080) — état, fichiers, agents délégués, études
# --------------------------------------------------------------------------

_add("app_status", "pc_app", "GET", "/api/status",
     description="État du moteur local et de l'application (modèle chargé, prêt, RAM).",
     props={}, category="systeme", terms="état statut moteur chargé prêt sante")
_add("app_models", "pc_app", "GET", "/api/models",
     description="Liste les modèles locaux réellement présents sur le disque.",
     props={}, category="systeme", terms="modèles llm gguf disponibles")
_add("app_stats", "pc_app", "GET", "/api/stats",
     description="Compteurs d'usage, CPU, RAM, uptime de l'application locale.",
     props={}, category="systeme", terms="statistiques performances cpu ram")
_add("app_system_info", "pc_app", "GET", "/api/system",
     description="Informations système détaillées (OS, GPU, disques, réseau).",
     props={}, category="systeme", terms="système matériel gpu disque os")
_add("app_logs", "pc_app", "GET", "/api/logs",
     description="Dernières lignes du journal de l'application locale.",
     props={"since": _p("integer", "Ne renvoyer que les entrées après ce numéro"),
            "limit": _p("integer", "Nombre de lignes (1-500)", default=200)},
     query={"since": "since", "limit": "limit"}, category="systeme",
     terms="journal logs erreurs diagnostic", limits="500 lignes maximum")
_add("app_settings_get", "pc_app", "GET", "/api/settings",
     description="Réglages persistés de l'application locale.",
     props={}, category="systeme", terms="réglages configuration paramètres")
_add("app_list", "pc_app", "GET", "/api/apps",
     description="Liste les applications locales connues avec leur port et leur état.",
     props={}, category="systeme", terms="applications services ports disponibles")
_add("app_start", "pc_app", "POST", "/api/apps/{name}/start",
     description="Démarre une application locale déclarée (port, commande, dossier).",
     props={"name": _p("string", "Nom de l'application (voir app_list)")},
     required=["name"], risk="write_reversible", category="systeme",
     terms="démarrer lancer service application", limits="commande déclarée uniquement")
_add("app_stop", "pc_app", "POST", "/api/apps/{name}/stop",
     description="Arrête une application locale précédemment lancée.",
     props={"name": _p("string", "Nom de l'application")},
     required=["name"], risk="irreversible", category="systeme",
     terms="arrêter stopper service application")
_add("conversation_list", "pc_app", "GET", "/api/conversations",
     description="Liste les conversations sauvegardées (historique).",
     props={}, category="memoire", terms="historique conversations sauvegardées")
_add("conversation_get", "pc_app", "GET", "/api/conversations/{conversation_id}",
     description="Lit une conversation sauvegardée par son identifiant.",
     props={"conversation_id": _p("string", "Identifiant de la conversation")},
     required=["conversation_id"], category="memoire", terms="lire conversation historique")
_add("conversation_delete", "pc_app", "DELETE", "/api/conversations/{conversation_id}",
     description="Supprime définitivement une conversation sauvegardée.",
     props={"conversation_id": _p("string", "Identifiant de la conversation")},
     required=["conversation_id"], risk="irreversible", category="memoire",
     terms="supprimer conversation historique")
_add("file_list", "pc_app", "GET", "/api/files",
     description="Liste les fichiers et dossiers du workspace pc_app.",
     props={"path": _p("string", "Sous-dossier relatif (vide = racine)", default="")},
     query={"path": "path"}, category="documents", terms="fichiers dossier workspace lister")
_add("file_read", "pc_app", "GET", "/api/files/content",
     description="Lit le contenu texte d'un fichier du workspace pc_app.",
     props={"path": _p("string", "Chemin relatif du fichier"),
            "offset": _p("integer", "Décalage en lignes", default=0),
            "limit": _p("integer", "Nombre de lignes", default=2000)},
     required=["path"], query={"path": "path", "offset": "offset", "limit": "limit"},
     category="documents", terms="lire fichier contenu texte")
_add("file_save", "pc_app", "POST", "/api/files/save",
     description="Écrit un fichier texte dans le workspace pc_app (créé ou remplacé).",
     props={"name": _p("string", "Chemin relatif du fichier"),
            "content": _p("string", "Contenu texte complet")},
     required=["name", "content"], body={"name": "name", "content": "content"},
     risk="write_reversible", category="documents",
     terms="écrire sauvegarder fichier texte")
_add("file_delete", "pc_app", "DELETE", "/api/files",
     description="Supprime un fichier du workspace pc_app.",
     props={"name": _p("string", "Chemin relatif du fichier")},
     required=["name"], query={"name": "name"}, risk="irreversible",
     category="documents", terms="supprimer effacer fichier")
_add("file_mkdir", "pc_app", "POST", "/api/files/folder",
     description="Crée un dossier dans le workspace pc_app.",
     props={"path": _p("string", "Chemin relatif du dossier")},
     required=["path"], body={"path": "path"}, risk="write_reversible",
     category="documents", terms="créer dossier répertoire")
_add("pdf_job_start", "pc_app", "POST", "/api/pdf/jobs",
     description="Lance l'extraction de texte PDF en tâche de fond (gros documents).",
     props={"file": _p("string", "Chemin du PDF dans le workspace"),
            "lang": _p("string", "Langue OCR", default="fra"),
            "ocr": _p("boolean", "Activer l'OCR", default=False)},
     required=["file"], risk="write_reversible", category="documents",
     terms="extraction pdf tâche fond ocr", limits="file d'attente locale")
_add("pdf_job_status", "pc_app", "GET", "/api/pdf/jobs/{job_id}",
     description="État d'une extraction PDF de fond.",
     props={"job_id": _p("string", "Identifiant du job PDF")},
     required=["job_id"], category="documents", terms="état extraction pdf progression")
_add("pdf_job_cancel", "pc_app", "DELETE", "/api/pdf/jobs/{job_id}",
     description="Annule une extraction PDF de fond.",
     props={"job_id": _p("string", "Identifiant du job PDF")},
     required=["job_id"], risk="write_reversible", category="documents",
     terms="annuler extraction pdf")
_add("pc_research_start", "pc_app", "POST", "/api/research",
     description="Lance une enquête OSINT approfondie (recherche web, DNS, WHOIS, TLS).",
     props={"query": _p("string", "Sujet ou question de l'enquête"),
            "mission": _p("string", "Mission d'enquête (facultatif)", default="")},
     required=["query"], body={"query": "query", "mission": "mission"},
     risk="write_reversible", category="recherche", terms="enquête osint whois dns archives",
     limits="verrou moteur pc_app, plusieurs minutes", alternatives=["deep_research"])
_add("pc_research_status", "pc_app", "GET", "/api/research/status",
     description="Progression et résultat de l'enquête OSINT en cours.",
     props={}, category="recherche", terms="progression enquête osint")
_add("pc_research_cancel", "pc_app", "POST", "/api/research/cancel",
     description="Annule l'enquête OSINT en cours.",
     props={}, risk="write_reversible", category="recherche", terms="annuler enquête")
_add("pc_task_start", "pc_app", "POST", "/api/tasks",
     description="Lance TaskFlow : décomposition et exécution d'une grande tâche.",
     props={"task": _p("string", "Tâche complète à exécuter")},
     required=["task"], body={"task": "task"}, risk="write_reversible",
     category="automatisation", terms="grande tâche taskflow décomposer étapes",
     limits="6 sous-tâches, budget 420 s", alternatives=["taskflow"])
_add("pc_task_status", "pc_app", "GET", "/api/tasks/status",
     description="Progression et rapport de TaskFlow.",
     props={}, category="automatisation", terms="progression taskflow rapport")
_add("pc_task_cancel", "pc_app", "POST", "/api/tasks/cancel",
     description="Annule TaskFlow en cours.",
     props={}, risk="write_reversible", category="automatisation", terms="annuler taskflow")
_add("aider_status", "pc_app", "GET", "/api/agent/status",
     description="État de l'agent éditeur Aider (en cours, journal, résultat).",
     props={}, category="developpement", terms="aider éditeur état")
_add("aider_stop", "pc_app", "POST", "/api/agent/stop",
     description="Arrête l'agent éditeur Aider.",
     props={}, risk="write_reversible", category="developpement", terms="arrêter aider")
_add("model_load", "pc_app", "POST", "/api/load",
     description="Charge un modèle local dans le moteur (peut prendre plusieurs minutes).",
     props={"model": _p("string", "Nom ou chemin du modèle")},
     required=["model"], body={"model": "model"}, risk="write_reversible",
     category="systeme", terms="charger modèle moteur", limits="verrou moteur")
_add("workspace_git_init", "pc_app", "POST", "/api/workspace/git/init",
     description="Initialise Git dans le workspace pc_app et crée .gitignore.",
     props={}, risk="write_reversible", category="developpement", terms="git initialiser versionner")

# --------------------------------------------------------------------------
# coderr (:8787) — agent de code, contexte, outils, tests
# --------------------------------------------------------------------------

_add("code_status", "coderr", "GET", "/api/status",
     description="État de l'agent de code coderr (session, rôle, tâche en cours).",
     props={}, category="developpement", terms="agent code état session rôle")
_add("code_files", "coderr", "GET", "/api/files",
     description="Liste les fichiers vus par l'agent de code.",
     props={}, category="developpement", terms="fichiers code lister")
_add("code_context", "coderr", "GET", "/api/context",
     description="Contexte courant de l'agent de code (fichiers, notes, extraits).",
     props={}, category="developpement", terms="contexte code fichiers notes")
_add("code_context_add_file", "coderr", "POST", "/api/context/add-file",
     description="Ajoute un fichier au contexte de l'agent de code.",
     props={"path": _p("string", "Chemin du fichier")},
     required=["path"], body={"path": "path"}, risk="write_reversible",
     category="developpement", terms="ajouter fichier contexte code")
_add("code_context_add_note", "coderr", "POST", "/api/context/add-note",
     description="Ajoute une note au contexte de l'agent de code.",
     props={"text": _p("string", "Texte de la note"),
            "kind": _p("string", "Type de note", default="note")},
     required=["text"], body={"text": "text", "kind": "kind"},
     risk="write_reversible", category="developpement", terms="note contexte code")
_add("code_context_add_code", "coderr", "POST", "/api/context/add-code",
     description="Ajoute un extrait de code au contexte de l'agent de code.",
     props={"text": _p("string", "Code à ajouter")},
     required=["text"], body={"text": "text"}, risk="write_reversible",
     category="developpement", terms="extrait code contexte")
_add("code_confirm", "coderr", "POST", "/api/action/confirm",
     description="Confirme l'action en attente de validation humaine dans coderr.",
     props={}, risk="write_reversible", category="developpement",
     terms="confirmer action code", limits="action déjà proposée par coderr")
_add("code_reject", "coderr", "POST", "/api/action/reject",
     description="Rejette l'action en attente dans coderr.",
     props={}, risk="write_reversible", category="developpement", terms="rejeter action code")
_add("code_cancel", "coderr", "POST", "/api/cancel",
     description="Annule la tâche de code en cours.",
     props={}, risk="write_reversible", category="developpement", terms="annuler code")
_add("code_patch_apply", "coderr", "POST", "/api/patch/apply",
     description="Applique un patch texte (diff unifié) dans coderr.",
     props={"text": _p("string", "Patch à appliquer")},
     required=["text"], body={"text": "text"}, risk="write_reversible",
     category="developpement", terms="appliquer patch diff")
_add("code_files_create", "coderr", "POST", "/api/files/create",
     description="Crée des fichiers via l'agent de code (format demandé par coderr).",
     props={"text": _p("string", "Spécification/description des fichiers")},
     required=["text"], body={"text": "text"}, risk="write_reversible",
     category="developpement", terms="créer fichiers code")
_add("code_plan_apply", "coderr", "POST", "/api/plan/apply",
     description="Fait exécuter un plan par l'agent de code.",
     props={"request": _p("string", "Demande d'origine"),
            "plan": _p("string", "Plan à exécuter")},
     required=["request", "plan"], body={"request": "request", "plan": "plan"},
     risk="write_reversible", category="developpement", terms="exécuter plan code")
_add("code_tests_run", "coderr", "POST", "/api/tests/run",
     description="Lance les tests du projet via coderr.",
     props={}, risk="write_reversible", category="developpement",
     terms="tests exécuter projet")
_add("code_tool_run", "coderr", "POST", "/api/tool/run",
     description="Appelle un outil interne de coderr (write_file, run_cmd, read_file…).",
     props={"tool": _p("string", "Nom de l'outil coderr"),
            "args": _p("object", "Arguments de l'outil")},
     required=["tool"], body={"tool": "tool", "args": "args"},
     risk="write_reversible", category="developpement",
     terms="outil coderr write_file run_cmd", limits="liste blanche par rôle coderr")
_add("code_models", "coderr", "GET", "/api/models",
     description="Modèles disponibles pour coderr.",
     props={}, category="developpement", terms="modèles code")
_add("code_model_select", "coderr", "POST", "/api/model/select",
     description="Sélectionne le modèle de l'agent de code.",
     props={"model": _p("string", "Identifiant du modèle")},
     required=["model"], body={"model": "model"}, risk="write_reversible",
     category="developpement", terms="choisir modèle code")
_add("code_import", "coderr", "POST", "/api/external/import",
     description="Importe un fichier externe dans le contexte de coderr.",
     props={"text": _p("string", "Chemin ou contenu à importer")},
     required=["text"], body={"text": "text"}, risk="write_reversible",
     category="developpement", terms="importer fichier code")

# --------------------------------------------------------------------------
# Postiz (:8002) — social, brouillons uniquement
# --------------------------------------------------------------------------

_add("social_media_list", "postiz", "GET", "/media/list",
     description="Liste les médias téléversés dans Postiz.",
     props={}, category="social", terms="médias images postiz lister", handler="postiz_media_list")
_add("social_integration_list", "postiz", "GET", "/integrations/list",
     description="Liste les canaux sociaux connectés dans Postiz.",
     props={}, category="social", terms="canaux connectés réseaux sociaux", handler="postiz_integration_list")
_add("social_post_list", "postiz", "GET", "/posts",
     description="Liste les posts et brouillons Postiz.",
     props={}, category="social", terms="posts brouillons publications lister", handler="postiz_post_list")
_add("social_post_delete", "postiz", "DELETE", "/posts/{post_id}",
     description="Supprime un BROUILLON Postiz (jamais un post publié).",
     props={"post_id": _p("string", "Identifiant du brouillon")},
     required=["post_id"], risk="write_reversible", category="social",
     terms="supprimer brouillon post", handler="postiz_post_delete")
_add("social_post_reschedule", "postiz", "PUT", "/posts/{post_id}/date",
     description="Reprogramme la date d'un brouillon Postiz.",
     props={"post_id": _p("string", "Identifiant du brouillon"),
            "date": _p("string", "Date ISO 8601")},
     required=["post_id", "date"], risk="write_reversible", category="social",
     terms="reprogrammer date brouillon", handler="postiz_reschedule")
_add("social_publish_now", "postiz", "POST", "/posts/{post_id}/now",
     description="Publie immédiatement un post — exige confirm=true (action irréversible).",
     props={"post_id": _p("string", "Identifiant du post"),
            "confirm": _p("boolean", "Confirmation humaine explicite", default=False)},
     required=["post_id"], risk="irreversible", category="social",
     terms="publier maintenant immédiat", handler="postiz_publish_now",
     limits="refusé sans confirm=true ; OAuth humain requis")

# --------------------------------------------------------------------------
# API externes : NewsAPI, extraction de page, embeddings Jina
# --------------------------------------------------------------------------

_add("news_search", "newsapi", "GET", "/everything",
     description="Recherche d'articles de presse récents via NewsAPI (dates, langue, sources).",
     props={"query": _p("string", "Mots-clés de recherche"),
            "language": _p("string", "Langue ISO 639-1", enum=["fr", "en", "ar", "es", "de"]),
            "from_date": _p("string", "Date de début ISO (AAAA-MM-JJ)"),
            "page_size": _p("integer", "Nombre d'articles (1-20)", default=10),
            "sort_by": _p("string", "Tri", enum=["relevancy", "popularity", "publishedAt"],
                          default="publishedAt")},
     required=["query"], risk="read", category="recherche",
     requires_env=["NEWSAPI_KEY"], limits="NewsAPI gratuit : 100 requêtes/jour, 20 articles max",
     cost="quota newsapi", alternatives=["web_search"], handler="news_search",
     terms="actualité presse news headlines articles récents")
_add("page_extract", "pc_app", "GET", "/",
     description="Télécharge une page web publique et en extrait le texte lisible (anti-SSRF).",
     props={"url": _p("string", "URL http(s) publique"),
            "max_chars": _p("integer", "Longueur maximale du texte", default=12000)},
     required=["url"], risk="read", category="recherche",
     alternatives=["jina_read", "web_search"], handler="page_extract",
     terms="lire page web extraire texte article", limits="3 Mo, http(s) public uniquement")
_add("jina_embed", "jina", "POST", "/v1/embeddings",
     description="Calcule des embeddings sémantiques (jina-embeddings-v3) pour un ou plusieurs textes.",
     props={"texts": _p("array", "Liste de textes (max 32)"),
            "task": _p("string", "Usage", enum=["text-matching", "retrieval.passage",
                                                  "retrieval.query", "classification"],
                       default="text-matching"),
            "save_to": _p("string", "Fichier JSON de sortie dans shared/embeddings")},
     required=["texts"], risk="read", category="recherche",
     requires_env=["JINA_API_KEY"], cost="quota jina", handler="jina_embed",
     limits="32 textes, 8192 tokens chacun", alternatives=["memory_search"],
     terms="embeddings vecteurs similarité sémantique")


# --------------------------------------------------------------------------
# Exécution générique
# --------------------------------------------------------------------------

def _qvalue(v: Any) -> Any:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple)):
        return ",".join(str(x) for x in v)
    return v


async def _generic(spec: Dict[str, Any], args: Dict[str, Any]) -> str:
    cap: Capability = spec["cap"]
    path = cap.path
    used: set[str] = set()
    for key in re.findall(r"\{([a-zA-Z0-9_]+)\}", path):
        if key not in args or args[key] in (None, ""):
            raise HttpCapError(f"argument obligatoire manquant : {key}")
        path = path.replace("{" + key + "}", quote(str(args[key]), safe=""))
        used.add(key)
    params = {}
    for arg, remote in (spec.get("query") or {}).items():
        if arg in args and args[arg] is not None:
            params[remote] = _qvalue(args[arg])
            used.add(arg)
    body = None
    mapping = spec.get("body") or {}
    if mapping:
        body = {}
        for arg, remote in mapping.items():
            if arg in args and args[arg] is not None:
                body[remote] = args[arg]
                used.add(arg)
    elif cap.method in ("POST", "PUT", "PATCH", "DELETE"):
        body = {k: v for k, v in args.items()
                if k not in used and k not in ("confirm", "save_to")}
    result = await _request(cap.provider or "pc_app", cap.method, path,
                            params=params or None, json_body=body,
                            timeout=spec.get("timeout") or None)
    return _dump(result)


# --------------------------------------------------------------------------
# Handlers spécifiques : HTTP brut, PDF, social, news, page, embeddings
# --------------------------------------------------------------------------

async def _pc_upload(args: Dict[str, Any]) -> str:
    src = _local_file(str(args.get("file") or ""))
    if src is None:
        return f"Erreur: fichier introuvable: {args.get('file')}"
    name = _safe_name(str(args.get("name") or src.name))
    overwrite = bool(args.get("overwrite"))
    content = src.read_bytes()
    data = await _request("pc_app", "POST", "/api/files/upload",
                          params={"name": name, "overwrite": "true" if overwrite else "false"},
                          content=content,
                          headers={"Content-Type": mimetypes.guess_type(src.name)[0]
                                   or "application/octet-stream"}, timeout=300)
    return f"Fichier '{name}' téléversé dans pc_app ({len(content)} octets). {_dump(data, 800)}"


async def _pc_download(args: Dict[str, Any]) -> str:
    name = str(args.get("name") or "").strip()
    if not name:
        return "Erreur: 'name' requis."
    content = await _request("pc_app", "GET", "/api/files/download",
                             params={"name": name}, raw=True, timeout=300)
    dest = _unique(DOWNLOADS, Path(name).stem or "fichier", Path(name).suffix or ".bin")
    dest.write_bytes(content)
    return f"Téléchargé {len(content)} octets depuis pc_app -> {dest.as_posix()}"


async def _pdf_session(args: Dict[str, Any], fn, suffix: str,
                      download: Optional[Callable] = None) -> str:
    src = pdf_tools._local(str(args.get("file") or args.get("path") or ""))
    if src is None:
        return f"Erreur: fichier PDF introuvable: {args.get('file') or args.get('path')}"

    async def run(client: httpx.AsyncClient, sess) -> str:
        info = await _request("pdfsurgeon", "GET", f"/api/sessions/{sess.sid}/info")
        if info.get("needs_password"):
            password = str(args.get("password") or "")
            if not password:
                return "Erreur: ce PDF est protégé — fournissez 'password'."
            unlocked = await sess.post(client, f"/api/sessions/{sess.sid}/unlock",
                                       {"password": password})
            if not unlocked.get("ok"):
                return "Erreur: mot de passe PDF refusé."
        result = await fn(client, sess)
        dest = _unique(PDF_OUT, f"{src.stem}_{suffix}", ".pdf")
        if download is not None:
            await download(client, sess, dest)
        else:
            await sess.download(client, dest)
        return f"{src.name} -> {dest.as_posix()} — {_dump(result, 1200)}"

    try:
        return await pdf_tools._with_session(src, run)
    except (RuntimeError, httpx.HTTPError, HttpCapError) as exc:
        return f"Erreur PDFSurgeon: {exc}"


async def _pdf_info(args: Dict[str, Any]) -> str:
    src = pdf_tools._local(str(args.get("file") or ""))
    if src is None:
        return f"Erreur: fichier PDF introuvable: {args.get('file')}"

    async def run(client, sess):
        data = await _request("pdfsurgeon", "GET", f"/api/sessions/{sess.sid}/info")
        return data

    try:
        return _dump(await pdf_tools._with_session(src, run))
    except (RuntimeError, httpx.HTTPError, HttpCapError) as exc:
        return f"Erreur PDFSurgeon: {exc}"


_PAGE_PAYLOAD = ("action", "pnos", "delta", "value", "order", "src", "dst", "index",
                 "width", "height", "dpi", "rect")


async def _pdf_pages(args: Dict[str, Any], action: str, suffix: str) -> str:
    payload = {k: args[k] for k in _PAGE_PAYLOAD if k in args and args[k] is not None}
    # Le schéma public parle de « pages » ; PDFSurgeon attend « pnos ».
    if args.get("pages") is not None:
        payload["pnos"] = args["pages"]
    payload["action"] = action

    async def fn(client, sess):
        if action == "extract":
            data = await sess.post(client, f"/api/sessions/{sess.sid}/pages/action", payload)
            out = await client.get(
                f"{PROVIDERS['pdfsurgeon'][0]}/api/sessions/{sess.sid}/file/extract.pdf",
                headers={"X-PS-CSRF": sess.csrf})
            if out.status_code != 200:
                raise HttpCapError(f"extract download HTTP {out.status_code}")
            return data, out.content

        return await sess.post(client, f"/api/sessions/{sess.sid}/pages/action", payload)

    src = pdf_tools._local(str(args.get("file") or ""))
    if src is None:
        return f"Erreur: fichier PDF introuvable: {args.get('file')}"
    try:
        async with httpx.AsyncClient(timeout=300) as client:
            sess = await pdf_tools.Session.open(client, src)
            try:
                info = await _request("pdfsurgeon", "GET", f"/api/sessions/{sess.sid}/info")
                if info.get("needs_password"):
                    password = str(args.get("password") or "")
                    if not password:
                        return "Erreur: PDF protégé — fournissez 'password'."
                    await sess.post(client, f"/api/sessions/{sess.sid}/unlock",
                                    {"password": password})
                data = await fn(client, sess)
                dest = _unique(PDF_OUT, f"{src.stem}_{suffix}", ".pdf")
                if action == "extract":
                    data, content = data
                    dest.write_bytes(content)
                    return f"Extraction de pages de {src.name} -> {dest.as_posix()} — {_dump(data, 800)}"
                await sess.download(client, dest)
                return f"{src.name} -> {dest.as_posix()} — {_dump(data, 1200)}"
            finally:
                await sess.close(client)
    except (RuntimeError, httpx.HTTPError, HttpCapError) as exc:
        return f"Erreur PDFSurgeon: {exc}"


async def _pdf_annotate(args: Dict[str, Any]) -> str:
    page = int(args.get("page") or 0)
    payload = {"action": args.get("action") or "highlight",
               "box": args.get("box"), "boxes": args.get("boxes") or [],
               "color": args.get("color") or "yellow", "text": args.get("text") or "",
               "author": "agent", "content": args.get("content") or ""}

    async def fn(client, sess):
        if not payload["boxes"] and payload["box"]:
            payload["boxes"] = [payload["box"]]
        return await sess.post(client, f"/api/sessions/{sess.sid}/pages/{page}/annot", payload)

    return await _pdf_session(args, fn, "annote")


async def _pdf_fields(args: Dict[str, Any]) -> str:
    values = args.get("values") or None

    async def fn(client, sess):
        if values:
            return await sess.post(client, f"/api/sessions/{sess.sid}/fields", {"values": values})
        return await _request("pdfsurgeon", "GET", f"/api/sessions/{sess.sid}/fields")

    suffix = "formulaire" if values else "champs"
    return await _pdf_session(args, fn, suffix)


async def _pdf_security(args: Dict[str, Any]) -> str:
    action = str(args.get("action") or "sanitize")
    payload = {"action": action, "password": args.get("password") or "",
               "owner_pw": args.get("owner_pw") or "",
               "clear_metadata": bool(args.get("clear_metadata", True)),
               "remove_javascript": bool(args.get("remove_javascript", True)),
               "remove_embedded": bool(args.get("remove_embedded", True)),
               "remove_links": bool(args.get("remove_links", False)),
               "remove_form_fields": bool(args.get("remove_form_fields", False)),
               "metadata": args.get("metadata") or {}}

    async def fn(client, sess):
        return await sess.post(client, f"/api/sessions/{sess.sid}/security", payload)

    async def download(client, sess, dest):
        if action != "encrypt":
            await sess.download(client, dest)
            return
        r = await client.get(
            f"{PROVIDERS['pdfsurgeon'][0]}/api/sessions/{sess.sid}/file/encrypted.pdf",
            headers={"X-PS-CSRF": sess.csrf})
        if r.status_code != 200 or not r.content.startswith(b"%PDF"):
            raise HttpCapError(f"téléchargement PDF chiffré HTTP {r.status_code}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(r.content)

    return await _pdf_session(args, fn, f"securite_{action}", download=download)


async def _pdf_optimize(args: Dict[str, Any]) -> str:
    payload = {"dpi": int(args.get("dpi") or 150), "quality": int(args.get("quality") or 80),
               "max_side": int(args.get("max_side") or 2200),
               "subset": bool(args.get("subset", True))}

    async def fn(client, sess):
        return await sess.post(client, f"/api/sessions/{sess.sid}/optimize", payload)

    return await _pdf_session(args, fn, "optimise")


async def _pdf_batch_replace(args: Dict[str, Any]) -> str:
    files = args.get("files") or []
    if isinstance(files, str):
        files = [f.strip() for f in files.split(",") if f.strip()]
    query = str(args.get("find") or "")
    replacement = str(args.get("replace") or "")
    if not query:
        return "Erreur: 'find' requis."
    if not files:
        return "Erreur: 'files' requis."
    results = []
    for name in files:
        src = pdf_tools._local(str(name))
        if src is None:
            results.append(f"{name}: introuvable")
            continue

        async def fn(client, sess, _src=src):
            found = await sess.post(client, f"/api/sessions/{sess.sid}/find", {"query": query})
            count = int(found.get("count") or 0)
            if not count:
                return {"matches": 0}
            res = await sess.post(client, f"/api/sessions/{sess.sid}/replace",
                                 {"query": query, "replacement": replacement,
                                  "all": True, "apply": True})
            dest = _unique(PDF_OUT, f"{_src.stem}_remplace", ".pdf")
            await sess.download(client, dest)
            return {"matches": count, "result": dest.as_posix(), "applied": res.get("replacements")}

        try:
            out = await pdf_tools._with_session(src, fn)
            results.append(f"{src.name}: {json.dumps(out, ensure_ascii=False)}")
        except (RuntimeError, httpx.HTTPError, HttpCapError) as exc:
            results.append(f"{src.name}: ERREUR {exc}")
    return "\n".join(results)


# --------------------------------------------------------------- social

async def _social(fn) -> str:
    try:
        return _dump(await fn())
    except (postiz_tools.PostizError, httpx.HTTPError) as exc:
        return f"Erreur Postiz : {exc}"


async def _postiz_media_list(args):
    return await _social(lambda: postiz_tools._call("GET", "/media/list"))


async def _postiz_integration_list(args):
    return await _social(lambda: postiz_tools._call("GET", "/integrations/list"))


async def _postiz_post_list(args):
    return await _social(lambda: postiz_tools._call("GET", "/posts"))


async def _postiz_post_delete(args):
    post_id = str(args.get("post_id") or "")
    if not post_id:
        return "Erreur: 'post_id' requis."
    return await _social(lambda: postiz_tools._call("DELETE", f"/posts/{quote(post_id)}"))


async def _postiz_reschedule(args):
    post_id = str(args.get("post_id") or "")
    date = str(args.get("date") or "")
    if not post_id or not date:
        return "Erreur: 'post_id' et 'date' requis."
    return await _social(lambda: postiz_tools._call(
        "PUT", f"/posts/{quote(post_id)}/date", json={"date": date}))


async def _postiz_publish_now(args):
    if not bool(args.get("confirm")):
        return ("Refusé: publier est irréversible. Relancez avec confirm=true après "
                "validation humaine explicite.")
    post_id = str(args.get("post_id") or "")
    if not post_id:
        return "Erreur: 'post_id' requis."
    return await _social(lambda: postiz_tools._call(
        "POST", f"/posts/{quote(post_id)}/now", json={}))


# --------------------------------------------------------------- news

def _news_key() -> str:
    return str(os.environ.get("NEWSAPI_KEY") or "").strip()


async def _news_search(args: Dict[str, Any]) -> str:
    key = _news_key()
    if not key:
        return ("Erreur: NEWSAPI_KEY absente — renseignez-la dans .env (ou portail > "
                "Intégrations). Aucune actualité simulée.")
    query = str(args.get("query") or "").strip()
    if not query:
        return "Erreur: 'query' requis."
    params: Dict[str, Any] = {"q": query, "pageSize": max(1, min(20, int(args.get("page_size") or 10))),
                              "sortBy": str(args.get("sort_by") or "publishedAt")}
    if args.get("language"):
        params["language"] = str(args["language"])
    if args.get("from_date"):
        params["from"] = str(args["from_date"])
    try:
        data = await _request("newsapi", "GET", "/everything", params=params,
                              headers={"X-Api-Key": key}, timeout=25)
    except HttpCapError as exc:
        return f"Erreur NewsAPI : {exc}"
    try:
        capacity.charge("newsapi", 1.0, "calls")
    except Exception:
        pass
    articles = (data or {}).get("articles") or []
    if not articles:
        return "NewsAPI: aucun article pour cette recherche."
    lines = []
    for a in articles:
        src = (a.get("source") or {}).get("name") or ""
        lines.append(f"- {a.get('title')} ({src}, {(a.get('publishedAt') or '')[:10]})\n"
                     f"  {a.get('url')}\n  {(a.get('description') or '')[:220]}")
    return (f"NewsAPI — {len(articles)} article(s) pour '{query}' "
            f"(total {data.get('totalResults')}):\n" + "\n".join(lines))[:12000]


# --------------------------------------------------------------- page web

class _TextExtractor(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr", "article", "section"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            text = " ".join(data.split())
            if text:
                self.parts.append(text + " ")


async def _page_extract(args: Dict[str, Any]) -> str:
    url = str(args.get("url") or "").strip()
    try:
        safe = net_guard.safe_url(url)
    except ValueError as exc:
        return f"Refusé (net_guard): {exc}"
    limit = max(1000, min(40000, int(args.get("max_chars") or 12000)))
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0 (compatible; GatewayBot/1.0)"}) as c:
            r = await c.get(safe)
    except httpx.HTTPError as exc:
        return f"Erreur réseau ({type(exc).__name__}) pour {safe}"
    if r.status_code >= 400:
        return f"Erreur HTTP {r.status_code} pour {safe}"
    ctype = r.headers.get("content-type", "")
    if "html" not in ctype and "text" not in ctype:
        return f"Contenu non textuel ({ctype}) — utilisez le téléchargement de fichier."
    raw = r.text[:3_000_000]
    if "html" in ctype:
        parser = _TextExtractor()
        parser.feed(raw)
        text = re.sub(r"\n{3,}", "\n\n", "".join(parser.parts)).strip()
        title = " ".join(parser.title.split())
    else:
        text, title = raw, ""
    if len(text) > limit:
        text = text[:limit] + "\n…(tronqué)"
    return f"# {title or safe}\n{safe}\n\n{text}"


# --------------------------------------------------------------- embeddings

async def _jina_embed(args: Dict[str, Any]) -> str:
    key = str(os.environ.get("JINA_API_KEY") or "").strip()
    if not key:
        return "Erreur: JINA_API_KEY absente — aucun vecteur simulé."
    texts = args.get("texts") or []
    if isinstance(texts, str):
        texts = [texts]
    texts = [str(t)[:8000] for t in texts][:32]
    if not texts:
        return "Erreur: 'texts' vide."
    ok, why = capacity.route_allowed("jina")
    if not ok:
        return f"Refusé: {why}"
    try:
        res_id = capacity.reserve("jina", 1.0, "calls")
    except capacity.CapacityExhausted as exc:
        return f"Erreur: {exc}"
    try:
        data = await _request("jina", "POST", "/v1/embeddings",
                              headers={"Authorization": f"Bearer {key}"},
                              json_body={"model": "jina-embeddings-v3",
                                         "task": str(args.get("task") or "text-matching"),
                                         "input": texts}, timeout=60)
    except HttpCapError as exc:
        capacity.release(res_id)
        return f"Erreur Jina embeddings : {exc}"
    capacity.settle(res_id, 1.0)
    vectors = [d.get("embedding") for d in (data.get("data") or [])]
    dims = len(vectors[0]) if vectors and vectors[0] else 0
    summary = f"Jina embeddings: {len(vectors)} vecteur(s), dimension {dims}"
    save_to = str(args.get("save_to") or "").strip()
    if save_to:
        dest = (SHARED / "embeddings" / _safe_name(save_to, "vecteurs.json")).resolve()
        if not str(dest).startswith(str((SHARED / "embeddings").resolve())):
            return "Erreur: 'save_to' doit rester dans shared/embeddings."
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({"model": "jina-embeddings-v3", "texts": texts,
                                    "vectors": vectors}, ensure_ascii=False), encoding="utf-8")
        summary += f" — enregistrés dans {dest.as_posix()}"
    return summary


# --------------------------------------------------------------- météo / cartes

_add("weather_current", "openweathermap", "GET", "/data/2.5/weather",
     description="Météo actuelle réelle pour une ville ou des coordonnées (OpenWeatherMap).",
     props={"q": _p("string", "Ville (ex: 'Paris,fr')"),
            "lat": _p("number", "Latitude (alternative à q)"),
            "lon": _p("number", "Longitude (alternative à q)"),
            "lang": _p("string", "Langue des descriptions", default="fr"),
            "units": _p("string", "Unités", enum=["metric", "imperial", "standard"],
                        default="metric")},
     risk="read", category="systeme", requires_env=["OPENWEATHERMAP_API_KEY"],
     handler="weather_current", terms="météo meteo temps température pluie vent actuel",
     limits="OpenWeatherMap gratuit : 1 000 appels/jour", cost="quota openweathermap",
     alternatives=["web_search"])
_add("weather_forecast", "openweathermap", "GET", "/data/2.5/forecast",
     description="Prévisions météo réelles par tranches de 3 h (OpenWeatherMap, 5 jours).",
     props={"q": _p("string", "Ville (ex: 'Paris,fr')"),
            "lat": _p("number", "Latitude (alternative à q)"),
            "lon": _p("number", "Longitude (alternative à q)"),
            "lang": _p("string", "Langue des descriptions", default="fr"),
            "units": _p("string", "Unités", enum=["metric", "imperial", "standard"],
                        default="metric")},
     risk="read", category="systeme", requires_env=["OPENWEATHERMAP_API_KEY"],
     handler="weather_forecast", terms="prévisions meteo forecast demain semaine température",
     limits="OpenWeatherMap gratuit : 1 000 appels/jour", cost="quota openweathermap",
     alternatives=["weather_current", "web_search"])
_add("maps_geocode", "google_maps", "GET", "/maps/api/geocode/json",
     description="Géocode une adresse ou un lieu en coordonnées réelles (Google Geocoding).",
     props={"address": _p("string", "Adresse ou lieu à géocoder"),
            "language": _p("string", "Langue des résultats", default="fr")},
     required=["address"], risk="read", category="recherche",
     requires_env=["GOOGLE_MAPS_KEY"], handler="maps_geocode",
     terms="adresse géocoder geocode coordonnées localiser lieu",
     limits="Google Geocoding : quota du projet Google Cloud",
     alternatives=["web_search"])
_add("maps_route", "google_maps", "GET", "/maps/api/directions/json",
     description="Calcule un itinéraire réel (distance, durée, étapes) entre deux lieux.",
     props={"origin": _p("string", "Départ (adresse ou lieu)"),
            "destination": _p("string", "Arrivée (adresse ou lieu)"),
            "mode": _p("string", "Mode de transport",
                       enum=["driving", "walking", "bicycling", "transit"],
                       default="driving"),
            "language": _p("string", "Langue des instructions", default="fr")},
     required=["origin", "destination"], risk="read", category="recherche",
     requires_env=["GOOGLE_MAPS_KEY"], handler="maps_route",
     terms="itinéraire itineraire trajet route distance durée directions",
     limits="Google Directions : quota du projet Google Cloud",
     alternatives=["maps_geocode", "web_search"])
_add("maps_places", "google_maps", "GET", "/maps/api/place/textsearch/json",
     description="Recherche réelle de lieux (commerces, adresses, points d'intérêt).",
     props={"query": _p("string", "Recherche de lieu"),
            "language": _p("string", "Langue des résultats", default="fr")},
     required=["query"], risk="read", category="recherche",
     requires_env=["GOOGLE_MAPS_KEY"], handler="maps_places",
     terms="lieux places commerces points intérêt chercher adresse",
     limits="Google Places : quota du projet Google Cloud",
     alternatives=["maps_geocode", "web_search"])


# --------------------------------------------------------------- météo / cartes

def _weather_params(args: Dict[str, Any]) -> Dict[str, Any]:
    q = str(args.get("q") or "").strip()
    lat, lon = args.get("lat"), args.get("lon")
    if not q and (lat is None or lon is None):
        raise ValueError("'q' (ville) ou le couple 'lat'+'lon' est requis")
    params: Dict[str, Any] = {"lang": str(args.get("lang") or "fr"),
                              "units": str(args.get("units") or "metric")}
    if q:
        params["q"] = q
    else:
        params.update({"lat": lat, "lon": lon})
    return params


async def _weather(args: Dict[str, Any], forecast: bool) -> str:
    key = str(os.environ.get("OPENWEATHERMAP_API_KEY") or "").strip()
    if not key:
        return ("Erreur: OPENWEATHERMAP_API_KEY absente — renseignez-la dans .env "
                "(ou portail > Intégrations). Aucune météo simulée.")
    try:
        params = _weather_params(args)
    except ValueError as exc:
        return f"Erreur: {exc}"
    ok, why = capacity.route_allowed("openweathermap")
    if not ok:
        return f"Refusé: {why}"
    try:
        res_id = capacity.reserve("openweathermap", 1.0, "calls")
    except capacity.CapacityExhausted as exc:
        return f"Erreur: {exc}"
    params["appid"] = key
    path = "/data/2.5/forecast" if forecast else "/data/2.5/weather"
    try:
        data = await _request("openweathermap", "GET", path, params=params, timeout=25)
    except HttpCapError as exc:
        capacity.release(res_id)
        return f"Erreur OpenWeatherMap : {exc}"
    capacity.settle(res_id, 1.0)
    if not forecast:
        main, wind = data.get("main") or {}, data.get("wind") or {}
        weather = (data.get("weather") or [{}])[0]
        city = data.get("name") or params.get("q") or "?"
        country = (data.get("sys") or {}).get("country") or ""
        unit = "°C" if params["units"] == "metric" else ("°F" if params["units"] == "imperial" else "K")
        rain = (data.get("rain") or {}).get("1h")
        lines = [f"Météo actuelle — {city}{', ' + country if country else ''}",
                 f"{str(weather.get('description') or '').capitalize()}",
                 f"Température : {main.get('temp')}{unit} (ressenti {main.get('feels_like')}{unit})",
                 f"Humidité : {main.get('humidity')}% · vent : {wind.get('speed')} m/s",
                 f"Pression : {main.get('pressure')} hPa"]
        if rain is not None:
            lines.append(f"Pluie (1 h) : {rain} mm")
        return "\n".join(lines)
    rows = data.get("list") or []
    if not rows:
        return "OpenWeatherMap: aucune prévision renvoyée."
    lines = [f"Prévisions — {(data.get('city') or {}).get('name') or params.get('q') or '?'} "
             f"({len(rows)} tranches de 3 h)"]
    for row in rows[:8]:
        w = (row.get("weather") or [{}])[0]
        main = row.get("main") or {}
        lines.append(f"- {row.get('dt_txt')} : {w.get('description')} · "
                     f"{main.get('temp')}° (ressenti {main.get('feels_like')}°) · "
                     f"vent {((row.get('wind') or {}).get('speed'))} m/s")
    return "\n".join(lines)


async def _weather_current(args: Dict[str, Any]) -> str:
    return await _weather(args, False)


async def _weather_forecast(args: Dict[str, Any]) -> str:
    return await _weather(args, True)


async def _maps(args: Dict[str, Any], endpoint: str, params: Dict[str, Any],
                extract) -> str:
    key = str(os.environ.get("GOOGLE_MAPS_KEY") or "").strip()
    if not key:
        return ("Erreur: GOOGLE_MAPS_KEY absente — renseignez-la dans .env "
                "(ou portail > Intégrations) et activez l'API dans Google Cloud. "
                "Aucun lieu simulé.")
    params = {**params, "key": key, "language": str(args.get("language") or "fr")}
    ok, why = capacity.route_allowed("google_maps")
    if not ok:
        return f"Refusé: {why}"
    try:
        res_id = capacity.reserve("google_maps", 1.0, "calls")
    except capacity.CapacityExhausted as exc:
        return f"Erreur: {exc}"
    try:
        data = await _request("google_maps", "GET", endpoint, params=params, timeout=25)
    except HttpCapError as exc:
        capacity.release(res_id)
        return f"Erreur Google Maps : {exc}"
    status = str(data.get("status") or "")
    if status not in ("OK", "ZERO_RESULTS"):
        capacity.release(res_id)
        reason = str(data.get("error_message") or status or "réponse inconnue")
        return (f"Erreur Google Maps : {reason}. Vérifiez que l'API correspondante est "
                "activée pour cette clé dans Google Cloud.")
    capacity.settle(res_id, 1.0)
    if status == "ZERO_RESULTS":
        return "Google Maps : aucun résultat pour cette requête."
    return extract(data)


_OSM_HEADERS = {"User-Agent": "unified-orchestrator/1.0 (local; contact: admin@localhost)"}


async def _osm_search(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    async with httpx.AsyncClient(timeout=25.0, headers=_OSM_HEADERS,
                                 follow_redirects=True) as client:
        resp = await client.get("https://nominatim.openstreetmap.org/search",
                                params={"q": query, "format": "jsonv2", "limit": limit,
                                        "addressdetails": 1, "accept-language": "fr"})
    if resp.status_code >= 400:
        raise HttpCapError(f"OpenStreetMap HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    if not isinstance(data, list):
        raise HttpCapError("OpenStreetMap: réponse inattendue")
    return data


async def _osm_geocode(args: Dict[str, Any]) -> str:
    address = str(args.get("address") or "").strip()
    if not address:
        return "Erreur: 'address' requis."
    try:
        rows = await _osm_search(address, 5)
    except (httpx.HTTPError, HttpCapError) as exc:
        return f"Erreur OpenStreetMap : {exc}"
    if not rows:
        return "OpenStreetMap/Nominatim : aucun résultat."
    lines = ["Géocodage (OpenStreetMap/Nominatim) :"]
    for row in rows:
        lines.append(f"- {row.get('display_name')} ({row.get('lat')}, {row.get('lon')}) "
                     f"— osm:{row.get('osm_type')}/{row.get('osm_id')}")
    return "\n".join(lines)


async def _osm_route(args: Dict[str, Any]) -> str:
    origin = str(args.get("origin") or "").strip()
    destination = str(args.get("destination") or "").strip()
    if not origin or not destination:
        return "Erreur: 'origin' et 'destination' requis."
    try:
        a = await _osm_search(origin, 1)
        b = await _osm_search(destination, 1)
    except (httpx.HTTPError, HttpCapError) as exc:
        return f"Erreur OpenStreetMap : {exc}"
    if not a or not b:
        return "OpenStreetMap : départ ou arrivée introuvable."
    pa, pb = a[0], b[0]
    coords = f"{pa.get('lon')},{pa.get('lat')};{pb.get('lon')},{pb.get('lat')}"
    try:
        async with httpx.AsyncClient(timeout=30.0, headers=_OSM_HEADERS,
                                     follow_redirects=True) as client:
            resp = await client.get(
                f"https://router.project-osrm.org/route/v1/driving/{coords}",
                params={"overview": "false", "steps": "true", "alternatives": "false"})
    except httpx.HTTPError as exc:
        return f"Erreur OSRM : {exc}"
    if resp.status_code >= 400:
        return f"Erreur OSRM : HTTP {resp.status_code} — {resp.text[:200]}"
    data = resp.json()
    routes = data.get("routes") or []
    if data.get("code") != "Ok" or not routes:
        return f"Erreur OSRM : {data.get('message') or data.get('code') or 'aucun itinéraire'}"
    route = routes[0]
    legs = route.get("legs") or []
    leg = legs[0] if legs else {}
    km = round(float(route.get("distance") or 0) / 1000.0, 1)
    minutes = round(float(route.get("duration") or 0) / 60.0)
    lines = [f"Itinéraire {origin} → {destination} (OpenStreetMap/OSRM, voiture)",
             f"Distance : {km} km · Durée : {minutes} min",
             f"Départ : {pa.get('display_name')}",
             f"Arrivée : {pb.get('display_name')}"]
    for step in (leg.get("steps") or [])[:12]:
        maneuver = step.get("maneuver") or {}
        name = step.get("name") or ""
        kind = maneuver.get("type") or ""
        modifier = maneuver.get("modifier") or ""
        dist = round(float(step.get("distance") or 0))
        if kind or name:
            lines.append(f"- {kind} {modifier} {name} ({dist} m)".replace("  ", " "))
    return "\n".join(lines)


async def _maps_geocode(args: Dict[str, Any]) -> str:
    address = str(args.get("address") or "").strip()
    if not address:
        return "Erreur: 'address' requis."
    def out(data):
        rows = data.get("results") or []
        if not rows:
            return "Google Geocoding : aucun résultat."
        lines = []
        for row in rows[:5]:
            loc = (row.get("geometry") or {}).get("location") or {}
            lines.append(f"- {row.get('formatted_address')} "
                         f"({loc.get('lat')}, {loc.get('lng')}) — {row.get('place_id')}")
        return "Géocodage :\n" + "\n".join(lines)
    result = await _maps(args, "/maps/api/geocode/json", {"address": address}, out)
    if result.startswith("Erreur") or "aucun résultat" in result:
        return await _osm_geocode(args)
    return result


async def _maps_route(args: Dict[str, Any]) -> str:
    origin = str(args.get("origin") or "").strip()
    destination = str(args.get("destination") or "").strip()
    if not origin or not destination:
        return "Erreur: 'origin' et 'destination' requis."
    mode = str(args.get("mode") or "driving")
    if mode not in ("driving", "walking", "bicycling", "transit"):
        mode = "driving"
    def out(data):
        routes = data.get("routes") or []
        if not routes:
            return "Google Directions : aucun itinéraire."
        route = routes[0]
        legs = route.get("legs") or []
        if not legs:
            return "Google Directions : itinéraire sans étape."
        leg = legs[0]
        lines = [f"Itinéraire {origin} → {destination} ({mode})",
                 f"Distance : {leg.get('distance', {}).get('text')} · "
                 f"Durée : {leg.get('duration', {}).get('text')}",
                 f"Départ : {leg.get('start_address')}",
                 f"Arrivée : {leg.get('end_address')}"]
        for step in (leg.get("steps") or [])[:12]:
            text = re.sub(r"<[^>]+>", " ", str(step.get("html_instructions") or ""))
            text = " ".join(html.unescape(text).split())
            if text:
                lines.append(f"- {text} ({step.get('distance', {}).get('text')}, "
                             f"{step.get('duration', {}).get('text')})")
        return "\n".join(lines)
    result = await _maps(args, "/maps/api/directions/json",
                         {"origin": origin, "destination": destination, "mode": mode}, out)
    if result.startswith("Erreur") or "aucun itinéraire" in result:
        return await _osm_route(args)
    return result


async def _maps_places(args: Dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "Erreur: 'query' requis."
    def out(data):
        rows = data.get("results") or []
        if not rows:
            return "Google Places : aucun lieu trouvé."
        lines = [f"Lieux pour '{query}' :"]
        for row in rows[:10]:
            rating = f" · note {row.get('rating')}/5" if row.get("rating") else ""
            lines.append(f"- {row.get('name')} — {row.get('formatted_address')}{rating}")
        return "\n".join(lines)
    result = await _maps(args, "/maps/api/place/textsearch/json", {"query": query}, out)
    if result.startswith("Erreur") or "aucun lieu" in result:
        try:
            rows = await _osm_search(query, 10)
        except (httpx.HTTPError, HttpCapError) as exc:
            return f"Erreur OpenStreetMap : {exc}"
        if not rows:
            return "OpenStreetMap/Nominatim : aucun lieu trouvé."
        lines = [f"Lieux pour '{query}' (OpenStreetMap/Nominatim) :"]
        for row in rows:
            lines.append(f"- {row.get('name') or row.get('display_name')} — "
                         f"{row.get('display_name')} ({row.get('type') or 'lieu'})")
        return "\n".join(lines)
    return result


HANDLERS = {
    "pc_upload": _pc_upload,
    "pc_download": _pc_download,
    "pdf_info": _pdf_info,
    "pdf_annotate": _pdf_annotate,
    "pdf_fields": _pdf_fields,
    "pdf_security": _pdf_security,
    "pdf_optimize": _pdf_optimize,
    "pdf_batch_replace": _pdf_batch_replace,
    "postiz_media_list": _postiz_media_list,
    "postiz_integration_list": _postiz_integration_list,
    "postiz_post_list": _postiz_post_list,
    "postiz_post_delete": _postiz_post_delete,
    "postiz_reschedule": _postiz_reschedule,
    "postiz_publish_now": _postiz_publish_now,
    "news_search": _news_search,
    "page_extract": _page_extract,
    "jina_embed": _jina_embed,
    "weather_current": _weather_current,
    "weather_forecast": _weather_forecast,
    "maps_geocode": _maps_geocode,
    "maps_route": _maps_route,
    "maps_places": _maps_places,
}


# --------------------------------------------------------------------------
# Capacités PDF haute valeur (déléguées à PDFSurgeon)
# --------------------------------------------------------------------------

_add("pdf_info_file", "pdfsurgeon", "GET", "/api/sessions/{sid}/info",
     description="Analyse un PDF : pages, dimensions, sécurité, formulaires, métadonnées.",
     props={"file": _p("string", "Chemin du PDF dans shared/")},
     required=["file"], category="documents", handler="pdf_info",
     terms="analyser pdf informations pages métadonnées formulaire",
     alternatives=["pdf_extract_text"])
_add("pdf_page_rotate", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Fait pivoter des pages d'un PDF (index 0-based).",
     props={"file": _p("string", "Chemin du PDF"),
            "pages": _p("array", "Index de pages (0-based)"),
            "delta": _p("integer", "Rotation en degrés", enum=[90, 180, 270]),
            "password": _p("string", "Mot de passe si protégé")},
     required=["file", "pages", "delta"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="pivoter tourner rotation page pdf")
_add("pdf_page_delete", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Supprime des pages d'un PDF (index 0-based).",
     props={"file": _p("string", "Chemin du PDF"), "pages": _p("array", "Index (0-based)"),
            "password": _p("string", "Mot de passe si protégé")},
     required=["file", "pages"], risk="irreversible", category="documents",
     handler="pdf_pages", terms="supprimer retirer pages pdf")
_add("pdf_page_reorder", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Réordonne toutes les pages d'un PDF selon une liste d'index.",
     props={"file": _p("string", "Chemin du PDF"), "order": _p("array", "Nouvel ordre (0-based)"),
            "password": _p("string", "Mot de passe si protégé")},
     required=["file", "order"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="réordonner organiser pages pdf")
_add("pdf_page_move", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Déplace une page d'un PDF vers une nouvelle position.",
     props={"file": _p("string", "Chemin du PDF"), "src": _p("integer", "Page source (0-based)"),
            "dst": _p("integer", "Destination (0-based)"), "password": _p("string", "Mot de passe")},
     required=["file", "src", "dst"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="déplacer page pdf")
_add("pdf_page_duplicate", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Duplique des pages d'un PDF.",
     props={"file": _p("string", "Chemin du PDF"), "pages": _p("array", "Index (0-based)"),
            "password": _p("string", "Mot de passe")},
     required=["file", "pages"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="dupliquer copier page pdf")
_add("pdf_split_pages", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Extrait une sélection de pages dans un nouveau PDF.",
     props={"file": _p("string", "Chemin du PDF"), "pages": _p("array", "Index (0-based)"),
            "password": _p("string", "Mot de passe")},
     required=["file", "pages"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="extraire découper split pages pdf", alternatives=["pdf_merge"])
_add("pdf_insert_blank", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Insère une page blanche dans un PDF.",
     props={"file": _p("string", "Chemin du PDF"), "index": _p("integer", "Position d'insertion"),
            "width": _p("number", "Largeur en points", default=595),
            "height": _p("number", "Hauteur en points", default=842),
            "password": _p("string", "Mot de passe")},
     required=["file"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="insérer page blanche pdf")
_add("pdf_crop_page", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Rogne une page PDF selon un rectangle.",
     props={"file": _p("string", "Chemin du PDF"), "pages": _p("array", "Index (0-based)"),
            "rect": _p("array", "[x0,y0,x1,y1] en points"), "password": _p("string", "Mot de passe")},
     required=["file", "rect"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="rogner recadrer crop page pdf")
_add("pdf_flatten", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/action",
     description="Aplatit les pages (annotations/formulaires rendus dans le contenu).",
     props={"file": _p("string", "Chemin du PDF"), "pages": _p("array", "Index (0-based)"),
            "dpi": _p("integer", "Résolution", default=300), "password": _p("string", "Mot de passe")},
     required=["file"], risk="write_reversible", category="documents",
     handler="pdf_pages", terms="aplatir flatten pdf formulaire")
_add("pdf_annotate_page", "pdfsurgeon", "POST", "/api/sessions/{sid}/pages/{pno}/annot",
     description="Ajoute surlignage/soulignement/barré/note sur une page PDF.",
     props={"file": _p("string", "Chemin du PDF"), "page": _p("integer", "Index (0-based)"),
            "action": _p("string", "Type", enum=["highlight", "underline", "strikeout",
                                                  "squiggly", "text", "note", "freehand"]),
            "box": _p("array", "[x0,y0,x1,y1] preview"), "boxes": _p("array", "Liste de rectangles"),
            "color": _p("string", "Couleur", default="yellow"), "text": _p("string", "Texte de la note"),
            "content": _p("string", "Contenu"), "password": _p("string", "Mot de passe")},
     required=["file", "page", "action"], risk="write_reversible", category="documents",
     handler="pdf_annotate", terms="annoter surligner souligner note pdf")
_add("pdf_fields", "pdfsurgeon", "GET", "/api/sessions/{sid}/fields",
     description="Liste ou remplit les champs de formulaire d'un PDF.",
     props={"file": _p("string", "Chemin du PDF"),
            "values": _p("object", "Dictionnaire champ -> valeur (remplit si fourni)"),
            "password": _p("string", "Mot de passe")},
     required=["file"], risk="write_reversible", category="documents",
     handler="pdf_fields", terms="formulaire champs remplir pdf")
_add("pdf_protect", "pdfsurgeon", "POST", "/api/sessions/{sid}/security",
     description="Chiffre, déchiffre, assainit ou modifie les métadonnées d'un PDF.",
     props={"file": _p("string", "Chemin du PDF"),
            "action": _p("string", "Action", enum=["encrypt", "decrypt", "sanitize", "metadata"]),
            "password": _p("string", "Mot de passe"), "owner_pw": _p("string", "Mot de passe propriétaire"),
            "metadata": _p("object", "Métadonnées à injecter"),
            "remove_links": _p("boolean", "Sanitize: retirer les liens", default=False),
            "remove_form_fields": _p("boolean", "Sanitize: retirer les formulaires", default=False)},
     required=["file", "action"], risk="irreversible", category="documents",
     handler="pdf_security", terms="protéger chiffrer déchiffrer métadonnées assainir pdf")
_add("pdf_optimize_file", "pdfsurgeon", "POST", "/api/sessions/{sid}/optimize",
     description="Réduit la taille d'un PDF (images, polices).",
     props={"file": _p("string", "Chemin du PDF"), "dpi": _p("integer", "DPI cible", default=150),
            "quality": _p("integer", "Qualité JPEG (1-100)", default=80),
            "max_side": _p("integer", "Côté maximum en pixels", default=2200),
            "subset": _p("boolean", "Sous-ensembler les polices", default=True),
            "password": _p("string", "Mot de passe")},
     required=["file"], risk="write_reversible", category="documents",
     handler="pdf_optimize", terms="optimiser compresser réduire taille pdf")
_add("pdf_batch_replace", "pdfsurgeon", "POST", "/api/sessions/{sid}/replace",
     description="Remplace un texte dans PLUSIEURS PDF et télécharge chaque résultat.",
     props={"files": _p("array", "Chemins des PDF"),
            "find": _p("string", "Texte à chercher"), "replace": _p("string", "Remplacement")},
     required=["files", "find", "replace"], risk="write_reversible", category="documents",
     handler="pdf_batch_replace", terms="remplacer texte plusieurs pdf lot batch",
     limits="une session PDFSurgeon par fichier")
_add("pc_upload", "pc_app", "POST", "/api/files/upload",
     description="Téléverse un fichier local vers le workspace pc_app.",
     props={"file": _p("string", "Chemin local du fichier"),
            "name": _p("string", "Nom distant (facultatif)"),
            "overwrite": _p("boolean", "Remplacer si existe", default=False)},
     required=["file"], risk="write_reversible", category="documents",
     handler="pc_upload", terms="téléverser uploader fichier workspace", timeout=300)
_add("pc_download", "pc_app", "GET", "/api/files/download",
     description="Télécharge un fichier du workspace pc_app dans shared/downloads.",
     props={"name": _p("string", "Chemin relatif dans le workspace")},
     required=["name"], category="documents", handler="pc_download",
     terms="télécharger récupérer fichier workspace", timeout=300)


# --------------------------------------------------------------------------
# Enregistrement + exécution
# --------------------------------------------------------------------------

def register() -> int:
    for spec in SIMPLE:
        try:
            REGISTRY.register_http(spec["cap"])
        except ValueError:
            pass
    return len(SIMPLE)


def _spec(cap_id: str) -> Optional[Tuple[Capability, Dict[str, Any]]]:
    cap = REGISTRY.get(cap_id)
    if cap is None or cap.kind != "http":
        return None
    for spec in SIMPLE:
        if spec["cap"].id == cap_id:
            return cap, spec
    return cap, {}


def _pdf_pages_dispatch(action: str):
    async def handler(args: Dict[str, Any]) -> str:
        return await _pdf_pages(args, action, action)
    return handler


# Les handlers PDF partagent un nom générique ; l'action est portée par la capacité.
async def execute(cap_id: str, args: Optional[Dict[str, Any]] = None) -> str:
    found = _spec(cap_id)
    if found is None:
        return f"Erreur: capacité HTTP inconnue '{cap_id}'."
    cap, spec = found
    args = dict(args or {})
    handler = cap.handler
    try:
        if handler == "pdf_pages":
            action = {"pdf_page_rotate": "rotate", "pdf_page_delete": "delete",
                      "pdf_page_reorder": "reorder", "pdf_page_move": "move",
                      "pdf_page_duplicate": "duplicate", "pdf_split_pages": "extract",
                      "pdf_insert_blank": "insert_blank", "pdf_crop_page": "crop",
                      "pdf_flatten": "flatten"}.get(cap.id, "rotate")
            return await _pdf_pages(args, action, action)
        fn = HANDLERS.get(handler)
        if fn is not None:
            return await fn(args)
        return await _generic(spec, args)
    except HttpCapError as exc:
        return f"Erreur: {exc}"
    except (postiz_tools.PostizError, httpx.HTTPError) as exc:
        return f"Erreur réseau: {exc}"
    except (ValueError, TypeError, KeyError) as exc:
        return f"Erreur d'arguments ({cap_id}): {type(exc).__name__}: {exc}"


def available_ids() -> List[str]:
    return [c.id for c in REGISTRY.all() if c.kind == "http"]


register()
