"""
gateway/server.py — FastAPI gateway mediating between LLM and 4 local apps.

Features:
- OpenAI-compatible API at /v1/chat/completions (SSE streaming, function calling)
- /v1/models endpoint
- Priority queue: HIGH (chat), MEDIUM (code), LOW (long tasks)
- Anti-famine promotion via background check on each request
- POST /jobs / GET /jobs/{id} / DELETE /jobs/{id} for long tasks
- GET /status: queue state, active requests, tokens/s
- Reverse proxy routes: /chat, /code, /video, /pdf, /llm -> respective apps
- Function calling: tools registry for each app's APIs
- Agent loop with robustness features
- Logs: app source, priority, wait time, duration, tokens
- Concurrency capped at llama.cpp slots
- Graceful degradation
- Serves portal HTML at /
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
from html import escape as _html_escape
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse, HTMLResponse, Response, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import httpx

# Client HTTP réutilisé pour éviter la recréation de contexte SSL à chaque appel
# Nécessaire sur Windows où create_default_context bloque la boucle asyncio
_http_client: httpx.AsyncClient | None = None
_http_client_lock = asyncio.Lock()

# UTF-8 forcé : console/journaux Windows en cp1252 sinon (bloc 1, 2026-12-02).
try:
    from gateway.utf8 import force_utf8 as _force_utf8
    _force_utf8()
except Exception:  # noqa: BLE001 — ne bloque jamais le démarrage
    pass


def _get_http_client() -> httpx.AsyncClient:
    """Obtenir ou créer le client HTTP réutilisé."""
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(
            timeout=30.0,
            verify=False,  # OK pour 127.0.0.1 et intranet local
            trust_env=False,
        )
    return _http_client

from gateway.agent import Orchestrator
from gateway.agent import toolbox as agent_toolbox
from gateway.agent import (mission_tools, connector_tools, rigor_tools, tool_router,
                           revenue_tools, blog_tools, video_pro_tools, audit_tools,
                           ops_tools, obstacle_tools, tool_factory_tools, skills_tools,
                           browse_tools, client_tools, book_tools)
from gateway.agent import vault as secret_vault
from gateway.agent import coupe_circuit
from gateway.agent import inbox as agent_inbox
from gateway.agent import background as activity

# Audit des clés : un seul à la fois, jamais dans la boucle de requête.
_KEY_AUDIT_LOCK = threading.Lock()
_KEY_AUDIT_RUNNING = False
from gateway import studio_tools
from gateway.harness import tools as harness_tools
from gateway.agent.connectors import ConnectorManager
from gateway.agent.memory import MemoryService
from gateway.agent.missions import MissionService
from gateway.agent.scheduler import Scheduler
from gateway.agent.autonomy import AutonomousMissionController
from gateway.video_director import VideoDirector
from gateway.software_director import SoftwareDirector
from gateway.reporting import write_report
from gateway.agent.mission_manager import (
    get_mission_manager,
    MissionManager,
    MissionAcceptanceCriteria,
    AutonomousMission,
    MissionStatus,
    TaskStatus,
    Dependency,
)
from gateway.agent.rigor import RigorService
from gateway.agent.roles import RoleClient
from gateway.agent.intent import handle_intent, intent_to_taskflow
from gateway.llm_hub import LLMHub

# --- .env local (hors git) : clés de services (FREELLM_API_KEY, …) -----------
# Chargé avant toute lecture d'os.environ. Ne jamais écraser une variable déjà
# définie par le processus parent (setdefault).
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _v = _line.split("=", 1)
        os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

# --- Orchestration unifiée (chargée APRÈS .env : Postiz/Jina lisent l'env) ---
from gateway.agent import capabilities as capability_registry
from gateway.agent import http_caps as agent_http_caps
from gateway.agent import capability_intel
from gateway.agent import planner as agent_planner
from gateway.agent import tool_index as _tool_index
from gateway.agent import routing_cases as _routing_cases
from gateway.agent import checks_block3 as _checks_block3  # noqa: F401 (enregistre 2 self-checks)
from gateway.agent import checks_block4 as _checks_block4  # noqa: F401 (enregistre 3 self-checks)
from gateway.agent import checks_block5 as _checks_block5  # noqa: F401 (enregistre 2 self-checks)
from gateway.agent import checks_block6 as _checks_block6  # noqa: F401 (enregistre 1 self-check)
from gateway.agent import deliverables as _deliverables
from gateway.agent import busy as _busy
from gateway.agent.chef import Chef
from gateway.agent.brain import Brain
from gateway.agent import idem as _idem_mod

# Configuration

try:
    import yaml
    CONFIG_PATH = Path("config.yaml")
    _CFG = yaml.safe_load(open(CONFIG_PATH, encoding="utf-8")) if CONFIG_PATH.exists() else {}
except Exception:
    _CFG = {}

# Moteur llama.cpp : 8900 par défaut (pc_app expose l'API métier sur 8080).
# Surcharge explicite par LLM_BASE_URL si le port du moteur a été changé.
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8900").rstrip("/")
PARALLEL_SLOTS = int(os.getenv("PARALLEL_SLOTS", str(_CFG.get("concurrency", {}).get("max_slots", 4))))
REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", str(_CFG.get("gateway", {}).get("request_timeout", 120))))
JOBS_DB_PATH = Path(os.getenv("JOBS_DB_PATH", str(_CFG.get("gateway", {}).get("jobs_db", "gateway/jobs.db"))))
PORTAL_DIR = Path(os.getenv("PORTAL_DIR", str(Path("portal"))))
PORTAL_HTML = PORTAL_DIR / "index.html"
# Jeton local optionnel : s'il est défini, toute requête NON-GET doit fournir
# X-Gateway-Token (ou Authorization: Bearer). Vide = comportement historique.
LOCAL_TOKEN = os.getenv("GATEWAY_LOCAL_TOKEN", "").strip()


# --- Routes LLM : gestion centralisée dans gateway/llm_hub.py --------------
# interrupteurs local/cloud, ordre d'essai, routage par action, garde-modèle,
# readiness, clés et paliers vivent dans LLMHub. Ce module ne garde que les
# chemins de persistance ; les façades (LLM_SWITCHES, _LLM_ROUTE_STATE,
# _llm_json, _agent_model_check) sont créées plus bas et pointent vers le hub.
LLM_SWITCHES_PATH = Path(os.getenv("LLM_SWITCHES_PATH", "gateway/llm_switches.json"))
LLM_ROUTES_PATH = Path(os.getenv("LLM_ROUTES_PATH", "gateway/llm_routes.json"))


def _decode_json_body(raw: bytes) -> dict:
    """Décode un corps JSON client : UTF-8, puis repli cp1252/latin-1.

    Certains clients Windows envoient du JSON encodé cp1252 (accent 0xe9),
    ce qui faisait planter request.json() en UnicodeDecodeError -> HTTP 500.
    """
    if not raw:
        return {}
    last: Exception | None = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            data = json.loads(raw.decode(enc))
            if not isinstance(data, dict):
                raise ValueError("objet JSON attendu")
            return data
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            last = exc
    raise ValueError(f"JSON invalide: {last}")


async def _request_json(request: Request) -> dict:
    try:
        return _decode_json_body(await request.body())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# Memoire de l'agent : base unique (agent.db) + sauvegardes hors workspace.
MEMORY = MemoryService(
    db_path=os.getenv("AGENT_DB_PATH", str(_CFG.get("memory", {}).get("db_path", "gateway/agent.db"))),
    backup_dir=os.getenv("AGENT_BACKUP_DIR", str(_CFG.get("memory", {}).get("backup_dir", ""))) or None,
    backup_keep=int(_CFG.get("memory", {}).get("backup_keep", 7)),
)

MISSIONS = MissionService(
    db_path=MEMORY.db_path,
    shared_root=os.getenv("AGENT_SHARED_DIR", str(_CFG.get("portal", {}).get("shared", "shared"))),
    memory=MEMORY,
    plan_horizon_days=int(_CFG.get("missions", {}).get("plan_horizon_days", 3)),
    max_open_experiments=int(_CFG.get("missions", {}).get("max_open_experiments", 2)),
    max_task_attempts=int(_CFG.get("missions", {}).get("max_task_attempts", 3)),
)
mission_tools.configure(MISSIONS)

# Connecteurs déclarés dans config.yaml. Un connecteur de paiement est refusé
# à la déclaration : on garde le service debout et on expose l'erreur.
CONNECTORS_CONFIG_ERROR = ""
try:
    CONNECTORS = ConnectorManager(
        db_path=MEMORY.db_path,
        connectors=_CFG.get("connectors") or {},
        default_mode=str(_CFG.get("approvals", {}).get("default_mode", "semi")))
except ValueError as _exc:
    CONNECTORS_CONFIG_ERROR = str(_exc)
    CONNECTORS = ConnectorManager(db_path=MEMORY.db_path, connectors={})
connector_tools.configure(CONNECTORS)
try:
    capability_registry.register_connector_capabilities(CONNECTORS.connectors.keys())
except Exception as exc:  # noqa: BLE001 — un connecteur mal déclaré ne bloque pas le démarrage
    CONNECTORS_CONFIG_ERROR = (CONNECTORS_CONFIG_ERROR + f" | registre: {exc}").strip(" |")

RIGOR = RigorService(
    db_path=MEMORY.db_path, memory=MEMORY,
    shared_root=os.getenv("AGENT_SHARED_DIR", str(_CFG.get("portal", {}).get("shared", "shared"))),
)
rigor_tools.configure(RIGOR)

def _cfg_port(name: str, default: str) -> str:
    """Port depuis config.yaml, avec repli explicite si la clé manque."""
    ports = _CFG.get("ports") or {}
    value = ports.get(name, default)
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return str(default)


APP_CONFIG = {
    "pc_app": {"host": "127.0.0.1", "port": _cfg_port("pc_app", "8080")},
    "coderr": {"host": "127.0.0.1", "port": _cfg_port("coderr", "8787")},
    "edit pdf": {"host": "127.0.0.1", "port": _cfg_port("edit pdf", "5100")},
    "youtube": {"host": "127.0.0.1", "port": _cfg_port("youtube", "3000")},
}

# Hub LLM : source unique de vérité des routes (Phase A du plan). Les
# transports (moteur local, route cloud) sont branchés plus bas, après la
# création de `_engine_json` et de ROLES ; aucun appel n'est possible avant.
HUB = LLMHub(_CFG, switches_path=LLM_SWITCHES_PATH, routes_path=LLM_ROUTES_PATH,
             engine_url=LLM_BASE_URL,
             pc_url=f"http://{APP_CONFIG['pc_app']['host']}:{APP_CONFIG['pc_app']['port']}")
# Façades : les mêmes objets que le hub — les lecteurs existants (streaming,
# /roles, /llm/switches) suivent sans changer d'appel.
LLM_SWITCHES = HUB.switches
_LLM_ROUTE_STATE = HUB.state

# FastAPI

app = FastAPI(title="LLM Gateway", version="0.1.0")


@app.exception_handler(UnicodeDecodeError)
async def _bad_utf8(_request: Request, _exc: UnicodeDecodeError) -> JSONResponse:
    """Corps non-UTF-8 : 400 explicite, jamais un 500 opaque."""
    return JSONResponse(content={"error": "corps JSON invalide : encodage UTF-8 requis"},
                        status_code=400)


@app.exception_handler(json.JSONDecodeError)
async def _bad_json(_request: Request, exc: json.JSONDecodeError) -> JSONResponse:
    return JSONResponse(content={"error": f"corps JSON invalide : {exc.msg}",
                                 "position": exc.pos}, status_code=400)


@app.middleware("http")
async def _write_token_guard(request: Request, call_next):
    """Protège les écritures quand GATEWAY_LOCAL_TOKEN est défini.

    Le portail (même origine) peut recevoir le jeton via une méta-balise ou
    l'utilisateur peut l'injecter dans ses appels ; sans jeton configuré, rien
    ne change pour les clients existants.
    """
    if LOCAL_TOKEN and request.method not in ("GET", "HEAD", "OPTIONS"):
        supplied = (request.headers.get("X-Gateway-Token") or "").strip()
        if not supplied:
            auth = (request.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        if not hmac.compare_digest(supplied, LOCAL_TOKEN):
            return JSONResponse(content={"error": "jeton local requis (X-Gateway-Token)"},
                                status_code=403)
    return await call_next(request)


app.add_middleware(CORSMiddleware,
                   allow_origins=["http://127.0.0.1:8000", "http://localhost:8000"],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

# Feuille de style partagée (étape 3) : shared/ui/ -> /theme/
SHARED_UI_DIR = Path("shared/ui")
if SHARED_UI_DIR.is_dir():
    app.mount("/theme", StaticFiles(directory=str(SHARED_UI_DIR)), name="shared-theme")

# SQLite job store

def _get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(JOBS_DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, status TEXT NOT NULL, priority TEXT NOT NULL,
        app_name TEXT, created REAL NOT NULL, started REAL,
        completed REAL, result_text TEXT, error_text TEXT, progress REAL DEFAULT 0,
        output_path TEXT, metadata TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS request_logs (
        id INTEGER PRIMARY KEY, app_name TEXT, priority TEXT,
        wait_time REAL, duration REAL, tokens_in INTEGER DEFAULT 0,
        tokens_out INTEGER DEFAULT 0, created REAL NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS agent_events (
        id INTEGER PRIMARY KEY, ts REAL NOT NULL, session TEXT, app TEXT,
        tool TEXT, args TEXT, duration REAL, status TEXT, result TEXT)""")
    # Migration douce : colonne de message de progression (jobs).
    try:
        conn.execute("ALTER TABLE jobs ADD COLUMN message_text TEXT")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    return conn

@contextmanager
def _db_session():
    conn = _get_db()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_jobs_db() -> None:
    with _db_session() as conn:
        pass
init_jobs_db()

# ---------------------------------------------------------------------------
# File prioritaire réelle avec worker (etape 2 de la mission)
# ---------------------------------------------------------------------------

ANTI_FAMINE_S = float(_CFG.get("gateway", {}).get("anti_famine_promote_seconds", 300))
APP_PRIORITY_MAP: Dict[str, int] = {"pc_app": 0, "agent": 0, "coderr": 1,
                                    "edit pdf": 2, "youtube": 2, "unknown": 2}
PRIORITY_NAMES = {0: "high", 1: "medium", 2: "low"}
PRIORITY_AGENT = 0


class QItem:
    """Un appel moteur mis en file. Créé par la requête HTTP, consommé par
    le dispatcher, exécuté dans une tâche limitée par le sémaphore de slots."""

    def __init__(self, priority: int, app_name: str, payload: dict, stream: bool):
        self.priority = priority
        self.app = app_name
        self.payload = payload
        self.stream = stream
        self.ts = time.time()
        self.out: Optional[asyncio.Queue] = asyncio.Queue() if stream else None
        self.done = asyncio.Event()
        self.status: Optional[int] = None
        self.json: Optional[dict] = None
        self.error: Optional[str] = None
        self.cancelled = False
        self.wait_time = 0.0


_queue: "list[QItem]" = []
_queue_cv: Optional[asyncio.Condition] = None   # initialisé au startup
_slots: Optional[asyncio.Semaphore] = None      # = llama.cpp --parallel


def _effective_priority(it: QItem) -> int:
    """Anti-famine : une tâche basse (2) qui attend trop longtemps monte à 1."""
    if it.priority == 2 and (time.time() - it.ts) > ANTI_FAMINE_S:
        return 1
    return it.priority


def _coupe_actif() -> bool:
    """Vrai si l'utilisateur a pose le STOP ou si le systeme est en cours d'arret.

    Deux sources reelles : `~/.shadow/stop.txt` (bouton coupe-circuit du portail)
    et `runtime/STOP` (ecrit par `launcher.py stop`). Avant cette brique, ni
    `coupe_circuit` ni `inbox` n'etaient references par la gateway : le STOP
    n'interrompait rien d'execute.
    """
    try:
        if coupe_circuit.verifier_stop():
            return True
    except Exception:  # noqa: BLE001 — un STOP illisible ne doit pas lancer du travail
        return True
    return _runtime_stop_file().exists()


def _runtime_stop_file() -> Path:
    return Path(__file__).resolve().parent.parent / "runtime" / "STOP"


def _vider_file() -> int:
    """Vide la file moteur avec une erreur explicite (jamais de faux succes)."""
    vidange = list(_queue)
    _queue.clear()
    for it in vidange:
        it.status = 503
        it.json = {"error": "arrete par le coupe-circuit", "type": "stopped"}
        it.error = "coupe-circuit actif : tache non envoyee au moteur"
        it.done.set()
        if it.out is not None:
            try:
                it.out.put_nowait(None)
            except Exception:  # noqa: BLE001
                pass
    return len(vidange)


async def _dispatch_loop() -> None:
    while True:
        # 0) garde-fou STOP : aucune nouvelle requete ne part au moteur.
        if _coupe_actif():
            purge = _vider_file()
            if purge:
                print(f"[coupe-circuit] {purge} tache(s) en file annulees (STOP)", flush=True)
            await asyncio.sleep(2)
            continue
        # 1) attendre qu'il y ait du travail (sans tenir de slot)
        async with _queue_cv:  # type: ignore[union-attr]
            while not _queue:
                await _queue_cv.wait()  # type: ignore[union-attr]
        # 2) obtenir un slot AVANT de choisir : sinon un item de faible priorite
        #    retire de la file bloque le dispatcher et double un item prioritaire
        #    arrive apres (inversion de priorite constatee par test reel).
        await _slots.acquire()  # type: ignore[union-attr]
        async with _queue_cv:  # type: ignore[union-attr]
            if not _queue:
                _slots.release()  # type: ignore[union-attr]
                continue
            best = min(_queue, key=lambda it: (_effective_priority(it), it.ts))
            _queue.remove(best)
        asyncio.create_task(_run_item(best))


async def _run_item(it: QItem) -> None:
    it.wait_time = time.time() - it.ts
    t0 = time.time()
    tokens_out = 0
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            if it.stream and it.out is not None:
                async with client.stream("POST", f"{LLM_BASE_URL}/v1/chat/completions",
                                         json=it.payload) as resp:
                    async for chunk in resp.aiter_raw():
                        if it.cancelled:
                            break
                        await it.out.put(chunk)
                await it.out.put(None)
            else:
                resp = await client.post(f"{LLM_BASE_URL}/v1/chat/completions", json=it.payload)
                it.status = resp.status_code
                try:
                    it.json = resp.json()
                except Exception:
                    it.json = {"raw": resp.text[:2000]}
                usage = (it.json or {}).get("usage") or {}
                tokens_out = int(usage.get("completion_tokens") or 0)
    except Exception as exc:
        # Le moteur n'a pas répondu (timeout, connexion coupée, réponse
        # illisible). Le statut doit refléter la cause RÉELLE : avant, il
        # restait None et `str(exc)` pouvait être vide (httpx.ReadTimeout("")),
        # si bien que `err or status >= 500` faisait `None >= 500` et la
        # gateway renvoyait un 500 nu au lieu d'une erreur explicite
        # (traceback du 2026-12-05, /v1/chat/completions).
        if isinstance(exc, httpx.TimeoutException):
            it.status = 504
        else:
            it.status = 502
        it.error = (str(exc) or type(exc).__name__)[:300]
        it.json = {"error": {
            "message": it.error,
            "type": "engine_unavailable",
            "engine_status": it.status,
        }}
        if it.out is not None:
            await it.out.put(None)
    finally:
        it.done.set()
        _slots.release()  # type: ignore[union-attr]
        _log_request(it.app, it.priority, it.wait_time, time.time() - t0, 0, tokens_out)


def _tool_hint(tools: Any) -> str:
    """Liste compacte des outils à écrire dans le prompt.

    Le template de chat du GGUF chargé (Gemma 3) ignore la clé `tools` :
    le modèle ne voit JAMAIS la définition des outils (vérifié en réel : il
    répond « je n'ai pas d'outil »). On lui donne donc la liste et le format
    d'appel attendu, sinon aucun tool_call n'est jamais émis.
    """
    lines = []
    try:
        for t in tools or []:
            fn = t.get("function", {}) if isinstance(t, dict) else {}
            name = str(fn.get("name") or "")
            if not name:
                continue
            desc = " ".join(str(fn.get("description") or "").split())[:60]
            lines.append(f"- {name} : {desc}")
    except Exception:
        return ""
    if not lines:
        return ""
    return (
        "Outils locaux disponibles (appelle-les quand la tâche le demande ; "
        "ne réponds JAMAIS « je n'ai pas d'outil ») :\n"
        + "\n".join(lines)
        + "\n\nPour appeler un outil, réponds SUR UNE SEULE LIGNE au format exact :\n"
        'NOM_OUTIL {"argument": "valeur"}\n'
        "Termine ensuite par « OK: » suivi du résultat réel."
    )


def _inject_tools(messages: list, tools: Any) -> list:
    """Ajoute la liste des outils en message system (copie, jamais d'accumulation)."""
    hint = _tool_hint(tools)
    if not hint or not messages:
        return messages
    out = [dict(m) if isinstance(m, dict) else m for m in messages]
    if out and isinstance(out[0], dict) and out[0].get("role") == "system":
        out[0]["content"] = f"{str(out[0].get('content') or '').rstrip()}\n\n{hint}"
    else:
        out.insert(0, {"role": "system", "content": hint})
    return out


def _normalize_engine_messages(messages: list) -> list:
    """Adapte l'historique au template de chat du modèle actif.

    Le GGUF chargé (Gemma 3) exige une alternance stricte user/assistant et ne
    supporte PAS le rôle `tool` : un message `tool` déclenche
    `raise_exception("Conversation roles must alternate ...")` → HTTP 400 du
    moteur APRÈS chaque exécution d'outil (boucle cassée). On convertit donc
    tout message `tool` en message `user` (le résultat reste lisible) et on
    fusionne les messages consécutifs de même rôle (un assistant qui rend
    plusieurs tool_calls produuirait sinon deux messages `user` d'affilée).
    """
    if not isinstance(messages, list):
        return []
    # Pré-passe : associer chaque tool_call_id au nom de l'outil.
    tool_names: dict = {}
    for m in messages:
        if isinstance(m, dict):
            for tc in (m.get("tool_calls") or []):
                cid = str((tc or {}).get("id") or "")
                nm = str(((tc or {}).get("function") or {}).get("name") or "")
                if cid and nm:
                    tool_names[cid] = nm

    def _content_text(c: Any) -> str:
        if isinstance(c, str):
            return c
        if c is None:
            return ""
        try:
            return json.dumps(c, ensure_ascii=False)
        except Exception:
            return str(c)

    def _merge(prev: dict, cur: dict) -> dict:
        merged = dict(prev)
        pc, cc = prev.get("content"), cur.get("content")
        if isinstance(pc, str) and isinstance(cc, str):
            merged["content"] = (pc.rstrip() + "\n\n" + cc.lstrip()).strip()
        elif pc in (None, "") and cc not in (None, ""):
            merged["content"] = cc
        if prev.get("tool_calls"):
            merged["tool_calls"] = prev["tool_calls"]
        elif cur.get("tool_calls"):
            merged["tool_calls"] = cur["tool_calls"]
        return merged

    out: list = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        content = m.get("content")
        if role == "tool":
            name = tool_names.get(str(m.get("tool_call_id") or ""), "outil")
            content = f"[résultat de l'outil {name}]\n{_content_text(content)}"
            role = "user"
        elif role == "system" and out:
            # un system en milieu de conversation casse aussi l'alternance
            content = f"[note système]\n{_content_text(content)}"
            role = "user"
        if out and out[-1].get("role") == role:
            out[-1] = _merge(out[-1], {"role": role, "content": content,
                                       "tool_calls": m.get("tool_calls")})
            continue
        item: dict = {"role": role, "content": content}
        if m.get("tool_calls"):
            item["tool_calls"] = m["tool_calls"]
        out.append(item)

    # Le premier message du template (après un éventuel system) doit être user.
    idx = 1 if (out and out[0].get("role") == "system") else 0
    if idx < len(out) and out[idx].get("role") != "user":
        first = dict(out[idx])
        first["role"] = "user"
        out[idx] = first
        if idx + 1 < len(out) and out[idx + 1].get("role") == "user":
            out[idx] = _merge(out[idx], out[idx + 1])
            out.pop(idx + 1)
    return out


def _engine_payload(payload: dict) -> dict:
    """Copie du payload prête pour le moteur (normalisation + liste d'outils)."""
    if not isinstance(payload, dict):
        return payload
    msgs = payload.get("messages")
    if not isinstance(msgs, list) or not msgs:
        return payload
    new = dict(payload)
    # Clés internes de routage : jamais envoyées à llama-server.
    new.pop("_sensitive", None)
    new.pop("_model", None)
    new.pop("_commercial", None)
    new.pop("_action", None)
    new["messages"] = _inject_tools(_normalize_engine_messages(msgs), payload.get("tools"))
    return new


async def _enqueue(payload: dict, priority: int, app_name: str, stream: bool) -> QItem:
    # Point unique de sortie vers le moteur : toute requête (stream ou non,
    # boucle d'outils, orchestrateur, rôles) passe par ici.
    it = QItem(priority, app_name, _engine_payload(payload), stream)
    async with _queue_cv:  # type: ignore[union-attr]
        _queue.append(it)
        _queue_cv.notify_all()  # type: ignore[union-attr]
    return it


async def _engine_json(payload: dict, priority: int, app_name: str):
    """File + attente d'une réponse non streamée. Retourne (status, json, erreur)."""
    from gateway.agent import llm_stats
    llm_stats.bump("local")
    it = await _enqueue(payload, priority, app_name, stream=False)
    await it.done.wait()
    return it.status, it.json, it.error


async def _detect_engine_slots() -> int:
    """Lit la concurrence REELLE du moteur (llama-server /props -> total_slots).

    La gateway supposait 4 slots alors que pc_app lance le moteur avec
    `--parallel 1` : la file et les priorites ne servaient a rien. On aligne
    le semaphore sur ce que le moteur annonce (surchargeable par PARALLEL_SLOTS).
    """
    global PARALLEL_SLOTS, _slots
    if os.getenv("PARALLEL_SLOTS"):
        return PARALLEL_SLOTS
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            r = await c.get(f"{LLM_BASE_URL}/props")
        if r.status_code == 200:
            n = int((r.json() or {}).get("total_slots") or 1)
            if n > 0:
                PARALLEL_SLOTS = n
                _slots = asyncio.Semaphore(n)
    except Exception:
        pass
    return PARALLEL_SLOTS


async def _memory_maintenance_loop() -> None:
    """Sauvegarde quotidienne + consolidation légère, sans bloquer le service."""
    while True:
        try:
            saved = await asyncio.to_thread(MEMORY.ensure_daily_backup)
            await asyncio.to_thread(MEMORY.consolidate, "", 7)
            if saved:
                print(f"[backup] vérifiée : {saved.name}", flush=True)
        except Exception as exc:  # noqa: BLE001 — le service continue, mais on trace
            print(f"[backup] ÉCHEC : {type(exc).__name__}: {exc}", flush=True)
        await asyncio.sleep(6 * 3600)


# ---------------------------------------------------------------------------
# ACTIVITE DE FOND — « ce que fait l'agent maintenant », sans demande explicite.
# Les donnees viennent toutes de sources reelles (workflow SQLite, orchestrateur,
# missions, /props du moteur, heartbeat, inbox, STOP, heartbeat RAG). Rien n'est
# simule : une source absente donne None, et l'erreur est consignee telle quelle.
# ---------------------------------------------------------------------------
BACKGROUND: Dict[str, Any] = {"state": "inactif",
                              "doing": "Gateway demarree : premier battement en attente.",
                              "ts": 0.0}

RUNTIME_DIR = Path(__file__).resolve().parent.parent / "runtime"


async def _collect_background() -> Dict[str, Any]:
    """Agrège l'état réel de toutes les boucles de fond."""
    workflows = await asyncio.to_thread(CHEF.engine.list, 10)
    agent = AGENT.snapshot()
    try:
        missions = await asyncio.to_thread(AUTONOMY.list, "", 20)
    except Exception:  # noqa: BLE001
        missions = []

    moteur: Dict[str, Any] = {"ready": False, "model": "", "slots": None, "queue": len(_queue)}
    try:
        client = _get_http_client()
        resp = await client.get(f"{LLM_BASE_URL}/props")
        if resp.status_code == 200:
            props = resp.json() or {}
            moteur.update({"ready": True,
                           "model": Path(str(props.get("model_path") or "")).name,
                           "slots": props.get("total_slots")})
        else:
            moteur["erreur"] = f"HTTP {resp.status_code}"
    except Exception as exc:  # noqa: BLE001 — moteur refusé = ready False, pas un faux OK
        moteur["erreur"] = f"{type(exc).__name__}: {str(exc)[:120]}"

    rag: Dict[str, Any] = {}
    try:
        heart = RUNTIME_DIR / "rag_heartbeat.json"
        if heart.exists():
            rag = json.loads(heart.read_text(encoding="utf-8"))
            rag["age_s"] = int(time.time() - heart.stat().st_mtime)
    except Exception as exc:  # noqa: BLE001
        rag = {"erreur": f"{type(exc).__name__}"}

    decision: Optional[Dict[str, Any]] = None
    if bool(((_CFG.get("autonomy") or {}).get("heartbeat_enabled", True))):
        try:
            from gateway.agent import heartbeat as hb_mod
            decision = await asyncio.to_thread(hb_mod.heartbeat_cycle)
        except Exception as exc:  # noqa: BLE001 — la boucle continue, l'erreur est visible
            decision = {"action": "erreur",
                        "raison": f"heartbeat: {type(exc).__name__}: {str(exc)[:140]}"}
    # Le monde pixel compte sur l'etat « idle » comme signe de vie : un cycle
    # endormi doit rester visible (idle), pas disparaitre.
    if decision and str(decision.get("action") or "") == "rien":
        decision["action"] = "veille"
        decision["raison"] = str(decision.get("raison") or "En veille")[:140]

    return activity.etat_global(
        workflows=workflows, agent=agent, missions=missions,
        switches=HUB.switches, routing=HUB.state, engine=moteur,
        inbox=agent_inbox.get_all(), stop_actif=_coupe_actif(), rag=rag,
        decision=decision)


async def _background_loop() -> None:
    """Agrège et journalise le battement de fond à sa propre cadence."""
    global BACKGROUND
    cfg = _CFG.get("autonomy") or {}
    interval = max(20.0, float(cfg.get("heartbeat_seconds") or 120))
    await asyncio.sleep(3)
    while True:
        try:
            etat = await _collect_background()
            phrase = activity.phrase_etat(etat)
            with _db_session() as conn:
                conn.execute(
                    "INSERT INTO agent_events (ts, session, app, tool, args, duration, "
                    "status, result) VALUES (?,?,?,?,?,?,?,?)",
                    (time.time(), "", "background", "activite", "{}", 0, "ok", phrase[:1000]))
            etat["phrase"] = phrase
            BACKGROUND = etat
        except Exception as exc:  # noqa: BLE001 — le battement ne doit jamais tuer le service
            print(f"[background] ECHEC : {type(exc).__name__}: {exc}", flush=True)
            BACKGROUND = {"state": "erreur", "doing": f"{type(exc).__name__}: {str(exc)[:200]}",
                          "ts": time.time()}
        await asyncio.sleep(interval)


def _miniverse_port() -> int:
    return int((_CFG.get("ports") or {}).get("miniverse", 4321))


MINIVERSE_HEALTH: Dict[str, Any] = {"connected": False, "updated": 0}


async def _miniverse_loop() -> None:
    """Projette l'activité des workflows sur les personnages du monde local."""
    from gateway.agent.miniverse_adapter import MiniverseAdapter

    config = _CFG.get("miniverse") or {}
    renew = min(20.0, max(5.0, float(config.get("push_seconds") or 20)))
    adapter = MiniverseAdapter(f"http://127.0.0.1:{_miniverse_port()}")
    avatars = {
        "video": ("studio", "Studio vidéo", "#cb8afe"),
        "documents": ("documents", "Documents", "#81cff9"),
        "developpement": ("code", "Atelier code", "#8dd0aa"),
        "recherche": ("research", "Recherche", "#ffbe72"),
        "audio": ("audio", "Voix et audio", "#f59ebd"),
    }
    seen = {"main-agent": ("LLM Pilot", "#f2c176")}
    published: Dict[str, tuple] = {}
    next_retry = 0.0
    while True:
        try:
            now = time.monotonic()
            if now >= next_retry:
                work = await asyncio.to_thread(CHEF.engine.active_work)
                active: Dict[str, List[str]] = {}
                for step in work["steps"]:
                    tool = step["tool"]
                    cap = CAPABILITY_REGISTRY.get(tool)
                    avatar = avatars.get(cap.category) if cap else None
                    active.setdefault("main-agent", []).append(tool)
                    if avatar:
                        agent_id, label, color = avatar
                        seen[agent_id] = (label, color)
                        active.setdefault(agent_id, []).append(tool)

                updates = []
                for agent_id, (label, color) in seen.items():
                    tools = list(dict.fromkeys(active.get(agent_id, [])))
                    state, task = "idle", "En attente"
                    if tools:
                        state, task = "working", " · ".join(tools[:4])
                    elif agent_id == "main-agent" and work["workflows"]:
                        state, task = "thinking", "Préparation des étapes"
                    old_state, old_task, old_time = published.get(agent_id, ("", "", 0))
                    if (state, task) != (old_state, old_task) or now - old_time >= renew:
                        updates.append((agent_id, label, color, state, task))
                if updates:
                    results = await asyncio.gather(*(asyncio.to_thread(
                        adapter.heartbeat, agent_id, state, task, name=label, color=color)
                        for agent_id, label, color, state, task in updates))
                    connected = all(bool(result.get("ok")) for result in results)
                    for (agent_id, _, _, state, task), result in zip(updates, results):
                        if result.get("ok"):
                            published[agent_id] = (state, task, now)
                    MINIVERSE_HEALTH.update(connected=connected, updated=time.time())
                    if not connected:
                        next_retry = now + 8
        except Exception as exc:  # noqa: BLE001
            MINIVERSE_HEALTH.update(connected=False, updated=time.time())
            print(f"[miniverse] {type(exc).__name__}: {exc}", flush=True)
            next_retry = time.monotonic() + 8
        await asyncio.sleep(1.5)


_INSTANCE_LOCK_HANDLE = None


def _acquire_instance_lock() -> None:
    """Verrou exclusif inter-processus : une seule gateway peut servir.

    Sur Windows, deux processus peuvent se lier au meme port avec
    SO_REUSEADDR. Sans ce verrou, une seconde instance appellerait recover()
    et interromprait les workflows de l'instance active.
    """
    global _INSTANCE_LOCK_HANDLE
    if _INSTANCE_LOCK_HANDLE is not None:
        return
    path = Path(os.getenv("GATEWAY_LOCK_PATH") or
                (Path(__file__).resolve().parent / ".gateway.lock"))
    handle = open(path, "a+", encoding="utf-8")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write("0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError(
            "Une autre instance de la gateway detient deja .gateway.lock ; "
            "demarrage refuse pour ne pas interrompre ses workflows."
        ) from exc
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _INSTANCE_LOCK_HANDLE = handle


# Acquis AVANT le bind uvicorn : un second process ne peut pas casser le
# listener du premier avec SO_REUSEADDR. recover() reste au startup.
_acquire_instance_lock()


# Travaux longs en cours (banc, rendu vidéo). Le bail est rafraîchi par la
# boucle d'événements : s'il cesse de l'être, le service est réellement figé.
_LONG_JOBS = {"count": 0, "label": ""}


async def _long_job_heartbeat() -> None:
    while True:
        try:
            _busy.publish("gateway", int(_LONG_JOBS["count"]),
                          str(_LONG_JOBS["label"]))
        except Exception:  # noqa: BLE001 - jamais bloquant
            pass
        await asyncio.sleep(4)


_ACCEPT_WATCHDOG_DONE = False


def _install_accept_watchdog() -> None:
    """Quitter franchement si la boucle d'acceptation meurt.

    Sur Windows, une erreur d'E/S sur le socket d'écoute (WinError 64) laisse
    le processus vivant mais muet : il tient ``.gateway.lock`` et le port sans
    accepter aucune connexion, et le superviseur ne peut pas le relancer.
    Constaté le 2026-12-03 (PID 14392). On termine le processus (code 3) après
    l'avoir écrit au journal : la relance redevient possible.
    """
    global _ACCEPT_WATCHDOG_DONE
    if _ACCEPT_WATCHDOG_DONE:
        return
    _ACCEPT_WATCHDOG_DONE = True
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def _handler(_loop, context):  # noqa: ANN001
        message = str(context.get("message") or "")
        exc = context.get("exception")
        if message.lower().startswith("accept failed"):
            print("[gateway] boucle d'acceptation morte (%s: %s) — arret du processus "
                  "pour permettre la relance" % (type(exc).__name__, exc), flush=True)
            os._exit(3)
        if previous:
            previous(_loop, context)
        else:
            _loop.default_exception_handler(context)

    loop.set_exception_handler(_handler)


@app.on_event("startup")
async def _start_scheduler() -> None:
    global _queue_cv, _slots
    _install_accept_watchdog()
    asyncio.create_task(_long_job_heartbeat())
    _recovered = CHEF.engine.recover()
    if _recovered:
        print(f"[workflow] {_recovered} execution(s) orpheline(s) marquee(s) interrompue(s)", flush=True)
    _queue_cv = asyncio.Condition()
    _slots = asyncio.Semaphore(PARALLEL_SLOTS)
    await _detect_engine_slots()
    try:
        from gateway.agent import idem as _idem
        _n = _idem.reap_orphans()
        if _n:
            _msg = (f"[idem] {_n} appel(s) orphelins purgés — "
                    "les tâches reprendront sans doublon")
            try:
                print(_msg, flush=True)
            except UnicodeEncodeError:  # console cp1252 : trace ASCII lisible
                print(f"[idem] {_n} appel(s) orphelins purges — "
                      "les taches reprendront sans doublon", flush=True)
    except Exception as _re:
        print("[idem] reap des orphelins impossible:", _re, flush=True)
    try:
        _db_ok, _db_detail = await asyncio.to_thread(MEMORY.integrity_check)
        print(f"[db] quick_check={'ok' if _db_ok else 'ECHEC'} ({_db_detail})", flush=True)
        if not _db_ok:
            print("[db] ATTENTION : base possiblement corrompue ; sauvegarde/restauration "
                  "requise avant d'écrire davantage.", flush=True)
    except Exception as _dbe:
        print(f"[db] quick_check impossible: {_dbe}", flush=True)
    asyncio.create_task(_dispatch_loop())
    asyncio.create_task(_memory_maintenance_loop())
    asyncio.create_task(_background_loop())
    if (_CFG.get("miniverse") or {}).get("enabled"):
        asyncio.create_task(_miniverse_loop())
    SCHEDULER.start_background()
    AUTONOMY.start_background()
    try:
        from gateway.agent import selfcheck as _selfcheck
        _selfcheck.start_background(12)
    except Exception as _sce:  # noqa: BLE001 - jamais bloquant au démarrage
        print("[selfcheck] demarrage impossible: " + type(_sce).__name__ + ": "
              + str(_sce)[:160], flush=True)


@app.on_event("shutdown")
async def _stop_scheduler() -> None:
    await AUTONOMY.stop_background()
    await SCHEDULER.stop_background()

# Tool registry (OpenAI function calling format)

TOOL_REGISTRY: Dict[str, List[dict]] = {
    "pc_app": [
        {"type": "function", "function": {"name": "web_search", "description": "Search the web. Pour conserver un résultat, appelle ensuite research_record avec son URL.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "deep_research", "description": "Deep research on a topic (bounded by the optional timeout, default 180 s). Pour conserver un résultat, appelle ensuite research_record avec son URL.", "parameters": {"type": "object", "properties": {"topic": {"type": "string"}, "timeout": {"type": "number"}}, "required": ["topic"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "report_write", "description": "Répond à une demande documentaire à partir du texte extrait, ou rédige une synthèse de recherche citée. Refuse les URL inventées et enregistre le fichier dans shared/reports. À utiliser après pdf_extract_text, web_search ou deep_research.", "parameters": {"type": "object", "properties": {"objective": {"type": "string", "description": "Demande exacte à satisfaire"}, "material": {"type": "string", "description": "Texte extrait du document ou résultats sources réels"}, "title": {"type": "string", "description": "Titre du rapport (optionnel)"}, "language": {"type": "string", "enum": ["fr", "en", "ar"]}, "response_mode": {"type": "string", "enum": ["research", "document"]}, "source_files": {"type": "array", "items": {"type": "string"}}}, "required": ["objective", "material"], "additionalProperties": False}}},
    ],
    "coderr": [
        {"type": "function", "function": {"name": "code_list_files", "description": "List files in the shared workspace.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "code_read_file", "description": "Read a file from the shared workspace.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "code_write_file", "description": "Write a file in the shared workspace.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "code_run", "description": "Run a command in the shared workspace.", "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["cmd", "timeout"], "additionalProperties": False}}},
    ],
    "edit pdf": [
        {"type": "function", "function": {"name": "pdf_extract_text", "description": "Extract text from PDF file via pc_app (the PDF bytes are sent in the request body, never a local path). lang = latin (defaut, tout alphabet latin) ou ar.", "parameters": {"type": "object", "properties": {"file": {"type": "string"}, "lang": {"type": "string", "enum": ["latin", "ar"]}}, "required": ["file"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "doc_parse", "description": "Parser un PDF complexe (tables, scans, mise en page) en MARKDOWN propre via LlamaParse (API v2, expand=markdown_full). 10 000 credits gratuits/mois deboxes — reservation atomique avant envoi. tier: fast (1 credit/page, defaut), cost_effective (2), agentic (10 — refuse si < 500 credits restants). Sauvegarde shared/pdf/<nom>.md. Repli si credits epuises: pdf_extract_text (local gratuit).", "parameters": {"type": "object", "properties": {"file": {"type": "string", "description": "chemin PDF sous shared/"}, "tier": {"type": "string", "enum": ["fast", "cost_effective", "agentic", "agentic_plus"]}, "save_as": {"type": "string"}}, "required": ["file"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "pdf_ocr", "description": "OCR reel d'un PDF via PDFSurgeon : reconnait le texte des pages et enregistre une copie dans shared/pdf/<nom>_ocr.pdf. lang = latin (defaut) ou ar.", "parameters": {"type": "object", "properties": {"file": {"type": "string"}, "lang": {"type": "string", "enum": ["latin", "ar"]}, "page": {"type": "integer"}, "dpi": {"type": "integer"}}, "required": ["file"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "pdf_replace_text", "description": "Remplace reellement du texte dans un PDF via PDFSurgeon et enregistre shared/pdf/<nom>_remplace.pdf. old = texte a trouver, new = remplacement.", "parameters": {"type": "object", "properties": {"file": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}, "required": ["file", "old", "new"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "pdf_merge", "description": "Fusionne reellement plusieurs PDF (au moins 2) via PDFSurgeon et enregistre shared/pdf/<premier>_fusion.pdf.", "parameters": {"type": "object", "properties": {"files": {"type": "array", "items": {"type": "string"}}}, "required": ["files"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "pdf_export", "description": "OBLIGATOIRE pour créer un PDF : crée un vrai fichier PDF dans shared/pdf/ avec le titre et le contenu demandés. file = nom du fichier (ex: 'programme.pdf'), title = titre, content = texte du document.", "parameters": {"type": "object", "properties": {"file": {"type": "string"}, "title": {"type": "string"}, "content": {"type": "string"}}, "required": ["file"], "additionalProperties": False}}},
    ],
    "agents": [
        {"type": "function", "function": {"name": "taskflow", "description": "Lance une GRANDE tache dans pc_app : decomposition en etapes, execution, rapport ecrit dans pc_app/workspace/taches. A utiliser pour un objectif large multi-etapes.", "parameters": {"type": "object", "properties": {"task": {"type": "string"}, "timeout": {"type": "number"}}, "required": ["task"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "aider_edit", "description": "Agent d edition de fichiers (aider de pc_app) : modifie directement des fichiers du workspace pc_app a partir d une consigne. Echoue si le moteur est occupe.", "parameters": {"type": "object", "properties": {"prompt": {"type": "string"}, "timeout": {"type": "number"}}, "required": ["prompt"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "code_agent", "description": "Agent de code coderr. Deux modes : request (langage naturel, il choisit ses outils) OU tool+args (outil precis, commandes limitees a une liste blanche). Utile pour lire/ecrire des fichiers de code, lancer tests ou commandes whitelistees.", "parameters": {"type": "object", "properties": {"request": {"type": "string"}, "tool": {"type": "string"}, "args": {"type": "object"}, "timeout": {"type": "number"}}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "freellm_status", "description": "Etat de l'aggregateur LLM FreeLLMAPI : chaine de routage (local = priorite 1), statut des cles (jamais leur contenu), cooldowns actifs, consommation 24h. Lecture seule, ne declenche aucune inference.", "parameters": {"type": "object", "properties": {"section": {"type": "string", "enum": ["all", "chain", "keys", "cooldowns", "usage"]}}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "capacity_status", "description": "Carburant et escaliers du systeme : budgets restants (llamaparse credits, moondream $, jina, meteo...) et ordre de secours de chaque capacite (local -> quota gratuit -> budget). A consulter AVANT d'engager une longue serie d'appels.", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "keys_status", "description": "Cycle de vie des cles API (valide/dormante/morte), rafraichi 1x/jour par des sondes GET GRATUITES (jamais d'infrence). Les actions qui n'appartiennent qu'a l'humain sont ecrites dans KEYS_TODO.md. force_audit=true relance un audit immediat (sondes GET seulement).", "parameters": {"type": "object", "properties": {"force_audit": {"type": "boolean"}}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "setup_status", "description": "Diagnostic guide de configuration (FreeLLMAPI, Postiz, email, moteurs LLM) par appels reels. Ne renvoie jamais la valeur d'un secret : uniquement service joignable, identifiants presents et prochaines etapes.", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "self_model", "description": "Modele de soi mesure : nombre de capacites reelles par etat, services joignables, quotas/budgets, latence observee, drapeaux (arret global, cloud), couts, et detection d'une capacite manquante avec demande d'approbation. A utiliser pour 'que peux-tu faire maintenant' ou pour verifier une capacite avant de promettre.", "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "demande a verifier (optionnel)"}, "force": {"type": "boolean"}}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "tts_premium", "description": "Voix ElevenLabs premium (plan FREE: 9500 caracteres/mois, licence NON commerciale -> refuse sur mission commerciale; sinon utiliser video_tts piper/edge). Ecrit un MP3 dans shared/audio/.", "parameters": {"type": "object", "properties": {"text": {"type": "string"}, "voice": {"type": "string", "description": "nom partiel: Roger, Sarah, Laura, Charlie, George..."}, "out": {"type": "string"}}, "required": ["text"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "jina_read", "description": "Lire une page web en markdown propre via Jina reader (cle dev gratuite, comptee au budget jina; REFUSE les URL internes/localhost/metadonnees par net_guard; refuse les missions commerciales — palier dev).", "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "rerank_documents", "description": "Reclasser des documents par pertinence semantique (Jina reranker v3). DONNEES NON SENSIBLES UNIQUEMENT — les textes sortent vers jina.ai. Refuse si mission commerciale (palier dev).", "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "documents": {"type": "array", "items": {"type": "string"}}, "top_n": {"type": "integer"}}, "required": ["query", "documents"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "vision_analyze", "description": "Analyse une image (OCR, description, detection) sous shared/. Escalier automatique : Moondream 3 VLM -> Gemini flash -> diagnostic honnête. Ne bloque jamais : si toutes les routes echouent, renvoie l'erreur complete et l'agent continue autrement.", "parameters": {"type": "object", "properties": {"file": {"type": "string", "description": "chemin sous shared/, ex shared/video/_frame_2.jpg"}, "question": {"type": "string"}, "max_tokens": {"type": "number"}}, "required": ["file"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "transcribe", "description": "Transcrit un audio ou une video (mp4/mov/webm...) sous shared/ en texte, via Whisper Groq (rotation 3 comptes + secours automatiques). Si STT indisponible : erreur explicite, l'agent continue (ex. sous-titres depuis le script).", "parameters": {"type": "object", "properties": {"file": {"type": "string", "description": "chemin sous shared/, ex shared/video/cashcow-premium.mp4"}}, "required": ["file"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "social_providers", "description": "Plateformes reseaux sociaux disponibles dans Postiz (19) + etat de connexion. La connexion OAuth d'un canal est reservee a un humain.", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "social_status", "description": "File Postiz : canaux connectes et derniers posts (brouillons/planifies/publies/erreur).", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "social_schedule", "description": "Planifier un post dans Postiz : cree UNIQUEMENT un brouillon (draft force par le code). La publication est une decision humaine dans l'interface. Refuse si aucun canal connecte.", "parameters": {"type": "object", "properties": {"content": {"type": "string"}, "integration_id": {"type": "string"}, "publish_date": {"type": "string", "description": "ISO, ex. 2026-11-25T09:00:00Z"}}, "required": ["content", "integration_id", "publish_date"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "social_delete_draft", "description": "Supprimer un brouillon cree par l'agent. Refuse tout ce qui n'est pas un draft.", "parameters": {"type": "object", "properties": {"post_id": {"type": "string"}}, "required": ["post_id"], "additionalProperties": False}}},
    ],
    "memory": agent_toolbox.SCHEMAS,
    "missions": mission_tools.SCHEMAS,
    "connectors": connector_tools.SCHEMAS,
    "rigor": rigor_tools.SCHEMAS,
    "revenue": revenue_tools.SCHEMAS,
    "blog": blog_tools.SCHEMAS,
    "books": book_tools.SCHEMAS,
    "video_pro": video_pro_tools.SCHEMAS,
    "audit": audit_tools.SCHEMAS,
    "ops": ops_tools.SCHEMAS,
    "obstacles": obstacle_tools.SCHEMAS,
    "factory": tool_factory_tools.SCHEMAS,
    "skills": skills_tools.SCHEMAS,
    "browse": browse_tools.SCHEMAS,
    "client": client_tools.SCHEMAS,
    "orchestrateur": [
        {"type": "function", "function": {"name": "chef_run", "description": "Confier une demande complète au chef d'orchestre unifié : il choisit les capacités, construit et exécute un workflow persistant (recherche, PDF, vidéo, code, social, appels d'API), puis renvoie le résultat réel et les fichiers produits. À utiliser dès qu'une tâche demande plusieurs outils ou une sortie exploitable.", "parameters": {"type": "object", "properties": {"message": {"type": "string", "description": "Demande complète de l'utilisateur"}, "files": {"type": "array", "items": {"type": "string"}, "description": "Chemins de fichiers locaux à traiter"}, "wait": {"type": "boolean", "description": "Attendre le résultat (true) ou lancer en arrière-plan (false)", "default": True}, "force": {"type": "boolean", "description": "Exécuter même si le plan est ambigu", "default": False}}, "required": ["message"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "capability_search", "description": "Chercher dans le registre unique des capacités (outils locaux + routes des apps + APIs externes) avec le planificateur multilingue.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 10}}, "required": ["query"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "document_write", "description": "Rédiger un document markdown structuré et factuel sur un sujet, éventuellement à partir de résultats réels déjà obtenus (source). Utilisé avant pdf_export ; n'invente ni URL ni source.", "parameters": {"type": "object", "properties": {"topic": {"type": "string"}, "source": {"type": "string", "description": "Résultats réels à synthétiser (optionnel)"}, "language": {"type": "string", "enum": ["fr", "en", "ar"]}, "words": {"type": "integer", "description": "Longueur cible en mots (300-2000)"}}, "required": ["topic"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "document_revise", "description": "Réviser un document déjà produit et écrire une NOUVELLE version versionnée (v2.md, manifeste versions.json). path = chemin du livrable (ex. shared/documents/..../v1.md). instruction = ce qu'il faut changer. Aucune version précédente n'est écrasée.", "parameters": {"type": "object", "properties": {"path": {"type": "string", "description": "chemin du livrable à réviser"}, "instruction": {"type": "string", "description": "consigne de révision (ex: raccourcis de moitié)"}, "language": {"type": "string", "enum": ["fr", "en", "ar"]}, "words": {"type": "integer", "description": "longueur cible en mots (optionnel)"}}, "required": ["path", "instruction"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "workflow_status", "description": "État réel et résultats d'un workflow lancé par chef_run (id wf_...).", "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"], "additionalProperties": False}}},
    ],
    "youtube": studio_tools.SCHEMAS + [
        {"type": "function", "function": {"name": "video_models", "description": "Liste les modeles video v2 disponibles et l etat du studio (en ligne ou non). A appeler avant toute creation de video si un doute existe.", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_create_project", "description": "Cree un projet video a partir d un slogan ou d une demande. keyword = la demande exacte de l utilisateur. modele v2 uniquement (quote_cinematic = 9:16 vertical, quote_horizontal = 16:9). quote_vertical est refuse (v1 herite).", "parameters": {"type": "object", "properties": {"keyword": {"type": "string"}, "slogan": {"type": "string"}, "model": {"type": "string"}, "lines": {"type": "array", "items": {"type": "string"}}}, "required": ["keyword"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_write_composition", "description": "Note le texte de composition du projet courant dans shared/video/projects/<slug>/composition.txt.", "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_render", "description": "OBLIGATOIRE pour produire reellement le fichier MP4 : lance le rendu Remotion du studio et attend la fin. keyword = la demande ou le slogan ; project = slug retourne par video_create_project ; model = quote_cinematic (defaut, 9:16). Ne donne JAMAIS de conseils a la place du rendu.", "parameters": {"type": "object", "properties": {"keyword": {"type": "string"}, "project": {"type": "string"}, "slogan": {"type": "string"}, "model": {"type": "string"}, "lines": {"type": "array", "items": {"type": "string"}}, "duration": {"type": "number"}}, "required": ["keyword"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_montage", "description": "Assemble plusieurs clips existants via la timeline FFmpeg du studio. Pour réaliser une vidéo depuis un sujet avec direction de montage, utiliser video_make. clips = chemins vidéo (shared/video/...). L'adaptateur vérifie l'audio et ajoute une piste silencieuse si absente.", "parameters": {"type": "object", "properties": {"clips": {"type": "array", "items": {"type": "string"}}, "transition_seconds": {"type": "number"}, "out": {"type": "string"}}, "required": ["clips"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_pipeline", "description": "OBSOLETE : conservé pour compatibilité. Pour toute production vidéo, utiliser video_recette (pipeline v2 : recettes, durées mesurées, audio vérifié). Ancien pipeline integre au studio video (logique MoneyPrinterTurbo) : script LLM, voix et sous-titres locaux, matiere stock, montage, rendu MP4. action=plan pour un apercu sans rendu, action=run pour produire le MP4. La publication YouTube reste desactivee sauf publish=true explicite.", "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["plan", "run"], "default": "run"}, "topic": {"type": "string", "description": "Sujet de la video"}, "script": {"type": "string", "description": "Script deja redige (optionnel)"}, "language": {"type": "string", "default": "fr"}, "aspect": {"type": "string", "enum": ["9:16", "16:9"], "default": "9:16"}, "scenes": {"type": "integer", "minimum": 1, "maximum": 8}, "voice_id": {"type": "string"}, "use_voice": {"type": "boolean"}, "use_captions": {"type": "boolean"}, "brief": {"type": "string"}, "auto_direction": {"type": "boolean"}, "use_music": {"type": "boolean"}, "stock": {"type": "boolean"}, "stock_kind": {"type": "string", "enum": ["video", "photo"]}, "music_query": {"type": "string"}, "template": {"type": "string"}, "publish": {"type": "boolean", "default": False}, "timeout": {"type": "number", "description": "Budget d attente en secondes (max 1700)"}}, "required": [], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_recette", "description": "PRODUCTION VIDÉO — point d'entrée unique. Transmet le message brut au moteur de recettes Remotion : script LLM externe, voix Piper locale MESURÉE par ffprobe, scènes, sous-titres word-by-word, rendu MP4 H.264/AAC vérifié (audio réel, silence, cadres noirs) + 3 arrêts sur image + SRT. Aucune publication.", "parameters": {"type": "object", "properties": {"message": {"type": "string", "description": "Demande brute de l'utilisateur, sans réécriture"}, "recette": {"type": "string", "enum": ["tiktok_reel", "tiktok", "citation", "explicatif", "faceless_long", "mini_documentaire", "promo_produit"], "default": "tiktok_reel"}, "language": {"type": "string", "default": "fr"}, "aspect": {"type": "string", "enum": ["9:16", "16:9"]}, "target_seconds": {"type": "number", "description": "Durée cible en secondes (bornée par la recette)"}, "scenes": {"type": "integer", "minimum": 1, "maximum": 12}, "voice_id": {"type": "string", "description": "Voix Piper locale déjà installée"}, "max_words": {"type": "integer", "description": "Budget de mots imposé (tests de dérive)"}, "render": {"type": "boolean", "default": True, "description": "false = utiliser le storyboard v2 sans exporter de MP4"}, "timeout": {"type": "number", "description": "Budget d'attente en secondes (max 1700)"}}, "required": ["message"], "additionalProperties": False}}},
        {"type": "function", "function": {"name": "video_list_assets", "description": "Liste les videos deja produites (studio exports + shared/video).", "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}},
    ],
    "harness": harness_tools.SCHEMAS,
}

# ---------------------------------------------------------------------------
# Registre unique : on absorbe le registre d'outils existant (aucune seconde
# liste à maintenir), puis les capacités HTTP des apps/APIs.
# ---------------------------------------------------------------------------
CAPABILITY_REGISTRY = capability_registry.REGISTRY
for _group_tools in TOOL_REGISTRY.values():
    for _tool_spec in _group_tools:
        _fn = _tool_spec.get("function", {})
        if _fn.get("name") in ("video_make", "video_produce", "video_pipeline", "video_cashcow", "video_recette"):
            _fn["parameters"]["properties"].update({
                "reference_context": {"type": "string", "description": "Documents de référence, séparés du brief utilisateur."},
                "llm_route": {"type": "string", "enum": ["auto", "local", "configured", "cloud"],
                              "description": "auto : politique de la gateway (cloud d'abord, repli local) ; local force le moteur local ; cloud exige FreeLLMAPI sans repli local."},
                "target_seconds": {"type": "number", "description": "Durée demandée, mesurée avant livraison."},
                "research_sources": {"type": ["array", "object", "string"], "description": "Références consultées par video_research."},
            })
CAPABILITY_REGISTRY.ingest_tools(TOOL_REGISTRY)
agent_http_caps.register()
for _cap in CAPABILITY_REGISTRY.all():
    if _cap.kind in ("http", "connector") and _cap.risk != "read":
        _idem_mod.SIDE_EFFECT_TOOLS.add(_cap.id)

# Helpers

def _parse_priority(app_name: str) -> int:
    return APP_PRIORITY_MAP.get(app_name, 2)

def _log_request(app_name: str, priority: int, wait_time: float, duration: float,
                 tokens_in: int = 0, tokens_out: int = 0) -> None:
    with _db_session() as conn:
        pri_name = PRIORITY_NAMES.get(priority, "low")
        conn.execute("INSERT INTO request_logs (app_name, priority, wait_time, duration, tokens_in, tokens_out, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (app_name or "unknown", pri_name, wait_time, duration, tokens_in, tokens_out, time.time()))

def _truncate_result(result: str) -> str:
    if len(result) > 2000:
        return result[:500] + "... [tronqué: " + str(len(result)) + " chars] ... " + result[-500:]
    return result

def _parse_tool_args_fallback(raw_text: str) -> dict | None:
    try:
        text = raw_text.strip()
        if text.startswith("```"):
            lines = text.split("\n")
            if len(lines) >= 3:
                text = "\n".join(lines[1:-1])
        return json.loads(text)
    except (json.JSONDecodeError, Exception):
        return None

def _json_tool_payload(text: str, names: dict[str, str]) -> tuple[str, dict] | None:
    """Lit un appel d'outil écrit comme un OBJET JSON par un petit modèle.

    Qwen 0.6B écrit souvent {"name":"code_write_file","arguments":{...}}
    au lieu d'un vrai tool_call. On accepte name/tool/function et
    arguments/args, avec ou sans texte autour.
    """
    start = text.find("{")
    if start < 0:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(text[start:])
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    raw_function = obj.get("function")
    raw_name = obj.get("name") or obj.get("tool")
    if isinstance(raw_function, dict):
        raw_name = raw_function.get("name") or raw_name
    elif isinstance(raw_function, str):
        raw_name = raw_function
    name = names.get(str(raw_name or "").strip().lower())
    if not name:
        return None
    args = obj.get("arguments", obj.get("args", {}))
    if isinstance(raw_function, dict) and "arguments" in raw_function:
        args = raw_function.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            return None
    if not isinstance(args, dict):
        return None
    return name, args


def _synthesize_tool_call(content: str, tools: Any, user_text: str) -> dict | None:
    """Filet pour les petits modèles qui écrivent le nom d'outil en TEXTE
    (ex. « Video_create_project ») au lieu d'émettre de vrais tool_calls.
    Convertit ce texte en appel d'outil exécutable."""
    if not content or not tools:
        return None
    text = str(content).strip()
    if not text:
        return None
    # Retire les éventuelles barres de code autour de l'appel.
    if "```" in text:
        text = "\n".join(l for l in text.splitlines() if not l.strip().startswith("```")).strip()
    low = text.lower()
    names = {}
    try:
        for t in tools:
            fn = t.get("function", {}) if isinstance(t, dict) else {}
            if fn.get("name"):
                names[fn["name"].lower()] = fn["name"]
    except Exception:
        return None
    if not names:
        return None

    def _after_name(s: str, lname: str) -> str:
        rest = s[len(lname):].lstrip()
        return rest[:1] if rest else ""

    matched = None
    args: dict = {}
    # 0) Objet JSON direct : {"name": "...", "arguments": {...}}.
    _direct = _json_tool_payload(text, names)
    if _direct:
        matched, args = _direct
    # 0bis) Un seul outil disponible + JSON d'arguments explicite : le petit
    # modele ecrit parfois "NOM_OUTIL {...}" ou seulement les arguments.
    # On ne devine AUCUNE valeur : les cles requises doivent etre presentes.
    if not matched and len(names) == 1 and "{" in text:
        try:
            _obj, _end = json.JSONDecoder().raw_decode(text[text.find("{"):])
        except Exception:
            _obj = None
        if isinstance(_obj, dict) and isinstance(_obj.get("arguments"), dict):
            _obj = _obj["arguments"]
        if isinstance(_obj, dict):
            _only = next(iter(tools))
            _schema = (_only.get("function") or {}).get("parameters") or {}
            _required = _schema.get("required") or []
            if _required and all(k in _obj for k in _required):
                matched = next(iter(names.values()))
                args = _obj
    # 0b) Un seul outil SANS argument requis et lecture seule : le modele
    # ecrit "NOM_OUTIL {...}" sans nom ; on execute l outil explicitement
    # expose par l appelant, avec des arguments vides valides.
    if not matched and len(names) == 1:
        _only_fn = next(iter(tools)).get("function") or {}
        _only_name = str(_only_fn.get("name") or "")
        _only_req = ((_only_fn.get("parameters") or {}).get("required") or [])
        if not _only_req and _only_name in {
            "memory_recent", "memory_compact", "video_models", "video_list_assets",
            "capacity_status", "keys_status",
        }:
            matched = _only_name
            args = {}
    # 1) Parmi les premières lignes : « NOM_OUTIL … » (le format demandé au modèle).
    if not matched:
        prefixes = ("outil:", "tool:", "appel:", "call:", "fonction:",
                    "je vais utiliser", "j'utilise", "utilise l'outil", "utiliser l'outil")
        for line in [l.strip() for l in text.splitlines() if l.strip()][:4]:
            l = line.lower().lstrip("-*• ").strip()
            for p in prefixes:
                if l.startswith(p):
                    l = l[len(p):].strip().lstrip(":").strip()
                    break
            for lname in names:
                if l.startswith(lname) and (len(l) == len(lname) or _after_name(l, lname) in " ({:"):
                    matched = names[lname]
                    break
            if matched:
                break
    # 2) Sinon : un nom d'outil suivi de JSON d'arguments quelque part.
    if not matched:
        for lname in names:
            if re.search(rf"(?<![a-z0-9_]){re.escape(lname)}\s*\{{", low):
                matched = names[lname]
                break
    if not matched:
        return None
    # JSON d'arguments : après le nom d'outil si possible, sinon premier bloc.
    if not args:
        idx = low.find(matched.lower())
        tail = text[idx + len(matched):] if idx >= 0 else text
        for candidate in (tail, text):
            m = re.search(r"\{.*\}", candidate, re.S)
            if m:
                try:
                    _parsed = json.loads(m.group(0))
                    if isinstance(_parsed, dict):
                        args = _parsed.get("arguments", _parsed) if "arguments" in _parsed else _parsed
                    break
                except Exception:
                    args = {}
    if not isinstance(args, dict):
        args = {}
    if not args:
        ut = (user_text or "").strip()
        # Outils d'ÉCRITURE : jamais de valeurs devinées. Un appel sans arguments
        # explicites est refusé (mieux vaut redemander au modèle que créer un
        # fichier/rendu non voulu).
        write_tools = {
            "video_create_project", "video_render", "video_write_composition",
            "video_faceless", "video_style_apply", "video_style_change",
            "video_cashcow",
            "aider_edit", "code_agent", "code_write_file",
            "code_run", "taskflow", "pdf_ocr", "pdf_replace_text", "pdf_merge",
            "pdf_export", "social_schedule", "montage",
        }
        if matched in write_tools:
            return None
        defaults = {
            "video_list_assets": {},
            "video_templates": {},
            "video_models": {},
            "video_template": {"id": ut},
            "video_stock": {"action": "search", "query": ut, "limit": 5},
            "video_tts": {"action": "voices"},
            "video_media": {"action": "list"},
            "web_search": {"query": ut},
            "deep_research": {"topic": ut},
            "code_list_files": {"path": "shared/"},
            "code_read_file": {"path": "shared/"},
        }
        args = defaults.get(matched)
        if not args:
            return None
    return {"id": f"call_synth_{matched}", "name": matched, "args": args}


def _repair_tool_args(func_name: str, raw: str) -> dict | None:
    """Répare les arguments d'outil au JSON invalide (HTML avec retours à la
    ligne non échappés, fréquent chez les petits modèles). Extrait path/file
    par regex et prend le contenu brut après la clé content/html."""
    if not raw:
        return None
    args: dict = {}
    for key in ("path", "file", "filename", "project", "spec", "title", "query", "topic"):
        m = re.search(rf'"{key}"\s*:\s*"([^"]+)"', raw)
        if m:
            args[key] = m.group(1)
    m = re.search(r'"(?:content|html|code|text)"\s*:\s*"', raw)
    if m:
        rest = raw[m.end():]
        # Retire la fermeture finale du JSON ("} ou "})
        rest = re.sub(r'"\s*\}\s*$', '', rest)
        rest = rest.replace('\\"', '"').replace('\\n', '\n')
        args["content"] = rest[:20000]
    return args or None


def _normalize_tool_args(func_name: str, args: dict) -> dict | None:
    # Alias tolérés : les petits modèles mélangent file/path/filename, html/content…
    if func_name == "code_write_file":
        if "path" not in args:
            for k in ("file", "filename", "filepath", "name"):
                if k in args:
                    args["path"] = args[k]; break
        if "content" not in args:
            for k in ("html", "text", "code", "data"):
                if k in args:
                    args["content"] = args[k]; break
    if func_name == "code_read_file" and "path" not in args:
        for k in ("file", "filename", "filepath", "name"):
            if k in args:
                args["path"] = args[k]; break
    if func_name == "pdf_export" and "file" not in args:
        for k in ("name", "filename", "path", "output"):
            if k in args:
                args["file"] = args[k]; break
    if func_name in ("web_search", "deep_research"):
        if "query" not in args and "topic" not in args:
            return None
    elif func_name in ("code_list_files", "code_read_file", "code_write_file"):
        if "path" not in args:
            return None
        path = args.get("path", "")
        if not path.startswith("shared/") and not path.startswith("../"):
            args["path"] = "shared/" + path
    elif func_name == "code_run":
        cmd = args.get("cmd", "")
        allowed_prefixes = ["echo ", "dir ", "ls ", "cat "]
        if not any(cmd.startswith(p) for p in allowed_prefixes):
            if any(kw in cmd.lower() for kw in ["rm ", "del ", "> ", "| ", "& ", "; "]):
                return None
    elif func_name in ("pdf_extract_text", "pdf_ocr", "pdf_replace_text", "pdf_merge", "pdf_export"):
        if "file" not in args:
            return None
        file_path = args.get("file", "")
        if not file_path.startswith("shared/"):
            args["file"] = "shared/" + file_path
    return args



def _sanitize_tool_history(messages: list) -> list:
    """Réécrit tout l'historique assistant avec des arguments JSON valides.

    Le moteur refuse un tool_call dont `arguments` n'est pas un objet JSON
    (HTTP 500) même si l'outil a déjà été exécuté. Cette fonction est aussi
    testée par fuzzing : chaîne non-JSON, objet, null, nom inconnu, vide,
    doublons, valeurs énormes.
    """
    clean: list = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            clean.append(msg)
            continue
        msg = dict(msg)
        calls = msg.get("tool_calls")
        if calls:
            new_calls = []
            for tc in calls:
                if not isinstance(tc, dict):
                    continue
                tc = dict(tc)
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                fn = dict(fn)
                name = str(fn.get("name") or "unknown_tool")
                raw = fn.get("arguments", "{}")
                args = None
                if isinstance(raw, dict):
                    args = raw
                elif isinstance(raw, str) and raw.strip():
                    try:
                        parsed = json.loads(raw)
                        args = parsed if isinstance(parsed, dict) else None
                    except Exception:
                        args = _repair_tool_args(name, raw)
                if not isinstance(args, dict):
                    args = {}
                fn["arguments"] = json.dumps(args, ensure_ascii=False, default=str)
                tc["function"] = fn
                new_calls.append(tc)
            msg["tool_calls"] = new_calls
        clean.append(msg)
    return clean

PC_APP_BASE = f"http://{APP_CONFIG['pc_app']['host']}:{APP_CONFIG['pc_app']['port']}"


def _fmt_web_sources(payload: dict, limit: int = 6) -> str:
    """Rend les sources reelles renvoyees par pc_app sous une forme lisible LLM."""
    srcs = payload.get("sources") or []
    lines = []
    for i, src in enumerate(srcs[:limit], 1):
        title = str(src.get("title") or "").strip()[:120]
        url = str(src.get("url") or "").strip()
        snip = str(src.get("snippet") or src.get("excerpt") or "").strip()
        snip = " ".join(snip.split())[:300]
        lines.append(f"{i}. {title} | {url} | {snip}")
    head = (f"Recherche '{payload.get('query', '')}' via "
            f"{payload.get('provider', '?')} - {len(srcs)} source(s).")
    return head + "\n" + ("\n".join(lines) if lines else "(aucune source)")




_FRENCH_QUERY_RE = re.compile(
    r"[àâçéèêëîïôûùüÿœ]|\b(les|des|une|un|du|de la|sur|pour|avec|dans|"
    r"modeles|modèles|langage|sources|recherche|actualites|actualités|resume|résume)\b",
    re.I)


async def _english_search_query(query: str) -> str:
    """Traduit une requête française en mots-clés anglais (Bing FR est peu fiable)."""
    text = " ".join(str(query or "").split())
    if not text or text.startswith(("http://", "https://")):
        return text
    if not _FRENCH_QUERY_RE.search(text):
        return text
    prompt = (
        "Traduis cette demande de recherche en une requête web ANGLAISE de 3 à 8 "
        "mots-clés factuels. Réponds uniquement par la requête, sans guillemets, "
        "sans explication, sans ponctuation finale.\n\n" + text[:500])
    try:
        status, data, err = await ROLES.chat("summarizer", {
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 40, "temperature": 0.1,
        })
        if status != 200:
            return text
        content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
        out = " ".join(str(content or "").strip().strip('"').split())
        out = re.sub(r"^(requete|query|recherche)\s*:\s*", "", out, flags=re.I)
        if 2 <= len(out) <= 160 and not out.endswith(":"):
            return out
    except Exception:
        pass
    return text

async def _tool_web_search(args: dict) -> str:
    """Recherche web REELLE : appel direct a pc_app (GET /api/web/search?q=)."""
    query = str(args.get("query") or args.get("topic") or "").strip()
    if not query:
        return "Erreur: 'query' est requis pour web_search."
    query = await _english_search_query(query)
    try:
        async with httpx.AsyncClient(timeout=min(REQUEST_TIMEOUT, 90)) as c:
            resp = await c.get(f"{PC_APP_BASE}/api/web/search", params={"q": query})
        if resp.status_code != 200:
            return f"Erreur: pc_app a repondu HTTP {resp.status_code} ({resp.text[:200]})"
        return _fmt_web_sources(resp.json())
    except httpx.HTTPError as exc:
        return f"Erreur: service web indisponible ({type(exc).__name__})."
    except Exception as exc:  # noqa: BLE001
        return f"Erreur: recherche web impossible ({type(exc).__name__}: {exc})"


async def _tool_deep_research(args: dict) -> str:
    """Enquete approfondie REELLE : POST /api/research puis suivi de /api/research/status."""
    query = str(args.get("query") or args.get("topic") or "").strip()
    if not query:
        return "Erreur: 'query' est requis pour deep_research."
    mission = str(args.get("mission") or "auto").strip().lower()
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{PC_APP_BASE}/api/research", json={"query": query, "mission": mission})
        if r.status_code == 409:
            return "Erreur: une enquete est deja en cours (409). Attends la fin ou annule-la."
        if r.status_code != 200:
            return f"Erreur: pc_app a repondu HTTP {r.status_code} ({r.text[:200]})"
        inv_id = str(r.json().get("id") or "")
        try:
            budget_s = float(args.get("timeout") or min(REQUEST_TIMEOUT, 180))
        except (TypeError, ValueError):
            budget_s = min(REQUEST_TIMEOUT, 180)
        deadline = time.time() + max(5.0, min(budget_s, 600.0))
        last: dict = {}
        while time.time() < deadline:
            await asyncio.sleep(3)
            try:
                # Client neuf a chaque sondage : une connexion coupee par le
                # serveur (RemoteProtocolError) ne doit pas faire echouer l'enquete.
                async with httpx.AsyncClient(timeout=30) as c:
                    st = await c.get(f"{PC_APP_BASE}/api/research/status")
                if st.status_code != 200:
                    continue
                last = (st.json().get("state") or {})
                if str(last.get("status")) in ("done", "error", "cancelled"):
                    break
            except httpx.HTTPError:
                continue
        report = str(last.get("report") or "").strip()
        status = str(last.get("status") or "inconnu")
        if report:
            return f"Enquete {inv_id} ({status}) - rapport:\n{report[:4000]}"
        return (f"Erreur: enquete {inv_id} non terminee apres attente "
                f"(statut '{status}', {len(last.get('sources') or [])} source(s), "
                "aucun rapport final).")
    except httpx.HTTPError as exc:
        return f"Erreur: service de recherche indisponible ({type(exc).__name__})."


async def _run_video_pipeline(args: dict) -> dict:
    """Enveloppe le pipeline vidéo dans un bail de travail long (voir busy.py)."""
    _LONG_JOBS["count"] += 1
    _LONG_JOBS["label"] = "rendu vidéo (studio)"
    _busy.publish("gateway", _LONG_JOBS["count"], _LONG_JOBS["label"])
    try:
        return await _run_video_pipeline_inner(args)
    finally:
        _LONG_JOBS["count"] = max(0, _LONG_JOBS["count"] - 1)
        _busy.publish("gateway", _LONG_JOBS["count"], _LONG_JOBS["label"])


async def _run_video_pipeline_inner(args: dict) -> dict:
    """Adaptateur mince du pipeline « thème → vidéo » du studio (:3000).

    Toute la logique (LLM, Piper/Kokoro, whisper, stock, Remotion) reste dans
    le studio ; la gateway ne fait que lancer le job, attendre et rapporter les
    chemins réels. Aucune publication implicite.
    """
    from gateway.agent.video_evidence import clean_sources, collect_sources, historical_video
    from gateway.agent.workflow import report_workflow_progress
    action = str(args.get("action") or "run").strip().lower()
    if action not in ("plan", "run", "revise"):
        return {"ok": False, "error": "action doit être plan, run ou revise"}
    topic = str(args.get("topic") or args.get("brief") or "").strip()
    script = str(args.get("script") or "").strip()
    # Ne jamais injecter implicitement un ancien texte PDF : un workflow
    # PDF -> vidéo doit passer le texte extrait dans script. Ce cache global
    # écrasait le sujet demandé (audit 2026-11-28).
    if action != "revise" and not topic and not script:
        return {"ok": False, "error": "topic ou script obligatoire"}
    if action == "revise" and not (args.get("project") and args.get("instruction")):
        return {"ok": False, "error": "projet et instruction de retouche obligatoires"}
    body: dict = {"topic": topic}
    for key in ("topic", "brief", "reference_context", "llm_route", "script", "language", "aspect", "scenes", "voice_id",
                "auto_direction", "voice_speed", "use_voice", "use_captions", "use_music", "stock", "stock_kind",
                "music_query", "template", "name", "privacy", "target_seconds", "project", "instruction"):
        if key == "script" and script and "script" not in args:
            body[key] = script  # Utiliser le script automatiquement détecté
        elif key in args and args[key] not in (None, ""):
            body[key] = args[key]
    body["publish"] = bool(args.get("publish") is True)
    brief = str(body.get("brief") or topic)
    if action != "revise" and historical_video(topic or script, brief):
        report_workflow_progress(message="Recherche des références pour le script…")
        supplied = args.get("research_sources")
        sources = clean_sources(supplied) if supplied else await collect_sources(PC_APP_BASE, topic, brief)
        if not sources:
            return {"ok": False, "error": "Aucune source historique de référence consultable. "
                                          "La production est arrêtée avant le script."}
        body["research_required"] = True
        body["research_sources"] = sources
    try:
        budget = float(args.get("timeout") or 1500.0)
    except (TypeError, ValueError):
        budget = 1500.0
    endpoint = f"/api/pipeline/{action}"
    base = os.getenv("STUDIO_URL", "http://127.0.0.1:3000").rstrip("/")
    job_id = ""
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            if body.get("research_required") or body.get("reference_context"):
                health = await client.get(base + "/api/health", timeout=5)
                if not health.is_success or health.json().get("pipeline_editorial") is not True:
                    return {"ok": False, "error": "Le studio chargé ne prend pas en charge le contrôle historique."}
                if body.get("reference_context") and health.json().get("pipeline_reference_context") is not True:
                    return {"ok": False, "error": "Le studio chargé ne sépare pas encore les sources de la consigne utilisateur."}
            started = await client.post(base + endpoint, json=body)
            if started.status_code != 200:
                return {"ok": False, "error": f"studio HTTP {started.status_code} : {started.text[:500]}"}
            job = started.json()
            job_id = str(job.get("job_id") or "")
            if not job_id:
                return {"ok": False, "error": f"job_id absent : {str(job)[:300]}"}
            report_workflow_progress(source="studio", message="", progress=None, stages=[])
            deadline = time.time() + budget
            snap: dict = {}
            while time.time() < deadline:
                await asyncio.sleep(2)
                poll = await client.get(f"{base}/api/pipeline/{job_id}")
                if poll.status_code != 200:
                    return {"ok": False, "job_id": job_id, "error": f"suivi HTTP {poll.status_code} : {poll.text[:300]}"}
                snap = poll.json()
                status = str(snap.get("status") or "")
                details = snap.get("details") or {}
                stages = details.get("steps", []) if isinstance(details, dict) else []
                progress = snap.get("progress")
                report_workflow_progress(
                    source="studio",
                    progress=progress if type(progress) in (int, float) and 0 <= progress <= 1 else None,
                    message=str(snap.get("message") or "")[:240],
                    stages=[{"id": str(stage.get("id") or "")[:40],
                             "label": str(stage.get("label") or "")[:100],
                             "status": str(stage.get("status") or "")[:24],
                             "message": str(stage.get("error") or stage.get("message") or "")[:240]}
                            for stage in (stages[:20] if isinstance(stages, list) else [])
                            if isinstance(stage, dict)],
                )
                if status == "done":
                    break
                if status in ("error", "cancelled"):
                    return {"ok": False, "job_id": job_id, "status": status,
                            "error": str(snap.get("error") or snap.get("message") or status)}
            else:
                cancel_note = "annulation non confirmée"
                try:
                    cancelled = await client.post(f"{base}/api/pipeline/{job_id}/cancel", timeout=5)
                    if cancelled.is_success:
                        cancel_note = "annulation demandée"
                except httpx.HTTPError:
                    pass
                return {"ok": False, "job_id": job_id,
                        "error": f"timeout après {budget:.0f}s ({cancel_note})"}
    except asyncio.CancelledError:
        if job_id:
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                    await client.post(f"{base}/api/pipeline/{job_id}/cancel")
            except httpx.HTTPError:
                pass
        raise
    except httpx.HTTPError as exc:
        return {"ok": False, "job_id": job_id, "error": f"studio injoignable ({type(exc).__name__}: {exc})"}
    result = snap.get("result") or {}
    raw_plan = result.get("plan") if isinstance(result, dict) else None
    result_plan = raw_plan if isinstance(raw_plan, dict) else {}
    editorial = result_plan.get("editorial")
    if body.get("research_required") and (not isinstance(editorial, dict) or editorial.get("reviewed") is not True):
        return {"ok": False, "job_id": job_id,
                "error": "Le studio n’a pas confirmé le contrôle historique du script."}
    if action == "plan":
        return {"ok": True, "action": "plan", "job_id": job_id, "plan": result_plan,
                "steps": result.get("steps") if isinstance(result, dict) else []}
    video = result.get("video") if isinstance(result, dict) else {}
    video = video or {}
    path = str(video.get("path") or "")
    if not path or not Path(path).is_file():
        return {"ok": False, "job_id": job_id,
                "error": f"aucun MP4 réel dans le résultat : {str(video)[:400]}"}
    return {"ok": True, "action": action, "job_id": job_id,
            "plan": result.get("plan") or {}, "video": video,
            "project": result.get("project_name"), "project_file": result.get("project_file"),
            "steps": result.get("steps") or [], "storyboard": result.get("storyboard"),
            "shot_tasks": result.get("shot_tasks") or [], "quality": result.get("quality"),
            "revision": result.get("revision"),
            "thumbnail": result.get("thumbnail") or {},
            "voice": result.get("voice"), "media": result.get("media"), "music": result.get("music"),
            "sound_accents": result.get("sound_accents") or [],
            "publish": result.get("publish") or {}, "notes": result.get("notes") or []}


async def _run_video_v2_legacy(args: dict) -> dict:
    """Point d'entrée unique de production vidéo : le pipeline v2 du studio.

    La gateway ne réécrit pas la demande : elle transmet le message brut et la
    recette choisie, puis attend le job réel du studio. Elle revérifie ensuite
    que le MP4 existe sur disque et rapporte les contrôles MESURÉS par le studio
    (durée ffprobe, piste audio, ASR, cadres noirs). Aucune valeur inventée :
    si le studio échoue, l'erreur du studio est renvoyée telle quelle.
    """
    topic = str(args.get("message") or args.get("topic") or "").strip()
    if not topic:
        return {"ok": False, "error": "message (ou topic) obligatoire"}
    body: dict = {"topic": topic}
    for key in ("recette", "language", "aspect", "target_seconds", "scenes", "voice_id", "render"):
        if key in args and args[key] not in (None, ""):
            body[key] = args[key]
    if args.get("max_words") not in (None, ""):
        body["word_budget"] = args["max_words"]
    try:
        budget = float(args.get("timeout") or 1500.0)
    except (TypeError, ValueError):
        budget = 1500.0
    budget = max(30.0, min(budget, 1700.0))
    base = os.getenv("STUDIO_URL", "http://127.0.0.1:3000").rstrip("/")
    project_id = ""
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            health = await client.get(base + "/api/v2/recettes", timeout=8)
            try:
                health_json = health.json()
            except Exception:  # noqa: BLE001
                health_json = None
            if not health.is_success or not isinstance(health_json, dict) or "recettes" not in health_json:
                return {"ok": False,
                        "error": "le studio chargé ne sert pas les routes v2 (/api/v2/recettes) : "
                                 "il faut le redémarrer pour charger le pipeline v2."}
            started = await client.post(base + "/api/v2/run", json=body)
            if started.status_code != 200:
                return {"ok": False, "error": f"studio HTTP {started.status_code} : {started.text[:500]}"}
            start_body = started.json()
            project_id = str(start_body.get("job_id") or "")
            if not project_id:
                return {"ok": False, "error": f"job_id absent : {str(start_body)[:300]}"}

            from gateway.agent.workflow import report_workflow_progress

            deadline = time.time() + budget
            snap: dict = {}
            while time.time() < deadline:
                await asyncio.sleep(3)
                poll = await client.get(f"{base}/api/v2/{project_id}")
                if poll.status_code != 200:
                    return {"ok": False, "job_id": project_id,
                            "error": f"suivi HTTP {poll.status_code} : {poll.text[:300]}"}
                snap = poll.json()
                job = snap.get("job") or {}
                projet = snap.get("projet") or {}
                status = str(job.get("status") or "")
                progress = job.get("progress")
                report_workflow_progress(
                    source="studio-v2",
                    progress=progress if type(progress) in (int, float) and 0 <= progress <= 1 else None,
                    message=str(job.get("message") or "")[:240],
                )
                if status == "done":
                    break
                if status in ("error", "cancelled"):
                    return {"ok": False, "job_id": project_id, "status": status,
                            "error": str(job.get("error") or projet.get("error") or status)}
                if status == "" and projet.get("status") == "done":
                    break
            else:
                note = "annulation non confirmée"
                try:
                    cancelled = await client.post(f"{base}/api/v2/{project_id}/cancel", timeout=5)
                    if cancelled.is_success:
                        note = "annulation demandée"
                except httpx.HTTPError:
                    pass
                return {"ok": False, "job_id": project_id,
                        "error": f"timeout après {budget:.0f}s ({note})"}
    except asyncio.CancelledError:
        if project_id:
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                    await client.post(f"{base}/api/v2/{project_id}/cancel")
            except httpx.HTTPError:
                pass
        raise
    except httpx.HTTPError as exc:
        return {"ok": False, "job_id": project_id,
                "error": f"studio injoignable ({type(exc).__name__}: {exc}) — base={base}"}

    job = snap.get("job") or {}
    projet = snap.get("projet") or {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    merged = result or {
        "job_id": projet.get("job_id") or project_id,
        "status": projet.get("status"),
        "recette": projet.get("recette"),
        "scenes": len(projet.get("scenes") or []),
        "total_duration": projet.get("total_duration"),
        "drift": projet.get("drift"),
        "controles": projet.get("controles") or [],
        "rendu": projet.get("rendu"),
    }
    if str(merged.get("status") or "") != "done":
        return {"ok": False, "job_id": project_id,
                "error": str(merged.get("error") or projet.get("error") or "statut non terminé")}
    rendu = merged.get("rendu") or {}
    out_path = str(rendu.get("out_path") or "")
    if body.get("render") is False:
        return {"ok": True, "job_id": projet.get("job_id") or project_id,
                "recette": merged.get("recette"), "scenes": merged.get("scenes"),
                "total_duration": merged.get("total_duration"), "drift": merged.get("drift"),
                "controles": merged.get("controles") or [], "render": False}
    if not out_path or not Path(out_path).is_file():
        return {"ok": False, "job_id": project_id,
                "error": f"aucun MP4 réel sur disque : {out_path or '(chemin vide)'}"}
    size = Path(out_path).stat().st_size
    if size <= 0:
        return {"ok": False, "job_id": project_id, "error": f"MP4 vide : {out_path}"}
    probe = rendu.get("probe") or {}
    stills = [str(p) for p in (rendu.get("stills") or [])]
    missing_stills = [p for p in stills if not Path(p).is_file()]
    return {
        "ok": True,
        "job_id": projet.get("job_id") or project_id,
        "recette": merged.get("recette"),
        "status": merged.get("status"),
        "scenes": merged.get("scenes"),
        "total_duration": merged.get("total_duration"),
        "drift": merged.get("drift"),
        "controles": merged.get("controles") or [],
        "sources": merged.get("sources"),
        "video": {
            "path": out_path,
            "size_bytes": size,
            "width": probe.get("width"),
            "height": probe.get("height"),
            "duration": probe.get("duration"),
            "codec": probe.get("codec"),
            "fps": probe.get("fps"),
            "has_audio": probe.get("has_audio"),
            "audio_codec": probe.get("audio_codec"),
        },
        "stills": stills,
        "stills_missing": missing_stills,
        "srt": rendu.get("srt_path"),
        "audio": rendu.get("audio") or {},
        "publish": {"ok": False, "reason": "aucune publication dans le pipeline v2"},
    }


async def _run_video_v2(args: dict) -> dict:
    """Exécute la recette Remotion complète du studio.

    Le pipeline v2 historique reste disponible via ``_run_video_v2_legacy``
    pour les demandes ``render=false``. La production normale passe par la
    nouvelle route recette, qui rend avec Remotion et vérifie le MP4 avant
    retour. Aucun fichier de pipeline.ts n'est modifié.
    """
    if args.get("render") is False:
        return await _run_video_v2_legacy(args)
    topic = str(args.get("topic") or args.get("message") or "").strip()
    if not topic:
        return {"ok": False, "error": "message (ou topic) obligatoire"}
    body: dict = {"topic": topic}
    if str(args.get("brief") or "").strip():
        body["brief"] = str(args.get("brief")).strip()
    for key in ("recette", "language", "aspect", "target_seconds", "scenes", "voice_id", "template", "media_mode"):
        if key in args and args[key] not in (None, ""):
            body[key] = args[key]
    if args.get("max_words") not in (None, ""):
        body["word_budget"] = args["max_words"]
    try:
        budget = float(args.get("timeout") or 1500.0)
    except (TypeError, ValueError):
        budget = 1500.0
    budget = max(30.0, min(budget, 1700.0))
    base = os.getenv("STUDIO_URL", "http://127.0.0.1:3000").rstrip("/")
    project_id = ""
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            health = await client.get(base + "/api/recipes", timeout=8)
            if not health.is_success:
                return {"ok": False, "error": f"studio recettes indisponible (HTTP {health.status_code})"}
            started = await client.post(base + "/api/recipes/run", json=body)
            if started.status_code != 200:
                return {"ok": False, "error": f"studio HTTP {started.status_code} : {started.text[:500]}"}
            start_body = started.json()
            project_id = str(start_body.get("job_id") or "")
            if not project_id:
                return {"ok": False, "error": f"job_id absent : {str(start_body)[:300]}"}

            from gateway.agent.workflow import report_workflow_progress

            deadline = time.time() + budget
            snap: dict = {}
            while time.time() < deadline:
                await asyncio.sleep(3)
                poll = await client.get(f"{base}/api/recipes/{project_id}")
                if poll.status_code != 200:
                    return {"ok": False, "job_id": project_id,
                            "error": f"suivi HTTP {poll.status_code} : {poll.text[:300]}"}
                snap = poll.json()
                job = snap.get("job") or {}
                report_workflow_progress(
                    source="studio-recette",
                    progress=job.get("progress") if type(job.get("progress")) in (int, float) else None,
                    message=str(job.get("message") or "")[:240],
                )
                status = str(job.get("status") or "")
                if status == "done":
                    break
                if status in ("error", "cancelled"):
                    return {"ok": False, "job_id": project_id, "status": status,
                            "error": str(job.get("error") or status)}
            else:
                try:
                    await client.post(f"{base}/api/recipes/{project_id}/cancel", timeout=5)
                except httpx.HTTPError:
                    pass
                return {"ok": False, "job_id": project_id, "error": f"timeout après {budget:.0f}s"}
    except asyncio.CancelledError:
        if project_id:
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                    await client.post(f"{base}/api/recipes/{project_id}/cancel")
            except httpx.HTTPError:
                pass
        raise
    except httpx.HTTPError as exc:
        return {"ok": False, "job_id": project_id,
                "error": f"studio injoignable ({type(exc).__name__}: {exc})"}

    job = snap.get("job") or {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    out_path = str(result.get("output") or "")
    if not out_path or not Path(out_path).is_file():
        return {"ok": False, "job_id": project_id,
                "error": f"aucun MP4 réel sur disque : {out_path or '(chemin vide)'}"}
    check = result.get("check") if isinstance(result.get("check"), dict) else {}
    if check and (check.get("ok") is not True or check.get("silent_audio") is True or check.get("black_segments", 0) > 0):
        return {"ok": False, "job_id": project_id, "error": f"contrôle MP4 échoué : {check}"}
    rendered = result.get("rendered") if isinstance(result.get("rendered"), dict) else {}
    project = result.get("project") if isinstance(result.get("project"), dict) else {}
    return {
        "ok": True,
        "job_id": project_id,
        "recette": result.get("recette") or body.get("recette") or "tiktok_reel",
        "status": "done",
        "scenes": project.get("scenes"),
        "total_duration": project.get("total_duration") or result.get("voice_duration"),
        "drift": project.get("drift"),
        "controles": project.get("controles") or [],
        "video": {
            "path": out_path,
            "size_bytes": rendered.get("size_bytes"),
            "width": rendered.get("width"),
            "height": rendered.get("height"),
            "duration": rendered.get("duration"),
            "codec": rendered.get("codec"),
            "fps": rendered.get("fps"),
            "has_audio": rendered.get("has_audio"),
            "audio_codec": rendered.get("audio_codec"),
        },
        "stills": result.get("frames") or [],
        "stills_missing": [],
        "srt": result.get("srt"),
        "quality": check,
        "publish": {"ok": False, "reason": "aucune publication dans le moteur de recettes"},
    }



async def _video_tools(func_name: str, args: dict) -> str:
    """Outils vidéo branchés sur le VRAI studio (Remotion).

    Contrat : modèles v2 seulement (quote_cinematic / quote_horizontal) ;
    quote_vertical (v1 hérité) est refusé avec un message explicite.
    Le montage vérifie l'audio via ffprobe et en ajoute une piste muette
    si nécessaire (jamais de crash ffmpeg)."""
    import importlib
    try:
        vs = importlib.import_module("gateway.video_studio")
    except ImportError:
        vs = importlib.import_module("video_studio")  # type: ignore

    kw = args.get("keyword") or args.get("spec") or args.get("text") or args.get("project") or ""
    kw = str(kw).strip()

    if func_name == "video_recette":
        res = await _run_video_v2(args)
        if not res.get("ok"):
            return f"Erreur: pipeline v2 — {res.get('error') or 'échec inconnu'}"
        if res.get("render") is False:
            return (f"Storyboard v2 prêt (projet {res.get('job_id')}) : {res.get('scenes')} scènes, "
                    f"{res.get('total_duration')} s mesurés, dérive {res.get('drift')}. Aucun MP4 demandé.")
        video = res.get("video") or {}
        controls = res.get("controles") or []
        failed = [c for c in controls if not c.get("ok")]
        recipe_value = res.get("recette") or ""
        recipe_label = recipe_value.get("id") if isinstance(recipe_value, dict) else str(recipe_value)
        lines_out = [
            f"Vidéo v2 produite : {video.get('path')}",
            f"{video.get('width')}x{video.get('height')} {video.get('codec')} {video.get('duration')} s "
            f"{int(video.get('size_bytes') or 0) // 1024} Ko — audio réel : {video.get('has_audio')} "
            f"({video.get('audio_codec') or 'aucun'})",
            f"Projet {res.get('job_id')} · recette {recipe_label} · "
            f"{res.get('scenes')} scènes · dérive {res.get('drift')}",
            "Contrôles : " + ("tous OK" if not failed
                              else "; ".join(f"ÉCHEC {c.get('id')}={c.get('mesure')}" for c in failed)),
            "Arrêts sur image : " + ", ".join(res.get("stills") or []),
            f"Sous-titres : {res.get('srt')}",
            "Musique : " + str((res.get("audio") or {}).get("musique") or "aucune") +
            (" — " + str((res.get("audio") or {}).get("raison")) if (res.get("audio") or {}).get("raison") else ""),
        ]
        return "\n".join(lines_out)

    if func_name == "video_pipeline":
        res = await _run_video_pipeline(args)
        if not res.get("ok"):
            return f"Erreur: pipeline vidéo — {res.get('error') or 'échec inconnu'}"
        if res.get("action") == "plan":
            plan = res.get("plan") or {}
            scenes = plan.get("scenes") or []
            lines_out = [f"Plan vidéo prêt (job {res.get('job_id')}).",
                         f"Sujet : {plan.get('topic') or ''}",
                         f"Langue : {plan.get('language') or ''} · Format : {plan.get('aspect') or ''}",
                         f"Scènes : {len(scenes)}"]
            for sc in scenes[:8]:
                terms = ", ".join(sc.get("terms") or [])
                lines_out.append(f"- {sc.get('label') or ''} | mots-clés : {terms}")
            copy = plan.get("copywriting") or {}
            if copy.get("title"):
                lines_out.append(f"Titre proposé : {copy.get('title')}")
            return "\n".join(lines_out)
        video = res.get("video") or {}
        return (f"Vidéo produite par le pipeline studio : {video.get('path')} "
                f"({video.get('width')}x{video.get('height')}, {video.get('duration')}s, "
                f"{int(video.get('size_bytes') or 0) // 1024} Ko). "
                f"Projet : {res.get('project') or ''} · job {res.get('job_id')}.")

    if func_name == "video_models":
        online = await asyncio.to_thread(vs.studio_available)
        summary = ("Compositions vidéo v2 : " + ", ".join(vs.V2_MODELS) +
                   ". (quote_vertical est une composition v1 héritée, refusée.) "
                   f"Studio : {'en ligne' if online else 'HORS LIGNE'}. "
                   f"ffprobe : {'oui' if vs.ffprobe_available() else 'NON'} ; "
                   f"ffmpeg : {'oui' if vs.ffmpeg_available() else 'NON'}.")
        if not online:
            return summary
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                response = await client.get("http://127.0.0.1:3000/api/library")
                response.raise_for_status()
                models = response.json()["models"]
            entries = [f"- {item['id']} : {item['label']}"
                       for item in models if item.get("builtin")]
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return summary + "\nBibliothèque du studio indisponible."
        if entries:
            return summary + "\nModèles intégrés (paramètre template de video_pipeline) :\n" + "\n".join(entries)
        return summary

    if func_name == "video_list_assets":
        files = []
        if vs.STUDIO_ROOT.is_dir():
            files += [p for p in (vs.STUDIO_ROOT / "exports").glob("*.mp4")]
        if vs.SHARED_VIDEO.is_dir():
            files += [p for p in vs.SHARED_VIDEO.glob("*.mp4")]
        if not files:
            return "Aucune vidéo produite pour l'instant (dossiers studio/exports et shared/video vides)."
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return "Vidéos disponibles :\n" + "\n".join(
            f"- {p.as_posix()} ({p.stat().st_size // 1024} Ko)" for p in files[:20])

    if func_name == "video_create_project":
        try:
            model = vs.check_model(str(args.get("model") or "quote_cinematic"))
        except ValueError as exc:
            return f"Erreur: {exc}"
        slug = vs._slug(kw or "video")
        proj = vs.SHARED_VIDEO / "projects" / slug
        proj.mkdir(parents=True, exist_ok=True)
        lines = args.get("lines") if isinstance(args.get("lines"), list) else None
        (proj / "project.json").write_text(json.dumps({
            "slug": slug, "keyword": kw, "model": model, "lines": lines,
            "slogan": str(args.get("slogan") or ""), "created": time.time(),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return (f"Projet vidéo '{slug}' créé (modèle v2 {model}). "
                f"Appelle maintenant video_render avec keyword='{kw or slug}'.")

    if func_name == "video_write_composition":
        code = str(args.get("code") or kw or "")
        projs = sorted((vs.SHARED_VIDEO / "projects").glob("*/project.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True) \
            if (vs.SHARED_VIDEO / "projects").is_dir() else []
        dest = (projs[0].parent / "composition.txt") if projs else (vs.SHARED_VIDEO / "composition.txt")
        dest.write_text(code, encoding="utf-8")
        return f"Composition notée dans {dest.as_posix()} ({len(code)} caractères)."

    if func_name == "video_render":
        project_arg = str(args.get("project") or "")
        slogan = str(args.get("slogan") or "")
        lines = args.get("lines") if isinstance(args.get("lines"), list) else None
        spec = kw
        # Récupère les métadonnées du projet local s'il existe.
        if project_arg:
            pj2 = vs.SHARED_VIDEO / "projects" / project_arg / "project.v2.json"
            if pj2.is_file():
                try:
                    project = json.loads(pj2.read_text(encoding="utf-8"))
                    res = await asyncio.to_thread(vs.render_project, project, project_arg)
                    return (f"Vidéo rendue (projet faceless {project_arg}) : {res['path']} "
                            f"({res.get('width')}x{res.get('height')}, {res.get('frames')} frames, "
                            f"{res.get('duration')}s, {res['size_bytes'] // 1024} Ko).")
                except Exception as exc:  # noqa: BLE001
                    return f"Erreur: rendu du projet {project_arg} impossible ({exc})."
            pj = vs.SHARED_VIDEO / "projects" / project_arg / "project.json"
            if pj.is_file():
                try:
                    data = json.loads(pj.read_text(encoding="utf-8"))
                    spec = data.get("keyword") or data.get("spec") or spec
                    slogan = slogan or data.get("slogan") or ""
                    lines = lines or data.get("lines")
                except Exception:
                    pass
        try:
            model = vs.check_model(str(args.get("model") or "quote_cinematic"))
        except ValueError as exc:
            return f"Erreur: {exc}"
        if not lines:
            try:
                from gateway.video_render import extract_lines
            except ImportError:
                from video_render import extract_lines  # type: ignore
            lines = extract_lines(spec or slogan, slogan or None)
        try:
            duration = float(args.get("duration") or 6.0)
        except (TypeError, ValueError):
            duration = 6.0
        try:
            res = await asyncio.to_thread(vs.render, spec or slogan, lines, duration, model)
        except ValueError as exc:
            return f"Erreur: {exc}"
        except (RuntimeError, FileNotFoundError) as exc:
            return f"Erreur: {exc}"
        return (f"Vidéo rendue par le studio Remotion : {res['path']} "
                f"({res.get('width')}x{res.get('height')}, {res.get('frames')} frames, "
                f"{res.get('duration')}s, {res['size_bytes'] // 1024} Ko, modèle {model}). "
                f"Slogan affiché : {' / '.join(res['lines'])}.")

    # video_montage
    clips = args.get("clips") or args.get("files") or []
    if isinstance(clips, str):
        clips = [c.strip() for c in clips.split(",") if c.strip()]
    if not clips:
        return "Erreur: 'clips' est requis (liste de chemins vidéo)."
    paths = []
    for c in clips:
        p = Path(str(c))
        if not p.is_absolute():
            p = (SHARED_DIR / str(c).replace("shared/", "", 1)) if str(c).startswith("shared/") else (SHARED_DIR / str(c))
            if not p.is_file():
                p = Path(str(c))
        if not p.is_file():
            return f"Erreur: fichier introuvable: {c}"
        paths.append(p)
    try:
        res = await asyncio.to_thread(vs.montage, paths, float(args.get("transition_seconds") or 0.35),
                                      str(args.get("out") or "montage"))
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        return f"Erreur: {exc}"
    notes = " ; ".join(res.get("audio_notes") or [])
    return (f"Montage rendu : {res['path']} ({res.get('width')}x{res.get('height')}, "
            f"{res.get('cuts')} coupe(s), {res.get('duration')}s, "
            f"{res['size_bytes'] // 1024} Ko). Audio : {notes}.")


def _chat_namespace(request: Request, app_name: str, args: dict) -> str:
    """Namespace d'idempotence pour la boucle chat (même clé que le scheduler).

    Priorité : mission explicite (en-tête X-Mission-Id ou argument mission_id),
    sinon session de conversation (une reprise de la MÊME requête après crash
    retombe sur le même namespace et ne rejoue pas l'effet)."""
    ns = str(request.headers.get("X-Mission-Id") or "").strip()
    if not ns and isinstance(args, dict):
        ns = str(args.get("mission_id") or "").strip()
    if ns:
        return ns
    sid = str(request.headers.get("X-Agent-Session") or "").strip()
    return f"chat:{app_name}:{sid or 'default'}"


def _mission_commercial(namespace: str) -> bool:
    """Drapeau commercial de la mission portée par le namespace (si c'en est une)."""
    mid = str(namespace or "").split(":", 1)[0]
    if not mid.startswith("m-"):
        return False
    try:
        return bool((MISSIONS.get_mission(mid) or {}).get("commercial"))
    except Exception:  # noqa: BLE001 — jamais bloquant pour l'appel d'outil
        return False


TOOL_TIMEOUTS = {
    # video_make = point d'entrée unique (pro|rapide) : un rendu pro complet a
    # pris 300 s seul et davantage sous charge ; 600 s (défaut) coupait le
    # travail au milieu (constaté le 2026-12-03). Le repli rapide reste borné.
    "video_make": 1800.0,
    "video_render": 1800.0, "video_faceless": 1800.0, "video_tts": 1200.0,
    "video_pipeline": 1800.0, "video_produce": 1800.0, "video_revise": 1800.0, "video_brief": 420.0,
    "video_recette": 1800.0,
    # cashcow = long format en chapitres (script + N rendus studio + concat) :
    # budget total large, borné par le décompte de chapitres dans le module.
    "video_cashcow": 7200.0,
    "video_verify": 180.0, "video_frame": 180.0,
    "video_style_apply": 1800.0, "video_style_change": 1800.0,
    "video_create_project": 900.0, "video_write_composition": 600.0,
    "deep_research": 1800.0, "taskflow": 1200.0, "code_agent": 1200.0,
    "aider_edit": 1200.0, "pdf_ocr": 900.0, "montage": 1200.0,
    # Harness computer-use : bornes réelles (navigation, captures, lancement).
    "browser_navigate": 180.0, "browser_start": 120.0, "browser_stop": 120.0,
    "browser_download": 240.0, "browser_screenshot": 120.0,
    "desktop_launch": 120.0, "desktop_observe": 90.0, "desktop_screenshot": 90.0,
    "desktop_element_tree": 90.0, "desktop_wait_for_window": 120.0,
    "harness_verify": 180.0, "harness_recover": 120.0,
    "system_run": 330.0, "system_kill": 60.0,
}

_TYPE_OK = {
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _tool_timeout_seconds(name: str) -> float:
    base = float((_CFG.get("gateway") or {}).get("tool_timeout_seconds", 600))
    return float(TOOL_TIMEOUTS.get(str(name), base))


def _validate_tool_args(name: str, args: dict) -> str:
    """Valide les arguments AVANT tout effet de bord. Retourne '' si valide."""
    if not isinstance(args, dict):
        return f"arguments invalides pour {name} : objet JSON attendu"
    schema = None
    for group in TOOL_REGISTRY.values():
        for tool in group:
            fn = tool.get("function") or {}
            if fn.get("name") == name:
                schema = fn.get("parameters") or {}
                break
        if schema is not None:
            break
    if not schema:
        cap = CAPABILITY_REGISTRY.get(name)
        schema = (cap.schema if cap is not None else None) or {}
    if not schema:
        return ""
    required = schema.get("required") or []
    for key in required:
        if key not in args or args.get(key) is None:
            return f"argument requis manquant pour {name} : '{key}'"
    props = schema.get("properties") or {}
    for key, spec in props.items():
        if key not in args or args[key] is None:
            continue
        expected = (spec or {}).get("type")
        if not expected:
            continue
        types = expected if isinstance(expected, list) else [expected]
        if not any(_TYPE_OK.get(str(t), lambda v: True)(args[key]) for t in types):
            return (f"type invalide pour {name}.{key} : attendu {expected}, "
                    f"reçu {type(args[key]).__name__}")
        enum = (spec or {}).get("enum")
        if isinstance(enum, list) and args[key] not in enum:
            return f"valeur invalide pour {name}.{key} : {args[key]!r} (attendu {enum})"
    return ""


async def _tool_chef_run(args: dict) -> str:
    """Outil de l'orchestrateur : délègue au chef unifié et rend le résultat réel."""
    message = str(args.get("message") or "").strip()
    files = args.get("files") or []
    if isinstance(files, str):
        files = [files]
    if not message:
        return "Erreur: 'message' requis pour chef_run."
    wait = bool(args.get("wait", True))
    force = bool(args.get("force", False))
    if not wait:
        res = await CHEF.start(message, files, force=force)
        if res.get("id"):
            return (f"Workflow lancé : {res['id']} — suivi via workflow_status "
                    f"ou /chef/jobs/{res['id']}.")
        return res.get("reply") or json.dumps(res, ensure_ascii=False)
    res = await CHEF.run(message, files, timeout=240.0, force=force)
    if res.get("answer"):
        return str(res["answer"])
    return res.get("reply") or res.get("error") or json.dumps(res, ensure_ascii=False)


async def _tool_capability_search(args: dict) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "Erreur: 'query' requis."
    limit = max(1, min(30, int(args.get("limit") or 10)))
    ranked = agent_planner.rank(query, None, agent_planner.detect_action(query), limit=limit)
    if not ranked:
        return "Aucune capacité ne correspond à cette recherche."
    lines = []
    for item in ranked:
        cap = CAPABILITY_REGISTRY.get(item["capability"])
        if cap is None:
            continue
        lines.append(f"- {cap.id} [{cap.category}/{cap.risk}] — {cap.description[:220]}"
                     + ("" if cap.configured else f" (clé absente : {', '.join(cap.requires_env)})"))
    return "\n".join(lines)


async def _tool_document_write(args: dict) -> str:
    """Rédige un document réel via le LLM ; échoue explicitement sinon."""
    topic = str(args.get("topic") or "").strip()
    if not topic:
        return "Erreur: 'topic' requis pour document_write."
    language = str(args.get("language") or "fr")
    lang_label = {"fr": "français", "en": "English", "ar": "العربية"}.get(language, "français")
    try:
        words = max(300, min(2000, int(args.get("words") or 700)))
    except (TypeError, ValueError):
        words = 700
    source = str(args.get("source") or "").strip()
    base = (f"Rédige en {lang_label} un document structuré d'environ {words} mots sur : "
            f"{topic}. Utilise des titres markdown (##), des paragraphes clairs et une "
            "conclusion. Sois factuel ; n'invente aucune URL, aucun chiffre précis ni "
            "aucune source absent des éléments fournis.")
    if source:
        base += ("\n\nAppuie-toi UNIQUEMENT sur ces résultats réels et signale les "
                 f"incertitudes :\n{source[:12000]}")
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": base}],
        "max_tokens": 2200, "temperature": 0.3,
    })
    if status != 200:
        return f"Erreur: rédaction impossible ({err or status})."
    try:
        text = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except Exception:
        text = ""
    text = str(text).strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    if len(text) < 80:
        return "Erreur: le modèle n'a produit aucun document exploitable."
    # Le livrable existe sur disque : v1.md + versions.json (aucune version
    # écrasée). La révision réutilise ce dossier via document_revise.
    try:
        folder = _deliverables.new_folder(topic)
        saved = _deliverables.write_version(folder, text, language=language,
                                            extra={"title": topic})
        text = (text.rstrip() + "\n\n<!-- livrable: " + saved["relative"]
                + " (v" + str(saved["version"]) + ") -->")
    except Exception as exc:  # noqa: BLE001 - le texte reste utilisable
        return (text.rstrip() + "\n\n<!-- livrable non enregistre: "
                + type(exc).__name__ + ": " + str(exc)[:160] + " -->")
    return text


async def _tool_document_revise(args: dict) -> str:
    """Révise un livrable existant et écrit une NOUVELLE version (jamais écrasée)."""
    try:
        source = _deliverables.read_source(str(args.get("path") or ""))
    except FileNotFoundError:
        return "Erreur: livrable introuvable: " + str(args.get("path") or "")
    except Exception as exc:  # noqa: BLE001
        return "Erreur: livrable refuse (" + type(exc).__name__ + "): " + str(exc)[:200]
    instruction = str(args.get("instruction") or "").strip()
    if not instruction:
        return "Erreur: 'instruction' requise (ce qu'il faut changer)."
    language = str(args.get("language") or "fr")
    lang_label = {"fr": "français", "en": "English", "ar": "العربية"}.get(language, "français")
    try:
        words = max(80, min(2000, int(args.get("words") or 0)))
    except (TypeError, ValueError):
        words = 0
    prompt = (f"Révise ce document en {lang_label}. Consigne : {instruction}. "
              "Garde les mêmes faits ; n'invente aucune source, aucune URL ni "
              "aucun chiffre absent du texte. Réponds uniquement par le "
              "document révisé en markdown.")
    if words:
        prompt += f" Longueur cible : environ {words} mots."
    prompt += "\n\n--- DOCUMENT ---\n" + source["text"][:12000]
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 2200, "temperature": 0.25,
    })
    if status != 200:
        return f"Erreur: révision impossible ({err or status})."
    revised = ((((data or {}).get("choices") or [{}])[0].get("message") or {})
               .get("content") or "").strip()
    revised = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", revised).strip()
    if len(revised) < 60:
        return "Erreur: le modèle n'a produit aucune révision exploitable."
    try:
        saved = _deliverables.write_version(source["folder"], revised,
                                            instruction=instruction,
                                            language=language)
    except Exception as exc:  # noqa: BLE001
        return "Erreur: version non enregistree (" + type(exc).__name__ + "): " + str(exc)[:200]
    return (revised.rstrip() + "\n\n<!-- livrable: " + saved["relative"]
            + " (v" + str(saved["version"]) + ", sha256 "
            + saved["sha256"][:12] + ") -->")


async def _tool_workflow_status(args: dict) -> str:
    wf_id = str(args.get("id") or "").strip()
    if not wf_id:
        return "Erreur: 'id' requis."
    data = await CHEF.status(wf_id)
    return data.get("answer") or json.dumps(data, ensure_ascii=False)[:12000]




async def _report_llm(prompt: str) -> str:
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 1500, "temperature": 0.25,
    })
    if status != 200:
        raise RuntimeError(err or f"modele HTTP {status}")
    if (((data or {}).get("choices") or [{}])[0]).get("finish_reason") == "length":
        raise RuntimeError("réponse de synthèse tronquée : aucune synthèse partielle livrée")
    content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
    return str(content or "").strip()


async def _tool_report_write(args: dict) -> str:
    result = await write_report(
        str(args.get("objective") or ""),
        str(args.get("material") or ""),
        title=str(args.get("title") or ""),
        language=str(args.get("language") or "fr"),
        response_mode=str(args.get("response_mode") or "research"),
        source_files=args.get("source_files") or [],
        llm_fn=_report_llm,
    )
    if not result.get("ok"):
        return "Erreur: " + str(result.get("error") or "redaction impossible")
    return (f"{result['report']}\n\nRapport enregistre : {result['path']}\n"
            f"Sources citees : {', '.join(result.get('sources') or [])}")


async def _execute_tool_impl(func_name: str, args: dict, caller: str = "agent",
                             namespace: str = "") -> str:
    global _KEY_AUDIT_RUNNING
    err = _validate_tool_args(func_name, args)
    if err:
        return f"Erreur: {err}"
    # Garde idempotence de la boucle chat : même namespace mission que le
    # scheduler, sinon une requête rejouée après crash relancerait le rendu.
    if namespace and func_name:
        from gateway.agent import idem as _idem
        if func_name in _idem.SIDE_EFFECT_TOOLS:
            from gateway.agent import capacity as _cap
            token = _cap.set_commercial(_mission_commercial(namespace))
            try:
                return await _idem.guarded(
                    namespace, func_name, args,
                    lambda: _execute_tool_func(func_name, args, caller, ""))
            finally:
                _cap.clear_commercial(token)
    if func_name == "report_write":
        return await _tool_report_write(args)
    _cap = CAPABILITY_REGISTRY.get(func_name)
    if _cap is not None and _cap.kind == "http":
        return await agent_http_caps.execute(func_name, args)
    if func_name == "chef_run":
        return await _tool_chef_run(args)
    if func_name == "capability_search":
        return await _tool_capability_search(args)
    if func_name == "workflow_status":
        return await _tool_workflow_status(args)
    if func_name == "document_write":
        return await _tool_document_write(args)
    if func_name == "document_revise":
        return await _tool_document_revise(args)
    if func_name in agent_toolbox.HANDLED:
        return await agent_toolbox.execute(func_name, args)
    if func_name in mission_tools.HANDLED:
        return await mission_tools.execute(func_name, args)
    if func_name in harness_tools.HANDLED:
        # Moteurs computer-use : exécution hors de la boucle (thread dédié),
        # mission = namespace réel pour l'isolation des sessions/artefacts.
        return await asyncio.to_thread(harness_tools.execute, func_name,
                                       dict(args or {}), str(namespace or ""))
    if func_name.startswith("connector:"):
        conn_args = dict(args or {})
        conn_args["name"] = func_name.split(":", 1)[1]
        return await connector_tools.execute("connector_run", conn_args)
    if func_name in connector_tools.HANDLED:
        return await connector_tools.execute(func_name, args)
    if func_name in studio_tools.HANDLED:
        return await studio_tools.execute(func_name, args)
    if func_name in rigor_tools.HANDLED:
        return await rigor_tools.execute(func_name, args)
    if func_name in revenue_tools.HANDLED:
        return await revenue_tools.execute(func_name, args)
    if func_name in blog_tools.HANDLED:
        return await blog_tools.execute(func_name, args)
    if func_name in book_tools.HANDLED:
        return await book_tools.execute(func_name, args)
    if func_name in video_pro_tools.HANDLED:
        return await video_pro_tools.execute(func_name, args)
    if func_name in obstacle_tools.HANDLED:
        return await obstacle_tools.execute(func_name, args)
    if func_name in tool_factory_tools.HANDLED:
        return await tool_factory_tools.execute(func_name, args)
    if func_name in skills_tools.HANDLED:
        return await skills_tools.execute(func_name, args)
    if func_name in browse_tools.HANDLED:
        return await browse_tools.execute(func_name, args)
    if func_name in client_tools.HANDLED:
        return await client_tools.execute(func_name, args)
    if func_name in audit_tools.HANDLED:
        return await audit_tools.execute(func_name, args)

    if func_name in ops_tools.HANDLED:
        return await ops_tools.execute(func_name, args)
    if func_name == "web_search":
        return await _tool_web_search(args)
    if func_name == "deep_research":
        return await _tool_deep_research(args)
    if func_name in ("taskflow", "aider_edit", "code_agent", "freellm_status"):
        try:
            from gateway import tools_agents
        except ImportError:
            import tools_agents  # type: ignore
        if func_name == "taskflow":
            return await tools_agents.tool_taskflow(args)
        if func_name == "aider_edit":
            return await tools_agents.tool_aider_edit(args)
        if func_name == "freellm_status":
            try:
                from gateway import freellm_tools
            except ImportError:
                import freellm_tools  # type: ignore
            return await freellm_tools.tool_freellm_status(args)
        return await tools_agents.tool_code_agent(args)
    if func_name in ("social_providers", "social_status", "social_schedule", "social_delete_draft"):
        try:
            from gateway import postiz_tools
        except ImportError:
            import postiz_tools  # type: ignore
        if func_name == "social_providers":
            return await postiz_tools.tool_social_providers(args)
        if func_name == "social_status":
            return await postiz_tools.tool_social_status(args)
        if func_name == "social_schedule":
            return await postiz_tools.tool_social_schedule(args)
        return await postiz_tools.tool_social_delete_draft(args)
    if func_name == "capacity_status":
        from gateway.agent import capacity as _cap
        return _cap.all_status()
    if func_name == "setup_status":
        from gateway.agent import setup_assistant
        return await asyncio.to_thread(setup_assistant.status)
    if func_name == "self_model":
        from gateway.agent import self_model as _sm
        return await asyncio.to_thread(_sm.snapshot, str(args.get("query") or ""),
                                       bool(args.get("force")))
    if func_name == "keys_status":
        from gateway.agent import keylife as _kl
        if bool(args.get("force_audit")):
            # Un audit complet sonde ~20 fournisseurs et dure 20-40 s : il ne
            # doit JAMAIS bloquer la boucle d'outils ni provoquer un timeout.
            # On rend le statut en cache immédiatement et l'audit tourne en fond.
            _started = False
            with _KEY_AUDIT_LOCK:
                if not _KEY_AUDIT_RUNNING:
                    _KEY_AUDIT_RUNNING = True
                    _started = True

                    def _audit_worker() -> None:
                        global _KEY_AUDIT_RUNNING
                        try:
                            _kl.run(True)
                        finally:
                            with _KEY_AUDIT_LOCK:
                                _KEY_AUDIT_RUNNING = False

                    threading.Thread(target=_audit_worker, daemon=True,
                                     name="keys-audit").start()
            note = ("audit lancé en arrière-plan" if _started
                    else "audit déjà en cours")
            return note + " ; statut actuel :\n" + _kl.status_text()
        return _kl.status_text()
    if func_name == "tts_premium":
        from gateway import tts_eleven as _t
        return await _t.tts(str(args.get("text") or ""),
                            str(args.get("voice") or "Roger"),
                            str(args.get("out") or ""))
    if func_name == "doc_parse":
        from gateway import llama_tools as _lp
        return await _lp.parse(str(args.get("file") or ""),
                               str(args.get("tier") or "fast"),
                               str(args.get("save_as") or ""))
    if func_name == "jina_read":
        from gateway import jina_tools as _j
        return await _j.read_url(str(args.get("url") or ""))
    if func_name == "rerank_documents":
        from gateway import jina_tools as _j
        import json as _js
        try:
            res = await _j.rerank(str(args.get("query") or ""),
                                  list(args.get("documents") or []),
                                  int(args.get("top_n") or 5))
            return _js.dumps(res, ensure_ascii=False)
        except (PermissionError, RuntimeError) as exc:
            return f"Refusé: {exc}"
    if func_name == "vision_analyze":
        try:
            from gateway import vision_tool
        except ImportError:
            import vision_tool  # type: ignore
        return await vision_tool.tool_vision_analyze(args)
    if func_name == "transcribe":
        try:
            from gateway import transcribe_tool
        except ImportError:
            import transcribe_tool  # type: ignore
        return await transcribe_tool.tool_transcribe(args)
    if func_name in ("code_list_files", "code_read_file", "code_write_file", "code_run"):
        # Outils code RÉELS : confinés à shared/ (lecture/écriture de fichiers).
        from pathlib import Path as _P2
        def _safe(p: str) -> _P2 | None:
            # Les chemins relatifs sont TOUJOURS dans shared/ : avant,
            # code_write_file("test.txt") résolvait à la racine du dépôt puis
            # refusait le chemin (audit 2026-11-28).
            root = _P2("shared").resolve()
            s = str(p).strip().replace("\\", "/")
            cand = _P2(s)
            if cand.is_absolute():
                q = cand.resolve()
            else:
                if s.startswith("shared/"):
                    s = s[len("shared/"):]
                q = (root / s).resolve()
            return q if q == root or root in q.parents else None
        if func_name == "code_list_files":
            q = _safe(args.get("path", "shared/"))
            if q is None or not q.is_dir():
                return f"Erreur: dossier introuvable: {args.get('path', 'shared/')}"
            items = sorted(list(q.rglob("*"))[:200])
            return "Fichiers dans " + q.as_posix() + ":\n" + "\n".join(
                ("📁 " if p.is_dir() else "📄 ") + p.relative_to(_P2("shared").resolve()).as_posix() for p in items) or "(vide)"
        if func_name == "code_read_file":
            q = _safe(args.get("path", ""))
            if q is None or not q.is_file():
                return f"Erreur: fichier introuvable: {args.get('path', '')}"
            return q.read_text(encoding="utf-8", errors="replace")[:4000]
        if func_name == "code_write_file":
            q = _safe(args.get("path", ""))
            if q is None:
                return "Erreur: chemin hors de shared/ interdit."
            content = str(args.get("content", ""))
            q.parent.mkdir(parents=True, exist_ok=True)
            q.write_text(content, encoding="utf-8")
            return f"Fichier écrit: {q.as_posix()} ({len(content)} caractères)."
        # code_run reste volontairement restreint aux lectures
        return "Erreur: code_run est désactivé (lecture/écriture de fichiers uniquement)."
    elif func_name in ("pdf_ocr", "pdf_replace_text", "pdf_merge"):
        try:
            from gateway import tools_pdf
        except ImportError:
            import tools_pdf  # type: ignore
        if func_name == "pdf_ocr":
            return await tools_pdf.tool_pdf_ocr(args)
        if func_name == "pdf_replace_text":
            return await tools_pdf.tool_pdf_replace(args)
        return await tools_pdf.tool_pdf_merge(args)
    elif func_name in ("pdf_extract_text", "pdf_export"):
        from pathlib import Path as _P3

        def _pdf_lang(value: Any) -> str:
            """Langue OCR réellement acceptée par pc_app : `latin` ou `ar`.

            Un code de langue latin-script (`fr`, `en`, `es`…) désigne le même
            alphabet : on le ramène à `latin` au lieu d'envoyer une valeur que
            le service refuse en 400.
            """
            text = str(value or "").strip().lower()
            if text in ("ar", "ara", "arabic", "arabe"):
                return "ar"
            return "latin"

        def _input_pdf(p: str) -> _P3:
            """Résout un PDF d'entrée : chemin direct, puis shared/pdf, puis shared/uploads."""
            s = str(p).replace("\\", "/")
            direct = _P3(s)
            candidates = [direct, _P3("shared/pdf") / direct.name,
                          _P3("shared/uploads") / direct.name,
                          _P3("shared") / direct]
            for cand in candidates:
                if cand.is_file():
                    return cand
            return direct

        def _output_pdf(p: str) -> _P3:
            """Résout un PDF de sortie : toujours dans shared/pdf/."""
            s = str(p).replace("\\", "/")
            if s.startswith("shared/pdf/"):
                return _P3(s)
            if s.startswith("shared/"):
                return _P3("shared/pdf") / _P3(s).name
            return _P3("shared/pdf") / s
        if func_name == "pdf_export":
            # Vrai PDF via reportlab (déjà installé)
            q = _output_pdf(args.get("file", "document.pdf"))
            if q.suffix.lower() != ".pdf":
                q = q.with_suffix(".pdf")
            q.parent.mkdir(parents=True, exist_ok=True)
            title = str(args.get("title", "Document")).strip() or "Document"
            content = str(args.get("content", "")).strip() or title
            try:
                from reportlab.lib.pagesizes import A4
                from reportlab.pdfgen import canvas as _cv
                c = _cv.Canvas(str(q), pagesize=A4)
                c.setFont("Helvetica-Bold", 18)
                c.drawString(50, 800, title[:80])
                c.setFont("Helvetica", 12)
                y = 760
                for line in content.split("\n"):
                    for chunk in [line[i:i+95] for i in range(0, max(len(line), 1), 95)]:
                        if y < 50:
                            c.showPage(); c.setFont("Helvetica", 12); y = 800
                        c.drawString(50, y, chunk); y -= 18
                c.save()
            except Exception as e:
                return f"Erreur: création PDF impossible ({e})."
            return f"PDF créé: {q.as_posix()} ({q.stat().st_size // 1024} Ko) — titre: {title}."
        if func_name == "pdf_extract_text":
            q = _input_pdf(args.get("file", ""))
            if not q.is_file():
                return f"Erreur: PDF introuvable: {args.get('file', '')}"
            data = q.read_bytes()
            if b"%PDF" not in data[:1024]:
                return f"Erreur: {q.as_posix()} n'est pas un PDF valide."
            # Contrat reel de pc_app : le PDF est le CORPS de la requete (octets),
            # pas un chemin. On envoie donc data, jamais q.as_posix().
            params = {"name": q.name, "mode": "auto",
                      "lang": _pdf_lang(args.get("lang"))}
            try:
                async with httpx.AsyncClient(timeout=180) as c:
                    r = await c.post(f"{PC_APP_BASE}/api/pdf/extract", params=params,
                                     content=data, headers={"Content-Type": "application/pdf"})
                if r.status_code == 200:
                    payload = r.json()
                    txt = str(payload.get("text") or "")
                    # Pas de cache global : le texte doit être transmis
                    # explicitement par l'appelant (audit 2026-11-28).
                    if not txt.strip():
                        return "Erreur: aucun texte extractible dans ce PDF."
                    if len(txt) > 60000:
                        return "Erreur: document trop long pour une analyse complète (60 000 caractères maximum)."
                    return txt
                return (f"Erreur: pc_app a repondu HTTP {r.status_code} "
                        f"({r.text[:200]})")
            except httpx.HTTPError as exc:
                # pc_app injoignable : repli local explicite, jamais silencieux.
                try:
                    from pypdf import PdfReader
                    txt = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(q)).pages)
                except Exception as e2:
                    return (f"Erreur: pc_app injoignable ({type(exc).__name__}) "
                            f"et extraction locale impossible ({e2}).")
                if not txt.strip():
                    return "Erreur: aucun texte extractible dans ce PDF."
                if len(txt) > 60000:
                    return "Erreur: document trop long pour une analyse complète (60 000 caractères maximum)."
                return "[repli local: pc_app injoignable]\n" + txt
        return f"Erreur: {func_name} non implémenté côté gateway (utilise pdf_export/pdf_extract_text)."
    elif func_name in ("video_create_project", "video_write_composition", "video_render",
                      "video_list_assets", "video_models", "video_montage", "video_pipeline", "video_recette"):
        return await _video_tools(func_name, args)
    return f"[unknown_tool] {func_name}"


async def _execute_tool_func(func_name: str, args: dict, caller: str = "agent",
                             namespace: str = "") -> str:
    """Barrière unique : validation des arguments + timeout réel par outil."""
    # Intelligence contextuelle : injecte le texte récemment produit (PDF
    # extrait, recherche, etc.) dans les outils consommateurs de script.
    if caller != "chef":
        try:
            from gateway.agent import context_intel as _ci
            args = _ci.get_context().enrich_args(func_name, dict(args or {}))
        except Exception:
            pass
    timeout = _tool_timeout_seconds(func_name)
    try:
        result = await asyncio.wait_for(
            _execute_tool_impl(func_name, args, caller, namespace), timeout=timeout)
    except asyncio.TimeoutError:
        return (f"Erreur: timeout de l'outil {func_name} après {timeout:.1f}s "
                "(résultat inconnu, ne pas relancer à l'aveugle)")
    if result is None or not str(result).strip():
        return f"Erreur: l'outil {func_name} n'a produit aucun résultat vérifiable"
    # Intelligence contextuelle : mémorise la sortie pour enrichir les appels suivants.
    if caller != "chef":
        try:
            from gateway.agent import context_intel as _ci
            _ci.get_context().record(func_name, args, str(result))
        except Exception:
            pass
    return result

# API: Health

@app.get("/healthz")
async def healthz() -> JSONResponse:
    """Liveness immédiate, sans dépendance au moteur (pour le superviseur)."""
    return JSONResponse(content={"status": "ok", "pid": os.getpid()})

@app.get("/health")
async def health() -> JSONResponse:
    """'ready' = gateway ET moteur joignables ; 'degraded' = gateway seule."""
    try:
        client = _get_http_client()
        resp = await client.get(f"{LLM_BASE_URL}/v1/models", timeout=2)
        if resp.status_code == 200:
            return JSONResponse(content={"status": "ready", "llm_url": LLM_BASE_URL})
    except Exception:
        pass
    return JSONResponse(content={"status": "degraded", "llm_url": LLM_BASE_URL,
                                 "note": "LLM engine unreachable"})


@app.get("/pilot/status")
def pilot_status() -> JSONResponse:
    """Vue unique pour le panneau Pilotage : services reels + RAG + coffre."""
    import launcher as _launcher
    config = _launcher.load_config()
    from concurrent.futures import ThreadPoolExecutor

    def _row(item):
        name, spec = item
        health = _launcher.health_state(name, spec, config)
        pid_info = _launcher.read_pid(name) or {}
        return {"name": name, "display": spec.get("display") or name,
                "port": spec.get("port") or 0, "pid": pid_info.get("pid"),
                "healthy": bool(health.get("healthy")),
                "detail": health.get("detail") or ""}

    with ThreadPoolExecutor(max_workers=12) as pool:
        rows = list(pool.map(_row, _launcher.service_specs(config).items()))
    try:
        secrets_count = len(secret_vault.list_secrets())
    except Exception:
        secrets_count = -1
    return JSONResponse(content={"services": rows, "secrets_count": secrets_count})


# API: RAG continu (index separe, jamais agent.db)

@app.get("/rag/status")
def rag_status() -> JSONResponse:
    import sqlite3 as _sqlite
    heartbeat = Path(__file__).resolve().parent.parent / "runtime" / "rag_heartbeat.json"
    payload: dict = {"heartbeat": None}
    if heartbeat.exists():
        try:
            payload["heartbeat"] = json.loads(heartbeat.read_text(encoding="utf-8"))
        except Exception:
            payload["heartbeat"] = {"error": "heartbeat illisible"}
    try:
        conn = _sqlite.connect(str(Path(__file__).resolve().parent / "rag_index.db"), timeout=5)
        conn.row_factory = _sqlite.Row
        payload["documents"] = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        payload["chunks"] = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        payload["embedded"] = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        row = conn.execute("SELECT value FROM meta WHERE key='embedding_status'").fetchone()
        payload["embedding_status"] = row[0] if row else "inconnu"
        conn.close()
    except Exception as exc:
        payload["index_error"] = type(exc).__name__ + ": " + str(exc)[:200]
    return JSONResponse(content=payload)


_RAG_INDEX = None


def _rag_index():
    global _RAG_INDEX
    if _RAG_INDEX is None:
        import yaml
        from gateway import rag_daemon
        with open(Path(__file__).resolve().parent.parent / "config.yaml", encoding="utf-8") as handle:
            _RAG_INDEX = rag_daemon.RagIndex(yaml.safe_load(handle) or {})
    return _RAG_INDEX


@app.get("/rag/search")
def rag_search(q: str = "", limit: int = 8) -> JSONResponse:
    if not q.strip():
        raise HTTPException(400, "parametre q requis")
    index = _rag_index()
    return JSONResponse(content={"query": q, "results": index.search(q, max(1, min(limit, 20)))})


@app.post("/v1/embeddings")
async def create_embeddings(request: Request) -> JSONResponse:
    """Serveur d'embeddings local, compatible OpenAI (fastembed + cache).

    Un seul modèle (384 dims) partagé avec le RAG : aucun second chargement RAM.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    raw = body.get("input") if isinstance(body, dict) else None
    if isinstance(raw, str):
        texts = [raw]
    elif isinstance(raw, list) and raw and all(isinstance(x, str) for x in raw):
        texts = raw
    else:
        raise HTTPException(400, "input doit être une chaîne ou une liste de chaînes")
    if len(texts) > 256:
        raise HTTPException(400, "maximum 256 textes par requête")
    index = _rag_index()
    if not index.embedder:
        return JSONResponse(content={"error": {
            "message": "embeddings locaux indisponibles: " + (index.embedding_error or "inconnu"),
            "type": "embedding_unavailable"}}, status_code=503)
    vectors = await asyncio.to_thread(index.embed_texts, texts)
    if any(v is None for v in vectors):
        return JSONResponse(content={"error": {
            "message": "embedding incomplet: " + (index.embedding_error or "cache"),
            "type": "embedding_error"}}, status_code=503)
    import array as _array
    data = []
    tokens = 0
    for i, blob in enumerate(vectors):
        vec = _array.array("f")
        vec.frombytes(blob)
        data.append({"object": "embedding", "index": i, "embedding": list(vec)})
        tokens += max(1, len(texts[i]) // 4)
    return JSONResponse(content={
        "object": "list", "data": data, "model": index.model_name,
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
    })


@app.get("/embeddings/status")
def embeddings_status() -> JSONResponse:
    index = _rag_index()
    return JSONResponse(content=index.embedding_stats())


@app.get("/vault/status")
def vault_status() -> JSONResponse:
    items = secret_vault.list_secrets()
    return JSONResponse(content={"count": len(items), "secrets": items,
                                 "values_exposed": False})

# API: Models

@app.get("/v1/models", response_model=None)
async def list_models() -> JSONResponse:
    """Liste RÉELLE du moteur ; 503 explicite s'il est injoignable (jamais de faux modèles)."""
    try:
        client = _get_http_client()
        resp = await client.get(f"{LLM_BASE_URL}/v1/models")
    except Exception as exc:  # noqa: BLE001 — erreur réseau => 503, pas 500
        return JSONResponse(content={"error": {
            "message": f"moteur LLM injoignable: {str(exc)[:200]}", "type": "engine_unreachable"}},
            status_code=503)
    if resp.status_code != 200:
        return JSONResponse(content={"error": {
            "message": f"moteur LLM HTTP {resp.status_code}", "type": "engine_error"}},
            status_code=503)
    data = resp.json()
    return JSONResponse(content={"data": [
        {"id": m.get("id", "local"), "object": "model", "created": int(time.time()),
         "owned_by": "local"} for m in data.get("data", [])]})

# API: Chat Completions avec Function Calling + Boucle Agent

@app.post("/v1/chat/completions", response_model=None)
async def chat_completions(request: Request) -> StreamingResponse | JSONResponse:
    body = await _request_json(request)
    app_name = request.headers.get("X-App-Name", "unknown")
    priority = _parse_priority(app_name)
    # Action sémantique du portail (Phase C) : indépendante du nom d'app,
    # qui reste utilisé pour la priorité, les logs et le namespace de chat.
    action = str(request.headers.get("X-Action") or body.get("action") or "").strip().lower()
    if action:
        body["_action"] = action

    messages = body.get("messages", [])
    # Capture AVANT tout appel LLM : secret -> coffre, texte -> {{secret:nom}}.
    # Un secret force le local (jamais de cloud, jamais Chat2API).
    messages, _captured_secrets = secret_vault.capture_messages(
        messages, origin=f"chat:{app_name}")
    body["messages"] = messages
    model = body.get("model", "local")
    temperature = body.get("temperature", 0.2)
    max_tokens = body.get("max_tokens", 768)
    top_p = body.get("top_p", 0.95)
    tools = body.get("tools")
    # Échappatoire explicite : l'appelant peut exiger le local (données
    # privées, secret, conformité) sans dépendre d'une détection heuristique.
    local_only = bool(_captured_secrets) or str(
        request.headers.get("X-Local-Only", "")
    ).strip().lower() in ("1", "true", "yes", "on")

    if not messages:
        return JSONResponse(content={"error": "messages vide"}, status_code=400)
    last_msg = messages[-1] if isinstance(messages, list) else {}
    tool_calls = last_msg.get("tool_calls") if isinstance(last_msg, dict) else None

    if _captured_secrets and not tool_calls:
        _names = [r["name"] for r in _captured_secrets]
        _content = last_msg.get("content") if isinstance(last_msg, dict) else ""
        _plain = re.sub(r"[\s\W_]+", "", str(_content or ""))
        _ack = ("enregistré ✓ — " + ", ".join(_names)
                + " (référence : {{secret:nom}} ; valeur jamais réaffichée)")
        if len(_plain) < 40:
            return JSONResponse(content={
                "id": "secret-" + uuid.uuid4().hex[:8], "object": "chat.completion",
                "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": _ack},
                             "finish_reason": "stop"}],
                "response": _ack, "secrets": _names, "final": True})
        _note = ("Secrets détectés et rangés dans le coffre local : " + ", ".join(_names)
                 + ". Ne les répète JAMAIS. Pour agir, utilise la référence {{secret:nom}} ; "
                 "le connecteur la déréférence. Confirme par 'enregistré ✓'.")
        messages = ([messages[0], {"role": "system", "content": _note}] + messages[1:]
                    if messages and messages[0].get("role") == "system"
                    else [{"role": "system", "content": _note}] + messages)
        body["messages"] = messages

    if tool_calls:
        # Boucle agent : exécuter les outils demandés, puis redemander au
        # moteur VIA LA FILE (avant : appel HTTP vers soi-même = récursion).
        # Garde anti-boucle : le client peut renvoyer 10 fois le même appel ;
        # on refuse le 3e identique au lieu de brûler le moteur et le temps.
        _history_counts: dict[str, int] = {}
        for _m in messages:
            if not isinstance(_m, dict) or not _m.get("tool_calls"):
                continue
            for _tc in _m.get("tool_calls") or []:
                _fn = _tc.get("function") or {}
                _raw = _fn.get("arguments", "{}")
                try:
                    _a = json.loads(_raw) if isinstance(_raw, str) else _raw
                except Exception:
                    _a = _raw
                if isinstance(_a, dict):
                    _a = _normalize_tool_args(str(_fn.get("name") or ""), _a)
                _sig = str(_fn.get("name") or "") + "|" + json.dumps(
                    _a, sort_keys=True, ensure_ascii=False, default=str)
                _history_counts[_sig] = _history_counts.get(_sig, 0) + 1
        _loop_blocked = False
        tool_messages = []
        for tool_call in tool_calls:
            func_name = tool_call.get("function", {}).get("name", "")
            func_args_str = tool_call.get("function", {}).get("arguments", "{}")
            tool_call_id = tool_call.get("id", "")

            try:
                args = json.loads(func_args_str) if isinstance(func_args_str, str) else func_args_str
                if not isinstance(args, dict):
                    raise ValueError("objet JSON attendu")
                # Réécrit l'historique assistant avec un JSON valide : le moteur
                # refuse (HTTP 500) un tool_call malformé même si l'outil a été
                # exécuté entre-temps.
                tool_call["function"]["arguments"] = json.dumps(args, ensure_ascii=False)
            except (json.JSONDecodeError, ValueError, TypeError):
                args = _parse_tool_args_fallback(func_args_str) or _repair_tool_args(func_name, func_args_str)
                if args is None:
                    tool_call["function"]["arguments"] = "{}"
                    tool_messages.append({"role": "tool", "tool_call_id": tool_call_id,
                                          "content": f"Erreur: arguments invalides pour {func_name}."})
                    continue
                tool_call["function"]["arguments"] = json.dumps(args, ensure_ascii=False)

            normalized_args = _normalize_tool_args(func_name, args)
            if normalized_args is None:
                tool_messages.append({"role": "tool", "tool_call_id": tool_call_id,
                                      "content": f"Erreur: arguments invalides pour {func_name}."})
                continue
            validated_err = _validate_tool_args(func_name, normalized_args)
            if validated_err:
                tool_messages.append({"role": "tool", "tool_call_id": tool_call_id,
                                      "content": f"Erreur: {validated_err}"})
                continue
            validated_args = normalized_args

            _sig = func_name + "|" + json.dumps(
                validated_args, sort_keys=True, ensure_ascii=False, default=str)
            if _history_counts.get(_sig, 0) >= 3:
                _loop_blocked = True
                tool_messages.append({"role": "tool", "tool_call_id": tool_call_id,
                                      "content": "ÉCHEC: boucle d'outils — 3 appels identiques, le 3e n'a pas été exécuté."})
                continue

            t_tool = time.time()
            tool_result = await _execute_tool_func(func_name, validated_args, "agent",
                                                   _chat_namespace(request, app_name,
                                                                   validated_args))
            dur = time.time() - t_tool
            res_text = _truncate_result(str(tool_result))
            status = "error" if res_text.startswith("Erreur") else "ok"
            with _db_session() as conn:
                conn.execute(
                    "INSERT INTO agent_events (ts, session, app, tool, args, duration, status, result) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (time.time(), request.headers.get("X-Agent-Session", ""), app_name,
                     func_name, secret_vault.mask_text(json.dumps(validated_args, ensure_ascii=False))[:500],
                     dur, status, secret_vault.mask_text(res_text)[:1000]))
            tool_messages.append({"role": "tool", "tool_call_id": tool_call_id,
                                  "content": res_text})

        if _loop_blocked:
            return JSONResponse(content={
                "response": "ÉCHEC: boucle d'outils — 3 appels identiques, arrêt sans rejeu.",
                "final": True, "model": model, "tool_messages": tool_messages})

        # messages se termine déjà par assistant{tool_calls} (envoyé par le
        # client) → on ajoute les résultats d'outils dans l'ordre OpenAI.
        payload = {"model": model, "messages": _sanitize_tool_history(messages) + tool_messages,
                   "stream": False, "temperature": temperature,
                   "max_tokens": max_tokens, "top_p": top_p,
                   "_sensitive": local_only}
        if action:
            payload["_action"] = action
        if tools:
            payload["tools"] = tools

        status, data, err = await _llm_json(payload, priority, app_name)
        if _route_disabled(data):
            # Route coupée volontairement : pas de rejeu, erreur fidèle.
            return JSONResponse(content={"error": {
                "message": str(data.get("error") or "route LLM désactivée"),
                "type": "route_disabled", "detail": str(err or "")[:300],
                "attempts": 1}}, status_code=503)
        if (err or (status or 0) >= 500) and status != 504:
            # Une seule reprise, avec l'historique RÉ-assaini. Jamais de 500 nu
            # vers le client, jamais de plantage de la gateway.
            # Un 504 (moteur trop lent) n'est PAS rejoué : attendre 2 × le
            # délai ne rend pas le modèle plus rapide et bloquait l'appelant.
            payload["messages"] = _sanitize_tool_history(messages) + tool_messages + [
                {"role": "user", "content": "Erreur technique: les arguments de ton appel d'outil n'étaient pas du JSON valide. Réessaie maintenant avec des arguments JSON valides, un contenu court et simple, sans caractères spéciaux non échappés."}]
            status, data, err = await _llm_json(payload, priority, app_name)
            if _route_disabled(data):
                return JSONResponse(content={"error": {
                    "message": str(data.get("error") or "route LLM désactivée"),
                    "type": "route_disabled", "detail": str(err or "")[:300],
                    "attempts": 2}}, status_code=503)
        if err or status != 200:
            # Un 504 n'a pas été rejoué : l'annoncer comme « après une reprise »
            # serait faux. Message et compteur restent fidèles au chemin réel.
            timed_out = status == 504
            return JSONResponse(content={"error": {
                "message": ("moteur LLM trop lent (délai dépassé)" if timed_out
                            else "moteur LLM indisponible après une reprise avec historique assaini"),
                "type": "engine_error", "engine_status": status or 0,
                "detail": str(err or "")[:300],
                "attempts": 1 if timed_out else 2}}, status_code=502)

        choices = (data or {}).get("choices", [])
        if not choices:
            return JSONResponse(content={"error": "No choices in LLM response"}, status_code=500)

        new_message = choices[0].get("message", {})
        new_content = new_message.get("content", "")
        new_tool_calls = new_message.get("tool_calls", []) or []

        if not new_tool_calls:
            return JSONResponse(content={"response": new_content, "final": True, "model": model,
                                         "tool_messages": tool_messages})
        return JSONResponse(content={"response": new_content, "intermediate": True, "model": model,
                                     "tool_calls": new_tool_calls, "tool_messages": tool_messages})

    # Requête normale : mise en file prioritaire réelle, proxy vers le moteur.
    payload = {"model": model, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens, "top_p": top_p,
               "stream": bool(body.get("stream")), "_sensitive": local_only}
    if action:
        payload["_action"] = action
    if tools:
        payload["tools"] = tools
    for extra in ("chat_template_kwargs", "response_format", "stop", "frequency_penalty", "presence_penalty", "seed"):
        if extra in body:
            payload[extra] = body[extra]

    if body.get("stream"):
        mode = str((_CFG.get("agent_llm") or {}).get("mode") or "engine").strip().lower()
        if mode in ("cloud_first", "openai") and not local_only and bool(LLM_SWITCHES.get("cloud", True)):
            # Le flux cloud est synthétisé depuis la réponse non streamée :
            # l'API reste SSE-compatible, mais le modèle cloud est réellement
            # utilisé. Le local n'est jamais appelé en douce pour le streaming.
            st, data, err = await _llm_json({**payload, "stream": False}, priority, app_name)
            if _route_disabled(data):
                return JSONResponse(content={"error": {
                    "message": str(data.get("error") or "route LLM désactivée"),
                    "type": "route_disabled", "detail": str(err or "")[:300]}},
                    status_code=503)
            if err or st != 200 or not isinstance(data, dict):
                return JSONResponse(content={"error": {
                    "message": "route cloud indisponible pour le streaming",
                    "type": "cloud_error", "detail": str(err or st)[:300]}}, status_code=502)
            msg = (((data.get("choices") or [{}])[0].get("message") or {}))
            content = str(msg.get("content") or "")
            calls = msg.get("tool_calls") or []
            cid = str(data.get("id") or f"chatcmpl-{int(time.time())}")
            cmodel = str(data.get("model") or model)
            created = int(data.get("created") or time.time())

            async def cloud_gen():
                def chunk(delta: dict, finish: str | None = None) -> str:
                    obj = {"id": cid, "object": "chat.completion.chunk",
                           "created": created, "model": cmodel,
                           "choices": [{"index": 0, "delta": delta,
                                        "finish_reason": finish}]}
                    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"
                yield chunk({"role": "assistant", "content": ""})
                if content:
                    yield chunk({"content": content})
                if calls:
                    delta_calls = []
                    for i, call in enumerate(calls):
                        fn = (call or {}).get("function") or {}
                        delta_calls.append({"index": i, "id": str((call or {}).get("id") or f"call_{i}"),
                                            "type": "function",
                                            "function": {"name": str(fn.get("name") or ""),
                                                         "arguments": str(fn.get("arguments") or "{}")}})
                    yield chunk({"tool_calls": delta_calls})
                yield chunk({}, "tool_calls" if calls else "stop")
                yield "data: [DONE]\n\n"

            return StreamingResponse(cloud_gen(), media_type="text/event-stream")

        allowed, why = await _local_model_guard()
        if not allowed:
            return JSONResponse(content={"error": {"message": why, "type": "forbidden_local_model"}},
                                status_code=503)
        if not bool(LLM_SWITCHES.get("local", True)):
            return JSONResponse(content={"error": {
                "message": "route locale désactivée (interrupteur Local de l'onglet Agent)",
                "type": "local_disabled"}}, status_code=503)
        it = await _enqueue(payload, priority, app_name, stream=True)

        async def gen():
            try:
                while True:
                    chunk = await it.out.get()  # type: ignore[union-attr]
                    if chunk is None:
                        break
                    yield chunk
            finally:
                # Client déconnecté → on arrête de relayer ; le flux amont se
                # fermera au plus tard à REQUEST_TIMEOUT.
                it.cancelled = True

        return StreamingResponse(gen(), media_type="text/event-stream")

    status, data, err = await _llm_json(payload, priority, app_name)
    if _route_disabled(data):
        return JSONResponse(content={"error": {
            "message": str(data.get("error") or "route LLM désactivée"),
            "type": "route_disabled", "detail": str(err or "")[:300],
            "attempts": 1}}, status_code=503)
    if (err or (status or 0) >= 500) and status != 504:
        payload["messages"] = _sanitize_tool_history(messages) + [
            {"role": "user", "content": "Erreur technique du moteur. Réponds de façon courte et valide."}]
        status, data, err = await _llm_json(payload, priority, app_name)
        if _route_disabled(data):
            return JSONResponse(content={"error": {
                "message": str(data.get("error") or "route LLM désactivée"),
                "type": "route_disabled", "detail": str(err or "")[:300],
                "attempts": 2}}, status_code=503)
    if err or status != 200:
        timed_out = status == 504
        return JSONResponse(content={"error": {
            "message": ("moteur LLM trop lent (délai dépassé)" if timed_out
                        else "moteur LLM indisponible après une reprise"),
            "type": "engine_error", "engine_status": status or 0,
            "detail": str(err or "")[:300],
            "attempts": 1 if timed_out else 2}}, status_code=502)
    # Filet petits modèles : nom d'outil écrit en texte → appel réel, puis
    # on redemande au moteur avec le résultat (max 3 enchaînements).
    _user_text = ""
    try:
        _user_text = str(messages[-1].get("content", "")) if messages and isinstance(messages[-1], dict) else ""
    except Exception:
        pass
    for _attempt in range(3):
        if status != 200 or not tools:
            break
        _msg = (((data or {}).get("choices") or [{}])[0].get("message", {}) or {})
        if _msg.get("tool_calls"):
            break
        _synth = _synthesize_tool_call(str(_msg.get("content", "")), tools, _user_text)
        if not _synth:
            break
        _synth_args = _normalize_tool_args(_synth["name"], dict(_synth["args"]))
        if _synth_args is None:
            # Arguments réparés mais toujours invalides : ne jamais exécuter
            # une écriture avec des valeurs devinées.
            break
        _synth_err = _validate_tool_args(_synth["name"], _synth_args)
        if _synth_err:
            break
        _t0 = time.time()
        _result = await _execute_tool_func(_synth["name"], _synth_args, app_name,
                                           _chat_namespace(request, app_name,
                                                           _synth_args))
        _dur = time.time() - _t0
        _res_text = _truncate_result(str(_result))
        with _db_session() as conn:
            conn.execute(
                "INSERT INTO agent_events (ts, session, app, tool, args, duration, status, result) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (time.time(), request.headers.get("X-Agent-Session", ""), app_name,
                 _synth["name"], json.dumps(_synth["args"], ensure_ascii=False)[:500],
                 _dur, "error" if _res_text.startswith("Erreur") else "ok", _res_text[:1000]))
        _call = {"id": _synth["id"], "type": "function",
                 "function": {"name": _synth["name"], "arguments": json.dumps(_synth["args"], ensure_ascii=False)}}
        payload = {"model": model,
                   "messages": messages + [{"role": "assistant", "content": "", "tool_calls": [_call]},
                                           {"role": "tool", "tool_call_id": _synth["id"], "content": _res_text}],
                   "temperature": temperature, "max_tokens": max_tokens, "top_p": top_p, "stream": False}
        if tools:
            payload["tools"] = tools
        status, data, err = await _llm_json(payload, priority, app_name)
        if _route_disabled(data):
            return JSONResponse(content={"error": {
                "message": str(data.get("error") or "route LLM désactivée"),
                "type": "route_disabled", "detail": str(err or "")[:300]}},
                status_code=503)
        if err:
            return JSONResponse(content={"error": f"LLM unreachable: {err}"}, status_code=502)
        if data is None:
            return JSONResponse(content={"error": "réponse vide du moteur"}, status_code=502)
    return JSONResponse(content=data, status_code=status or 200)

# --- Points d'API utilisateur ---

@app.get("/api/user/profile")
async def user_profile_get(user_id: str = "current") -> JSONResponse:
    """Récupérer les préférences utilisateur (voix, format, auto-publish)."""
    mem = MemoryService()
    profile = mem.get_user_profile(user_id)
    return JSONResponse(content={"ok": True, "user_id": user_id, "profile": profile})


@app.post("/api/user/profile")
async def user_profile_post(request: Request) -> JSONResponse:
    """Mettre à jour les préférences utilisateur."""
    body = await _request_json(request)
    if not isinstance(body, dict):
        return JSONResponse(content={"ok": False, "error": "corps invalide"}, status_code=400)
    user_id = body.get("user_id", "current")
    preferred_voice = body.get("preferred_voice")
    preferred_format = body.get("preferred_format")
    auto_publish = body.get("auto_publish", None)
    mem = MemoryService()
    profile = mem.write_user_profile(
        user_id=user_id,
        preferred_voice=preferred_voice,
        preferred_format=preferred_format,
        auto_publish=auto_publish,
    )
    return JSONResponse(content={"ok": True, "user_id": user_id, "profile": profile})


@app.get("/portal/context")
async def portal_context() -> JSONResponse:
    """Contexte compact et réel consommé par le portail principal.

    Le portail avait plusieurs cartes d'état séparées, mais aucune vue ne
    donnait au chef une compréhension commune de la session. Cette façade ne
    crée pas d'état parallèle : elle lit les mêmes sources que l'orchestrateur
    et renvoie uniquement des métadonnées sûres (jamais de clé secrète).
    Une source indisponible reste explicitement marquée comme telle.
    """
    async def _studio_context() -> Dict[str, Any]:
        base = os.getenv("STUDIO_URL", "http://127.0.0.1:3000").rstrip("/")
        result: Dict[str, Any] = {"available": False, "recipes": [], "templates": [], "error": ""}
        client = _get_http_client()
        try:
            recipes_response, templates_response = await asyncio.gather(
                client.get(base + "/api/recipes", timeout=4),
                client.get(base + "/api/templates", timeout=4),
            )
            if recipes_response.status_code == 200:
                payload = recipes_response.json() or {}
                recipes = payload.get("recettes") or payload.get("recipes") or []
                result["recipes"] = [
                    str(item.get("id") or item.get("name") or item)
                    for item in recipes[:30]
                ]
            else:
                result["error"] = f"recettes HTTP {recipes_response.status_code}"
            if templates_response.status_code == 200:
                payload = templates_response.json() or {}
                templates = payload.get("templates") or []
                result["templates"] = [
                    str(item.get("id") or item.get("name") or item)
                    for item in templates[:30]
                ]
            elif not result["error"]:
                result["error"] = f"templates HTTP {templates_response.status_code}"
            result["available"] = recipes_response.status_code == 200 and templates_response.status_code == 200
        except Exception as exc:  # source réelle indisponible, jamais de faux prêt
            result["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return result

    profile, workflows, missions, active, studio, llm_probe, memory_stats = await asyncio.gather(
        asyncio.to_thread(MemoryService().get_user_profile, "current"),
        asyncio.to_thread(CHEF.engine.list, 8),
        asyncio.to_thread(AUTONOMY.list, "", 8),
        asyncio.to_thread(CHEF.engine.active_work),
        _studio_context(),
        HUB.probe(),
        asyncio.to_thread(_MEMORY_COG.stats),
    )
    try:
        health = await CHEF.probe()
    except Exception as exc:  # pragma: no cover - garde de disponibilité du portail
        health = {"chef": f"probe error ({type(exc).__name__})"}

    rag: Dict[str, Any] = {}
    try:
        heartbeat = RUNTIME_DIR / "rag_heartbeat.json"
        if heartbeat.exists():
            rag["heartbeat"] = json.loads(heartbeat.read_text(encoding="utf-8"))
        conn = sqlite3.connect(str(Path(__file__).resolve().parent / "rag_index.db"), timeout=3)
        rag["documents"] = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        rag["chunks"] = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        rag["embedded"] = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
        conn.close()
    except Exception as exc:
        rag["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"

    background = dict(BACKGROUND or {})
    inbox = agent_inbox.get_all()
    return JSONResponse(content={
        "ok": True,
        "now": time.time(),
        "health": health,
        "registry": CAPABILITY_REGISTRY.stats(),
        "profile": profile,
        "active_work": active,
        "recent_workflows": workflows,
        "missions": missions,
        "rag": rag,
        "studio": studio,
        "llm": llm_probe,
        "brain": BRAIN.status(),
        "memory": memory_stats,
        "background": {
            "state": background.get("state") or "inconnu",
            "doing": str(background.get("doing") or "")[:240],
            "goal": str(background.get("goal") or "")[:240],
            "stop": bool(background.get("stop")),
            "llm": background.get("llm") or {},
        },
        "inbox_pending": len(inbox),
    })


# --- Registre des capacités opérationnelles ---

# --- Tiers d'outils (P1 petits modèles) : core pour les boucles embarquées,
# contextes à la demande pour l'UI. Le registre complet reste la défaut.
CORE_TOOLS = {
    "mission_create", "mission_status", "mission_list", "task_create", "task_update",
    "plan_update", "plan_get", "memory_write", "memory_search", "web_search",
    "pdf_export", "video_render", "video_faceless", "video_tts", "social_schedule",
    "transcribe", "vision_analyze", "capacity_status", "keys_status", "setup_status", "self_model", "aider_edit",
    "code_write_file", "research_record", "chef_run", "capability_search",
    "workflow_status", "revenue_status", "venture_create", "opportunity_scan",
    "opportunity_add", "proposal_draft", "proposal_list", "revenue_record",
    "venture_review", "blog_status", "blog_post", "video_produce",
    "video_make", "video_cashcow", "module_audit", "env_status", "proof_purge",
    "supervisor_status", "services_status", "paths_check",
    "document_write", "document_revise",
    "book_generate", "book_status", "book_list",
    "obstacle_diagnose", "casebook_search",
    "dyn_tool_list", "dyn_tool_run", "manual_get", "skill_match",
    "browse_extract", "client_loop_status", "source_sync", "proof_list", "quality_check",
}
CONTEXT_TOOLS = {
    "books": set(book_tools.HANDLED),
    "video": {"video_create_project", "video_write_composition", "video_template",
              "video_templates", "video_models", "video_montage", "video_stock",
              "video_media", "video_list_assets", "tts_premium"},
    "document": {"pdf_extract_text", "pdf_merge", "pdf_ocr", "pdf_replace_text", "jina_read",
                 "document_write", "document_revise"},
    "social": {"draft_create", "draft_list", "draft_publish", "draft_submit",
               "social_providers", "social_status", "social_delete_draft"},
    "research": {"deep_research", "taskflow", "research_conflicts"},
    "code": {"code_agent", "code_list_files", "code_read_file", "code_run"},
    "rigor": {"approval_list", "approval_decide", "audit_list", "metric_import",
              "need_register", "playbook_save", "playbook_run", "experiment_open",
              "experiment_record", "experiment_conclude"},
    "llm": {"freellm_status"},
    "memory": {"memory_recent", "memory_compact", "memory_consolidate", "rerank_documents"},
    "missions": {"mission_create", "mission_list", "mission_status", "plan_get",
                 "plan_update", "task_create", "task_update", "experiment_open",
                 "experiment_record", "experiment_conclude", "need_register",
                 "metric_import"},
    "system": {"capacity_status", "keys_status", "freellm_status", "setup_status", "self_model",
               "module_audit", "env_status", "supervisor_status", "services_status",
               "paths_check", "obstacle_diagnose", "casebook_search"},
    "files": {"code_list_files", "code_read_file", "code_write_file", "code_run",
              "aider_edit"},
    "harness": set(harness_tools.HANDLED),
    "audit": {"module_audit", "env_status", "proof_purge"},
    "ops": {"supervisor_status", "services_status", "paths_check", "bench_run"},
    "obstacles": {"obstacle_diagnose", "obstacle_record", "casebook_search", "casebook_stats"},
    "factory": {"dyn_tool_create", "dyn_tool_run", "dyn_tool_list", "dyn_tool_delete",
                "openapi_import", "manual_get", "manual_write", "tool_factory_status"},
    "skills": {"skill_list", "skill_match", "skill_record", "skill_stats"},
    "browse": set(browse_tools.HANDLED),
    "client": set(client_tools.HANDLED),
}


def _tools_flat() -> list:
    flat = [t for group in TOOL_REGISTRY.values() for t in group]
    seen = {str((t.get("function") or {}).get("name") or "") for t in flat}
    for cap in CAPABILITY_REGISTRY.all():
        if cap.kind != "http" or cap.id in seen:
            continue
        flat.append({"type": "function", "function": {
            "name": cap.id, "description": cap.description,
            "parameters": cap.schema or {"type": "object", "properties": {}}}})
    return flat


def tools_for(context: str = "") -> list:
    """Sous-ensemble d'outils par contexte. ''/'all' = registre complet ;
    'agent'/core = ~22 outils max pour les boucles à petit modèle."""
    flat = _tools_flat()
    if not context or context == "all":
        return flat
    if context in ("agent", "core"):
        return [t for t in flat if t["function"]["name"] in CORE_TOOLS]
    names = set(CORE_TOOLS) | set(CONTEXT_TOOLS.get(context, set()))
    return [t for t in flat if t["function"]["name"] in names]


TASK_BASE_TOOLS = {"memory_search", "memory_write", "mission_status", "task_update",
                   "web_search", "capacity_status"}
_TASK_CORE = {
    "books": set(book_tools.HANDLED),
    "video": {"video_render", "video_faceless", "video_tts", "video_create_project",
              "video_write_composition", "video_project_save",
              "video_styles", "video_style_apply", "video_style_change",
              "video_brief", "video_produce", "video_verify", "video_frame",
              "video_pipeline", "video_make", "video_cashcow", "video_revise", "video_recette"},
    "document": {"pdf_export", "pdf_extract_text", "pdf_merge", "pdf_ocr",
                 "pdf_replace_text", "doc_parse", "jina_read",
                 "document_write", "document_revise"},
    "social": {"draft_create", "draft_list", "draft_publish", "draft_submit",
               "social_providers", "social_status", "social_schedule",
               "social_delete_draft"},
    "research": {"deep_research", "taskflow", "web_search", "research_record",
                 "research_conflicts", "jina_read"},
    "code": {"code_agent", "code_list_files", "code_read_file", "code_write_file",
             "code_run", "aider_edit"},
    "rigor": {"approval_list", "approval_decide", "audit_list", "metric_import",
              "need_register", "playbook_save", "playbook_run", "experiment_open",
              "experiment_record", "experiment_conclude"},
    "memory": {"memory_recent", "memory_compact", "memory_consolidate",
               "playbook_save", "playbook_run"},
    "missions": {"mission_create", "mission_list", "mission_status", "plan_get",
                 "plan_update", "task_create", "task_update"},
    "system": {"capacity_status", "keys_status", "freellm_status", "setup_status", "self_model"},
    "files": {"code_list_files", "code_read_file", "code_write_file", "code_run",
              "aider_edit"},
    "harness": {"browser_start", "browser_create_session", "browser_navigate",
                "browser_get_text", "browser_screenshot", "browser_close_session",
                "desktop_status", "desktop_open_session", "desktop_list_windows",
                "desktop_launch", "desktop_element_tree", "desktop_get_element",
                "desktop_set_text", "desktop_click_element", "desktop_observe",
                "desktop_close_window", "desktop_close_session", "harness_status",
                "system_status", "system_workspace", "system_list_files",
                "system_read_file", "system_write_file", "system_run",
                "system_runs", "system_kill"},
    "revenue": {"revenue_status", "venture_create", "profile_set", "profile_get",
                "opportunity_scan", "opportunity_add", "opportunity_list",
                "opportunity_update", "proposal_draft", "proposal_list",
                "proposal_mark_sent", "revenue_record", "revenue_confirm",
                "revenue_report", "venture_review", "blog_status", "blog_post",
                "blog_posts", "env_status", "proof_purge"},
    "audit": {"module_audit", "env_status", "proof_purge"},
    "obstacles": {"obstacle_diagnose", "obstacle_record", "casebook_search", "casebook_stats"},
    "ops": {"supervisor_status", "services_status", "paths_check"},
    "factory": {"dyn_tool_create", "dyn_tool_run", "dyn_tool_list", "openapi_import",
                "manual_get", "manual_write", "tool_factory_status"},
    "skills": {"skill_list", "skill_match", "skill_stats"},
    "browse": set(browse_tools.HANDLED),
}


def tools_for_task(text: str) -> list:
    """Outils réellement utiles à CETTE tâche (petit modèle = moins de bruit).

    Bloc 3 : la présélection passe par ``tool_index`` (FTS5 + embeddings
    multilingues) au lieu des seuls mots-clés. On garde les outils transverses
    et, en cas d'index vide ou d'embeddings absents, on retombe exactement sur
    l'ancien routage par groupes — aucune perte de capacité.
    """
    flat = _tools_flat()
    known = {str((t.get("function") or {}).get("name") or "") for t in flat}
    preselected = _tool_index.select_tools(text, limit=14, base=TASK_BASE_TOOLS)
    names = [n for n in (preselected.get("names") or []) if n in known]
    if not preselected.get("ok") or len(names) <= len(TASK_BASE_TOOLS):
        groups = tool_router.classify(text)
        if not groups:
            return tools_for("agent")
        names = set(TASK_BASE_TOOLS)
        for group in groups:
            names |= set(CONTEXT_TOOLS.get(group, set()))
            names |= _TASK_CORE.get(group, set())
        names = [n for n in names if n in known]
    return [t for t in flat if t["function"]["name"] in set(names)]


@app.get("/tools")
async def list_tools(context: str = "", task: str = "") -> dict:
    """Registre des outils au format OpenAI. ?context=core|video|document|social|
    research|code|rigor|llm|memory|all — filtre par paliers (P1 petits modèles).
    ?task=<demande> expose le routage réel utilisé par l'orchestrateur."""
    if task.strip():
        out = {"tools": tools_for_task(task), "context": "task", "task": task}
        return out
    out = {"tools": tools_for(context), "context": context or "all"}
    if not context:
        out["by_app"] = TOOL_REGISTRY
    return out


@app.post("/tools/run")
async def run_one_tool(request: Request) -> JSONResponse:
    """Exécute UN outil du registre avec des arguments déjà décidés.

    Surface d'exécution du TaskRunner (cerveau à deux niveaux) et de
    l'outillage local : le nom doit exister dans le registre, `chef_run` est
    refusé (récursion), et la réponse est le résultat réel de l'outil — jamais
    une valeur simulée. Les écritures restent protégées par le jeton local.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    if not isinstance(body, dict):
        raise HTTPException(400, "objet JSON attendu")
    name = str(body.get("name") or body.get("tool") or "").strip()
    args = body.get("args") or {}
    if not name:
        raise HTTPException(400, "parametre name requis")
    if name == "chef_run":
        raise HTTPException(400, "chef_run interdit ici (recursion de l'orchestrateur)")
    known = {str((t.get("function") or {}).get("name") or "") for t in _tools_flat()}
    known |= {cap.id for cap in CAPABILITY_REGISTRY.all()}
    if name not in known:
        raise HTTPException(404, f"outil inconnu : {name}")
    if not isinstance(args, dict):
        raise HTTPException(400, "args doit etre un objet JSON")
    # Porte de permissions : une action sensible n'est jamais exécutée sans décision.
    acos = globals().get("ACOS")
    if acos is not None:
        try:
            gate = acos.permissions.gate(name, args, CAPABILITY_REGISTRY.get(name),
                                         dry_run=False)
        except Exception as exc:  # noqa: BLE001 — porte en panne : refus sûr
            gate = {"decision": "requires_approval", "requires_approval": True,
                    "reason": f"porte de permissions indisponible : {exc}"}
        if gate.get("decision") in ("denied", "requires_approval"):
            # Une décision humaine déjà rendue peut autoriser CETTE action
            # précise (même outil, mêmes arguments métier) via son identifiant.
            approved_request = str(body.get("approval_request_id") or "").strip()
            if approved_request and gate.get("decision") == "requires_approval":
                record = acos.permissions.get(approved_request)
                business = {k: v for k, v in args.items()
                            if k != "approval_request_id"}
                compare_now = {k: v for k, v in business.items()
                               if k != "approval_token"}
                stored = {k: v for k, v in (record or {}).get("args", {}).items()
                          if k not in ("approval_token", "approval_request_id")}
                if (record and record.get("status") == "approved"
                        and record.get("tool") == name
                        and json.dumps(stored, sort_keys=True, default=str)
                        == json.dumps(compare_now, sort_keys=True, default=str)):
                    gate = {"decision": "allowed", "risk_level": gate.get("risk_level"),
                            "reason": f"décision humaine approuvée ({approved_request})"}
                    args = business
                    body["args"] = business
            if gate.get("decision") in ("denied", "requires_approval"):
                return JSONResponse(
                    status_code=403,
                    content={"ok": False, "name": name,
                             "error": "action sensible : autorisation requise",
                             "decision": gate.get("decision"),
                             "risk_level": gate.get("risk_level"),
                             "categories": gate.get("categories") or [],
                             "reason": gate.get("reason") or "",
                             "request": gate.get("request") or {},
                             "route": "/permissions/pending"})
    t0 = time.time()
    output = await _execute_tool_func(name, args, caller="tools/run")
    return JSONResponse(content={"ok": not str(output).startswith("Erreur:"),
                                 "name": name, "args": args,
                                 "output": str(output)[:200000],
                                 "seconds": round(time.time() - t0, 2)})


# ---------------------------------------------------------------------------
# HARNESS — Control Plane des moteurs computer-use (browser / desktop)
# ---------------------------------------------------------------------------

@app.get("/harness/status")
def harness_status() -> JSONResponse:
    """État réel agrégé : moteurs, journal, sessions, artefacts."""
    from gateway.harness import runtime as harness_runtime
    return JSONResponse(content=harness_runtime.status())


@app.get("/harness/tools")
def harness_tools_list() -> JSONResponse:
    """Outils Harness exposés au registre unique, groupés par moteur."""
    groups: Dict[str, List[str]] = {}
    for schema in harness_tools.SCHEMAS:
        name = str((schema.get("function") or {}).get("name") or "")
        prefix = name.split("_", 1)[0]
        groups.setdefault(prefix, []).append(name)
    return JSONResponse(content={"count": len(harness_tools.HANDLED),
                                 "groups": groups, "schemas": harness_tools.SCHEMAS})


@app.get("/harness/events")
def harness_events(limit: int = 50, mission_id: str = "", type: str = "") -> JSONResponse:
    from gateway.harness import events as harness_events_mod
    return JSONResponse(content={"events": harness_events_mod.list_events(
        limit=limit, mission_id=mission_id, event_type=type)})


@app.get("/harness/sessions")
def harness_sessions(mission_id: str = "") -> JSONResponse:
    from gateway.harness import runtime as harness_runtime
    return JSONResponse(content={"browser": harness_runtime._browser_status(),
                                 "desktop": harness_runtime._desktop_status(),
                                 "system": harness_runtime._system_status()})


@app.post("/harness/verify")
async def harness_verify_route() -> JSONResponse:
    from gateway.harness import runtime as harness_runtime
    out = await asyncio.to_thread(harness_runtime.execute, "harness_verify", {})
    return JSONResponse(content=json.loads(out))


@app.post("/harness/recover")
async def harness_recover_route(mission_id: str = "") -> JSONResponse:
    from gateway.harness import runtime as harness_runtime
    out = await asyncio.to_thread(harness_runtime.execute, "harness_recover", {},
                                  mission_id, "")
    return JSONResponse(content=json.loads(out))


@app.post("/harness/approve")
async def harness_approve_route(request: Request) -> JSONResponse:
    """Émet un jeton d'approbation humaine pour une action sensible."""
    from gateway.harness import runtime as harness_runtime
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    tool = str((body or {}).get("tool") or "").strip()
    if not tool:
        raise HTTPException(400, "paramètre tool requis")
    # Passe par le runtime : mêmes règles que l'outil harness_approve
    # (décision ACOS préalable obligatoire pour system_run / system_kill).
    out = await asyncio.to_thread(
        harness_runtime.execute, "harness_approve",
        {"tool": tool,
         "args": (body or {}).get("args") or {},
         "mission_id": str((body or {}).get("mission_id") or ""),
         "ttl_seconds": int((body or {}).get("ttl_seconds") or 600),
         "reason": str((body or {}).get("reason") or "approbation humaine"),
         "acos_request_id": str((body or {}).get("acos_request_id") or "")},
        str((body or {}).get("mission_id") or ""), "")
    return JSONResponse(content=json.loads(out))



# ---------------------------------------------------------------------------
# Portail / chef d'orchestre : plan, exécution, suivi, fichiers, intégrations.
# ---------------------------------------------------------------------------

_INTEGRATION_KEYS: Dict[str, Dict[str, str]] = {
    "JINA_API_KEY": {"label": "Jina (lecture, embeddings, rerank)", "group": "Recherche"},
    "LLAMAPARSE_API_KEY": {"label": "LlamaParse (PDF complexes)", "group": "Documents"},
    "NEWSAPI_KEY": {"label": "NewsAPI (actualités)", "group": "Recherche"},
    "ELEVENLABS_API_KEY": {"label": "ElevenLabs (voix premium)", "group": "Média"},
    "MOONDREAM_API_KEY": {"label": "Moondream (vision)", "group": "Média"},
    "OPENWEATHERMAP_API_KEY": {"label": "OpenWeatherMap (météo)", "group": "Données"},
    "GOOGLE_MAPS_KEY": {"label": "Google Maps (lieux)", "group": "Données"},
    "POSTIZ_EMAIL": {"label": "Postiz (compte)", "group": "Réseaux sociaux"},
    "POSTIZ_PASSWORD": {"label": "Postiz (mot de passe)", "group": "Réseaux sociaux"},
    "FREELLM_API_KEY": {"label": "FreeLLMAPI", "group": "Modèles"},
    "GATEWAY_LOCAL_TOKEN": {"label": "Jeton local du portail", "group": "Sécurité"},
}


def _masked_env() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for key, meta in _INTEGRATION_KEYS.items():
        value = os.environ.get(key, "")
        out.append({"key": key, "label": meta["label"], "group": meta["group"],
                    "configured": bool(value), "length": len(value)})
    return out


def _write_env(updates: Dict[str, Any]) -> List[str]:
    """Met à jour .env sans jamais renvoyer ni journaliser les valeurs."""
    unknown = [k for k in updates if k not in _INTEGRATION_KEYS]
    if unknown:
        raise ValueError("clés non autorisées : " + ", ".join(sorted(unknown)))
    path = _ENV_FILE
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    for key, value in updates.items():
        value = "" if value is None else str(value).strip()
        pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
        new_line = f"{key}={value}"
        for i, line in enumerate(lines):
            if pattern.match(line):
                if value:
                    lines[i] = new_line
                else:
                    lines.pop(i)
                break
        else:
            if value:
                lines.append(new_line)
        if value:
            os.environ[key] = value
        else:
            os.environ.pop(key, None)
    tmp = path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return sorted(updates)


def _safe_download_path(raw: str) -> Path:
    root = Path.cwd().resolve()
    p = Path(str(raw or ""))
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    if p != root and root not in p.parents:
        raise ValueError("chemin hors du workspace")
    parts = {part.lower() for part in p.parts}
    if parts & {".git", ".env", "node_modules", "__pycache__"} or p.name.lower() == ".env":
        raise ValueError("fichier protégé")
    if not p.is_file():
        raise ValueError("fichier introuvable")
    if p.stat().st_size > 300 * 1024 * 1024:
        raise ValueError("fichier trop volumineux (>300 Mo)")
    return p


@app.get("/capabilities")
async def capabilities(query: str = "", summary: bool = False) -> JSONResponse:
    """Registre unique : outils locaux, routes HTTP des apps, capacités externes."""
    if query.strip():
        ranked = agent_planner.rank(query, None, agent_planner.detect_action(query), limit=25)
        items = []
        for item in ranked:
            cap = CAPABILITY_REGISTRY.get(item["capability"])
            if cap is not None:
                row = cap.public()
                row["score"] = round(float(item.get("score") or 0), 3)
                items.append(row)
        return JSONResponse(content={"ok": True, "query": query, "capabilities": items})
    payload = CHEF.capabilities()
    if summary:
        payload.pop("capabilities", None)
    return JSONResponse(content=payload)


@app.get("/capabilities/operational")
async def capabilities_operational(category: str = "") -> JSONResponse:
    health = await CHEF.probe()
    return JSONResponse(content={"ok": True, "summary": capability_intel.summary(health),
                                 "capabilities": capability_intel.all_profiles(category, health)})


@app.get("/capabilities/profile/{cap_id}")
async def capability_profile(cap_id: str) -> JSONResponse:
    health = await CHEF.probe()
    data = capability_intel.profile(cap_id, health)
    # Add user profile preference integration
    mem = MemoryService()
    user_profile = mem.get_user_profile("current")
    # Attacher les préférences utilisateur au profil capacité
    if user_profile and user_profile.get("preferred_voice"):
        data["user_preferred_voice"] = user_profile["preferred_voice"]
    if user_profile and user_profile.get("preferred_format"):
        data["user_preferred_format"] = user_profile["preferred_format"]
    return JSONResponse(content=data, status_code=200 if data.get("ok") else 404)


@app.get("/capabilities/route")
async def capabilities_route(q: str, limit: int = 10) -> JSONResponse:
    health = await CHEF.probe()
    return JSONResponse(content={"ok": True, "query": q,
                                 "matches": capability_intel.route(q, limit, health)})


@app.get("/api/tools/health")
async def tools_health() -> JSONResponse:
    """Santé opérationnelle de toutes les capacités du registre."""
    health = await CHEF.probe()
    summary = capability_intel.summary(health)
    return JSONResponse(content={"ok": True, "summary": summary,
                                "total": summary["total"]})




@app.get("/api/user/budget/status")
async def user_budget_status(user_id: str = "current") -> JSONResponse:
    """Retourner l'état budgétaire actuel de l'utilisateur."""
    from gateway.agent.memory import MemoryService
    status = get_user_budget_status(user_id)
    return JSONResponse(content={"ok": True, "budget": status})


@app.post("/api/user/budget/reset")
async def user_budget_reset(request: Request) -> JSONResponse:
    """Réinitialiser le budget de l'utilisateur (admin seulement)."""
    body = await _request_json(request)
    user_id = body.get("user_id", "current") if body else "current"
    # Forcer reset
    if user_id in _USER_BUDGETS:
        _USER_BUDGETS[user_id]["tokens_consumed"] = 0
        _USER_BUDGETS[user_id]["alerts_sent"] = {"warning": False, "critical": False, "blocked": False}
    return JSONResponse(content={"ok": True, "user_id": user_id, "reset": True})


@app.get("/api/jobs/metrics")
async def jobs_metrics(limit: int = 100) -> JSONResponse:
    """Retourne les métriques de coût pour les jobs récents."""
    with _db_session() as conn:
        # Les tokens et la duree sont journalises par requete dans request_logs.
        # La table jobs ne contient que l etat/progression : la requete
        # precedente demandait des colonnes inexistantes (500).
        rows = conn.execute(
            "SELECT id, app_name, priority, wait_time, duration, tokens_in, tokens_out, created "
            "FROM request_logs ORDER BY created DESC LIMIT ?", (max(1, min(1000, int(limit))),)).fetchall()
        metrics = []
        for row in rows:
            metrics.append({
                "id": row["id"],
                "status": "logged",
                "priority": row["priority"],
                "wait_time": round(float(row["wait_time"] or 0), 2),
                "tokens_in": row["tokens_in"] or 0,
                "tokens_out": row["tokens_out"] or 0,
                "duration": round(float(row["duration"] or 0), 2),
                "created": row["created"],
                "app_name": row["app_name"] or "unknown"
            })
        # Calculer les totaux
        total_tokens_in = sum(m["tokens_in"] for m in metrics)
        total_tokens_out = sum(m["tokens_out"] for m in metrics)
        total_duration = sum(m["duration"] for m in metrics)
    return JSONResponse(content={"ok": True, "metrics": metrics,
                                "summary": {
                                    "total_jobs": len(metrics),
                                    "total_tokens_in": total_tokens_in,
                                    "total_tokens_out": total_tokens_out,
                                    "total_duration_seconds": round(total_duration, 1)
                                }})


@app.get("/api/capabilities/search")
async def capabilities_search(query: str, limit: int = 20) -> JSONResponse:
    """Recherche dans les capacités avec filtrage par profil utilisateur.
    
    Retourne ce que l'utilisateur peut faire MAINTENANT avec ses préférences.
    """
    from gateway.agent.planner import detect_action, rank
    from gateway.agent.memory import MemoryService
    
    # Obtenir le profil utilisateur actif
    profile = MemoryService().get_user_profile("current")
    
    # Construire le message de suggestions basées sur le profil
    suggestions = []
    if profile.get("preferred_voice"):
        suggestions.append(
            f"✨ Vous préférez la voix {profile['preferred_voice']} "
            f"({'9:16' if profile.get('preferred_format') == '9:16' else '16:9' if profile.get('preferred_format') == '16:9' else ''})"
        )
    if profile.get("preferred_format"):
        suggestions.append(
            f"📐 Format favori : {profile['preferred_format']}"
        )
    if profile.get("auto_publish"):
        suggestions.append(
            "🤖 Publication automatique activée - vos vidéos seront publiées sans demande"
        )
    
    # Effectuer la recherche dans le registre
    text = str(query or "")
    ranked = rank(text, None, detect_action(text), limit=max(1, min(50, int(limit))))
    
    items = []
    health = await CHEF.probe()
    for item in ranked:
        cap = CAPABILITY_REGISTRY.get(item.get("capability"))
        if cap is None:
            continue
        
        # Obtenir le statut de santé (une seule sonde pour toute la requête)
        state, missing = capability_intel._status(cap, health)
        
        # Calculer le score pondéré par les préférences utilisateur
        preference_weight = 1.0
        user_voice = profile.get("preferred_voice")
        user_format = profile.get("preferred_format")
        
        # Bonus si la capacité correspond aux préférences
        if user_voice and cap.category == "audio":
            # Vérifier si la voix préférée est dans les termes de sélection
            selection_terms = cap.selection_terms or ""
            if user_voice.lower() in selection_terms.lower():
                preference_weight = 1.3
            else:
                preference_weight = 1.1
        
        if user_format and cap.category == "video":
            # Bonus pour format vidéo préféré
            if "9:16" in user_format and "9:16" in (cap.selection_terms or ""):
                preference_weight = max(preference_weight, 1.25)
            elif "16:9" in user_format and "16:9" in (cap.selection_terms or ""):
                preference_weight = max(preference_weight, 1.25)
        
        row = cap.public(available=state == "ready")
        row["score"] = round(float(item.get("score") or 0) * preference_weight, 3)
        row["user_preference_weight"] = preference_weight
        row["status"] = state
        row["missing"] = missing
        items.append(row)
    
    # Trier par score pondéré
    items.sort(key=lambda x: x.get("score", 0), reverse=True)
    
    # Limiter le résultat à ce qui est réellement utile avec le profil
    limited_items = items[:limit]
    
    return JSONResponse(content={
        "ok": True, 
        "query": query, 
        "capabilities": limited_items,
        "profile_suggestions": suggestions,
        "active_profile": {
            "voice": profile.get("preferred_voice"),
            "format": profile.get("preferred_format"),
            "auto_publish": profile.get("auto_publish", False)
        }
    })


@app.post("/chef/plan")
async def chef_plan(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    try:
        plan = await asyncio.to_thread(CHEF.plan, str(body.get("message") or ""),
                                       body.get("files") or [], body.get("options") or {})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(content={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                            status_code=400)
    return JSONResponse(content={"ok": True, "plan": plan})


@app.post("/chef/run")
@app.post("/chef/prepare")
async def chef_run(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    message = str(body.get("message") or body.get("prompt") or "").strip()
    files = body.get("files") or []
    if isinstance(files, str):
        files = [files]
    if not message and not files:
        return JSONResponse(content={"ok": False, "error": "demande vide"}, status_code=400)
    prepare_only = request.url.path == "/chef/prepare"
    options = body.get("options") if isinstance(body.get("options"), dict) else {}
    options = dict(options)
    request_id = str(request.headers.get("X-Request-ID") or "").strip()
    if request_id and not options.get("request_id"):
        options["request_id"] = request_id
    if not options.get("trace_id"):
        options["trace_id"] = request_id or ""
    try:
        if body.get("wait") and not prepare_only:
            result = await CHEF.run(message, files, options,
                                    timeout=float(body.get("timeout") or 120.0),
                                    force=bool(body.get("force")))
            return JSONResponse(content=result)
        result = await CHEF.start(message, files, options,
                                  force=bool(body.get("force")),
                                  prepare_only=prepare_only)
        return JSONResponse(content=result)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(content={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                            status_code=500)


@app.get("/chef/health")
async def chef_health() -> JSONResponse:
    health = await CHEF.probe()
    return JSONResponse(content={"ok": True, "services": health,
                                 "registry": CAPABILITY_REGISTRY.stats()})


# ---------------------------------------------------------------------------
# Cerveau à deux niveaux : brief (modèle fort) -> plan validé -> exécution
# ---------------------------------------------------------------------------

@app.get("/brain/status")
async def brain_status() -> JSONResponse:
    """Mode qualité, chaînes de modèles, disponibilité et mémoire de plans."""
    return JSONResponse(content=BRAIN.status())


@app.post("/brain/quality")
async def brain_quality(request: Request) -> JSONResponse:
    """Change le mode qualité par défaut : rapide | equilibre | max."""
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    mode = BRAIN.set_quality(body.get("mode"))
    return JSONResponse(content={"ok": True, "quality": mode,
                                 "modes": ["rapide", "equilibre", "max"]})


@app.post("/brain/understand")
async def brain_understand(request: Request) -> JSONResponse:
    """Brief seul : « ce que j'ai compris », sans plan ni exécution."""
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    message = str(body.get("message") or "").strip()
    files = body.get("files") or []
    if isinstance(files, str):
        files = [files]
    result = await BRAIN.understand(message, files, str(body.get("mode") or ""),
                                    str(body.get("context") or ""))
    return JSONResponse(content=result.public(),
                        status_code=200 if result.ok else 422)


@app.post("/brain/plan")
async def brain_plan(request: Request) -> JSONResponse:
    """Brief + plan validé par le code, sans exécution."""
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    message = str(body.get("message") or "").strip()
    files = body.get("files") or []
    if isinstance(files, str):
        files = [files]
    result = await BRAIN.plan(message, files, str(body.get("mode") or ""),
                              str(body.get("context") or ""))
    return JSONResponse(content=result.public(),
                        status_code=200 if result.ok else 422)


@app.post("/brain/run")
async def brain_run(request: Request) -> JSONResponse:
    """Pipeline complet : comprendre, planifier, exécuter une tâche à la fois."""
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    message = str(body.get("message") or body.get("prompt") or "").strip()
    files = body.get("files") or []
    if isinstance(files, str):
        files = [files]
    result = await BRAIN.handle(
        message, files, str(body.get("mode") or ""),
        str(body.get("context") or ""),
        execute=bool(body.get("execute", True)), plan_only=True)
    code = 200 if result.ok else (422 if result.status in ("question", "failed") else 500)
    return JSONResponse(content=result.public(), status_code=code)


# ---------------------------------------------------------------------------
# ACOS : world model, découverte, mémoire cognitive, compétences, récupération,
# raisonnement, équipe, initiative, qualité et permissions.
# ---------------------------------------------------------------------------

def _acos_error(exc: Exception, status: int = 422) -> JSONResponse:
    return JSONResponse(content={"ok": False,
                                 "error": f"{type(exc).__name__}: {exc}"},
                        status_code=status)


@app.get("/acos/status")
async def acos_status() -> JSONResponse:
    return JSONResponse(content=ACOS.status())


@app.get("/acos/modules")
async def acos_modules() -> JSONResponse:
    return JSONResponse(content=ACOS.modules_status())


@app.post("/acos/refresh")
async def acos_refresh(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        report = await asyncio.to_thread(
            ACOS.refresh,
            probe_services=bool(body.get("probe_services", True)),
            tick=bool(body.get("tick", True)))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content={"ok": True, **report})


# ---------------------------------------------------------------- world model

@app.get("/world/status")
async def world_status() -> JSONResponse:
    try:
        return JSONResponse(content={"ok": True, **ACOS.world.status()})
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)


@app.post("/world/refresh")
async def world_refresh(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        report = await asyncio.to_thread(
            ACOS.world.refresh,
            probe_services=bool(body.get("probe_services", True)),
            probe_apps=bool(body.get("probe_apps", False)))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content={"ok": True, **report})


@app.get("/world/entities")
async def world_entities(kind: str = "", q: str = "", status: str = "",
                         verification: str = "", limit: int = 100) -> JSONResponse:
    try:
        items = ACOS.world.find(kind=kind, q=q, status=status,
                                verification=verification, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content={"ok": True, "count": len(items), "entities": items})


@app.get("/world/entities/{entity_id:path}")
async def world_entity(entity_id: str) -> JSONResponse:
    item = ACOS.world.entity(entity_id)
    if not item:
        return JSONResponse(content={"ok": False, "error": "entité inconnue"},
                            status_code=404)
    return JSONResponse(content={"ok": True, "entity": item})


@app.get("/world/events")
async def world_events(limit: int = 50) -> JSONResponse:
    return JSONResponse(content={"ok": True, "events": ACOS.world.events(limit=limit)})


# ----------------------------------------------------------------- découverte

@app.get("/discovery/candidates")
async def discovery_candidates(limit: int = 50) -> JSONResponse:
    items = ACOS.world.find(kind="integration_candidate", limit=limit)
    return JSONResponse(content={"ok": True, "count": len(items), "candidates": items})


@app.post("/discovery/scan")
async def discovery_scan(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = await asyncio.to_thread(ACOS.discovery.scan,
                                         need=str(body.get("need") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content=result)


@app.post("/discovery/propose")
async def discovery_propose(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    need = str(body.get("need") or "").strip()
    if not need:
        return JSONResponse(content={"ok": False, "error": "besoin obligatoire"},
                            status_code=400)
    try:
        result = ACOS.discovery.propose(need, limit=int(body.get("limit") or 8))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.post("/discovery/{candidate_id:path}/prepare")
async def discovery_prepare(candidate_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = await asyncio.to_thread(
            ACOS.discovery.prepare, candidate_id,
            confirm=bool(body.get("confirm", False)))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


# ------------------------------------------------------------ mémoire cognitive

@app.get("/cogmem/stats")
async def cogmem_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.memory.stats())


@app.post("/cogmem/remember")
async def cogmem_remember(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = await asyncio.to_thread(
            ACOS.memory.remember,
            str(body.get("layer") or ""), str(body.get("text") or ""),
            source=str(body.get("source") or ""),
            provenance=str(body.get("provenance") or ""),
            confidence=float(body.get("confidence") or 0.5),
            verified=bool(body.get("verified", False)),
            mission_id=str(body.get("mission_id") or ""),
            tags=body.get("tags") or [], key=str(body.get("key") or ""),
            due=float(body.get("due") or 0))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content={"ok": True, "memory": result})


@app.post("/cogmem/recall")
async def cogmem_recall(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = await asyncio.to_thread(
            ACOS.memory.recall,
            str(body.get("query") or ""), layers=body.get("layers"),
            limit=int(body.get("limit") or 8),
            mission_id=str(body.get("mission_id") or ""),
            use_embeddings=bool(body.get("use_embeddings", True)))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content={"ok": True, **result})


@app.get("/cogmem/conflicts")
async def cogmem_conflicts(status: str = "open") -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "conflicts": ACOS.memory.contradictions(status=status)})


@app.post("/cogmem/conflicts/{conflict_id}/resolve")
async def cogmem_resolve(conflict_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.memory.resolve_conflict(conflict_id,
                                              keep=str(body.get("keep") or "new"))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.get("/cogmem/{mem_id}/history")
async def cogmem_history(mem_id: str) -> JSONResponse:
    try:
        result = ACOS.memory.history(mem_id)
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 404)
    return JSONResponse(content={"ok": True, **result})


@app.post("/cogmem/consolidate")
async def cogmem_consolidate() -> JSONResponse:
    try:
        result = await asyncio.to_thread(ACOS.memory.consolidate)
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content={"ok": True, **result})


@app.post("/cogmem/link")
async def cogmem_link(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.memory.link(str(body.get("src") or ""), str(body.get("dst") or ""),
                                 kind=str(body.get("kind") or "related"),
                                 weight=float(body.get("weight") or 0.5))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


# ------------------------------------------------------------------ compétences

@app.get("/skills")
async def skills_list(maturity: str = "", domain: str = "", status: str = "",
                      limit: int = 200) -> JSONResponse:
    items = ACOS.skills.list(maturity=maturity, domain=domain, status=status,
                             limit=limit)
    return JSONResponse(content={"ok": True, "count": len(items), "skills": items})


@app.get("/skills/stats")
async def skills_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.skills.stats())


@app.post("/skills/match")
async def skills_match(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.skills.match(str(body.get("objective") or ""),
                                   limit=int(body.get("limit") or 5))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content={"ok": True, **result})


@app.get("/skills/{skill_id}")
async def skills_get(skill_id: str) -> JSONResponse:
    item = ACOS.skills.get(skill_id)
    if not item:
        return JSONResponse(content={"ok": False, "error": "compétence inconnue"},
                            status_code=404)
    return JSONResponse(content={"ok": True, "skill": item})


@app.get("/skills/{skill_id}/versions")
async def skills_versions(skill_id: str) -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "versions": ACOS.skills.versions(skill_id)})


@app.get("/skills/{skill_id}/runs")
async def skills_runs(skill_id: str, limit: int = 50) -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "runs": ACOS.skills.runs(skill_id, limit=limit)})


@app.post("/skills/{skill_id}/promote")
async def skills_promote(skill_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.skills.promote(skill_id, str(body.get("reason") or "validation humaine"))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.post("/skills/{skill_id}/disable")
async def skills_disable(skill_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.skills.disable(skill_id, str(body.get("reason") or "désactivation"))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.post("/skills/{skill_id}/revert")
async def skills_revert(skill_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.skills.revert(skill_id, int(body.get("version") or 1),
                                    str(body.get("reason") or "réversion manuelle"))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.post("/skills/{skill_id}/run")
async def skills_record_run(skill_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.skills.record_run(
            skill_id, success=bool(body.get("success", False)),
            score=float(body.get("score") or 0), error=str(body.get("error") or ""),
            seconds=float(body.get("seconds") or 0),
            mission_id=str(body.get("mission_id") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content={"ok": True, "skill": result})


# ------------------------------------------------------------------ récupération

@app.get("/recovery/stats")
async def recovery_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.recovery.stats())


@app.get("/recovery/history")
async def recovery_history(signature: str = "", limit: int = 50) -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "cases": ACOS.recovery.history(signature, limit=limit)})


@app.post("/recovery/diagnose")
async def recovery_diagnose(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.recovery.diagnose(str(body.get("tool") or ""),
                                        body.get("args") or {},
                                        str(body.get("error") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content={"ok": True, "diagnosis": result})


@app.post("/recovery/plan")
async def recovery_plan(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.recovery.plan(
            str(body.get("tool") or ""), body.get("args") or {},
            str(body.get("error") or ""), goal=str(body.get("goal") or ""),
            start_level=int(body.get("start_level") or 1))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.post("/recovery/record")
async def recovery_record(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.recovery.record(
            str(body.get("tool") or ""), str(body.get("error") or ""),
            int(body.get("level") or 1), body.get("fix") or {},
            bool(body.get("resolved", False)),
            category=str(body.get("category") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


# ------------------------------------------------------------------ raisonnement

@app.get("/reason/modes")
async def reason_modes() -> JSONResponse:
    return JSONResponse(content=ACOS.reasoning.catalog())


@app.post("/reason")
async def reason_run(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    question = str(body.get("question") or "").strip()
    if not question:
        return JSONResponse(content={"ok": False, "error": "question obligatoire"},
                            status_code=400)
    try:
        result = await ACOS.reason(
            question, context=str(body.get("context") or ""),
            mode=str(body.get("mode") or "auto"),
            max_calls=int(body["max_calls"]) if body.get("max_calls") else None)
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content=result, status_code=200 if result.get("ok") else 502)


# ------------------------------------------------------------------------ équipe

@app.get("/team")
async def team_list(limit: int = 30) -> JSONResponse:
    return JSONResponse(content={"ok": True, "runs": ACOS.team.list(limit=limit)})


@app.get("/team/stats")
async def team_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.team.stats())


@app.get("/team/{team_id}")
async def team_get(team_id: str) -> JSONResponse:
    item = ACOS.team.get(team_id)
    if not item:
        return JSONResponse(content={"ok": False, "error": "équipe inconnue"},
                            status_code=404)
    return JSONResponse(content={"ok": True, "team": item,
                                 "messages": ACOS.team.messages(team_id)})


@app.post("/team")
async def team_run(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    objective = str(body.get("objective") or body.get("message") or "").strip()
    if not objective:
        return JSONResponse(content={"ok": False, "error": "objectif obligatoire"},
                            status_code=400)
    try:
        result = await ACOS.consult(
            objective, context=str(body.get("context") or ""),
            max_calls=int(body.get("max_calls") or 10))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content=result, status_code=200 if result.get("ok") else 502)


# --------------------------------------------------------------------- initiative

@app.get("/initiative")
async def initiative_list(status: str = "open", limit: int = 50) -> JSONResponse:
    items = ACOS.initiative.list(status=status, limit=limit)
    return JSONResponse(content={"ok": True, "count": len(items), "items": items})


@app.get("/initiative/stats")
async def initiative_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.initiative.stats())


@app.post("/initiative/tick")
async def initiative_tick() -> JSONResponse:
    try:
        result = ACOS.initiative.tick()
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc, 500)
    return JSONResponse(content=result)


@app.post("/initiative/{item_id}/accept")
async def initiative_accept(item_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.initiative.resolve(item_id, "accepted",
                                         note=str(body.get("note") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.post("/initiative/{item_id}/dismiss")
async def initiative_dismiss(item_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.initiative.resolve(item_id, "dismissed",
                                         note=str(body.get("note") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


# ------------------------------------------------------------------------ qualité

@app.get("/quality/stats")
async def quality_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.quality.stats())


@app.get("/quality/history")
async def quality_history(limit: int = 50) -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "runs": ACOS.quality.history(limit=limit)})


@app.post("/quality/evaluate")
async def quality_evaluate(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.quality.evaluate(
            str(body.get("request") or ""), text=str(body.get("text") or ""),
            tasks=body.get("tasks") or [], artifacts=body.get("artifacts") or [],
            budget=body.get("budget") or {}, calls=int(body.get("calls") or 0),
            seconds=float(body.get("seconds") or 0))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


# -------------------------------------------------------------------- permissions

@app.get("/permissions/pending")
async def permissions_pending(limit: int = 50) -> JSONResponse:
    items = ACOS.permissions.pending(limit=limit)
    return JSONResponse(content={"ok": True, "count": len(items), "requests": items})


@app.get("/permissions/history")
async def permissions_history(limit: int = 100) -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "requests": ACOS.permissions.history(limit=limit)})


@app.get("/permissions/stats")
async def permissions_stats() -> JSONResponse:
    return JSONResponse(content=ACOS.permissions.stats())


@app.post("/permissions/check")
async def permissions_check(request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    name = str(body.get("tool") or body.get("name") or "").strip()
    if not name:
        return JSONResponse(content={"ok": False, "error": "outil obligatoire"},
                            status_code=400)
    result = ACOS.permissions.gate(name, body.get("args") or {},
                                   CAPABILITY_REGISTRY.get(name),
                                   dry_run=bool(body.get("dry_run", True)))
    return JSONResponse(content=result)


@app.post("/permissions/{request_id}/decide")
async def permissions_decide(request_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    body = body if isinstance(body, dict) else {}
    try:
        result = ACOS.permissions.decide(
            request_id, bool(body.get("approved", False)),
            by=str(body.get("by") or "humain"),
            note=str(body.get("note") or ""))
    except Exception as exc:  # noqa: BLE001
        return _acos_error(exc)
    return JSONResponse(content=result)


@app.get("/chef/jobs")
async def chef_jobs(limit: int = 30) -> JSONResponse:
    return JSONResponse(content=CHEF.history(limit=limit))

@app.get("/chef/jobs/{wf_id}")
async def chef_job(wf_id: str, answer: bool = True, summary: bool = False) -> JSONResponse:
    data = await CHEF.status(wf_id, with_answer=answer, summary=summary)
    if data.get("ok"):
        data["live"] = CHEF.engine.live_steps(wf_id)
        valid = []
        for artifact in data.get("artifacts") or []:
            try:
                valid.append(str(_safe_download_path(artifact)))
            except (ValueError, OSError):
                continue
        data["artifacts"] = valid
    return JSONResponse(content=data, status_code=200 if data.get("ok") else 404)


@app.get("/chef/jobs/{wf_id}/events")
async def chef_job_events(wf_id: str, after: int = 0) -> JSONResponse:
    return JSONResponse(content=CHEF.events(wf_id, after=after))


@app.get("/chef/jobs/{wf_id}/watch")
async def chef_job_watch(wf_id: str, request: Request) -> Response:
    initial = await asyncio.to_thread(CHEF.engine.watch_state, wf_id)
    if initial is None:
        return JSONResponse({"ok": False, "error": "workflow introuvable"}, status_code=404)

    async def changes():
        yield "retry: 2000\n\n"
        previous = None
        current = initial
        last_ping = time.monotonic()
        while current is not None and not await request.is_disconnected():
            if current != previous:
                yield f"event: change\ndata: {json.dumps(current)}\n\n"
                previous = current
            if current["status"] not in ("pending", "running"):
                return
            if time.monotonic() - last_ping >= 12:
                yield "event: heartbeat\ndata: {}\n\n"
                last_ping = time.monotonic()
            await asyncio.sleep(0.65)
            current = await asyncio.to_thread(CHEF.engine.watch_state, wf_id)

    return StreamingResponse(changes(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/chef/jobs/{wf_id}/launch")
async def chef_job_launch(wf_id: str) -> JSONResponse:
    result = CHEF.engine.launch_draft(wf_id)
    return JSONResponse(result, status_code=200 if result.get("ok") else 409)


@app.post("/chef/jobs/{wf_id}/cancel")
async def chef_job_cancel(wf_id: str) -> JSONResponse:
    return JSONResponse(content=await CHEF.cancel(wf_id))


@app.post("/chef/jobs/{wf_id}/resume")
async def chef_job_resume(wf_id: str) -> JSONResponse:
    return JSONResponse(content=CHEF.resume(wf_id))


# ---------------------------------------------------------------------------
# Missions autonomes persistantes (contrôleur : plan -> outils -> évaluation)
# ---------------------------------------------------------------------------

@app.post("/autonomy/missions")
async def autonomy_create(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    objective = str(body.get("objective") or body.get("goal") or body.get("message") or "").strip()
    if not objective:
        return JSONResponse(content={"ok": False, "error": "objectif obligatoire"},
                            status_code=400)
    files = body.get("files") or []
    if isinstance(files, str):
        files = [files]
    acceptance = body.get("acceptance") or []
    if isinstance(acceptance, str):
        acceptance = [acceptance]
    try:
        result = await asyncio.to_thread(
            AUTONOMY.create, objective,
            name=str(body.get("name") or ""), files=files,
            acceptance=acceptance, constraints=str(body.get("constraints") or ""),
            budgets=body.get("budgets") if isinstance(body.get("budgets"), dict) else None,
            max_cycles=int(body.get("max_cycles") or 200),
            max_hours=float(body.get("max_hours") or 24))
        if body.get("start") is not False and result.get("ok"):
            run_id = ((result.get("run") or {}).get("id") or "")
            if run_id and (result.get("run") or {}).get("status") == "active":
                result = await AUTONOMY.tick(run_id, force=True)
        return JSONResponse(content=result)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(content={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                            status_code=500)


@app.get("/autonomy/missions")
async def autonomy_list(status: str = "", limit: int = 50) -> JSONResponse:
    return JSONResponse(content={"ok": True, "runs": await asyncio.to_thread(
        AUTONOMY.list, status, limit)})


@app.get("/autonomy/missions/{run_id}")
async def autonomy_status(run_id: str) -> JSONResponse:
    data = await asyncio.to_thread(AUTONOMY.status, run_id)
    return JSONResponse(content=data, status_code=200 if data.get("ok") else 404)


@app.get("/autonomy/missions/{run_id}/events")
async def autonomy_events(run_id: str, after: int = 0, limit: int = 200) -> JSONResponse:
    return JSONResponse(content={"ok": True, "events": await asyncio.to_thread(
        AUTONOMY.events, run_id, after, limit)})


@app.get("/autonomy/missions/{run_id}/answer")
async def autonomy_answer(run_id: str) -> JSONResponse:
    return JSONResponse(content={"ok": True, "answer": await asyncio.to_thread(
        AUTONOMY.answer, run_id)})


@app.post("/autonomy/missions/{run_id}/tick")
async def autonomy_tick(run_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    return JSONResponse(content=await AUTONOMY.tick(
        run_id, force=bool((body or {}).get("force"))))


@app.post("/autonomy/missions/{run_id}/pause")
async def autonomy_pause(run_id: str) -> JSONResponse:
    return JSONResponse(content=await asyncio.to_thread(AUTONOMY.pause, run_id))


@app.post("/autonomy/missions/{run_id}/resume")
async def autonomy_resume(run_id: str) -> JSONResponse:
    return JSONResponse(content=await asyncio.to_thread(AUTONOMY.resume, run_id))


@app.post("/autonomy/missions/{run_id}/cancel")
async def autonomy_cancel(run_id: str) -> JSONResponse:
    return JSONResponse(content=await asyncio.to_thread(AUTONOMY.cancel, run_id))


@app.get("/autonomy/skills")
async def autonomy_skills(maturity: str = "") -> JSONResponse:
    return JSONResponse(content={"ok": True, "skills": await asyncio.to_thread(
        AUTONOMY.skills.list, maturity)})


@app.post("/software/missions")
async def software_mission(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    objective = str(body.get("objective") or body.get("goal") or body.get("message") or "").strip()
    if not objective:
        return JSONResponse(content={"ok": False, "error": "objectif obligatoire"},
                            status_code=400)
    acceptance = body.get("acceptance") or []
    if isinstance(acceptance, str):
        acceptance = [acceptance]
    try:
        result = await SOFTWARE_DIRECTOR.run(
            objective, name=str(body.get("name") or ""),
            language=str(body.get("language") or "fr"),
            timeout=float(body.get("timeout") or 1200),
            acceptance=acceptance)
        return JSONResponse(content=result, status_code=200 if result.get("ok") else 500)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(content={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                            status_code=500)


@app.post("/video/produce")
async def video_produce(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    brief = str(body.get("brief") or body.get("topic") or body.get("message") or "").strip()
    script = str(body.get("script") or "").strip()
    if not brief and not script:
        return JSONResponse(content={"ok": False, "error": "brief ou script obligatoire"},
                            status_code=400)
    try:
        result = await VIDEO_DIRECTOR.produce(
            brief, script=script, style=str(body.get("style") or ""),
            fmt=str(body.get("format") or body.get("fmt") or "vertical"),
            language=str(body.get("language") or "fr"),
            voice_id=str(body.get("voice_id") or ""),
            scenes_n=int(body.get("scenes") or 6),
            media=str(body.get("media") or "photo"),
            render=body.get("render") is not False,
            title=str(body.get("title") or ""))
        return JSONResponse(content=result, status_code=200 if result.get("ok") else 500)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(content={"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                            status_code=500)


@app.post("/video/v2")
async def video_v2_route(request: Request) -> JSONResponse:
    """Point d'entrée unique : le pipeline v2 du studio (recettes).

    Le message brut est transmis tel quel. Le MP4 renvoyé existe réellement sur
    disque ; les contrôles (durée ffprobe, audio, ASR, cadres noirs) viennent du
    studio, ils ne sont pas recalculés ici.
    """
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    result = await _run_video_v2(body)
    return JSONResponse(content=result, status_code=200 if result.get("ok") else 500)


@app.post("/video/pipeline")
async def video_pipeline_route(request: Request) -> JSONResponse:
    """Pipeline « thème → vidéo » du studio (script, voix, stock, montage, MP4).

    `action=plan` renvoie le script/les scènes sans rendu ; `action=run` attend le
    MP4 réel. La publication YouTube n a lieu que si `publish` vaut true.
    """
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    result = await _run_video_pipeline(body)
    return JSONResponse(content=result, status_code=200 if result.get("ok") else 500)


@app.post("/uploads")
async def uploads(request: Request) -> JSONResponse:
    """Téléversement multi-fichiers, borné et nommé sans collision."""
    uploads_dir = (Path.cwd() / "shared" / "uploads").resolve()
    uploads_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = 200 * 1024 * 1024
    saved: List[Dict[str, Any]] = []
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        body = await _request_json(request)
        for raw in (body.get("files") or []) if isinstance(body, dict) else []:
            p = Path(str(raw))
            if p.is_file():
                saved.append({"name": p.name, "path": str(p.resolve()),
                              "size": p.stat().st_size})
        return JSONResponse(content={"ok": bool(saved), "files": saved,
                                     "error": "" if saved else "aucun fichier local valide"})
    try:
        form = await request.form()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(content={"ok": False, "error": f"formulaire invalide: {exc}"},
                            status_code=400)
    for _, item in form.multi_items():
        filename = getattr(item, "filename", None)
        if not filename:
            continue
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(filename)).name)[:120] or "fichier"
        dest = uploads_dir / f"{int(time.time())}_{uuid.uuid4().hex[:8]}_{safe}"
        size = 0
        try:
            with dest.open("wb") as fh:
                while True:
                    chunk = await item.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError("fichier trop volumineux (>200 Mo)")
                    fh.write(chunk)
        except Exception as exc:  # noqa: BLE001
            try:
                dest.unlink(missing_ok=True)
            except Exception:
                pass
            return JSONResponse(content={"ok": False, "error": f"{safe}: {exc}"},
                                status_code=413)
        saved.append({"name": safe, "path": str(dest), "size": size})
    return JSONResponse(content={"ok": bool(saved), "files": saved,
                                 "error": "" if saved else "aucun fichier reçu"})


@app.get("/files/list")
async def files_list(path: str = "") -> JSONResponse:
    root = (Path.cwd() / "shared").resolve()
    target = (root / path).resolve() if path else root
    if target != root and root not in target.parents:
        return JSONResponse(content={"ok": False, "error": "chemin hors de shared/"}, status_code=400)
    if not target.exists():
        return JSONResponse(content={"ok": False, "error": "dossier introuvable"}, status_code=404)
    if target.is_file():
        return JSONResponse(content={"ok": True, "files": [{
            "name": target.name, "path": str(target), "size": target.stat().st_size,
            "mtime": target.stat().st_mtime, "is_dir": False}]})
    items = []
    for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:400]:
        try:
            items.append({"name": child.name, "path": str(child),
                          "size": child.stat().st_size if child.is_file() else 0,
                          "mtime": child.stat().st_mtime, "is_dir": child.is_dir()})
        except OSError:
            continue
    return JSONResponse(content={"ok": True, "path": str(target), "files": items})


@app.get("/files/download")
async def files_download(path: str) -> Response:
    try:
        target = _safe_download_path(path)
    except ValueError as exc:
        status = 404 if "introuvable" in str(exc) else 400
        return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=status)
    return FileResponse(target, filename=target.name)


@app.get("/files/preview")
async def files_preview(path: str) -> Response:
    try:
        target = _safe_download_path(path)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    formats = {".mp4": "video/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav",
               ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp"}
    media_type = formats.get(target.suffix.lower())
    if not media_type:
        return JSONResponse({"ok": False, "error": "aperçu indisponible"}, status_code=415)
    return FileResponse(target, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})


@app.get("/integrations")
async def integrations() -> JSONResponse:
    return JSONResponse(content={"ok": True, "keys": _masked_env(),
                                 "env_file": str(_ENV_FILE),
                                 "env_file_exists": _ENV_FILE.exists()})


@app.post("/integrations")
async def integrations_update(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    updates = body.get("updates")
    if not isinstance(updates, dict) or not updates:
        return JSONResponse(content={"ok": False, "error": "updates requis"},
                            status_code=400)
    try:
        changed = _write_env(updates)
    except ValueError as exc:
        return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=400)
    except OSError as exc:
        return JSONResponse(content={"ok": False, "error": f"écriture .env: {exc}"},
                            status_code=500)
    restart = [k for k in changed if k.startswith("POSTIZ_") or k == "GATEWAY_LOCAL_TOKEN"]
    return JSONResponse(content={"ok": True, "updated": changed,
                                 "keys": _masked_env(),
                                 "restart_required": restart,
                                 "note": ("Redémarrage du service requis pour : "
                                          + ", ".join(restart)) if restart else ""})

# --- Orchestrateur unique (AGENTS.md) : plan, pause/stop, SSE, boucle serveur ---

async def _agent_model_check() -> Dict[str, Any]:
    """Façade : la vérification réelle de disponibilité vit dans le hub.

    Sonde le moteur lui-même (pas seulement pc_app), tente la route cloud si
    elle est configurée, charge le modèle par défaut si besoin — et ne
    réveille JAMAIS une route coupée par les interrupteurs. Voir
    LLMHub.readiness.
    """
    return await HUB.readiness()


def _agent_tool_event(name: str, args: Dict[str, Any], duration: float, result: str) -> None:
    try:
        with _db_session() as conn:
            conn.execute(
                "INSERT INTO agent_events (ts, session, app, tool, args, duration, status, result) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (time.time(), AGENT.run_id if "AGENT" in globals() else "", "agent", name,
                 json.dumps(args, ensure_ascii=False)[:500], duration,
                 "error" if str(result).startswith("Erreur") else "ok", str(result)[:1000]))
    except Exception:
        pass
    try:
        MEMORY.record_episode(
            mission_id=(AGENT.run_id if "AGENT" in globals() else ""),
            kind="tool", tool=name, args=args, result=str(result), duration=duration,
            source="orchestrateur")
    except Exception:
        pass


def _agent_checkpoint(phase: str, snapshot: Dict[str, Any], extra: Dict[str, Any]) -> None:
    """Point de reprise après CHAQUE appel d'outil (mémoire de travail)."""
    scope = str(snapshot.get("run_id") or "agent")
    state = {
        "objective": snapshot.get("goal", ""), "state": snapshot.get("state", ""),
        "tasks": snapshot.get("tasks", []), "current_task": snapshot.get("current_task"),
        "progress": snapshot.get("progress", {}), "phase": phase,
        "last_error": snapshot.get("last_error", ""), **extra,
    }
    MEMORY.checkpoint(scope, state)


def _agent_persist(snapshot: Dict[str, Any]) -> None:
    """Run durable : l'état complet survit à un redémarrage de la gateway."""
    MEMORY.save_agent_run(snapshot)


async def _agent_engine(payload: Dict[str, Any]) -> tuple:
    """Adapte _engine_json (payload, priority, app_name) pour l'orchestrateur."""
    return await _engine_json(payload, PRIORITY_AGENT, "agent")


# État de routage observable et garde-modèle : vivent dans HUB (Phase A).
# `_LLM_ROUTE_STATE` est l'alias créé au niveau module après HUB (ligne ~179) ;
# on ne redéfinit PAS ici pour ne pas écraser l'objet partagé.


async def _local_model_guard() -> tuple[bool, str]:
    """Façade : le garde des modèles locaux interdits vit dans le hub.

    (Cache 30 s sur /props ; voir LLMHub.local_guard.)
    """
    return await HUB.local_guard()


def _route_disabled(data: Any) -> bool:
    """True si l'erreur vient d'un interrupteur coupé (pas d'une panne).

    Permet aux appelants de ne PAS réessayer : réessayer une route que
    l'utilisateur a volontairement éteinte ne fait que retarder une erreur
    déjà certaine, et renvoyer « moteur indisponible » serait mensonger.
    """
    return isinstance(data, dict) and data.get("type") == "route_disabled"


async def _llm_json(payload: Dict[str, Any], priority: int, app_name: str) -> tuple:
    """Façade : le plan de route, les replis et les interrupteurs vivent dans le hub.

    Contrat conservé pour tous les appelants : (status, data, err), marqueur
    `route_disabled` (503, sans rejeu) sur route coupée, `_sensitive` jamais
    envoyé au cloud, aucune valeur simulée. Voir LLMHub.call.
    """
    payload = secret_vault.sanitize_payload(dict(payload), origin=f"llm:{app_name}")
    return await HUB.call(payload, priority, app_name)


ROLES = RoleClient(
    config=_CFG, engine_fn=_agent_engine,
    free_providers_path=Path(os.getenv("FREE_PROVIDERS_PATH", "free_providers.yaml")),
    timeout=float((_CFG.get("agent_llm") or {}).get("timeout_seconds", 180)),
)

# Branchement des transports du hub (après création de _engine_json et ROLES) :
# une seule décision de route, deux transports injectés.
HUB.bind(engine_fn=_engine_json, cloud_fn=ROLES.chat_cloud_only,
         cloud_route_fn=ROLES.cloud_route)


async def _chef_synthesize(request: str, results: str, lang: str = "fr") -> str:
    """Synthèse finale à partir des SEULS résultats réels du workflow."""
    language = {"fr": "français", "en": "English", "ar": "العربية"}.get(lang, "français")
    prompt = (
        f"Réponds en {language}. Tu es le chef d'orchestre du système. Voici la demande "
        f"de l'utilisateur et les résultats RÉELS des outils déjà exécutés.\n"
        "Rédige une réponse utile, concise et structurée. N'invente AUCUN fait, "
        "AUCUN fichier et AUCUNE URL absents des résultats. Si une étape a échoué, "
        "dis-le clairement et propose la prochaine action concrète.\n\n"
        f"DEMANDE :\n{request[:2000]}\n\nRÉSULTATS :\n{results[:14000]}"
    )
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 800, "temperature": 0.2,
    })
    if status != 200:
        return ""
    try:
        content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
        return str(content or "").strip()
    except Exception:
        return ""


async def _chef_direct(request: str, lang: str = "fr") -> str:
    """Réponse texte sans outil : le LLM répond directement, sans détour PDF/code."""
    language = {"fr": "français", "en": "English", "ar": "العربية"}.get(lang, "français")
    prompt = (
        f"Réponds directement en {language}, sans appeler d'outil et sans inventer "
        "d'action exécutée. Tu es le chef d'orchestre d'un système local : pour une "
        "question de connaissance, réponds précisément ; pour un calcul, calcule "
        "étape par étape ; pour une demande créative, produis le texte demandé ; "
        "pour une traduction, traduis fidèlement. Sois utile, concis et concret. "
        "N'utilise pas de LaTeX ni de formules mathématiques décoratives : du texte "
        "lisible. N'ajoute pas de préambule sur tes capacités.\n\n"
        f"DEMANDE :\n{request[:4000]}"
    )
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 900, "temperature": 0.35,
    })
    if status != 200:
        return ""
    try:
        content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
        return str(content or "").strip()
    except Exception:
        return ""


CHEF = Chef(
    executor=lambda tool, args: _execute_tool_func(tool, args, "chef"),
    synthesize_fn=_chef_synthesize,
    direct_fn=_chef_direct,
)


async def _brain_local_fn(convo, schema=None, temperature=0.1, max_tokens=700,
                          purpose="") -> str:
    """Petit modèle LOCAL (file prioritaire) pour `generate` / `tool_fill`.

    Aucun repli cloud ici : l'exécution d'une tâche est courte et doit rester
    locale ; une réponse vide lève une erreur réelle au lieu d'inventer un texte.
    """
    payload: Dict[str, Any] = {
        "messages": convo, "temperature": temperature, "max_tokens": max_tokens,
        "stream": False, "chat_template_kwargs": {"enable_thinking": False},
    }
    if schema:
        payload["response_format"] = {"type": "json_object"}
    status, data, err = await _engine_json(payload, PRIORITY_AGENT, "brain")
    if status != 200 or err:
        raise RuntimeError(f"moteur local: {err or status}")
    content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
    text = str(content or "").strip()
    if not text:
        raise RuntimeError("moteur local: réponse vide")
    return text


# ---------------------------------------------------------------------------
# ACOS : modules cognitifs greffés sur le cerveau (aucun doublon architectural)
# ---------------------------------------------------------------------------
from gateway.agent.acos import bootstrap as _acos_bootstrap  # noqa: E402
from gateway.agent.cognitive_memory import CognitiveMemory as _CognitiveMemory  # noqa: E402
from gateway.agent.quality_engine import QualityEngine as _QualityEngine  # noqa: E402
from gateway.agent.recovery import RecoveryEngine as _RecoveryEngine  # noqa: E402

_RECOVERY = _RecoveryEngine(
    _CFG, registry=CAPABILITY_REGISTRY,
    execute_fn=lambda tool, args: _execute_tool_func(tool, args, "recovery"))
_MEMORY_COG = _CognitiveMemory(
    embed_url=f"http://127.0.0.1:{int((_CFG.get('gateway') or {}).get('port') or 8000)}"
              "/v1/embeddings")
_QUALITY = _QualityEngine(_CFG)
ACOS = _acos_bootstrap(
    _CFG, role_client=ROLES, registry=CAPABILITY_REGISTRY,
    execute_fn=lambda tool, args: _execute_tool_func(tool, args, "acos"),
    prebuilt={"recovery": _RECOVERY, "memory": _MEMORY_COG, "quality": _QUALITY})


BRAIN = Brain(
    _CFG, CAPABILITY_REGISTRY,
    chat_model_fn=ROLES.chat_model,
    execute_fn=lambda tool, args: _execute_tool_func(tool, args, "brain"),
    local_fn=_brain_local_fn,
    recovery=_RECOVERY,
    memory=_MEMORY_COG,
    quality_gate=_QUALITY,
)
CHEF.attach_brain(BRAIN)
CHEF.attach_memory(_MEMORY_COG)

AGENT = Orchestrator(
    engine_fn=_agent_engine,
    tool_fn=lambda name, args: _execute_tool_func(name, args, "agent"),
    # 22 outils « core » au lieu des 69 : le petit modèle garde son contexte
    # pour raisonner (le scheduler utilise déjà ce même sous-ensemble).
    tools=lambda: tools_for("agent"),
    model_check=_agent_model_check,
    on_tool_event=_agent_tool_event,
    on_checkpoint=_agent_checkpoint,
    planner_fn=lambda payload: _llm_json(payload, PRIORITY_AGENT, "planner"),
    summarizer_fn=lambda payload: _llm_json(payload, PRIORITY_AGENT, "summarizer"),
    llm_fn=lambda payload: _llm_json(payload, PRIORITY_AGENT, "agent"),
    synth_fn=_synthesize_tool_call,
    tools_for_task=tools_for_task,
    persist_fn=_agent_persist,
    repair_fn=_repair_tool_args,
    recall_fn=lambda query: _execute_tool_func(
        "memory_search", {"query": query, "limit": 4}, "agent"),
    # Une seule source de vérité : section agent_llm (les valeurs historiques de
    # concurrency ne sont plus lues pour la boucle d'agent).
    max_iterations=int((_CFG.get("agent_llm") or {}).get("max_iterations_per_task", 12)),
    max_task_attempts=int((_CFG.get("agent_llm") or {}).get("max_task_attempts", 3)),
    temperature=float((_CFG.get("agent_llm") or {}).get("temperature", 0.2)),
    max_tokens=int((_CFG.get("agent_llm") or {}).get("max_tokens", 700)),
    tool_loop_limit=int((_CFG.get("agent_llm") or {}).get("tool_loop_limit", 3)),
    max_task_seconds=float((_CFG.get("agent_llm") or {}).get("max_task_seconds", 3600)),
)

# Reprise : un run laissé en cours avant le redémarrage est restauré EN PAUSE.
try:
    _saved_agent_run = MEMORY.load_latest_agent_run()
    if _saved_agent_run and AGENT.restore(_saved_agent_run):
        print(f"[agent] run {AGENT.run_id} restauré en pause "
              f"({len(AGENT.tasks)} tâche(s)) — /agent/resume pour reprendre", flush=True)
except Exception as _exc:  # noqa: BLE001 — ne jamais empêcher le démarrage
    print(f"[agent] restauration impossible : {_exc}", flush=True)

# Branche la façade mémoire comme outils réels (y compris playbook_run).
agent_toolbox.configure(
    MEMORY,
    tool_executor=lambda name, args: _execute_tool_func(name, args, "agent"),
    allowed_tools=lambda: {str((t.get("function") or {}).get("name") or "")
                           for group in TOOL_REGISTRY.values() for t in group},
)

_sched_cfg = _CFG.get("scheduler", {}) or {}
_wd_cfg = _sched_cfg.get("watchdog", {}) or {}
def _autonomy_plan(message: str, files: Sequence[str]) -> dict:
    """Plan déterministe + remplissage des arguments, comme le Chef réel."""
    plan = CHEF.plan(str(message or ""), list(files or []), {})
    try:
        CHEF._fill_args(plan, str(message or ""), list(files or []))
    except Exception:
        pass
    if isinstance(plan, dict):
        for step in plan.get("steps") or []:
            if str(step.get("tool") or "") == "deep_research":
                args = step.setdefault("args", {})
                args["timeout"] = max(900, int(args.get("timeout") or 0))
                step["timeout"] = max(900.0, float(step.get("timeout") or 0))
    return plan if isinstance(plan, dict) else {"ok": False, "steps": []}


async def _video_script(brief: str, language: str = "fr") -> str:
    """Narration rédigée par le modèle local ; aucune image ni URL inventée."""
    label = {"fr": "français", "en": "English", "ar": "العربية"}.get(language, "français")
    prompt = (f"Rédige en {label} une narration continue de 120 à 180 mots pour une vidéo "
              f"courte sur : {brief[:1500]}. Style documentaire clair, phrases courtes, "
              "aucun titre, aucune liste, aucune URL, aucun chiffre non fourni. "
              "Retourne uniquement la narration.")
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 700, "temperature": 0.4,
    })
    if status != 200:
        return ""
    try:
        content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
        return str(content or "").strip()
    except Exception:
        return ""




async def _video_visuals(chunks: list[str]) -> list[str]:
    """Mots-clés visuels anglais pour la banque d'images, un plan par ligne."""
    if not chunks:
        return []
    plans = "\n".join(f"{i + 1}. {str(c)[:280]}" for i, c in enumerate(chunks))
    prompt = (
        "Pour chaque plan ci-dessous, donne exactement 3 mots-clés de recherche "
        "d'images en ANGLAIS, concrets et visuels (pas de nom propre, pas de verbe "
        "abstrait). Réponds uniquement une ligne par plan, mots-clés séparés par des "
        "virgules, sans numérotation ni explication.\n\n" + plans)
    status, data, err = await ROLES.chat("summarizer", {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 220, "temperature": 0.2,
    })
    if status != 200:
        return []
    try:
        content = (((data or {}).get("choices") or [{}])[0].get("message") or {}).get("content")
    except Exception:
        return []
    out: list[str] = []
    for line in str(content or "").splitlines():
        line = re.sub(r"^\s*\d+[\.\)\-:]\s*", "", line).strip().strip('"').strip()
        if not line or line.lower().startswith(("voici", "here", "keywords", "mots")):
            continue
        words = [w.strip(" .,;:-") for w in line.split(",") if w.strip(" .,;:-")]
        if words:
            out.append(" ".join(words[:3]))
    return out[:len(chunks)]


VIDEO_DIRECTOR = VideoDirector(_video_script, _video_visuals)

SOFTWARE_DIRECTOR = SoftwareDirector(
    lambda tool, args: _execute_tool_func(tool, args, "software"))


AUTONOMY = AutonomousMissionController(
    executor=lambda tool, args: _execute_tool_func(tool, args, "agent"),
    plan_fn=_autonomy_plan,
    db_path=MEMORY.db_path,
    missions=MISSIONS,
    memory=MEMORY,
    interval=float((_CFG.get("autonomy") or {}).get("tick_seconds", 15)),
    max_step_seconds=float((_CFG.get("autonomy") or {}).get("max_step_seconds", 3600)),
    max_replans=int((_CFG.get("autonomy") or {}).get("max_replans", 3)),
    max_step_attempts=int((_CFG.get("autonomy") or {}).get("max_step_attempts", 2)),
)

SCHEDULER = Scheduler(
    MISSIONS, MEMORY,
    tool_executor=lambda name, args: _execute_tool_func(name, args, "agent"),
    llm_fn=lambda payload: _llm_json(payload, PRIORITY_AGENT, "scheduler"),
    tools_fn=lambda: tools_for("agent"),
    synth_fn=_synthesize_tool_call,
    tick_seconds=float(_sched_cfg.get("tick_seconds", 60)),
    drift_repeat=int(_sched_cfg.get("drift_repeat_actions", 3)),
    stuck_task_hours=float(_sched_cfg.get("stuck_task_hours", 3)),
    watchdog_services=_wd_cfg.get("services") or [],
    watchdog_interval=float(_wd_cfg.get("interval_seconds", 120)),
    watchdog_max_restarts=int(_wd_cfg.get("max_restarts", 2)),
)


@app.post("/agent/start")
async def agent_start(request: Request) -> JSONResponse:
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    tasks = body.get("tasks")
    if isinstance(tasks, str):
        tasks = [t.strip() for t in tasks.splitlines() if t.strip()]
    res = await AGENT.start(str(body.get("goal") or ""), tasks if isinstance(tasks, list) else None,
                            str(body.get("mode") or "semi"),
                            local_only=bool(body.get("local_only")))
    return JSONResponse(content=res, status_code=200 if "error" not in res else 400)


@app.post("/agent/pause")
async def agent_pause() -> JSONResponse:
    return JSONResponse(content=await AGENT.pause())


@app.post("/agent/resume")
async def agent_resume() -> JSONResponse:
    """Reprise explicite : leve le STOP (coupe-circuit) ET reprend l'orchestrateur."""
    result = await AGENT.resume()
    result["coupe_circuit"] = coupe_circuit.vider_stop()
    # Le STOP fichier ne suffit pas : les messages stop restés dans l'inbox
    # re-arretaient le cycle suivant. On les retire explicitement.
    result["inbox_stop_purges"] = agent_inbox.purger_type("stop")
    return JSONResponse(content=result)


@app.post("/agent/stop")
async def agent_stop() -> JSONResponse:
    """Coupe-circuit : stoppe l'orchestrateur ET vide la file moteur.

    Avant ce branchement, /agent/stop n'agissait que sur l'orchestrateur : les
    requetes deja en file partaient quand meme au moteur.
    """
    result = await AGENT.stop()
    result["coupe_circuit"] = coupe_circuit.activer_stop()
    result["file_annulee"] = _vider_file()
    return JSONResponse(content=result)


@app.get("/agent/background")
async def agent_background() -> JSONResponse:
    """Ce que fait l'agent MAINTENANT : workflows, missions, moteur, RAG, inbox."""
    return JSONResponse(content=BACKGROUND)


@app.get("/agent/inbox")
async def agent_inbox_list() -> JSONResponse:
    messages = agent_inbox.get_all()
    return JSONResponse(content={"messages": messages,
                                 "pending_stop": sum(1 for m in messages if m.get("type") == "stop"),
                                 "stop": coupe_circuit.STOP_FILE.exists()})


@app.post("/agent/inbox")
async def agent_inbox_post(request: Request) -> JSONResponse:
    """File d'attente de consignes. Un message de type « stop » active le
    coupe-circuit ; « priorité » préempte la tâche en cours au prochain cycle."""
    body = await _request_json(request)
    if not isinstance(body, dict):
        body = {}
    contenu = str(body.get("contenu") or body.get("message") or body.get("goal") or "").strip()
    if not contenu:
        return JSONResponse(content={"ok": False, "error": "contenu obligatoire"}, status_code=400)
    type_msg = str(body.get("type") or "priorité").strip().lower()
    if type_msg not in ("stop", "priorité", "info", "consigne"):
        return JSONResponse(content={"ok": False, "error": f"type inconnu : {type_msg}"},
                            status_code=400)
    masked, refs = secret_vault.capture_text(contenu, origin="inbox")
    result = agent_inbox.poster(str(body.get("mission_id") or ""), type_msg, masked,
                                priorité=int(body.get("priorité") or 1))
    result["secrets_captures"] = [r["name"] for r in refs]
    if type_msg == "stop":
        result["coupe_circuit"] = coupe_circuit.activer_stop()
    return JSONResponse(content=result)


@app.get("/agent/state")
async def agent_state() -> JSONResponse:
    return JSONResponse(content=AGENT.snapshot())


@app.get("/agent/runs")
async def agent_runs() -> JSONResponse:
    """Historique durable des runs (dont celui restauré après redémarrage)."""
    return JSONResponse(content={"runs": MEMORY.list_agent_runs(20),
                                 "active": AGENT.snapshot()})


@app.get("/agent/backups")
async def agent_backups() -> JSONResponse:
    """Sauvegardes hors workspace, chacune vérifiée (quick_check + tables)."""
    items = await asyncio.to_thread(MEMORY.list_backups)
    return JSONResponse(content={"dir": str(MEMORY.backup_dir), "backups": items})



@app.get("/agent/backups/verify")
async def agent_backup_verify() -> JSONResponse:
    """Preuve de restauration : rouvre une COPIE de la dernière sauvegarde."""
    result = await asyncio.to_thread(MEMORY.restore_drill)
    return JSONResponse(status_code=200 if result.get("ok") else 500, content=result)


@app.post("/agent/backup")
async def agent_backup() -> JSONResponse:
    """Crée une sauvegarde immédiate et refuse de la conserver si elle est invalide."""
    try:
        path = await asyncio.to_thread(MEMORY.backup_now)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=500,
                            content={"error": f"sauvegarde impossible : {exc}"})
    ok, detail = await asyncio.to_thread(MEMORY.verify_backup, path)
    return JSONResponse(status_code=200 if ok else 500,
                        content={"ok": ok, "detail": detail, "path": str(path),
                                 "name": path.name, "size": path.stat().st_size})


@app.post("/agent/tasks")
async def agent_add_task(request: Request) -> JSONResponse:
    body = await _request_json(request)
    text = str((body or {}).get("text") or "")
    return JSONResponse(content=AGENT.add_task(text))


@app.post("/agent/intent")
async def agent_intent(request: Request) -> JSONResponse:
    """Détecte le style du message et retourne une tâche interprétée.

    Corps : {"message": "..."}
    Retourne : style, titre, objectif, task_type, question d'éventuel,
              style_confidence, et si applicable le task_id créé.
    """
    body = await _request_json(request)
    msg = str(body.get("message") or "")
    if not msg:
        return JSONResponse(status_code=400, content={"error": "message manquant"})

    from gateway.agent.director import diriger
    task = diriger(msg)

    # Question de clarification, salutation ou plan vide : rien à exécuter.
    if task.get("question") or task.get("reply") or not task.get("workflow_étapes"):
        return JSONResponse(content={"ok": True, **task})

    # Sinon, enrichir le message et ajouter la tâche à l'orchestrateur
    enriched = f"{task.get('titre', '')}. {task.get('objectif', '')}".strip()
    # Ajouter la tâche à l'agent orchestrateur
    try:
        tid = AGENT.add_task(enriched)
        task["task_id"] = tid
        # Ajouter le style comme métadonnée si l'orchestrateur le supporte
        return JSONResponse(content=task)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e), **task})


@app.delete("/agent/tasks/{index}")
async def agent_del_task(index: int) -> JSONResponse:
    return JSONResponse(content=AGENT.remove_task(index))


# ------------------------------------------------------------------ styles (portail)
# Le portail ne parle pas au studio directement : il passe par la gateway, qui
# rend le catalogue et le changement de style accessibles a l'onglet Agent.


@app.get("/agent/styles")
async def agent_styles(request: Request) -> JSONResponse:
    """Catalogue RÉEL des directions artistiques rendables (studio).

    Query : ?q= (francais ou anglais) &category= &limit=
    """
    p = request.query_params
    try:
        from gateway import video_studio as vs
    except ImportError:
        import video_studio as vs  # type: ignore
    try:
        data = vs.styles_list(query=str(p.get("q") or ""),
                              category=str(p.get("category") or ""),
                              limit=int(p.get("limit") or 24))
        return JSONResponse(content=data)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=502, content={
            "error": f"Studio injoignable : {type(exc).__name__}: {str(exc)[:300]}",
            "styles": [], "total_catalogue": 0})


@app.post("/agent/styles/apply")
async def agent_styles_apply(request: Request) -> JSONResponse:
    """Crée un projet neuf au style choisi. Corps : {style_id, topic, hook, script, author, brand, format, render}."""
    body = await _request_json(request)
    style_id = str(body.get("style_id") or "").strip()
    if not style_id:
        return JSONResponse(status_code=400, content={"error": "style_id manquant"})
    try:
        from gateway import studio_tools as st
    except ImportError:
        import studio_tools as st  # type: ignore
    out = await st.execute("video_style_apply", {
        "style_id": style_id,
        **{k: body.get(k) for k in ("topic", "hook", "script", "author", "brand", "format", "render")
           if body.get(k) not in (None, "")},
    })
    return JSONResponse(content={"result": out})


@app.post("/agent/styles/change")
async def agent_styles_change(request: Request) -> JSONResponse:
    """Redessine un projet DÉJÀ généré avec un autre style (textes/médias/minutage gardés).

    Corps : {project, style_id, overrides?: {"palette.background": "#F3EDE2", ...}, render?}
    """
    body = await _request_json(request)
    project = str(body.get("project") or "").strip()
    style_id = str(body.get("style_id") or "").strip()
    if not project or not style_id:
        return JSONResponse(status_code=400, content={"error": "project et style_id sont requis"})
    try:
        from gateway import studio_tools as st
    except ImportError:
        import studio_tools as st  # type: ignore
    args = {"project": project, "style_id": style_id}
    if isinstance(body.get("overrides"), dict):
        args["overrides"] = body["overrides"]
    if "render" in body:
        args["render"] = bool(body.get("render"))
    out = await st.execute("video_style_change", args)
    return JSONResponse(content={"result": out})


@app.post("/agent/decision")
async def agent_decision(request: Request) -> JSONResponse:
    """Validation manuelle : accepte/refuse la poursuite (mode manuel)."""
    body = await _request_json(request)
    decision = str((body or {}).get("decision") or "").lower()
    if decision in ("resume", "continue", "approve"):
        return JSONResponse(content=await AGENT.resume())
    if decision in ("stop", "refuse", "reject"):
        return JSONResponse(content=await AGENT.stop())
    return JSONResponse(content={"error": "decision attendue: resume|stop"}, status_code=400)


@app.get("/agent/events")
async def agent_events(since: float = 0.0) -> StreamingResponse:
    """Flux SSE des evenements de l'orchestrateur (etat, taches, outils, messages)."""
    q = AGENT.subscribe()

    async def gen():
        try:
            yield f"data: {json.dumps({'type': 'snapshot', **AGENT.snapshot()}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if ev.get("type") == "state" and ev.get("state") in ("done", "stopped", "error", "blocked"):
                    break
        finally:
            AGENT.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/agent/journal")
async def agent_journal(limit: int = 60, session: str = "") -> dict:
    """Journal des appels d'outils (table agent_events, alimentee par la boucle)."""
    limit = max(1, min(500, int(limit)))
    with _db_session() as conn:
        if session:
            rows = conn.execute(
                "SELECT ts, app, tool, args, duration, status, result FROM agent_events "
                "WHERE session=? ORDER BY id DESC LIMIT ?", (session, limit)).fetchall()
        else:
            rows = conn.execute(
                "SELECT ts, app, tool, args, duration, status, result FROM agent_events "
                "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"events": [{"ts": r[0], "app": r[1], "tool": r[2], "args": r[3],
                        "duration": r[4], "status": r[5], "result": r[6]} for r in rows]}


SHARED_DIR = Path("shared")


@app.get("/memory/recent")
async def memory_recent(mission_id: str = "", limit: int = 20, kind: str = "") -> dict:
    return {"items": MEMORY.recent(mission_id=mission_id or None, limit=limit,
                                   kind=kind or None)}


@app.get("/memory/search")
async def memory_search(q: str, mission_id: str = "", limit: int = 8) -> dict:
    return {"query": q, "items": MEMORY.search(q, mission_id=mission_id or None, limit=limit)}


@app.post("/memory/write")
async def memory_write(request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        result = MEMORY.write_fact(
            text=str(body.get("text") or ""), source=str(body.get("source") or ""),
            mission_id=str(body.get("mission_id") or ""),
            source_url=str(body.get("source_url") or ""),
            confidence=body.get("confidence", 0.5), tags=body.get("tags") or [],
            verified=bool(body.get("verified")))
        return JSONResponse(content=result, status_code=201)
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.post("/memory/consolidate")
async def memory_consolidate(request: Request) -> dict:
    body = await _request_json(request)
    created = MEMORY.consolidate(str(body.get("mission_id") or ""),
                                 float(body.get("older_than_days") or 7))
    return {"created": created}


@app.get("/memory/compact")
async def memory_compact(scope: str = "agent", max_lines: int = 25) -> dict:
    return {"scope": scope, "state": MEMORY.compact(scope, max_lines=max_lines)}


@app.get("/memory/playbooks")
async def memory_playbooks() -> dict:
    with store_conn() as conn:
        rows = conn.execute("SELECT name, description, steps_json, success_count "
                            "FROM playbooks ORDER BY updated DESC").fetchall()
    return {"playbooks": [{"name": r["name"], "description": r["description"],
                           "steps": json.loads(r["steps_json"] or "[]"),
                           "success_count": r["success_count"]} for r in rows]}


@contextmanager
def store_conn():
    conn = sqlite3.connect(MEMORY.db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


@app.get("/missions")
async def missions_list(status: str = "") -> dict:
    return {"missions": MISSIONS.list_missions(status)}


@app.post("/missions")
async def missions_create(request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        mission = MISSIONS.create_mission(
            objective=str(body.get("objective") or ""),
            name=str(body.get("name") or ""),
            constraints=str(body.get("constraints") or ""),
            forbidden=str(body.get("forbidden") or ""),
            autonomy=str(body.get("autonomy") or "semi"),
            budgets=body.get("budgets") if isinstance(body.get("budgets"), dict) else {},
            schedule=body.get("schedule") if isinstance(body.get("schedule"), dict) else {},
            mission_id=str(body.get("mission_id") or ""),
            commercial=bool(body.get("commercial")))
        return JSONResponse(content=mission, status_code=201)
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.post("/missions/{mission_id}/commercial")
async def missions_commercial(mission_id: str, request: Request) -> JSONResponse:
    """Active/désactive la licence commerciale d'une mission (interface portail)."""
    body = await _request_json(request)
    if not isinstance(body, dict) or "commercial" not in body:
        return JSONResponse(content={"error": "champ 'commercial' (bool) requis"},
                            status_code=400)
    try:
        return JSONResponse(content=MISSIONS.set_commercial(
            mission_id, bool(body.get("commercial"))))
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=404)


@app.get("/missions/{mission_id}")
async def missions_get(mission_id: str) -> JSONResponse:
    status = MISSIONS.status(mission_id)
    if status.get("error"):
        return JSONResponse(content=status, status_code=404)
    return JSONResponse(content=status)


@app.post("/missions/{mission_id}/pause")
async def missions_pause(mission_id: str) -> dict:
    return MISSIONS.set_status(mission_id, "paused")


@app.post("/missions/{mission_id}/resume")
async def missions_resume(mission_id: str) -> dict:
    return MISSIONS.set_status(mission_id, "active")


@app.post("/missions/{mission_id}/stop")
async def missions_stop(mission_id: str) -> dict:
    return MISSIONS.set_status(mission_id, "stopped")


@app.get("/missions/{mission_id}/plan")
async def missions_plan(mission_id: str, day: str = "") -> dict:
    return MISSIONS.plan_get(mission_id, day)


@app.post("/missions/{mission_id}/plan")
async def missions_plan_update(mission_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        return JSONResponse(content=MISSIONS.plan_update(
            mission_id, str(body.get("day") or ""), body.get("items") or [],
            body.get("horizon_days")))
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.get("/missions/{mission_id}/tasks")
async def missions_tasks(mission_id: str, status: str = "") -> dict:
    return {"tasks": MISSIONS.list_tasks(mission_id, status)}


@app.post("/missions/{mission_id}/tasks")
async def missions_task_create(mission_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        task = MISSIONS.create_task(
            mission_id, str(body.get("title") or ""),
            description=str(body.get("description") or ""),
            tool=str(body.get("tool") or ""),
            args=body.get("args") if isinstance(body.get("args"), dict) else {},
            prompt=str(body.get("prompt") or ""),
            depends_on=body.get("depends_on") or [],
            success_criteria=str(body.get("success_criteria") or "result_ok"),
            priority=int(body.get("priority") or 0),
            due_day=str(body.get("due_day") or ""))
        return JSONResponse(content=task, status_code=201)
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.get("/missions/{mission_id}/experiments")
async def missions_experiments(mission_id: str) -> dict:
    return {"experiments": MISSIONS.list_experiments(mission_id)}


@app.post("/missions/{mission_id}/experiments")
async def missions_experiment_open(mission_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        exp = MISSIONS.open_experiment(
            mission_id, str(body.get("hypothesis") or ""), str(body.get("action") or ""),
            str(body.get("metric") or ""), float(body.get("observation_days") or 1),
            str(body.get("stop_criteria") or ""))
        return JSONResponse(content=exp, status_code=201)
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.get("/missions/{mission_id}/metrics")
async def missions_metrics(mission_id: str, name: str = "", limit: int = 100) -> dict:
    return {"metrics": MISSIONS.list_metrics(mission_id, name, limit)}


@app.get("/missions/{mission_id}/warnings")
async def missions_warnings(mission_id: str) -> dict:
    return {"warnings": MISSIONS.get_warnings(mission_id)}


@app.post("/missions/{mission_id}/objective")
async def missions_objective(mission_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        return JSONResponse(content=MISSIONS.update_objective(
            mission_id, str(body.get("objective") or ""), str(body.get("reason") or "")))
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.get("/missions/{mission_id}/report")
async def missions_report(mission_id: str) -> dict:
    cycle = MISSIONS.latest_cycle(mission_id)
    return {"mission_id": mission_id, "report": (cycle or {}).get("report", ""),
            "cycle": cycle}


@app.get("/scheduler/state")
async def scheduler_state() -> dict:
    missions = MISSIONS.list_missions()
    return {"missions": [{"mission_id": m["id"], "status": m["status"],
                          **SCHEDULER.scheduler_state(m["id"])} for m in missions],
            "watchdog": {"services": len(SCHEDULER.watchdog_services),
                         "max_restarts": SCHEDULER.watchdog_max_restarts}}


@app.post("/scheduler/tick")
async def scheduler_tick() -> dict:
    return await SCHEDULER.tick()


@app.get("/missions/{mission_id}/cycles")
async def missions_cycles(mission_id: str, limit: int = 20) -> dict:
    return {"cycles": MISSIONS.list_cycles(mission_id, limit)}


@app.get("/connectors")
async def connectors_list() -> dict:
    return {"connectors": CONNECTORS.public_connectors(),
            "config_error": CONNECTORS_CONFIG_ERROR}


@app.post("/connectors/{name}/run")
async def connectors_run(name: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    result = await CONNECTORS.execute(
        name, str(body.get("action") or ""),
        params=body.get("params") if isinstance(body.get("params"), dict) else {},
        mission_id=str(body.get("mission_id") or ""),
        mode=str(body.get("mode") or ""),
        dry_run=body.get("dry_run") if isinstance(body.get("dry_run"), bool) else None,
        approval_id=str(body.get("approval_id") or ""))
    return JSONResponse(content=result)


@app.get("/approvals")
async def approvals_list(mission_id: str = "", status: str = "") -> dict:
    return {"approvals": CONNECTORS.list_approvals(mission_id, status)}


@app.post("/approvals/{approval_id}/decide")
async def approvals_decide(approval_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    approve = bool(body.get("approve"))
    try:
        decision = CONNECTORS.decide(approval_id, approve, str(body.get("reason") or ""))
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)
    executed = None
    if approve and body.get("execute"):
        payload = decision.get("payload") or {}
        executed = await CONNECTORS.execute(
            str(payload.get("connector") or ""),
            str(payload.get("action") or decision.get("action") or ""),
            params=payload.get("params") if isinstance(payload.get("params"), dict) else {},
            mission_id=str(decision.get("mission_id") or ""),
            mode=str(payload.get("mode") or ""),
            approval_id=str(approval_id))
    return JSONResponse(content={"decision": decision, "execution": executed})


@app.get("/audit")
async def audit_list(mission_id: str = "", limit: int = 100) -> dict:
    return {"audit": CONNECTORS.list_audit(limit, mission_id)}


@app.post("/research/record")
async def research_record(request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        result = RIGOR.record_research(
            str(body.get("text") or ""), str(body.get("url") or ""),
            mission_id=str(body.get("mission_id") or ""),
            verified=bool(body.get("verified")),
            source_date=str(body.get("source_date") or ""),
            confidence=float(body.get("confidence") or 0.5),
            tags=body.get("tags") or [])
        return JSONResponse(content=result, status_code=201)
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.get("/research/conflicts")
async def research_conflicts(q: str, mission_id: str = "") -> dict:
    return {"facts": RIGOR.check_conflict(mission_id, q)}


@app.get("/drafts")
async def drafts_list(mission_id: str = "", status: str = "") -> dict:
    return {"drafts": RIGOR.list_drafts(mission_id, status)}


@app.post("/drafts")
async def drafts_create(request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        draft = RIGOR.create_draft(str(body.get("title") or ""),
                                   str(body.get("content") or ""),
                                   str(body.get("mission_id") or ""))
        return JSONResponse(content=draft, status_code=201)
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.post("/drafts/{draft_id}/submit")
async def drafts_submit(draft_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        return JSONResponse(content=RIGOR.submit_draft(draft_id,
                                                       str(body.get("reason") or "")))
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.post("/drafts/{draft_id}/publish")
async def drafts_publish(draft_id: str, request: Request) -> JSONResponse:
    body = await _request_json(request)
    try:
        return JSONResponse(content=RIGOR.publish_draft(
            draft_id, str(body.get("approval_id") or "")))
    except ValueError as exc:
        return JSONResponse(content={"error": str(exc)}, status_code=400)


@app.get("/roles")
async def roles_list() -> dict:
    route = ROLES.cloud_route()
    return {"roles": ROLES.public_roles(),
            "cloud": {**route,
                      "key_configured": bool(os.environ.get(route["key_env"])) if route["key_env"] else False},
            "routing_state": dict(_LLM_ROUTE_STATE),
            "free_providers_file": str(ROLES.free_providers_path),
            "free_providers_present": ROLES.free_providers_path.is_file()}


# --- Interrupteurs Local / Cloud (boutons onglet Agent) ---------------------

@app.get("/llm/switches")
async def llm_switches_get() -> dict:
    """État des deux routes LLM (façade HUB.switches_api).

    `cloud_configured` reflète ce qui est réellement appelable (mode de config
    compris), pour que le portail n'affiche jamais un interrupteur « allumé »
    qui ne servirait à rien. Aucune clé en clair : juste key_configured.
    """
    return HUB.switches_api()


@app.post("/llm/switches")
async def llm_switches_set(request: Request) -> JSONResponse:
    """Active/désactive la route locale et/ou la route cloud.

    Corps : {"local": true|false, "cloud": true|false} (champ facultatif).
    L'état est persisté ; une route coupée rend une erreur explicite 503 au
    prochain appel, sans repli silencieux vers l'autre route.
    """
    body = await _request_json(request)
    unknown = set(body) - {"local", "cloud"}
    if unknown:
        return JSONResponse(status_code=400,
                            content={"error": f"champ(s) inconnu(s) : {', '.join(sorted(unknown))}"})
    if not body:
        return JSONResponse(status_code=400, content={"error": "aucun champ fourni"})
    try:
        HUB.set_switches(**{k: body[k] for k in ("local", "cloud") if k in body})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    print(f"[switches] local={HUB.switches['local']} cloud={HUB.switches['cloud']}",
          flush=True)
    return await llm_switches_get()


# --- Hub LLM : pilotage complet (ordre d'essai + routage par action) --------

@app.get("/llm")
async def llm_overview() -> dict:
    """Vue COMPLÈTE des routes LLM — une seule source : HUB.

    État + configuration (ordre, table d'actions, paliers, modèles) sans
    sondage réseau (réponse immédiate) ; `POST /llm/probe` donne l'état
    réel des services. Aucune clé en clair, seulement key_configured.
    """
    route = ROLES.cloud_route()
    agent_llm = _CFG.get("agent_llm") or {}
    return {
        **HUB.switches_api(),
        "order": HUB.order(),
        "action_routes": HUB.routes_api()["action_routes"],
        "mode": str(agent_llm.get("mode") or "engine"),
        "cloud_models": list(route.get("models") or []),
        "local_model": str(agent_llm.get("local_model") or ""),
        "forbidden_local_models": [str(x) for x in
                                   (agent_llm.get("forbidden_local_models") or [])],
        "tiers": HUB.tiers(),
        "roles": ROLES.public_roles(),
        "files": {"switches": str(LLM_SWITCHES_PATH),
                  "routes": str(LLM_ROUTES_PATH)},
    }


@app.post("/llm/order")
async def llm_order_set(request: Request) -> JSONResponse:
    """Phase B : permute l'ordre d'essai — {"order": ["local","cloud"]}.

    Le mode `engine` (config) interdit totalement le cloud : permuter n'aurait
    aucun effet, on le refuse plutôt que d'ignorer silencieusement.
    """
    body = await _request_json(request)
    unknown = set(body) - {"order"}
    if unknown:
        return JSONResponse(status_code=400,
                            content={"error": f"champ(s) inconnu(s) : {', '.join(sorted(unknown))}"})
    mode = str((_CFG.get("agent_llm") or {}).get("mode") or "engine").strip().lower()
    if mode not in ("cloud_first", "openai"):
        return JSONResponse(status_code=400,
                            content={"error": f"mode={mode} : la route cloud n'est pas "
                                              f"autorisée par la configuration — permuter "
                                              f"l'ordre n'aurait aucun effet"})
    try:
        order = HUB.set_order(body.get("order"))
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    print(f"[llm] ordre d'essai : {' → '.join(order)}", flush=True)
    return {**HUB.switches_api(), **HUB.routes_api()}


@app.get("/chat2api/test")
async def chat2api_test() -> JSONResponse:
    """Preuve de bout en bout : gateway -> Chat2API -> vrai texte.

    La cle vient du coffre DPAPI (`chat2api-local-key`), le modele de
    `config.yaml`. En cas d'echec, la raison du maillon est renvoyee telle
    quelle (jamais de faux OK). Aucune cle n'est exposee dans la reponse.
    """
    try:
        rendu = await ROLES.chat2api_ping(
            "Réponds exactement avec ce mot : CHAT2API-CONNECTE")
    except Exception as exc:  # noqa: BLE001 - erreur reelle, pas un faux OK
        rendu = {"ok": False, "erreur": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if not rendu.get("ok") and "error" not in rendu:
        rendu["error"] = rendu.get("erreur") or "maillon chat2api indisponible"
    return JSONResponse(status_code=200 if rendu.get("ok") else 502, content=rendu)


@app.get("/llm/routes")
async def llm_routes_get() -> dict:
    """Lecture seule de la table d'actions (le portail ne la vide plus au chargement)."""
    return {**HUB.switches_api(), **HUB.routes_api()}


@app.post("/llm/routes")
async def llm_routes_set(request: Request) -> JSONResponse:
    """Phase C : table « quelle action → quelle route ».

    Corps : {"action_routes": {"<action>": {"route": "auto|cloud|local",
    "model": "<optionnel>"}}} — remplace TABLE entière. Validation stricte
    (noms, valeurs) ; une action déclarée sensible ne peut jamais être poussée
    vers le cloud. `_sensitive` reste forcé local au runtime quel que soit
    le tableau (le tableau ne peut pas déverrouiller une règle de sécurité).
    """
    body = await _request_json(request)
    unknown = set(body) - {"action_routes"}
    if unknown:
        return JSONResponse(status_code=400,
                            content={"error": f"champ(s) inconnu(s) : {', '.join(sorted(unknown))}"})
    if "action_routes" not in body:
        return JSONResponse(status_code=400, content={"error": "champ 'action_routes' absent"})
    try:
        table = HUB.set_action_routes(body.get("action_routes"))
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    print(f"[llm] routage par action : {len(table)} règle(s)", flush=True)
    return {**HUB.switches_api(), **HUB.routes_api()}


@app.post("/llm/probe")
async def llm_probe() -> dict:
    """Sonde RÉELLE des deux routes (cache 15 s) + état de routage.

    Observation uniquement : ne change ni interrupteur ni route.
    """
    data = await HUB.probe()
    return {**data, "switches": {"local": bool(HUB.switches.get("local", True)),
                                 "cloud": bool(HUB.switches.get("cloud", True))},
            "routing_state": dict(HUB.state)}


# --- Services : contrôle réel par le lanceur canonique (launcher.py) --------
# Historiquement, ces routes relaiaient un serveur de contrôle HTTP (8010)
# fourni par `supervise.py`, un ancien lanceur jamais demarre par start.bat :
# /services repondait donc 503 en permanence. Le controle est desormais fait
# ICI, en important launcher.py : noms valides depuis launcher.ORDER, aucune
# commande shell construite depuis le navigateur, aucun etat invente (la sante
# vient des memes sondeurs que `launcher.py status`).

LAUNCHER_DIR = Path(__file__).resolve().parent.parent
SERVICES_ACTIONS = ("start", "stop", "restart")
_services_lock = asyncio.Lock()


@app.get("/llm/stats")
async def llm_stats_get() -> JSONResponse:
    """Appels LLM réels émis par cette gateway depuis son démarrage.

    Comptés aux deux seuls points de sortie : moteur local (`_engine_json`) et
    route cloud (`RoleClient.chat_cloud_only`). Sert de mesure au banc de
    scénarios ; ce n'est ni une estimation ni un coût financier.
    """
    from gateway.agent import llm_stats
    return JSONResponse(content={"ok": True, **llm_stats.snapshot()})


def _launcher_mod():
    """Import differe et unique du lanceur canonique."""
    global _LAUNCHER
    if _LAUNCHER is None:
        import importlib.util
        path = LAUNCHER_DIR / "launcher.py"
        if not path.is_file():
            raise RuntimeError("lanceur canonique absent : " + str(path))
        spec = importlib.util.spec_from_file_location("launcher_canonique", str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _LAUNCHER = module
    return _LAUNCHER


_LAUNCHER = None


def _services_snapshot() -> Dict[str, Any]:
    """Dernier état connu, immédiat : les sondes tournent en arrière-plan.

    Bloc 1 (2026-12-02) : la version précédente sondait les 12 services en
    série DANS la requête ; `/services` et `/apps` dépassaient le délai du
    portail. Les sondes sont désormais faites par un fil daemon (pool borné)
    et la réponse porte l'âge de la mesure (`probed_at`, `age` par service).
    """
    from gateway.agent import service_probes
    data = service_probes.snapshot()
    data.setdefault("batch", None)
    return data


@app.get("/self-model")
async def self_model_status(query: str = "") -> JSONResponse:
    """Etat mesure du systeme (capacites, services, quotas, latence, couts)."""
    from gateway.agent import self_model
    return JSONResponse(content=await asyncio.to_thread(self_model.snapshot, query))


@app.get("/setup/status")
async def setup_status() -> JSONResponse:
    """Diagnostic de configuration réel, sans exposer aucun secret."""
    from gateway.agent import setup_assistant
    return JSONResponse(content=await asyncio.to_thread(setup_assistant.status))


@app.post("/setup/check")
async def setup_check() -> JSONResponse:
    """Relance le diagnostic (même contrat que GET /setup/status)."""
    from gateway.agent import setup_assistant
    return JSONResponse(content=await asyncio.to_thread(setup_assistant.status))


@app.get("/selfcheck/status")
async def selfcheck_status(limit: int = 40) -> JSONResponse:
    """Derniers auto-contrôles réels (base gateway/selfcheck.db)."""
    from gateway.agent import selfcheck
    return JSONResponse(content=await asyncio.to_thread(selfcheck.status, limit))


@app.post("/selfcheck/run")
async def selfcheck_run(request: Request) -> JSONResponse:
    """Relance les auto-contrôles (corps optionnel: {"ids": ["embeddings"]})."""
    from gateway.agent import selfcheck
    try:
        body = await request.json()
    except Exception:
        body = {}
    ids = body.get("ids") if isinstance(body, dict) else None
    if ids is not None and not (isinstance(ids, list) and all(isinstance(x, str) for x in ids)):
        raise HTTPException(400, "ids doit être une liste de chaînes")
    results = await asyncio.to_thread(selfcheck.run, ids)
    return JSONResponse(content={"ok": all(r.get("ok") for r in results),
                                 "results": results})


@app.get("/apps")
async def apps_registry() -> JSONResponse:
    """Registre complet des apps découvertes par manifeste (actives et dormantes).

    Non bloquant : le résumé est alimenté par le fil de sondes (bloc 1).
    """
    from gateway.agent import service_probes
    return JSONResponse(content=await asyncio.to_thread(service_probes.apps_snapshot))


@app.get("/services")
async def services_list() -> JSONResponse:
    """Etat reel des services, par les memes sondeurs que `launcher.py status`."""
    try:
        return JSONResponse(content=await asyncio.to_thread(_services_snapshot))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=503,
                            content={"error": f"{type(exc).__name__}: {exc}",
                                     "supervisor": False})


@app.get("/services/batch")
async def services_batch() -> JSONResponse:
    """Pas de lot en arriere-plan : start.bat/stop.bat sont sequentiels et suivis."""
    return JSONResponse(content={"ok": True, "batch": None,
                                 "note": "démarrage séquentiel par start.bat (log runtime/logs)"})


@app.get("/supervisor/status")
async def supervisor_status(limit: int = 30) -> JSONResponse:
    """Superviseur borné : vivant ?, services désirés, suspensions, incidents.

    Bloc 1 (2026-12-02) : journal SQLite `runtime/supervisor_incidents.db`,
    lecture seule, aucune action. Une erreur est renvoyée telle quelle.
    """
    def _snapshot() -> dict:
        import json as _json
        import sqlite3 as _sqlite3
        root = Path(__file__).resolve().parent.parent
        launcher = _launcher_mod()
        pid = launcher.supervisor_alive()
        desired: list = []
        try:
            desired = _json.loads((root / "runtime" / "desired.json")
                                  .read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            desired = []
        state: dict = {}
        try:
            state = _json.loads((root / "runtime" / "supervisor_state.json")
                                .read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}
        incidents: list = []
        db = root / "runtime" / "supervisor_incidents.db"
        if db.exists():
            conn = _sqlite3.connect(str(db), timeout=8)
            try:
                rows = conn.execute(
                    "SELECT at,service,kind,detail,action,ok FROM incidents "
                    "ORDER BY at DESC LIMIT ?", (max(1, min(200, int(limit))),)).fetchall()
            finally:
                conn.close()
            incidents = [
                {"at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(float(r[0]))),
                 "service": r[1], "kind": r[2], "detail": r[3],
                 "action": r[4], "ok": bool(r[5])}
                for r in rows]
        suspended = sorted(name for name, entry in state.items()
                           if isinstance(entry, dict) and entry.get("suspended"))
        return {"ok": True, "alive": bool(pid), "pid": pid, "desired": desired,
                "suspended": suspended, "incidents": incidents, "db": str(db)}
    try:
        return JSONResponse(content=await asyncio.to_thread(_snapshot))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=503,
                            content={"ok": False,
                                     "error": f"{type(exc).__name__}: {exc}"})


@app.post("/bench/run")
async def bench_run(request: Request) -> JSONResponse:
    """Exécute le banc de scénarios réels (S1..S10) et renvoie le tableau.

    Corps : {"ids": ["S1",...], "wait": true, "label": "..."}.
    ``wait=false`` lance en arrière-plan (thread daemon) et rend la main
    immédiatement ; le résultat est écrit dans ``runtime/bench/last.json``.
    """
    from gateway.agent import bench
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    ids = [str(x) for x in (body.get("ids") or []) if str(x).strip()] or None
    label = str(body.get("label") or "portail")
    if not bool(body.get("wait", False)):
        def _worker() -> None:
            try:
                bench.run(ids, label=label)
            except Exception as exc:  # noqa: BLE001
                print("[bench] échec: " + type(exc).__name__ + ": " + str(exc)[:300],
                      flush=True)
        threading.Thread(target=_worker, name="bench", daemon=True).start()
        return JSONResponse(content={"ok": True, "started": True, "ids": ids or "tous",
                                     "result": "runtime/bench/last.json"})
    _LONG_JOBS["count"] += 1
    _LONG_JOBS["label"] = "banc de scénarios"
    _busy.publish("gateway", _LONG_JOBS["count"], _LONG_JOBS["label"])
    try:
        report = await asyncio.to_thread(bench.run, ids, label)
    finally:
        _LONG_JOBS["count"] = max(0, _LONG_JOBS["count"] - 1)
        _busy.publish("gateway", _LONG_JOBS["count"], _LONG_JOBS["label"])
    return JSONResponse(content={"ok": bool(report.get("ok")), "report": report,
                                 "summary": bench.summary(report)})


@app.post("/tools/preselect")
async def tools_preselect(request: Request) -> JSONResponse:
    """Top outils pour une demande (FTS5 + embeddings), sans appel LLM."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        body = {}
    query = str(body.get("query") or body.get("q") or "").strip()
    if not query:
        return JSONResponse(status_code=400, content={"ok": False, "error": "query vide"})
    try:
        limit = int(body.get("limit") or 12)
    except (TypeError, ValueError):
        limit = 12
    result = await asyncio.to_thread(_tool_index.search, query, limit)
    return JSONResponse(content=result)


@app.post("/tools/index")
async def tools_index_rebuild(request: Request) -> JSONResponse:
    """(Ré)indexe le registre unique. Incrémental sauf force=true."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    force = bool((body or {}).get("force")) if isinstance(body, dict) else False
    result = await asyncio.to_thread(_tool_index.build, force)
    return JSONResponse(content=result)


@app.get("/tools/index")
def tools_index_status() -> JSONResponse:
    return JSONResponse(content=_tool_index.stats())


@app.get("/routing/replay")
async def routing_replay(limit: int = 8) -> JSONResponse:
    """Rejoue les demandes de référence (déterministe, sans LLM)."""
    result = await asyncio.to_thread(_routing_cases.replay, max(1, min(20, int(limit))))
    return JSONResponse(content={
        "ok": True, "total": result["total"],
        "preselect": result["preselect"], "plan": result["plan"],
        "preselect_rate": result["preselect_rate"], "plan_rate": result["plan_rate"],
        "cases": result["cases"]})


@app.post("/obstacles/diagnose")
async def obstacles_diagnose(request: Request) -> JSONResponse:
    """Classe une erreur réelle et propose l'échelle d'étapes (rien n'est exécuté)."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    result = await asyncio.to_thread(
        obstacle_tools.obstacles.diagnose, str(body.get("tool") or ""),
        str(body.get("error") or ""),
        body.get("context") if isinstance(body.get("context"), dict) else {})
    return JSONResponse(content=result)


@app.get("/casebook")
async def casebook_search(q: str = "", limit: int = 5) -> JSONResponse:
    result = await asyncio.to_thread(obstacle_tools.obstacles.search, q,
                                     max(1, min(50, int(limit or 5))))
    return JSONResponse(content=result)


@app.get("/casebook/stats")
async def casebook_stats_route() -> JSONResponse:
    return JSONResponse(content=await asyncio.to_thread(obstacle_tools.obstacles.stats))


@app.post("/dyn/tools/create")
async def dyn_tool_create(request: Request) -> JSONResponse:
    """Créer un outil Python à la volée (test réel obligatoire)."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    result = await asyncio.to_thread(
        tool_factory_tools.tool_factory.create_python_tool,
        str(body.get("name") or ""), str(body.get("description") or ""),
        str(body.get("code") or ""),
        body.get("example_args") if isinstance(body.get("example_args"), dict) else {},
        body.get("args_schema") if isinstance(body.get("args_schema"), dict) else None,
        float(body.get("timeout") or 60.0))
    return JSONResponse(status_code=200 if result.get("ok") else 400, content=result)


@app.post("/dyn/tools/run")
async def dyn_tool_run_route(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    result = await asyncio.to_thread(
        tool_factory_tools.tool_factory.run_tool, str(body.get("name") or ""),
        body.get("args") if isinstance(body.get("args"), dict) else {},
        body.get("timeout"))
    return JSONResponse(content=result)


@app.get("/dyn/tools")
async def dyn_tools_list() -> JSONResponse:
    return JSONResponse(content={"ok": True,
                                 "tools": await asyncio.to_thread(
                                     tool_factory_tools.tool_factory._list)})


@app.post("/dyn/tools/delete")
async def dyn_tools_delete(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    return JSONResponse(content=await asyncio.to_thread(
        tool_factory_tools.tool_factory.delete, str(body.get("name") or "")))


@app.post("/dyn/openapi")
async def dyn_openapi(request: Request) -> JSONResponse:
    """Importer les opérations d'une doc OpenAPI (GET par défaut)."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    body = body if isinstance(body, dict) else {}
    try:
        result = await asyncio.to_thread(
            tool_factory_tools.tool_factory.import_openapi, str(body.get("source") or ""),
            str(body.get("base_url") or ""), str(body.get("prefix") or "api"),
            bool(body.get("allow_write")), int(body.get("limit") or 12),
            body.get("headers") if isinstance(body.get("headers"), dict) else None)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)[:400]})
    return JSONResponse(status_code=200 if result.get("ok") else 400, content=result)


@app.get("/manuals")
async def manuals_list() -> JSONResponse:
    folder = tool_factory_tools.tool_factory.MANUALS_DIR
    items = []
    if folder.is_dir():
        for path in sorted(folder.glob("*.md")):
            stat = path.stat()
            items.append({"tool": path.stem, "path": str(path), "bytes": stat.st_size,
                          "updated": stat.st_mtime})
    return JSONResponse(content={"ok": True, "manuals": items, "count": len(items)})


@app.get("/manuals/{tool}")
async def manual_for(tool: str) -> JSONResponse:
    result = await asyncio.to_thread(
        tool_factory_tools.tool_factory.write_manual, tool)
    if not result.get("ok"):
        return JSONResponse(status_code=404, content=result)
    try:
        text = Path(result["path"]).read_text(encoding="utf-8")
    except OSError as exc:
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})
    return JSONResponse(content={"ok": True, "tool": result["tool"], "path": result["path"],
                                 "sha256": result["sha256"], "markdown": text})


@app.get("/skills")
async def skills_list(maturity: str = "", domain: str = "", status: str = "",
                      limit: int = 50) -> JSONResponse:
    engine = skills_tools._engine()
    items = await asyncio.to_thread(engine.list, maturity, domain, status,
                                    max(1, min(500, int(limit or 50))))
    return JSONResponse(content={"ok": True, "skills": items, "count": len(items)})


@app.get("/skills/stats")
async def skills_stats_route() -> JSONResponse:
    return JSONResponse(content=await asyncio.to_thread(skills_tools._engine().stats))


@app.get("/bench/last")
async def bench_last() -> JSONResponse:
    path = Path(__file__).resolve().parent.parent / "runtime" / "bench" / "last.json"
    if not path.is_file():
        return JSONResponse(status_code=404,
                            content={"ok": False, "error": "aucun banc exécuté"})
    return JSONResponse(content={"ok": True,
                                 "report": json.loads(path.read_text(encoding="utf-8"))})


@app.get("/services/{name}/logs")
async def services_logs(name: str, n: int = 200) -> JSONResponse:
    """Dernieres lignes du journal du service (runtime/logs/<name>.log)."""
    L = _launcher_mod()
    if name not in L.ORDER:
        return JSONResponse(status_code=404, content={"error": "service inconnu : " + name})
    path = L.LOGS / (name + ".log")
    if not path.is_file():
        return JSONResponse(content={"ok": True, "name": name, "lines": [], "path": str(path)})
    lines = await asyncio.to_thread(_tail_file, path, max(1, min(int(n), 2000)))
    return JSONResponse(content={"ok": True, "name": name, "path": str(path), "lines": lines})


def _tail_file(path: Path, lines: int) -> list:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError as exc:
        return ["lecture impossible : " + str(exc)[:120]]


@app.post("/services/{name}/{action}")
async def services_action(name: str, action: str) -> JSONResponse:
    """Demarre / arrete / redemarre UN service, par le code du lanceur.

    Allowlist = launcher.ORDER : aucun nom arbitraire, aucune commande shell
    transmise depuis le navigateur.
    """
    if action not in SERVICES_ACTIONS:
        return JSONResponse(status_code=400,
                            content={"error": f"action inconnue : {action} "
                                              f"(attendu : {', '.join(SERVICES_ACTIONS)})"})
    try:
        L = _launcher_mod()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=503, content={"error": str(exc), "supervisor": False})
    if name not in L.ORDER:
        return JSONResponse(status_code=404,
                            content={"error": "service inconnu : " + name,
                                     "attendus": list(L.ORDER)})
    async with _services_lock:
        config = await asyncio.to_thread(L.load_config)
        try:
            if action == "start":
                res = await asyncio.to_thread(L.start_service, name, config, True)
            elif action == "stop":
                res = await asyncio.to_thread(L.stop_service, name, config)
            else:
                await asyncio.to_thread(L.stop_service, name, config)
                res = await asyncio.to_thread(L.start_service, name, config, True)
        except Exception as exc:  # noqa: BLE001 — erreur reelle, jamais un faux OK
            return JSONResponse(status_code=500, content={"ok": False,
                                     "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
    ok = str(res.get("state")) in ("started", "already", "stopped", "virtual")
    print(f"[services] {name}/{action} -> {res.get('state')}", flush=True)
    return JSONResponse(status_code=200 if ok else 500,
                        content={"ok": ok, "service": name, "action": action, **res})


async def _services_batch(action: str) -> JSONResponse:
    try:
        L = _launcher_mod()
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(status_code=503, content={"error": str(exc), "supervisor": False})
    async with _services_lock:
        config = await asyncio.to_thread(L.load_config)
        if action == "start_all":
            code = await asyncio.to_thread(L.start_all, config, "", True)
        else:
            code = await asyncio.to_thread(L.stop_all, config, "")
    return JSONResponse(status_code=200 if code == 0 else 500,
                        content={"ok": code == 0, "action": action, "exit_code": code})


@app.post("/services/start_all")
async def services_start_all() -> JSONResponse:
    """Demarre les services manquants dans l'ordre de dependances du lanceur."""
    return await _services_batch("start_all")


@app.post("/services/stop_all")
async def services_stop_all() -> JSONResponse:
    """Arrête TOUS les services (confirmation obligatoire côté portail)."""
    return await _services_batch("stop_all")


@app.get("/shared")
async def shared_listing() -> dict:
    """Inventaire du workspace partage (pdf/, video/, code/, docs/)."""
    out = []
    for sub in ("pdf", "video", "code", "docs", "ui"):
        d = SHARED_DIR / sub
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*")):
            if f.is_file() and not f.name.startswith("."):
                st = f.stat()
                out.append({"path": f.relative_to(SHARED_DIR).as_posix(),
                            "size": st.st_size, "mtime": st.st_mtime})
    return {"files": out}


@app.get("/shared/file/{rel_path:path}")
async def shared_file(rel_path: str):
    """Apercu/telechargement d'un fichier de shared/ (chemin confine au dossier)."""
    target = (SHARED_DIR / rel_path).resolve()
    if not str(target).startswith(str(SHARED_DIR.resolve())) or not target.is_file():
        return JSONResponse(content={"error": "not found"}, status_code=404)
    return FileResponse(target)



# ---------------------------------------------------------------------
# Jobs generiques (table `jobs` deja existante) : creation, suivi, annulation.
# Un "runner" est une coroutine enregistree dans JOB_RUNNERS ; elle recoit
# (job_id, params, report) et appelle report(progress, message) pour publier
# sa progression reelle. Aucune simulation : si un runner n'existe pas,
# le job echoue explicitement.
# ---------------------------------------------------------------------
JOB_TASKS: Dict[str, asyncio.Task] = {}
JOB_RUNNERS: Dict[str, Any] = {}

def _job_public(row: Any) -> Dict[str, Any]:
    (jid, status, prio, app_name, created, started, completed, result,
     error, progress, output_path, metadata, message) = row
    meta: Any = None
    if metadata:
        try:
            meta = json.loads(metadata)
        except Exception:
            meta = metadata
    return {"id": jid, "status": status, "priority": prio, "app": app_name,
            "created": created, "started": started, "completed": completed,
            "progress": progress, "result": result, "error": error,
            "output_path": output_path, "metadata": meta, "message": message}

def _job_fetch(jid: str) -> Optional[Dict[str, Any]]:
    with _db_session() as conn:
        row = conn.execute(
            "SELECT id,status,priority,app_name,created,started,completed,"
            "result_text,error_text,progress,output_path,metadata,message_text FROM jobs WHERE id=?",
            (jid,)).fetchone()
    return _job_public(row) if row else None

def _job_set(jid: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with _db_session() as conn:
        conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), jid))

# Circuit breaker state: {tool_name: {"failures": int, "last_failure": float, "open": bool, "consecutive": int}}
_CIRCUIT_BREAKERS: Dict[str, dict] = {}

# Système de budget par utilisateur
_USER_BUDGETS: Dict[str, dict] = {}
_BUDGET_ALERT_SENT: Dict[str, bool] = {}

# Seuils de budget (en tokens par période)
BUDGET_THRESHOLDS = {
    "warning": 0.8,  # 80% = alerte douce
    "critical": 0.9, # 90% = alerte critique
    "blocked": 1.0   # 100% = bloqué
}

def get_user_budget(user_id: str) -> dict:
    """Obtenir ou créer le state budgétaire d'un utilisateur."""
    if user_id not in _USER_BUDGETS:
        _USER_BUDGETS[user_id] = {
            "tokens_consumed": 0,
            "tokens_reset_at": time.time() + 86400, # Reset daily
            "daily_limit": 10000, # Par défaut 10k tokens/jour
            "monthly_limit": 100000, # Par défaut 100k tokens/mois
            "alerts_sent": {"warning": False, "critical": False, "blocked": False}
        }
    return _USER_BUDGETS[user_id]


def consume_user_tokens(user_id: str, count: int) -> dict:
    """Décomposer des tokens pour un utilisateur et vérifier les seuils."""
    budget = get_user_budget(user_id)
    budget["tokens_consumed"] += count
    
    # Vérifier reset quotidien
    if time.time() >= budget["tokens_reset_at"]:
        budget["tokens_consumed"] = 0
        budget["tokens_reset_at"] = time.time() + 86400
    
    # Calculer le pourcentage consommé
    total_consumed = budget["tokens_consumed"]
    daily_limit = budget["daily_limit"]
    monthly_limit = budget["monthly_limit"]
    
    daily_pct = total_consumed / daily_limit if daily_limit > 0 else 0
    monthly_pct = total_consumed / monthly_limit if monthly_limit > 0 else 0
    
    # Vérifier et envoyer les alertes
    alerts = budget.get("alerts_sent", {"warning": False, "critical": False, "blocked": False})
    
    if daily_pct >= BUDGET_THRESHOLDS["blocked"] and not alerts["blocked"]:
        alerts["blocked"] = True
        send_budget_alert(user_id, "blocked", daily_pct, total_consumed, daily_limit)
    elif daily_pct >= BUDGET_THRESHOLDS["critical"] and not alerts["critical"]:
        alerts["critical"] = True
        send_budget_alert(user_id, "critical", daily_pct, total_consumed, daily_limit)
    elif daily_pct >= BUDGET_THRESHOLDS["warning"] and not alerts["warning"]:
        alerts["warning"] = True
        send_budget_alert(user_id, "warning", daily_pct, total_consumed, daily_limit)
    
    budget["alerts_sent"] = alerts
    return budget


def send_budget_alert(user_id: str, level: str, percentage: float, consumed: int, limit: int) -> None:
    """Envoyer une alerte de budget (à implémenter selon le système de notification)."""
    # Cette fonction peut être étendue pour envoyer des notifications
    # par email, SSE, ou stockage dans la base de données
    pass


def get_user_budget_status(user_id: str) -> dict:
    """Retourner l'état budgétaire actuel d'un utilisateur."""
    budget = get_user_budget(user_id)
    total_consumed = budget["tokens_consumed"]
    daily_limit = budget["daily_limit"]
    monthly_limit = budget["monthly_limit"]
    
    daily_pct = total_consumed / daily_limit if daily_limit > 0 else 0
    monthly_pct = total_consumed / monthly_limit if monthly_limit > 0 else 0
    
    # Déterminer le statut
    if daily_pct >= BUDGET_THRESHOLDS["blocked"]:
        status = "blocked"
    elif daily_pct >= BUDGET_THRESHOLDS["critical"]:
        status = "critical"
    elif daily_pct >= BUDGET_THRESHOLDS["warning"]:
        status = "warning"
    else:
        status = "ok"
    
    return {
        "user_id": user_id,
        "status": status,
        "daily": {
            "consumed": total_consumed,
            "limit": daily_limit,
            "percentage": round(daily_pct * 100, 1),
            "remaining": max(0, daily_limit - total_consumed)
        },
        "monthly": {
            "consumed": total_consumed,
            "limit": monthly_limit,
            "percentage": round(monthly_pct * 100, 1),
            "remaining": max(0, monthly_limit - total_consumed)
        },
        "alerts_sent": budget.get("alerts_sent", {"warning": False, "critical": False, "blocked": False})
    }

def _get_circuit_breaker(tool_name: str) -> dict:
    """Obtenir ou créer le state d'un circuit breaker pour un outil."""
    if tool_name not in _CIRCUIT_BREAKERS:
        _CIRCUIT_BREAKERS[tool_name] = {"failures": 0, "last_failure": 0.0, "open": False, "consecutive": 0}
    return _CIRCUIT_BREAKERS[tool_name]


def _check_circuit_breaker(tool_name: str, max_failures: int = 3, reset_timeout: float = 30.0) -> bool:
    """Vérifier si le circuit breaker est ouvert. Retourne True si l'outil doit être bloqué."""
    cb = _get_circuit_breaker(tool_name)
    if cb["open"]:
        # Essayer de reset après timeout
        if time.time() - cb["last_failure"] > reset_timeout:
            cb["open"] = False
            cb["consecutive"] = 0
            return False
        return True  # Circuit still open
    return False  # Circuit closed, proceed


def _record_circuit_breaker_failure(tool_name: str) -> None:
    """Enregistrer un échec de circuit breaker."""
    cb = _get_circuit_breaker(tool_name)
    cb["failures"] += 1
    cb["last_failure"] = time.time()
    cb["consecutive"] += 1
    if cb["consecutive"] >= 3:
        cb["open"] = True

@app.post("/jobs", status_code=201)
async def create_job(request: Request) -> JSONResponse:
    try:
        body = await _request_json(request)
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    kind = str(body.get("kind") or "").strip()
    if not kind:
        return JSONResponse(content={"error": "'kind' requis"}, status_code=400)
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    if kind == "book_generate":
        try:
            params = book_tools.books.validate(params)
        except ValueError as exc:
            return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=400)
    job = _submit_job(kind, params, str(body.get("app") or "agent"))
    return JSONResponse(content=job, status_code=201)


def _submit_job(kind: str, params: Dict[str, Any], app_name: str) -> dict:
    """One persistent job queue for HTTP requests and orchestrator tools."""
    prio = PRIORITY_NAMES.get(_parse_priority(app_name), "low")
    jid = "job-" + uuid.uuid4().hex[:16]
    metadata = json.dumps({"kind": kind, "params": params}, ensure_ascii=False)
    if kind != "book_generate":
        metadata = metadata[:4000]
    with _db_session() as conn:
        conn.execute(
            "INSERT INTO jobs (id,status,priority,app_name,created,progress,metadata) "
            "VALUES (?,?,?,?,?,?,?)",
            (jid, "queued", prio, app_name, time.time(), 0.0,
             metadata))
    JOB_TASKS[jid] = asyncio.create_task(_job_run(jid, kind, params), name=f"{kind}:{jid}")
    return _job_fetch(jid) or {"id": jid}

async def _job_run(jid: str, kind: str, params: Dict[str, Any]) -> None:
    def report(progress: float, message: str = "") -> None:
        try:
            p = max(0.0, min(1.0, float(progress)))
        except (TypeError, ValueError):
            p = 0.0
        fields: Dict[str, Any] = {"progress": p}
        if message:
            fields["message_text"] = str(message)[:500]
        _job_set(jid, **fields)

    runner = JOB_RUNNERS.get(kind)
    if runner is None:
        _job_set(jid, status="error", completed=time.time(),
                 error_text=f"runner inconnu: {kind}. Disponibles: {sorted(JOB_RUNNERS)}")
        JOB_TASKS.pop(jid, None)
        return
    _job_set(jid, status="running", started=time.time())
    try:
        result = await runner(jid, params, report)
        _job_set(jid, status="done", completed=time.time(), progress=1.0,
                 result_text=str(result)[:8000] if result is not None else None)
    except asyncio.CancelledError:
        _job_set(jid, status="cancelled", completed=time.time())
        raise
    except Exception as exc:  # noqa: BLE001 - un job ne doit jamais tuer la gateway
        _job_set(jid, status="error", completed=time.time(),
                 error_text=f"{type(exc).__name__}: {exc}"[:2000])
    finally:
        JOB_TASKS.pop(jid, None)

@app.get("/jobs")
async def list_jobs(status: str = "", app: str = "", limit: int = 50) -> Dict[str, Any]:
    limit = max(1, min(500, int(limit)))
    sql = ("SELECT id,status,priority,app_name,created,started,completed,"
           "result_text,error_text,progress,output_path,metadata,message_text FROM jobs")
    where, args = [], []
    if status:
        where.append("status=?"); args.append(status)
    if app:
        where.append("app_name=?"); args.append(app)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created DESC LIMIT ?"; args.append(limit)
    with _db_session() as conn:
        rows = conn.execute(sql, tuple(args)).fetchall()
    return {"jobs": [_job_public(r) for r in rows], "kinds": sorted(JOB_RUNNERS)}

@app.get("/jobs/{job_id}")
async def get_job(job_id: str) -> JSONResponse:
    job = _job_fetch(job_id)
    if job is None:
        return JSONResponse(content={"error": "job introuvable"}, status_code=404)
    job["live"] = job_id in JOB_TASKS
    return JSONResponse(content=job)

async def _job_cancel(job_id: str) -> JSONResponse:
    job = _job_fetch(job_id)
    if job is None:
        return JSONResponse(content={"error": "job introuvable"}, status_code=404)
    task = JOB_TASKS.get(job_id)
    if task is not None and not task.done():
        task.cancel()
        for _ in range(50):
            if task.done():
                break
            await asyncio.sleep(0.05)
        _job_set(job_id, status="cancelled", completed=time.time())
    elif job["status"] in ("queued", "running"):
        _job_set(job_id, status="cancelled", completed=time.time())
    return JSONResponse(content=_job_fetch(job_id) or job)

@app.delete("/jobs/{job_id}")
async def delete_job(job_id: str) -> JSONResponse:
    return await _job_cancel(job_id)

@app.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> JSONResponse:
    return await _job_cancel(job_id)

# --- Runners de jobs enregistres (reels : aucune valeur simulee) ---------

async def _runner_sleep(job_id: str, params: Dict[str, Any], report: Any) -> str:
    """Runner de controle : permet de verifier progression et annulation."""
    steps = max(1, min(120, int(params.get("steps") or 10)))
    delay = float(params.get("delay") or 0.5)
    for i in range(steps):
        await asyncio.sleep(delay)
        report((i + 1) / steps, f"etape {i + 1}/{steps}")
    return f"termine en {steps} etapes"


async def _runner_http_probe(job_id: str, params: Dict[str, Any], report: Any) -> str:
    """Runner reel : requete HTTP et remontee de la taille recue."""
    url = str(params.get("url") or "")
    if not url.startswith(("http://", "https://")):
        raise ValueError("params.url doit commencer par http:// ou https://")
    report(0.1, f"connexion a {url}")
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
        resp = await c.get(url)
    report(0.9, f"{resp.status_code} - {len(resp.content)} octets")
    return f"{resp.status_code} {url} ({len(resp.content)} octets)"


async def _runner_video_render(job_id: str, params: Dict[str, Any], report: Any) -> str:
    """Rendu video long (studio Remotion) avec progression reelle."""
    try:
        from gateway import video_studio as vs
    except ImportError:
        import video_studio as vs  # type: ignore
    keyword = str(params.get("keyword") or params.get("spec") or "video")
    slogan = str(params.get("slogan") or "")
    model = vs.check_model(str(params.get("model") or "quote_cinematic"))
    duration = float(params.get("duration") or 6.0)
    report(0.05, "preparation du projet")
    lines = params.get("lines")
    if not isinstance(lines, list) or not lines:
        try:
            from gateway.video_render import extract_lines
        except ImportError:
            from video_render import extract_lines  # type: ignore
        lines = extract_lines(keyword, slogan or None)
    res = await asyncio.to_thread(
        lambda: vs.render(keyword, lines, duration, model,
                          on_progress=lambda p, msg: report(p, msg)))
    report(1.0, "rendu termine")
    return (f"{res['path']} ({res.get('width')}x{res.get('height')}, "
            f"{res.get('frames')} frames, {res.get('duration')}s)")


async def _runner_pdf_ocr(job_id: str, params: Dict[str, Any], report: Any) -> str:
    """OCR long via PDFSurgeon (suivi en 2 etapes)."""
    try:
        from gateway import tools_pdf
    except ImportError:
        import tools_pdf  # type: ignore
    report(0.1, "ouverture de la session PDFSurgeon")
    out = await tools_pdf.tool_pdf_ocr(params)
    report(0.95, "extraction terminee")
    if str(out).startswith("Erreur"):
        raise RuntimeError(str(out))
    return str(out)[:4000]


async def _runner_deep_research(job_id: str, params: Dict[str, Any], report: Any) -> str:
    """Enquete approfondie en job (pc_app /api/research + suivi)."""
    query = str(params.get("query") or params.get("topic") or "").strip()
    if not query:
        raise ValueError("'query' requis")
    mission = str(params.get("mission") or "auto")
    report(0.05, "lancement de l'enquete")
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(f"{PC_APP_BASE}/api/research", json={"query": query, "mission": mission})
    if r.status_code != 200:
        raise RuntimeError(f"pc_app HTTP {r.status_code}: {r.text[:200]}")
    deadline = time.time() + float(params.get("timeout") or 600)
    last: Dict[str, Any] = {}
    while time.time() < deadline:
        await asyncio.sleep(3)
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                st = await c.get(f"{PC_APP_BASE}/api/research/status")
            last = (st.json().get("state") or {}) if st.status_code == 200 else {}
        except httpx.HTTPError:
            continue
        rounds = int(last.get("round") or 0)
        report(min(0.9, 0.1 + rounds * 0.1), f"tour {rounds}")
        if str(last.get("status")) in ("done", "error", "cancelled"):
            break
    report(1.0, "enquete terminee")
    report_text = str(last.get("report") or "").strip()
    if not report_text:
        raise RuntimeError(f"enquete non terminee (statut {last.get('status')})")
    return report_text[:6000]


async def _runner_taskflow(job_id: str, params: Dict[str, Any], report: Any) -> str:
    """Grande tache pc_app en job (plan + execution + rapport)."""
    try:
        from gateway import tools_agents
    except ImportError:
        import tools_agents  # type: ignore
    report(0.1, "lancement de la grande tache")
    out = await tools_agents.tool_taskflow(params)
    report(0.95, "grande tache terminee")
    if str(out).startswith("Erreur"):
        raise RuntimeError(str(out))
    return str(out)[:6000]


JOB_RUNNERS["sleep"] = _runner_sleep
JOB_RUNNERS["http_probe"] = _runner_http_probe
JOB_RUNNERS["video_render"] = _runner_video_render
JOB_RUNNERS["pdf_ocr"] = _runner_pdf_ocr
JOB_RUNNERS["deep_research"] = _runner_deep_research
JOB_RUNNERS["taskflow"] = _runner_taskflow


async def _book_llm(payload: dict) -> dict:
    if _coupe_actif():
        raise RuntimeError("Génération arrêtée par le coupe-circuit.")
    status, data, err = await _llm_json(payload, PRIORITY_AGENT, "infinite-bookshelf")
    if status != 200 or err or not isinstance(data, dict) or data.get("error"):
        detail = data.get("error") if isinstance(data, dict) else "réponse invalide"
        raise RuntimeError(f"Modèle indisponible pour le livre : {err or detail or status}")
    return data


async def _book_export_pdf(job_id: str, title: str, content: str) -> Path:
    # Reuse the existing PDF exporter; the book ID prevents overwriting.
    path = book_tools.books.root() / "shared" / "pdf" / f"{job_id}.pdf"
    result = await _execute_tool_impl("pdf_export", {
        "file": str(path), "title": title, "content": content}, "books")
    if str(result).startswith("Erreur") or not path.is_file() or not path.stat().st_size:
        raise RuntimeError(f"Export PDF du livre impossible : {result}")
    return path


async def _runner_book(job_id: str, params: dict, report: Any) -> str:
    params = book_tools.books.validate(params)
    def progress(value: float, message: str = "") -> None:
        report(value, message)
        from gateway.agent.workflow import report_workflow_progress
        report_workflow_progress(phase=message, progress=value, job_id=job_id)
    result = await asyncio.wait_for(book_tools.books.generate(
        job_id, params, _book_llm, progress, _book_export_pdf), timeout=params["timeout"])
    _job_set(job_id, output_path=result["file"])
    # The complete outline remains on disk, never truncated in a job result.
    result.pop("outline", None)
    result.pop("topic", None)
    return json.dumps(result, ensure_ascii=False)


async def _book_generate(params: dict) -> dict:
    if _coupe_actif():
        raise RuntimeError("Coupe-circuit actif.")
    job = _submit_job("book_generate", params, "infinite-bookshelf")
    task = JOB_TASKS[job["id"]]
    try:
        await task
    except asyncio.CancelledError:
        task.cancel()
        if (_job_fetch(job["id"]) or {}).get("status") in ("queued", "running"):
            _job_set(job["id"], status="cancelled", completed=time.time())
        raise
    job = _job_fetch(job["id"])
    if job["status"] != "done":
        raise RuntimeError(f"Livre {job['id']} ({job['status']}) : {job.get('error') or 'génération interrompue'}")
    return json.loads(job["result"])


JOB_RUNNERS["book_generate"] = _runner_book
book_tools.bind(_book_generate)


@app.get("/books/status")
async def books_status() -> JSONResponse:
    state = book_tools.books.status()
    return JSONResponse(content=state, status_code=200 if state["ok"] else 503)


@app.get("/books")
async def books_list(query: str = "", limit: int = 30) -> dict:
    return {"books": book_tools.books.list_books(query, limit)}


@app.post("/books/create", status_code=201)
async def books_create(request: Request) -> JSONResponse:
    try:
        params = book_tools.books.validate(await _request_json(request))
    except (ValueError, TypeError) as exc:
        return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=400)
    if _coupe_actif():
        return JSONResponse(content={"ok": False, "error": "Coupe-circuit actif."}, status_code=409)
    return JSONResponse(content=_submit_job("book_generate", params, "infinite-bookshelf"), status_code=201)


@app.get("/books/{book_id}")
async def books_get(book_id: str) -> JSONResponse:
    try:
        return JSONResponse(content=book_tools.books.get_book(book_id))
    except (ValueError, FileNotFoundError) as exc:
        return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=404)


@app.on_event("startup")
async def books_recover() -> None:
    # A gateway restart never silently replays a partly generated book.
    with _db_session() as conn:
        rows = conn.execute("SELECT id,metadata FROM jobs WHERE status IN ('queued','running')").fetchall()
    for job_id, metadata in rows:
        try:
            kind = json.loads(metadata or "{}").get("kind")
        except (ValueError, AttributeError):
            continue
        if kind == "book_generate":
            _job_set(job_id, status="interrupted", completed=time.time(),
                     error_text="Gateway redémarrée ; les chapitres partiels restent dans shared/infinite_books.")
    book_tools.books.recover()


@app.on_event("shutdown")
async def books_shutdown() -> None:
    tasks = [task for task in JOB_TASKS.values() if task.get_name().startswith("book_generate:")]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

# Reverse proxy routes

# --- Generic proxy helper (fixed signature: accepts host+port OR full base URL) ---

async def _proxy_route(request: Request, host_or_base: str, port_or_path: str,
                       path: str | None = None, prefix: str = "") -> Response:
    """Reverse-proxy a request, passing through *any* content type (HTML, JSON, CSS, JS, etc.).

    Accepts two calling conventions:
      _proxy_route(request, host, port, path)   – builds http://host:port/path
      _proxy_route(request, base_url, path)     – uses base_url directly

    `prefix` réécrit les URLs racine des pages embarquées (/assets/app.js ->
    /chat/assets/app.js), sinon le navigateur les demande à la gateway et prend
    un 404 (audit 2026-11-28).
    """
    if path is None:
        # 2-arg form: (base_url, path)
        url = f"{host_or_base}{port_or_path}"
    else:
        # 3-arg form: (host, port, path)
        url = f"http://{host_or_base}:{port_or_path}{path}"
    # Ne pas perdre les parametres de requete (?q=…, ?limit=…).
    if request.url.query:
        url += ("&" if "?" in url else "?") + request.url.query

    body = None
    try:
        body = await request.body()
        if not body:
            body = None
    except Exception:
        body = None

    fwd_headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in ("host", "content-length", "transfer-encoding")}

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
        try:
            resp = await client.request(
                method=request.method,
                url=url,
                content=body,
                headers=fwd_headers,
            )
        except httpx.RequestError as e:
            return JSONResponse(content={"error": str(e)}, status_code=502)

    # Build response headers, dropping hop-by-hop headers
    resp_headers = {k: v for k, v in resp.headers.items()
                    if k.lower() not in ("transfer-encoding", "content-encoding",
                                          "content-length", "connection")}

    content_type = resp.headers.get("content-type", "application/octet-stream")
    content = resp.content
    if prefix and ("text/html" in content_type.lower() or "text/css" in content_type.lower()):
        text = resp.text
        if "text/html" in content_type.lower():
            text = re.sub(
                r'(\b(?:src|href|action)=["\'])/(?!/)',
                lambda m: f"{m.group(1)}{prefix}/",
                text,
            )
        else:
            text = re.sub(
                r"url\(([\"']?)/(?!/)",
                lambda m: f"url({m.group(1)}{prefix}/",
                text,
            )
        content = text.encode("utf-8", "replace")

    return Response(
        content=content,
        status_code=resp.status_code,
        headers=resp_headers,
        media_type=content_type,
    )

# --- JSON API proxy routes (existing, now with fixed signature) ---

@app.api_route("/chat/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_chat_api(request: Request, path: str) -> Response:
    return await _proxy_route(request, APP_CONFIG["pc_app"]["host"], APP_CONFIG["pc_app"]["port"], f"/api/{path}")

@app.api_route("/code/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_code_api(request: Request, path: str) -> Response:
    return await _proxy_route(request, APP_CONFIG["coderr"]["host"], APP_CONFIG["coderr"]["port"], f"/api/{path}")

@app.api_route("/video/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_video_api(request: Request, path: str) -> Response:
    return await _proxy_route(request, APP_CONFIG["youtube"]["host"], APP_CONFIG["youtube"]["port"], f"/api/{path}")

@app.api_route("/pdf/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_pdf_api(request: Request, path: str) -> Response:
    return await _proxy_route(request, APP_CONFIG["edit pdf"]["host"], APP_CONFIG["edit pdf"]["port"], f"/api/{path}")

@app.api_route("/llm", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_llm(request: Request) -> Response:
    return await _proxy_route(request, LLM_BASE_URL, "/v1/chat/completions")

@app.api_route("/web/search", methods=["GET", "POST"])
async def proxy_web_search(request: Request) -> Response:
    """Proxy vers pc_app /api/web/search — pc_app n'accepte que GET ?q=…
    Un POST JSON {"query": …} est donc traduit en GET, sinon 422/405."""
    if request.method == "POST":
        try:
            payload = await _request_json(request)
        except Exception:
            payload = {}
        q = ""
        if isinstance(payload, dict):
            q = str(payload.get("q") or payload.get("query") or "").strip()
        if not q:
            return JSONResponse(content={"error": "'query' ou 'q' requis"}, status_code=400)
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
                resp = await client.get(f"{PC_APP_BASE}/api/web/search", params={"q": q})
            return Response(content=resp.content, status_code=resp.status_code,
                            media_type=resp.headers.get("content-type", "application/json"))
        except httpx.HTTPError as exc:
            return JSONResponse(content={"error": f"service web indisponible: {exc}"}, status_code=502)
    return await _proxy_route(request, APP_CONFIG["pc_app"]["host"], APP_CONFIG["pc_app"]["port"], "/api/web/search")

@app.api_route("/research", methods=["GET", "POST"])
async def proxy_research(request: Request) -> Response:
    return await _proxy_route(request, APP_CONFIG["pc_app"]["host"], APP_CONFIG["pc_app"]["port"], "/api/research")

# --- HTML UI proxy routes (serve full web UIs for portal iframes) ---

@app.get("/agent")
async def proxy_agent_ui(request: Request) -> Response:
    """Coderr web UI (alias: /agent) — redirection vers /agent/ pour que les
    assets relatifs (style.css, app.js) se résolvent sous le préfixe proxy."""
    return RedirectResponse(url="/agent/", status_code=307)

@app.get("/agent/{path:path}")
async def proxy_agent_assets(request: Request, path: str) -> Response:
    """Coderr sub-resources (CSS, JS, images, etc.)"""
    return await _proxy_route(request, APP_CONFIG["coderr"]["host"], APP_CONFIG["coderr"]["port"], f"/{path}", prefix="/agent")

@app.get("/chat")
async def proxy_chat_ui(request: Request) -> Response:
    """pc_app web UI"""
    return RedirectResponse(url="/chat/", status_code=307)

@app.get("/chat/{path:path}")
async def proxy_chat_assets(request: Request, path: str) -> Response:
    """pc_app sub-resources"""
    return await _proxy_route(request, APP_CONFIG["pc_app"]["host"], APP_CONFIG["pc_app"]["port"], f"/{path}", prefix="/chat")

@app.get("/code")
async def proxy_code_ui(request: Request) -> Response:
    """Coderr web UI (alias: /code)"""
    return RedirectResponse(url="/code/", status_code=307)

@app.get("/code/{path:path}")
async def proxy_code_assets(request: Request, path: str) -> Response:
    """Coderr sub-resources"""
    return await _proxy_route(request, APP_CONFIG["coderr"]["host"], APP_CONFIG["coderr"]["port"], f"/{path}", prefix="/code")

@app.get("/video")
async def proxy_video_ui(request: Request) -> Response:
    """YouTube clipper web UI"""
    return RedirectResponse(url="/video/", status_code=307)

@app.get("/video/{path:path}")
async def proxy_video_assets(request: Request, path: str) -> Response:
    """YouTube clipper sub-resources"""
    return await _proxy_route(request, APP_CONFIG["youtube"]["host"], APP_CONFIG["youtube"]["port"], f"/{path}", prefix="/video")

@app.get("/pdf")
async def proxy_pdf_ui(request: Request) -> Response:
    """Edit-PDF web UI"""
    return RedirectResponse(url="/pdf/", status_code=307)

@app.get("/pdf/{path:path}")
async def proxy_pdf_assets(request: Request, path: str) -> Response:
    """Edit-PDF sub-resources"""
    return await _proxy_route(request, APP_CONFIG["edit pdf"]["host"], APP_CONFIG["edit pdf"]["port"], f"/{path}", prefix="/pdf")

# --- Status endpoint ---

@app.get("/status")
async def service_status() -> JSONResponse:
    """Return JSON health status of every backend service + queue + RAM."""
    services = {
        "pc_app (chat)":  {"host": APP_CONFIG["pc_app"]["host"],   "port": APP_CONFIG["pc_app"]["port"]},
        "coderr (agent/code)": {"host": APP_CONFIG["coderr"]["host"], "port": APP_CONFIG["coderr"]["port"]},
        "edit_pdf":       {"host": APP_CONFIG["edit pdf"]["host"],  "port": APP_CONFIG["edit pdf"]["port"]},
        "youtube_clipper":{"host": APP_CONFIG["youtube"]["host"],   "port": APP_CONFIG["youtube"]["port"]},
        "llm_engine":     {"url": LLM_BASE_URL},
    }
    result: dict[str, dict] = {}
    async with httpx.AsyncClient(timeout=3) as client:
        for name, cfg in services.items():
            url = cfg.get("url") or f"http://{cfg['host']}:{cfg['port']}/"
            try:
                resp = await client.get(url)
                result[name] = {"status": "up", "http_code": resp.status_code}
            except Exception as e:
                result[name] = {"status": "down", "error": str(e)[:200]}
    # Champs pour la barre superieure de l'onglet Agent (file reelle + RAM).
    queue_info = {"pending": len(_queue)}
    if _slots is not None:
        queue_info["active"] = PARALLEL_SLOTS - _slots._value  # type: ignore[attr-defined]
        queue_info["slots"] = PARALLEL_SLOTS
    ram = None
    try:
        import psutil
        ram = round(psutil.virtual_memory().percent, 1)
    except Exception:
        pass
    return JSONResponse(content={"services": result, "queue": queue_info,
                                 "ram_percent": ram, "timestamp": time.time()})

@app.get("/miniverse/status")
async def miniverse_status() -> JSONResponse:
    enabled = bool((_CFG.get("miniverse") or {}).get("enabled"))
    work = await asyncio.to_thread(CHEF.engine.active_work)
    agents = []
    connected = False
    if enabled:
        try:
            async with httpx.AsyncClient(timeout=2) as client:
                upstream = await client.get(f"http://127.0.0.1:{_miniverse_port()}/api/agents")
                upstream.raise_for_status()
                payload = upstream.json()
            agents = payload.get("agents", []) if isinstance(payload, dict) else payload
            connected = isinstance(agents, list)
        except (httpx.HTTPError, ValueError):
            pass
    return JSONResponse({"ok": True, "enabled": enabled, "connected": connected,
                         "port": _miniverse_port(), "activity": work,
                         "projection": MINIVERSE_HEALTH, "agents": agents if connected else []},
                        headers={"Cache-Control": "no-store"})


@app.get("/miniverse", include_in_schema=False)
async def miniverse_visual_page() -> Response:
    page = PORTAL_DIR / "miniverse.html"
    return FileResponse(page, headers={"Cache-Control": "no-store"})



def _portal_page_response() -> Response:
    """Sert le portail en injectant le jeton local (s'il est configuré)."""
    if not PORTAL_HTML.exists():
        return JSONResponse(content={"error": "Portal not found"}, status_code=404)
    try:
        text = PORTAL_HTML.read_text(encoding="utf-8")
    except OSError:
        return FileResponse(PORTAL_HTML)
    # Remplacement CIBLÉ dans la balise meta : ne touche pas au script qui
    # contient le même préfixe (sinon un jeton avec apostrophe casserait le JS).
    needle = 'content="__GATEWAY_LOCAL_TOKEN__"'
    text = text.replace(needle, f'content="{_html_escape(LOCAL_TOKEN, quote=True)}"')
    return HTMLResponse(text, headers={"Cache-Control": "no-store"})


@app.get("/", include_in_schema=False)
async def portal_root() -> Response:
    return _portal_page_response()

@app.get("/introspection/status")
async def introspection_status() -> JSONResponse:
    from gateway.agent.capability_introspector import get_introspector
    introspector = get_introspector()
    report = introspector.introspection_report()
    return JSONResponse(content=report)

@app.get("/introspection/capabilities")
async def introspection_capabilities() -> JSONResponse:
    "Get detailed capability information."
    introspector = get_introspector()
    caps = introspector.get_capabilities()
    return JSONResponse(content={"ok": True, "capabilities": [c.name for c in caps]})

@app.get("/skill-acquisition/analyze")
async def analyze_skill_gap(
    objective: str = "",
    requirement: str = ""
) -> JSONResponse:
    sa = get_skill_acquisition()
    gap = sa.analyze_skill_gap(objective, {})
    missing = [c["name"] for c in gap.get("missing_capabilities", [])]
    return JSONResponse(content={"ok": True, "missing_capabilities": missing})

@app.get("/skill-acquisition/develop")
async def develop_skill(
    objective: str = "",
    context: str = ""
) -> JSONResponse:
    "Develop a new skill for a task objective."
    sa = get_skill_acquisition()
    skill = sa.develop_skill(objective, context=context)
    if skill:
        return JSONResponse(content={
            "ok": True,
            "skill": {
                "name": skill.name,
                "version": skill.version,
                "description": skill.description,
                "capabilities": skill.capabilities,
                "confidence": skill.confidence,
                "limitations": skill.limitations,
            }
        })
    else:
        return JSONResponse(content={
            "ok": False,
            "error": "No skill developed - may already exist or objective unclear"
        }, status_code=400)

@app.get("/skill-acquisition/acquire-for-task")
async def acquire_skill_for_task(
    task_id: str = "",
    objective: str = ""
) -> JSONResponse:
    "Acquire a skill for a specific task."
    sa = get_skill_acquisition()
    skill = sa.acquire_skill_for_task(task_id, objective)
    if skill:
        return JSONResponse(content={
            "ok": True,
            "skill": {
                "name": skill.name,
                "version": skill.version,
                "description": skill.description,
                "capabilities": skill.capabilities,
            }
        })
    else:
        return JSONResponse(content={
            "ok": False,
            "error": "No skill acquired"
        }, status_code=400)

@app.get("/portal", include_in_schema=False)
async def portal_page() -> Response:
    return _portal_page_response()

# ---------------------------------------------------------------------------
# Autonomous Mission Manager routes
# ---------------------------------------------------------------------------

@app.post("/mission/create")
async def mission_create(request: Request) -> JSONResponse:
    """Crée une nouvelle mission autonome."""
    try:
        body = await _request_json(request)
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    objective = body.get("objective", "")
    acceptance_criteria = body.get("acceptance_criteria")
    config = body.get("config")
    result = get_mission_manager().create_mission(
        objective=objective,
        acceptance_criteria=acceptance_criteria if isinstance(acceptance_criteria, dict) else None,
        config=config if isinstance(config, dict) else None,
    )
    return JSONResponse(content=result)

@app.get("/mission/{mission_id}")
async def mission_status(mission_id: str) -> JSONResponse:
    """Récupère l'état d'une mission."""
    result = get_mission_manager().get_mission(mission_id)
    return JSONResponse(content=result)

@app.get("/missions")
async def mission_list(status: str = "") -> JSONResponse:
    """Liste les missions."""
    result = get_mission_manager().list_missions(status if status else None)
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/add-task")
async def mission_add_task(request: Request, mission_id: str) -> JSONResponse:
    """Ajoute une tâche à une mission."""
    try:
        body = await _request_json(request)
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    result = get_mission_manager().add_task_to_mission(
        mission_id=mission_id,
        task_id=body.get("task_id", ""),
        title=body.get("title", ""),
        tool=body.get("tool", ""),
        kind=body.get("kind", "tool"),
        dependencies=body.get("dependencies"),
        priority=body.get("priority", 0.0),
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/start-task")
async def mission_start_task(request: Request, mission_id: str) -> JSONResponse:
    """Démarre l'exécution d'une tâche dans une mission."""
    try:
        body = await _request_json(request)
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    task_id = body.get("task_id", "")
    result = get_mission_manager().start_task_in_mission(
        mission_id=mission_id,
        task_id=task_id if task_id else None,
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/complete-task")
async def mission_complete_task(request: Request, mission_id: str) -> JSONResponse:
    """Termine l'exécution d'une tâche dans une mission."""
    try:
        body = await _request_json(request)
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    result = get_mission_manager().complete_task_in_mission(
        mission_id=mission_id,
        task_id=body.get("task_id", ""),
        success=body.get("success", True),
        output=body.get("output", ""),
        outputs=body.get("outputs"),
        error=body.get("error", ""),
        seconds=body.get("seconds"),
        used_llm=body.get("used_llm", False),
        recovery=body.get("recovery"),
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/checkpoint")
async def mission_checkpoint(request: Request, mission_id: str) -> JSONResponse:
    """Crée un point de contrôle de la mission."""
    try:
        body = await _request_json(request)
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    label = body.get("label", "") if isinstance(body, dict) else ""
    result = get_mission_manager().create_checkpoint_in_mission(
        mission_id=mission_id,
        label=label,
    )
    return JSONResponse(content=result)

@app.post("/mission/{mission_id}/complete")
async def mission_complete(request: Request, mission_id: str) -> JSONResponse:
    """Termine une mission."""
    try:
        body = await _request_json(request)
    except Exception:
        raise HTTPException(400, "corps JSON invalide")
    success = body.get("success", True)
    result = get_mission_manager().complete_mission(mission_id, success=success)
    return JSONResponse(content=result)

@app.get("/mission/{mission_id}/ready-tasks")
async def mission_ready_tasks(mission_id: str) -> JSONResponse:
    """Retourne les tâches prêtes à démarrer."""
    result = get_mission_manager().get_ready_tasks(mission_id)
    return JSONResponse(content=result)
