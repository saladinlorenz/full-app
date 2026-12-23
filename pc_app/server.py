#!/usr/bin/env python3
"""Local Chat - interface web ultra-legere pour llama.cpp.

Sert une interface statique et pilote un unique processus llama-server.
Aucune connexion externe n'est necessaire : tout reste sur la machine.
"""
from __future__ import annotations

import argparse
import atexit
import hmac
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pdf_extract
import psutil
import requests
import storage
import system_info
import uvicorn
import web_search
import deep_research
import taskflow
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

APP_VERSION = "1.3.0"
FROZEN = bool(getattr(sys, "frozen", False))
BASE = Path(__file__).resolve().parent
APP_HOME = Path(sys.executable).resolve().parent if FROZEN else BASE
STATIC = (Path(getattr(sys, "_MEIPASS", BASE)) if FROZEN else BASE) / "static"

DEFAULTS: dict[str, Any] = {
    "host": "0.0.0.0",
    "port": 8080,
    "engine_port": 8900,
    "models_dir": "../models_gguf",
    "bin_dir": "../llama_bin",
    "workspace_dir": "workspace",
    "pin": "",
    "default_model": "Qwen3.5-2B-Unredacted-MAX.Q4_K_M.gguf",
    "default_mmproj": "mmproj-BF16.gguf",
    "system_prompt": (
        "Tu es un assistant local, utile et direct. Reponds en francais par defaut, "
        "sauf si l'utilisateur demande une autre langue. Sois precis et concis, "
        "utilise du Markdown quand cela aide la lecture."
    ),
    "temperature": 0.2,
    "max_tokens": 768,
    "top_p": 0.95,
    "history_messages": 24,
    "max_upload_mb": 20,
    "max_pdf_mb": 50,
    "max_logs": 500,
    "warmup": True,
    "searxng_url": "",
    "web_search_pages": 3,
    "web_search_timeout": 8,
    "web_search_relay": True,
    "web_search_depth": 2,
    "web_search_results": 8,
    "web_search_planner": True,
    "web_search_research_rounds": 4,
    "web_search_research_budget": 240,
    "taskflow_max_tasks": 6,
    "taskflow_budget": 420,
}


def _load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = APP_HOME / "config.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass
    return cfg


CFG = _load_config()


def _resolve(value: str) -> Path:
    p = Path(str(value)).expanduser()
    return (p if p.is_absolute() else APP_HOME / p).resolve()


MODELS = _resolve(CFG["models_dir"])
BIN = _resolve(CFG["bin_dir"])
WORKSPACE = _resolve(CFG["workspace_dir"])
PORT = int(CFG["port"])
ENGINE_PORT = int(CFG["engine_port"])
ENGINE = f"http://127.0.0.1:{ENGINE_PORT}"
WORKSPACE.mkdir(parents=True, exist_ok=True)

# Gateway used by the sibling apps (set by start_all.py via LLM_BASE_URL).
GATEWAY_URL = os.getenv("LLM_BASE_URL", "http://127.0.0.1:8000")

# Applications that can be opened (and, when possible, started) from this UI.
APP_LAUNCHERS: dict[str, dict[str, Any]] = {
    "portal": {
        "label": "Portail",
        "icon": "globe",
        "url": "http://127.0.0.1:8000",
        "port": 8000,
        "cwd": str(BASE.parent),
        "cmd": [sys.executable, "-m", "uvicorn", "gateway.server:app",
                "--host", "127.0.0.1", "--port", "8000"],
        "env_engine": True,
    },
    "coderr": {
        "label": "Assistant code",
        "icon": "spark",
        "url": "http://127.0.0.1:8787",
        "port": 8787,
        "cwd": str(BASE.parent / "coderr" / "local-dev-agent"),
        "cmd": [sys.executable, "main.py", "serve"],
    },
    "edit_pdf": {
        "label": "Editeur PDF",
        "icon": "file",
        "url": "http://127.0.0.1:5100",
        "port": 5100,
        "cwd": str(BASE.parent / "edit pdf" / "pdfsurgeon"),
        "cmd": [sys.executable, "app.py"],
    },
    "youtube": {
        "label": "YouTube clipper",
        "icon": "download",
        "url": "http://127.0.0.1:5173",
        "port": 5173,
        "cwd": str(BASE.parent / "youtube" / "youtube_clipper"),
        "cmd": [("npm.cmd" if os.name == "nt" else "npm"), "run", "dev"],
    },
}
APP_PROCS: dict[str, subprocess.Popen] = {}

LOCK = threading.Lock()
RESEARCH_LOCK = threading.Lock()
RESEARCH: dict[str, Any] = {"run": None}
TASKFLOW_LOCK = threading.Lock()
TASKFLOW: dict[str, Any] = {"run": None}
START_TS = time.time()

STATE: dict[str, Any] = {
    "proc": None,
    "ps": None,
    "active": {},
    "loading": False,
    "error": "",
    "started_at": None,
}
TOTALS: dict[str, Any] = {
    "requests": 0,
    "prompt_tokens": 0,
    "completion_tokens": 0,
    "images": 0,
}
LAST_GEN: dict[str, Any] = {}

LOG_LINES: deque[dict[str, Any]] = deque(maxlen=max(100, int(CFG["max_logs"])))
LOG_SEQ = 0
LOG_LOCK = threading.Lock()

PIN = {"value": str(CFG.get("pin") or "")}
FAILS: dict[str, deque[float]] = {}
FAILS_LOCK = threading.Lock()

AGENT_TIMEOUT_S = 900
AGENT_STATE: dict[str, Any] = {
    "proc": None,
    "started": 0.0,
    "model": "",
    "stopped": False,
    "lines": deque(maxlen=500),
    "changed": [],
    "exit": None,
}
AGENT_STATE_LOCK = threading.Lock()
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def save_config() -> None:
    path = APP_HOME / "config.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(CFG, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def log(line: str) -> None:
    global LOG_SEQ
    text = str(line).rstrip("\r\n")[:4000]
    with LOG_LOCK:
        LOG_SEQ += 1
        LOG_LINES.append({"n": LOG_SEQ, "t": time.time(), "line": text})
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        pass


def app_log(line: str) -> None:
    log("[app] " + line)


def engine_command() -> str:
    return f"{ENGINE}/v1/chat/completions"


def engine_complete(prompt: str, max_tokens: int = 380, timeout: float = 20.0) -> str:
    """Completion non streamee du modele local (planification, notes, synthese)."""
    st = status()
    if not st["running"] or not st.get("ready"):
        raise RuntimeError("Le modele n'est pas charge.")
    payload: dict[str, Any] = {
        "model": "local",
        "messages": [{"role": "user", "content": str(prompt or "")}],
        "stream": False,
        "temperature": 0.2,
        "max_tokens": max(64, int(max_tokens)),
        "top_p": 0.9,
    }
    profile = model_profile(str((STATE.get("active") or {}).get("model") or ""))
    if profile.get("reasoning"):
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    response = requests.post(
        engine_command(),
        json=payload,
        timeout=(5, max(5.0, float(timeout or 20.0))),
        headers={"Content-Type": "application/json"},
    )
    if not response.ok:
        raise RuntimeError(engine_error_text(response.text))
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("Reponse du modele invalide") from exc
    return str(content or "")


def make_llm() -> Any:
    """Callback (prompt, timeout) -> texte pour les etapes de recherche web."""

    def call(prompt: str, timeout: float = 20.0) -> str:
        text = str(prompt or "").lower()
        heavy = any(key in text for key in ("rapport", "## synthese", "dossier d'enquete",
                                            "chef d'une enquete"))
        try:
            budget = max(10.0, float(timeout or 0)) or 20.0
        except (TypeError, ValueError):
            budget = 20.0
        return engine_complete(prompt, max_tokens=900 if heavy else 400, timeout=budget)

    return call


def planner_enabled() -> bool:
    return bool(CFG.get("web_search_planner", True))


def research_llm() -> Any:
    """LLM pour web_search/deep_research, ou None si le planificateur est desactive."""
    return make_llm() if planner_enabled() else None


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.35)
        return sock.connect_ex((host, int(port))) == 0


def lan_urls() -> list[str]:
    ips: list[str] = []
    try:
        for _, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family != socket.AF_INET:
                    continue
                ip = addr.address
                if ip.startswith("127.") or ip.startswith("169.254."):
                    continue
                if ip not in ips:
                    ips.append(ip)
    except psutil.Error:
        pass
    priority = sorted(ips, key=lambda ip: (not ip.startswith("192.168."), not ip.startswith("10."), ip))
    return [f"http://{ip}:{PORT}" for ip in priority]


def model_profile(name: str) -> dict[str, Any]:
    n = name.lower().replace("_", "-")
    if "qwen3.5" in n or "qwen35" in n:
        # libelle dynamique : taille (2B, 4B…) et variante (unredacted, abliterated…)
        size = ""
        match = re.search(r"(\d+(?:\.\d+)?)\s*-?b\b", n)
        if match:
            size = f" {match.group(1)}B"
        variant = ""
        if "abliterated" in n:
            variant = " Abliterated"
        elif "unredacted" in n:
            variant = " Unredacted"
        return {
            "label": f"Qwen3.5{size}{variant}".strip(),
            "note": f"Qwen3.5{size} non filtre, texte seul".strip(),
            "vision": False,
            "reasoning": True,
            "threads": 4,
            "context": 8192,
            "flash_attn": False,
            "disable_thinking": True,
        }
    if "qwen3" in n:
        return {
            "label": "Qwen3 0.6B",
            "note": "Le plus rapide, texte seul",
            "vision": False,
            "reasoning": True,
            "threads": 4,
            "context": 4096,
            "flash_attn": False,
            "disable_thinking": True,
            "extra_system": "/no_think\nRéponds directement, sans raisonnement visible.",
        }
    if "gemma-3n" in n:
        return {
            "label": "Gemma 3n E2B",
            "note": "Polyvalent et econome",
            "vision": False,
            "reasoning": False,
            "threads": 4,
            "context": 4096,
            "flash_attn": True,
            "disable_thinking": False,
        }
    if "gemma-4" in n:
        return {
            "label": "Gemma 4 E2B",
            "note": "Le plus capable, vision",
            "vision": True,
            "reasoning": True,
            "threads": 4,
            "context": 4096,
            "flash_attn": False,
            "disable_thinking": True,
        }
    if "gemma-3" in n:
        return {
            "label": "Gemma 3 1B",
            "note": "Equilibre qualite / vitesse",
            "vision": False,
            "reasoning": False,
            "threads": 8,
            "context": 4096,
            "flash_attn": True,
            "disable_thinking": False,
        }
    return {
        "label": name.rsplit(".", 1)[0],
        "note": "Modele local",
        "vision": False,
        "reasoning": False,
        "threads": max(1, min(8, (os.cpu_count() or 4))),
        "context": 4096,
        "flash_attn": False,
        "disable_thinking": False,
    }


def list_models() -> tuple[list[dict[str, Any]], list[str], str]:
    if not MODELS.is_dir():
        return [], [], f"Dossier de modeles introuvable : {MODELS}"
    files = sorted(MODELS.glob("*.gguf"), key=lambda p: p.name.lower())
    projectors = [p.name for p in files if "mmproj" in p.name.lower()]
    default_mmproj = str(CFG.get("default_mmproj") or "")
    if default_mmproj not in projectors:
        default_mmproj = projectors[0] if projectors else ""
    models: list[dict[str, Any]] = []
    for path in files:
        if "mmproj" in path.name.lower():
            continue
        try:
            size_mb = round(path.stat().st_size / 1024**2)
        except OSError:
            continue
        prof = model_profile(path.name)
        models.append(
            {
                "name": path.name,
                "label": prof["label"],
                "note": prof["note"],
                "mb": size_mb,
                "vision": prof["vision"],
                "reasoning": prof["reasoning"],
                "text_only": path.name.lower().startswith("qwen"),
                "recommended": {
                    "threads": prof["threads"],
                    "context": prof["context"],
                    "flash_attn": prof["flash_attn"],
                    "disable_thinking": prof["disable_thinking"],
                    "mmproj": default_mmproj if prof["vision"] else "",
                },
            }
        )
    return models, projectors, ""


def find_engine() -> Path:
    if not BIN.is_dir():
        raise HTTPException(404, f"Dossier du moteur introuvable : {BIN}")
    engines = sorted(BIN.rglob("llama-server.exe"))
    if not engines:
        raise HTTPException(
            404,
            "llama-server.exe est absent de llama_bin. Copie le moteur complet avec ses DLL.",
        )
    return engines[0].resolve()


def _log_reader(proc: subprocess.Popen) -> None:
    try:
        if proc.stdout is None:
            return
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if line:
                log(line)
    except (OSError, ValueError):
        pass
    finally:
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except (OSError, ValueError):
            pass


def stop_engine() -> None:
    proc = STATE.get("proc")
    STATE["proc"] = None
    STATE["ps"] = None
    STATE["active"] = {}
    STATE["started_at"] = None
    if proc is not None and proc.poll() is None:
        app_log("Arret du moteur")
        try:
            proc.terminate()
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                pass
        except OSError:
            pass


def stop_external_engine() -> None:
    """Stop a llama-server that this process did not spawn (e.g. an orphan)."""
    if not port_open(ENGINE_PORT):
        return
    try:
        connections = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError):
        return
    for conn in connections:
        try:
            local = getattr(conn, "laddr", None)
            if not local or local.port != ENGINE_PORT or not conn.pid:
                continue
            process = psutil.Process(conn.pid)
            if "llama" not in (process.name() or "").lower():
                continue
            app_log(f"Arret d'un moteur externe sur le port {ENGINE_PORT} (PID {conn.pid})")
            process.terminate()
            try:
                process.wait(timeout=6)
            except psutil.TimeoutExpired:
                process.kill()
        except (psutil.Error, OSError):
            continue


atexit.register(stop_engine)


_EXTERNAL_ENGINE_CACHE: dict[str, Any] = {"at": 0.0, "data": None}


def probe_external_engine(force: bool = False) -> dict[str, Any] | None:
    """Detecte un llama-server deja lance (gateway/launcher) sans le tuer.

    Le moteur du lanceur est proprietaire du port 8900. pc_app doit l'adopter
    comme client, pas lancer un second processus ni l'arreter.
    """
    now = time.time()
    cached = _EXTERNAL_ENGINE_CACHE.get("data")
    if not force and now - float(_EXTERNAL_ENGINE_CACHE.get("at") or 0.0) < 2.0:
        return cached if isinstance(cached, dict) else None
    result: dict[str, Any] | None = None
    if port_open(ENGINE_PORT):
        try:
            health = requests.get(ENGINE + "/health", timeout=1.5)
            if health.status_code == 200:
                props: dict[str, Any] = {}
                try:
                    payload = requests.get(ENGINE + "/props", timeout=1.5).json()
                    if isinstance(payload, dict):
                        props = payload
                except (requests.RequestException, ValueError):
                    props = {}
                raw_path = str(props.get("model_path") or props.get("model_alias") or "").strip()
                model = Path(raw_path).name if raw_path else ""
                settings = props.get("default_generation_settings") or {}
                context = settings.get("n_ctx") if isinstance(settings, dict) else None
                if not context:
                    context = props.get("n_ctx")
                pid = None
                try:
                    for conn in psutil.net_connections(kind="inet"):
                        local = getattr(conn, "laddr", None)
                        if local and local.port == ENGINE_PORT and conn.pid:
                            pid = conn.pid
                            break
                except (psutil.Error, OSError):
                    pid = None
                profile = model_profile(model) if model else {}
                active = {
                    "model": model,
                    "mmproj": "",
                    "threads": None,
                    "context": context,
                    "flash_attn": None,
                    "disable_thinking": bool(profile.get("disable_thinking", True)),
                    "load_s": None,
                    "external": True,
                    "owner": "gateway",
                }
                result = {"available": True, "pid": pid, "active": active}
        except requests.RequestException:
            result = None
    _EXTERNAL_ENGINE_CACHE["at"] = now
    _EXTERNAL_ENGINE_CACHE["data"] = result
    return result


def process_stats() -> tuple[float, int]:
    ps = STATE.get("ps")
    if ps is None:
        return 0.0, 0
    try:
        return round(ps.cpu_percent(None), 1), round(ps.memory_info().rss / 1024**2)
    except psutil.Error:
        return 0.0, 0


def status() -> dict[str, Any]:
    proc = STATE.get("proc")
    running = bool(proc is not None and proc.poll() is None)
    external = None if running else probe_external_engine()
    if proc is not None and proc.poll() is not None and not STATE["loading"]:
        if STATE.get("active") and not external:
            code = proc.returncode
            STATE["error"] = f"Le moteur s'est arrete (code {code}). Consulte les journaux."
            STATE["active"] = {}
            STATE["started_at"] = None
        STATE["ps"] = None
    if external:
        running = True
        STATE["active"] = dict(external.get("active") or {})
        STATE["error"] = ""
        if not STATE.get("started_at"):
            STATE["started_at"] = time.time()
    cpu, ram = process_stats() if (running and proc is not None) else (0.0, 0)
    active = dict(STATE.get("active") or {})
    pid = proc.pid if (running and proc is not None) else (external or {}).get("pid")
    return {
        "running": running,
        "loading": bool(STATE["loading"]),
        "ready": bool(running and active and not STATE["loading"]),
        "active": active,
        "model": active.get("model", ""),
        "mmproj": active.get("mmproj", ""),
        "threads": active.get("threads"),
        "context": active.get("context"),
        "flash_attn": active.get("flash_attn"),
        "disable_thinking": active.get("disable_thinking"),
        "load_s": active.get("load_s"),
        "pid": pid,
        "cpu": cpu,
        "ram_mb": ram,
        "uptime_s": round(time.time() - STATE["started_at"], 1) if STATE.get("started_at") else 0,
        "engine_port": ENGINE_PORT,
        "external": bool(external),
        "engine_owner": "gateway" if external else ("pc_app" if running else ""),
        "error": STATE.get("error", ""),
    }


def public_config() -> dict[str, Any]:
    return {
        "pin_set": bool(PIN["value"]),
        "default_model": CFG.get("default_model", ""),
        "default_mmproj": CFG.get("default_mmproj", ""),
        "system_prompt": CFG.get("system_prompt", ""),
        "temperature": CFG.get("temperature", 0.7),
        "max_tokens": CFG.get("max_tokens", 768),
        "top_p": CFG.get("top_p", 0.95),
        "history_messages": CFG.get("history_messages", 24),
        "max_upload_mb": CFG.get("max_upload_mb", 20),
        "max_pdf_mb": CFG.get("max_pdf_mb", 50),
        "warmup": bool(CFG.get("warmup", True)),
        "searxng_url": CFG.get("searxng_url", ""),
        "web_search_pages": CFG.get("web_search_pages", 3),
        "web_search_timeout": CFG.get("web_search_timeout", 8),
        "web_search_relay": bool(CFG.get("web_search_relay", True)),
        "web_search_depth": CFG.get("web_search_depth", 2),
        "web_search_results": CFG.get("web_search_results", 8),
        "web_search_planner": bool(CFG.get("web_search_planner", True)),
        "web_search_research_rounds": CFG.get("web_search_research_rounds", 4),
        "web_search_research_budget": CFG.get("web_search_research_budget", 240),
        "taskflow_max_tasks": CFG.get("taskflow_max_tasks", 6),
        "taskflow_budget": CFG.get("taskflow_budget", 420),
    }


def verify_pin(token: str) -> bool:
    return bool(PIN["value"]) and hmac.compare_digest(token or "", PIN["value"])


def workspace_path(name: str, must_exist: bool = False) -> Path:
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(400, "Nom de fichier manquant")
    rel = name.replace("\\", "/").strip().lstrip("/")
    if len(rel) > 240:
        raise HTTPException(400, "Nom de fichier trop long")
    path = (WORKSPACE / rel).resolve()
    try:
        path.relative_to(WORKSPACE)
    except ValueError:
        raise HTTPException(400, "Chemin interdit") from None
    if path == WORKSPACE:
        raise HTTPException(400, "Chemin invalide")
    if must_exist and not path.is_file():
        raise HTTPException(404, "Fichier absent")
    return path


def file_entry(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {"name": path.relative_to(WORKSPACE).as_posix(), "size": 0, "mtime": 0}
    return {
        "name": path.relative_to(WORKSPACE).as_posix(),
        "size": st.st_size,
        "mtime": st.st_mtime,
    }


def list_workspace_files() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    try:
        paths = sorted(WORKSPACE.rglob("*"))
    except OSError:
        return entries
    for path in paths[:2000]:
        if not path.is_file():
            continue
        rel = path.relative_to(WORKSPACE)
        if any(part.startswith(".") or part.startswith("~$") for part in rel.parts):
            continue
        entries.append(file_entry(path))
    return entries


SKIP_WORKSPACE_DIRS = {
    ".git",
    ".aider",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    ".idea",
    ".vscode",
    "site-packages",
}


def list_workspace_folders(limit: int = 2000) -> list[str]:
    folders: list[str] = []
    try:
        paths = sorted(WORKSPACE.rglob("*"))
    except OSError:
        return folders
    for path in paths:
        if len(folders) >= limit:
            break
        try:
            if not path.is_dir():
                continue
            rel = path.relative_to(WORKSPACE)
        except (OSError, ValueError):
            continue
        if any(part.startswith(".") or part.startswith("~$") for part in rel.parts):
            continue
        if any(part.lower() in SKIP_WORKSPACE_DIRS for part in rel.parts):
            continue
        folders.append(rel.as_posix())
    return folders


def workspace_folder_path(raw: Any) -> tuple[Path, str]:
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(400, "Nom de dossier manquant")
    if len(text) > 240:
        raise HTTPException(400, "Chemin trop long")
    normalized = text.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized) or "\0" in normalized:
        raise HTTPException(400, "Chemin interdit")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." or ":" in part for part in parts):
        raise HTTPException(400, "Chemin interdit")
    rel = Path(*parts)
    target = (WORKSPACE / rel).resolve()
    try:
        target.relative_to(WORKSPACE)
    except ValueError:
        raise HTTPException(400, "Chemin interdit") from None
    if target == WORKSPACE:
        raise HTTPException(400, "Chemin invalide")
    return target, rel.as_posix()


def normalize_messages(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise HTTPException(400, "Messages manquants")
    out: list[dict[str, Any]] = []
    total_chars = 0
    images = 0
    for item in raw[-80:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("system", "user", "assistant"):
            continue
        content = item.get("content")
        if isinstance(content, str):
            text = content[:200_000]
            total_chars += len(text)
            if text.strip():
                out.append({"role": role, "content": text})
            continue
        if not isinstance(content, list):
            continue
        parts: list[dict[str, Any]] = []
        for part in content[:8]:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype == "text":
                text = str(part.get("text") or "")[:200_000]
                total_chars += len(text)
                if text.strip():
                    parts.append({"type": "text", "text": text})
            elif ptype == "image_url":
                url = part.get("image_url")
                if isinstance(url, dict):
                    url = url.get("url")
                url = str(url or "")
                if not url.startswith("data:image/"):
                    raise HTTPException(400, "Image invalide : data URL attendue")
                if len(url) > 12 * 1024**2:
                    raise HTTPException(413, "Image trop volumineuse")
                images += 1
                parts.append({"type": "image_url", "image_url": {"url": url}})
        if parts:
            out.append({"role": role, "content": parts})
    if not out:
        raise HTTPException(400, "Aucun message valide")
    if total_chars > 500_000:
        raise HTTPException(413, "Conversation trop volumineuse")
    return out


def apply_extra_system(
    messages: list[dict[str, Any]], model_name: str, thinking: bool = False
) -> list[dict[str, Any]]:
    if thinking:
        return messages
    extra = model_profile(model_name).get("extra_system") or ""
    if not extra:
        return messages
    prepared = [dict(message) for message in messages]
    if prepared and prepared[0].get("role") == "system":
        prepared[0]["content"] = f"{extra}\n\n{prepared[0].get('content') or ''}".strip()
    else:
        prepared.insert(0, {"role": "system", "content": extra})
    return prepared


def last_user_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = " ".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ).strip()
        else:
            text = ""
        if text:
            return text[:800]
    return ""


def inject_system_context(messages: list[dict[str, Any]], context: str) -> list[dict[str, Any]]:
    if not context:
        return messages
    prepared = [dict(message) for message in messages]
    if prepared and prepared[0].get("role") == "system":
        prepared[0]["content"] = f"{prepared[0].get('content') or ''}\n\n{context}".strip()
    else:
        prepared.insert(0, {"role": "system", "content": context})
    return prepared


def trim_web_history(messages: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    systems = [message for message in messages if message.get("role") == "system"]
    rest = [message for message in messages if message.get("role") != "system"]
    return systems + rest[-limit:]


def messages_have_image(messages: list[dict[str, Any]]) -> bool:
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(p.get("type") == "image_url" for p in content):
            return True
    return False


def engine_error_text(text: str) -> str:
    try:
        obj = json.loads(text)
        err = obj.get("error", obj)
        if isinstance(err, dict):
            err = err.get("message") or err.get("detail") or json.dumps(err, ensure_ascii=False)
        return str(err)[:900]
    except (ValueError, TypeError):
        return text.strip()[:900] or "Erreur inconnue du moteur"


def _sse(payload: dict[str, Any]) -> bytes:
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")


def _clean_output(text: str) -> list[str]:
    text = ANSI_RE.sub("", str(text or "")).replace("\ufeff", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line.rstrip() for line in text.split("\n") if line.strip()]


def find_aider() -> str:
    candidates: list[Path | str | None] = []
    override = os.environ.get("LOCALCHAT_AIDER")
    if override:
        candidates.append(override)
    if os.name == "nt":
        candidates.append(APP_HOME / ".aider-venv" / "Scripts" / "aider.exe")
    else:
        candidates.append(APP_HOME / ".aider-venv" / "bin" / "aider")
    candidates.append(shutil.which("aider"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    raise HTTPException(
        503,
        "Aider n'est pas installe. Lance: python -m pip install aider-chat "
        "ou cree .aider-venv dans le dossier de l'application.",
    )


def workspace_files(limit: int = 40, max_bytes: int = 300_000) -> list[str]:
    skip_dirs = {".git", ".aider", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", ".idea", ".vscode"}
    files: list[str] = []
    try:
        entries = sorted(WORKSPACE.rglob("*"))
    except OSError:
        return files
    for path in entries:
        if len(files) >= limit:
            break
        try:
            if not path.is_file():
                continue
            rel = path.relative_to(WORKSPACE)
            if any(part.lower() in skip_dirs for part in rel.parts):
                continue
            if path.name.startswith(".aider"):
                continue
            if path.stat().st_size > max_bytes:
                continue
            with path.open("rb") as handle:
                if b"\0" in handle.read(4096):
                    continue
            files.append(rel.as_posix())
        except (OSError, ValueError):
            continue
    return files


def workspace_is_git() -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(WORKSPACE), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return result.returncode == 0 and result.stdout.strip().lower() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def workspace_snapshot() -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    try:
        entries = WORKSPACE.rglob("*")
        for path in entries:
            try:
                if not path.is_file():
                    continue
                rel = path.relative_to(WORKSPACE)
                if any(part.lower().startswith(".aider") for part in rel.parts):
                    continue
                if any(part.lower() in {".git", "__pycache__"} for part in rel.parts):
                    continue
                stat = path.stat()
                snap[rel.as_posix()] = (stat.st_mtime_ns, stat.st_size)
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return snap


def workspace_changes(before: dict[str, tuple[int, int]], is_git: bool) -> tuple[list[dict[str, str]], str]:
    # On compare l'INSTANTANE du workspace avant/apres, jamais `git status` :
    # le workspace est imbrique dans un depot plus large, donc `git status`
    # remontait les modifications pre-existantes du depot (faux positifs :
    # aider n'avait rien touche mais 12 fichiers etaient annonces modifies).
    after = workspace_snapshot()
    changed: list[dict[str, str]] = []
    for path in sorted(set(before) | set(after)):
        old = before.get(path)
        new = after.get(path)
        if old is None:
            changed.append({"status": "A", "path": path})
        elif new is None:
            changed.append({"status": "D", "path": path})
        elif old != new:
            changed.append({"status": "M", "path": path})
    changed = changed[:80]
    diff = ""
    if is_git and changed:
        paths = [c["path"] for c in changed if c["status"] != "A"]
        if paths:
            try:
                result = subprocess.run(
                    ["git", "-C", str(WORKSPACE), "diff", "--stat", "--", *paths],
                    capture_output=True, text=True, timeout=10)
                diff = result.stdout.strip()[:4000]
            except (OSError, subprocess.SubprocessError):
                diff = ""
    return changed, diff


def terminate_agent() -> bool:
    with AGENT_STATE_LOCK:
        proc = AGENT_STATE.get("proc")
        if proc is not None and proc.poll() is None:
            AGENT_STATE["stopped"] = True
            try:
                proc.terminate()
                proc.wait(timeout=4)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
            return True
    return False


def require_local(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "Endpoint reserve au moteur local")


try:
    storage.init_db()
except Exception as exc:
    app_log(f"Stockage local indisponible : {exc}")


app = FastAPI(title="Local Chat", version=APP_VERSION, docs_url=None, redoc_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    host = request.client.host if request.client else ""
    local_agent = path.startswith("/api/agent/v1/") and host in ("127.0.0.1", "::1", "localhost")
    if PIN["value"] and path.startswith("/api/") and path not in ("/api/info", "/api/auth") and not local_agent:
        token = request.headers.get("x-pin") or request.query_params.get("pin") or ""
        if not verify_pin(token):
            return JSONResponse({"detail": "PIN requis ou incorrect"}, status_code=401)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    # Intégration portail (mission LLM Pilot) : l'interface doit pouvoir être
    # affichée dans une iframe depuis le portail local (ports 8000/8001), tout
    # en restant fermée au reste du web. X-Frame-Options: DENY est remplacé par
    # CSP frame-ancestors (les deux ensemble seraient contradictoires ; CSP
    # prime dans les navigateurs modernes et permet une liste d'origines).
    response.headers.setdefault(
        "Content-Security-Policy",
        "frame-ancestors 'self' http://127.0.0.1:8000 http://localhost:8000",
    )
    return response


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "version": APP_VERSION}


@app.get("/api/info")
def api_info() -> dict[str, Any]:
    models, projectors, model_error = list_models()
    vm = psutil.virtual_memory()
    return {
        "app": "Local Chat",
        "version": APP_VERSION,
        "pin_required": bool(PIN["value"]),
        "lan_urls": lan_urls(),
        "port": PORT,
        "engine_port": ENGINE_PORT,
        "models_dir": str(MODELS),
        "bin_dir": str(BIN),
        "workspace": str(WORKSPACE),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "ram_total_gb": round(vm.total / 1024**3, 1),
        "ram_available_gb": round(vm.available / 1024**3, 1),
        "models": models,
        "projectors": projectors,
        "model_error": model_error,
        "config": public_config(),
        "started_at": START_TS,
    }


@app.post("/api/auth")
def api_auth(data: dict, request: Request) -> dict[str, Any]:
    if not PIN["value"]:
        return {"ok": True, "protected": False}
    ip = request.client.host if request.client else "local"
    now = time.time()
    with FAILS_LOCK:
        attempts = FAILS.setdefault(ip, deque(maxlen=12))
        while attempts and now - attempts[0] > 60:
            attempts.popleft()
        if len(attempts) >= 8:
            raise HTTPException(429, "Trop de tentatives. Reessaie dans une minute.")
    token = str(data.get("pin") or "")
    if not verify_pin(token):
        with FAILS_LOCK:
            FAILS.setdefault(ip, deque(maxlen=12)).append(now)
        raise HTTPException(401, "PIN incorrect")
    with FAILS_LOCK:
        FAILS.pop(ip, None)
    return {"ok": True, "protected": True}


@app.get("/api/config")
def api_get_config() -> dict[str, Any]:
    return public_config()


@app.put("/api/config")
def api_put_config(data: dict) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Configuration invalide")
    try:
        if "pin" in data:
            pin = str(data.get("pin") or "").strip()
            if len(pin) > 64:
                raise HTTPException(400, "PIN trop long (64 caracteres max)")
            CFG["pin"] = pin
            PIN["value"] = pin
        if "system_prompt" in data:
            CFG["system_prompt"] = str(data.get("system_prompt") or "")[:20_000]
        if "temperature" in data:
            CFG["temperature"] = max(0.0, min(2.0, float(data.get("temperature"))))
        if "max_tokens" in data:
            CFG["max_tokens"] = max(64, min(4096, int(data.get("max_tokens"))))
        if "top_p" in data:
            CFG["top_p"] = max(0.1, min(1.0, float(data.get("top_p"))))
        if "history_messages" in data:
            CFG["history_messages"] = max(2, min(60, int(data.get("history_messages"))))
        if "default_model" in data:
            name = str(data.get("default_model") or "")
            if name and not (MODELS / name).is_file():
                raise HTTPException(400, "Modele par defaut introuvable")
            CFG["default_model"] = name
        if "default_mmproj" in data:
            name = str(data.get("default_mmproj") or "")
            if name and not (MODELS / name).is_file():
                raise HTTPException(400, "Projecteur introuvable")
            CFG["default_mmproj"] = name
        if "max_upload_mb" in data:
            CFG["max_upload_mb"] = max(1, min(100, int(data.get("max_upload_mb"))))
        if "max_pdf_mb" in data:
            CFG["max_pdf_mb"] = max(1, min(200, int(data.get("max_pdf_mb"))))
        if "warmup" in data:
            CFG["warmup"] = bool(data.get("warmup"))
        if "searxng_url" in data:
            raw_url = str(data.get("searxng_url") or "").strip()
            if raw_url:
                parsed = urlparse(raw_url)
                if parsed.scheme not in ("http", "https") or not parsed.hostname:
                    raise HTTPException(400, "URL SearXNG invalide")
                if parsed.username or parsed.password:
                    raise HTTPException(400, "URL SearXNG sans identifiants")
            CFG["searxng_url"] = raw_url[:500]
        if "web_search_pages" in data:
            CFG["web_search_pages"] = max(1, min(5, int(data.get("web_search_pages"))))
        if "web_search_timeout" in data:
            CFG["web_search_timeout"] = max(3, min(20, int(data.get("web_search_timeout"))))
        if "web_search_relay" in data:
            CFG["web_search_relay"] = bool(data.get("web_search_relay"))
        if "web_search_depth" in data:
            CFG["web_search_depth"] = max(0, min(3, int(data.get("web_search_depth"))))
        if "web_search_results" in data:
            CFG["web_search_results"] = max(4, min(12, int(data.get("web_search_results"))))
        if "web_search_planner" in data:
            CFG["web_search_planner"] = bool(data.get("web_search_planner"))
        if "web_search_research_rounds" in data:
            CFG["web_search_research_rounds"] = max(2, min(6, int(data.get("web_search_research_rounds"))))
        if "web_search_research_budget" in data:
            CFG["web_search_research_budget"] = max(60, min(600, int(data.get("web_search_research_budget"))))
        if "taskflow_max_tasks" in data:
            CFG["taskflow_max_tasks"] = max(2, min(10, int(data.get("taskflow_max_tasks"))))
        if "taskflow_budget" in data:
            CFG["taskflow_budget"] = max(120, min(900, int(data.get("taskflow_budget"))))
    except (TypeError, ValueError):
        raise HTTPException(400, "Valeur de configuration invalide") from None
    save_config()
    app_log("Configuration enregistree")
    return public_config()


@app.get("/api/models")
def api_models() -> dict[str, Any]:
    models, projectors, error = list_models()
    return {
        "models": models,
        "projectors": projectors,
        "error": error,
        "engine": status(),
    }


@app.get("/api/apps")
def api_apps() -> dict[str, Any]:
    apps: list[dict[str, Any]] = []
    for key, meta in APP_LAUNCHERS.items():
        apps.append({
            "id": key,
            "label": meta["label"],
            "icon": meta["icon"],
            "url": meta["url"],
            "running": port_open(int(meta["port"])),
            "startable": bool(meta.get("cmd")),
        })
    return {"apps": apps, "gateway": GATEWAY_URL}


@app.post("/api/apps/{name}/start")
def api_apps_start(name: str) -> dict[str, Any]:
    meta = APP_LAUNCHERS.get(name)
    if meta is None:
        raise HTTPException(404, "Application inconnue")
    if port_open(int(meta["port"])):
        return {"ok": True, "running": True, "already": True, "url": meta["url"]}
    cmd = meta.get("cmd")
    if not cmd:
        raise HTTPException(400, "Cette application ne peut pas etre lancee depuis l'interface.")
    cwd = Path(str(meta["cwd"]))
    if not cwd.exists():
        raise HTTPException(400, f"Dossier introuvable : {cwd}")
    env = os.environ.copy()
    env["LLM_BASE_URL"] = ENGINE if meta.get("env_engine") else GATEWAY_URL
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    except OSError as exc:
        raise HTTPException(500, f"Lancement impossible : {exc}") from exc
    APP_PROCS[name] = proc
    app_log(f"Application lancee depuis l'interface : {name} (PID {proc.pid})")
    return {"ok": True, "running": False, "starting": True, "pid": proc.pid, "url": meta["url"]}


@app.post("/api/apps/{name}/stop")
def api_apps_stop(name: str) -> dict[str, Any]:
    if name not in APP_LAUNCHERS:
        raise HTTPException(404, "Application inconnue")
    proc = APP_PROCS.pop(name, None)
    if proc is None or proc.poll() is not None:
        return {"ok": True, "running": port_open(int(APP_LAUNCHERS[name]["port"]))}
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    app_log(f"Application arretee depuis l'interface : {name}")
    return {"ok": True, "running": False}


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    return status()


@app.get("/api/stats")
def api_stats() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    return {
        "engine": status(),
        "system": {
            "cpu": round(psutil.cpu_percent(None), 1),
            "ram_percent": round(vm.percent, 1),
            "ram_used_gb": round((vm.total - vm.available) / 1024**3, 1),
            "ram_total_gb": round(vm.total / 1024**3, 1),
        },
        "counters": dict(TOTALS),
        "last": dict(LAST_GEN),
        "uptime_s": round(time.time() - START_TS, 1),
    }


@app.post("/api/load")
def api_load(data: dict) -> dict[str, Any]:
    if not LOCK.acquire(False):
        raise HTTPException(409, "Une generation est en cours. Arrete-la d'abord.")
    try:
        if not isinstance(data, dict):
            raise HTTPException(400, "Requete invalide")
        name = str(data.get("model") or CFG.get("default_model") or "")
        model = (MODELS / name).resolve()
        if not name or model.parent != MODELS or not model.is_file() or model.suffix.lower() != ".gguf":
            raise HTTPException(400, "Modele invalide")
        if "mmproj" in name.lower():
            raise HTTPException(400, "Selectionne le modele, pas le projecteur")
        prof = model_profile(name)

        mmproj_name = str(data.get("mmproj") or "").strip()
        if mmproj_name:
            projector = (MODELS / mmproj_name).resolve()
            if projector.parent != MODELS or not projector.is_file():
                raise HTTPException(404, "Projecteur introuvable")
            if mmproj_name.lower() == name.lower():
                raise HTTPException(400, "Projecteur invalide")
            if name.lower().startswith("qwen"):
                raise HTTPException(400, "Ce Qwen est texte uniquement : retire le projecteur")
        else:
            projector = None

        try:
            threads = int(data.get("threads") or prof["threads"])
            context = int(data.get("context") or prof["context"])
        except (TypeError, ValueError):
            raise HTTPException(400, "Reglages numeriques invalides") from None
        if not 1 <= threads <= (os.cpu_count() or 64):
            raise HTTPException(400, "Nombre de threads invalide")
        if not 512 <= context <= 32768:
            raise HTTPException(400, "Contexte invalide (512 a 32768)")
        flash_attn = bool(data.get("flash_attn", prof["flash_attn"]))
        disable_thinking = bool(data.get("disable_thinking", prof["disable_thinking"]))

        external = probe_external_engine(force=True)
        if external:
            ext_model = str((external.get("active") or {}).get("model") or "")
            if ext_model and ext_model.lower() == model.name.lower() and projector is None:
                app_log(f"Moteur externe deja actif ({ext_model}) : adoption sans rechargement.")
                return status()
            raise HTTPException(
                409,
                "Le port moteur est deja gere par la gateway "
                f"({ext_model or 'modele inconnu'}). "
                "Arrete-la avec le lanceur avant de charger un autre modele.",
            )

        engine = find_engine()
        STATE["loading"] = True
        STATE["error"] = ""
        app_log(f"Chargement de {name} ({threads} threads, contexte {context})")
        stop_engine()

        if port_open(ENGINE_PORT):
            raise RuntimeError(
                f"Le port {ENGINE_PORT} est deja utilise. Ferme l'ancien serveur ou change engine_port."
            )

        cmd = [
            str(engine),
            "--model", str(model),
            "--host", "127.0.0.1",
            "--port", str(ENGINE_PORT),
            "--threads", str(threads),
            "--threads-batch", str(threads),
            "--ctx-size", str(context),
            "--parallel", "1",
            "--no-webui",
            "--jinja",
            "--flash-attn", "on" if flash_attn else "off",
        ]
        if projector is not None:
            cmd += ["--mmproj", str(projector)]

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(engine.parent),
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=creationflags,
        )
        STATE["proc"] = proc
        STATE["ps"] = psutil.Process(proc.pid)
        STATE["ps"].cpu_percent(None)
        threading.Thread(target=_log_reader, args=(proc,), daemon=True).start()

        deadline = time.monotonic() + 300
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    "Le moteur s'est arrete pendant le chargement :\n"
                    + "\n".join(item["line"] for item in list(LOG_LINES)[-18:])
                )
            try:
                if requests.get(ENGINE + "/health", timeout=2).status_code == 200:
                    ready = True
                    break
            except requests.RequestException:
                pass
            time.sleep(0.35)
        if not ready:
            raise RuntimeError("Chargement trop long (300 s). Consulte les journaux.")

        load_s = round(time.perf_counter() - t0, 2)
        STATE["active"] = {
            "model": name,
            "mmproj": projector.name if projector is not None else "",
            "threads": threads,
            "context": context,
            "flash_attn": flash_attn,
            "disable_thinking": disable_thinking,
            "load_s": load_s,
        }
        STATE["started_at"] = time.time()

        if CFG.get("warmup", True):
            for prompt in ("Bonjour", "Réponds uniquement par : prêt"):
                try:
                    warm: dict[str, Any] = {
                        "model": "local",
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": 16,
                        "temperature": 0.2,
                        "stream": False,
                    }
                    if disable_thinking and prof.get("reasoning"):
                        warm["chat_template_kwargs"] = {"enable_thinking": False}
                    requests.post(engine_command(), json=warm, timeout=(10, 120))
                except requests.RequestException as exc:
                    app_log(f"Warmup ignore : {exc}")
                    break

        STATE["loading"] = False
        app_log(f"Moteur pret en {load_s} s")
        return status()
    except HTTPException:
        STATE["loading"] = False
        raise
    except Exception as exc:
        STATE["error"] = str(exc)
        STATE["loading"] = False
        app_log(f"Echec du chargement : {exc}")
        stop_engine()
        raise HTTPException(500, str(exc))
    finally:
        STATE["loading"] = False
        LOCK.release()


@app.post("/api/unload")
def api_unload() -> dict[str, Any]:
    if not LOCK.acquire(False):
        raise HTTPException(409, "Attends la fin de la generation")
    try:
        if not STATE.get("proc") and probe_external_engine(force=True):
            raise HTTPException(409, "Moteur gere par la gateway : arrete-la avec le lanceur.")
        stop_engine()
        STATE["error"] = ""
        return status()
    finally:
        LOCK.release()


@app.post("/api/restart")
def api_restart() -> dict[str, Any]:
    active = dict(STATE.get("active") or {})
    if not active:
        raise HTTPException(400, "Aucun modele charge")
    data = {
        "model": active.get("model"),
        "mmproj": active.get("mmproj"),
        "threads": active.get("threads"),
        "context": active.get("context"),
        "flash_attn": active.get("flash_attn"),
        "disable_thinking": active.get("disable_thinking"),
    }
    return api_load(data)


def resolve_model_name(req_name: str | None) -> str:
    models, _, _ = list_models()
    available = [m["name"] for m in models]
    if not available:
        return ""
    if not req_name or str(req_name).lower() in ("local", "default"):
        active = STATE.get("active") or {}
        if active.get("model") in available:
            return active["model"]
        default_m = str(CFG.get("default_model") or "")
        return default_m if default_m in available else available[0]

    req_str = str(req_name).strip()
    for name in available:
        if req_str.lower() == name.lower():
            return name

    clean_req = re.sub(r"^(localchat/|local/|google/)", "", req_str, flags=re.I).lower()
    clean_req = clean_req.replace("-it-q4_k_m", "").replace(".gguf", "").replace("-it", "").replace("_", "-")
    for name in available:
        clean_avail = name.lower().replace("google_", "").replace("-it-q4_k_m", "").replace(".gguf", "").replace("-it", "").replace("_", "-")
        if clean_req == clean_avail or clean_req in clean_avail or clean_avail in clean_req:
            return name

    for name in available:
        if clean_req in name.lower():
            return name

    active = STATE.get("active") or {}
    return active.get("model") or available[0]


def ensure_model_loaded(req_name: str | None = None) -> dict[str, Any]:
    target_name = resolve_model_name(req_name)
    st = status()
    active = STATE.get("active") or {}
    if st.get("running") and target_name and active.get("model") == target_name:
        return st
    if st.get("external"):
        raise HTTPException(
            409,
            f"Le moteur de la gateway est actif ({active.get('model') or 'modele inconnu'}) "
            f"et ne peut pas etre remplace par {target_name or 'un autre modele'} depuis pc_app.",
        )
    # Moteur externe déjà en ligne sur le port (chargé à la main, par un
    # autre onglet, etc.) : on le conserve au lieu de le tuer pour en
    # charger un autre (bug : Qwen tué et Gemma rechargé tout seul).
    if not st.get("running") and port_open(ENGINE_PORT):
        try:
            if requests.get(ENGINE + "/health", timeout=2).status_code == 200:
                app_log("Moteur externe deja actif sur le port moteur : on le conserve, pas de rechargement.")
                adopted = dict(st)
                adopted["running"] = True
                adopted["ready"] = True
                return adopted
        except requests.RequestException:
            pass

    prof = model_profile(target_name) if target_name else {}
    threads = prof.get("threads") or max(4, (os.cpu_count() or 4) // 2)
    context = prof.get("context") or 8192
    flash_attn = bool(prof.get("flash_attn", True))
    disable_thinking = bool(prof.get("disable_thinking", True))

    load_data = {
        "model": target_name,
        "threads": threads,
        "context": context,
        "flash_attn": flash_attn,
        "disable_thinking": disable_thinking,
    }
    app_log(f"Auto-load / reveil du modele : {target_name}")
    return api_load(load_data)


@app.get("/api/agent/status")
def api_agent_status() -> dict[str, Any]:
    with AGENT_STATE_LOCK:
        proc = AGENT_STATE.get("proc")
        running = bool(proc is not None and proc.poll() is None)
        return {
            "running": running,
            "model": AGENT_STATE.get("model") or "",
            "seconds": round(time.time() - AGENT_STATE.get("started", 0.0), 1) if running else 0,
            "stopped": bool(AGENT_STATE.get("stopped")),
            "lines": list(AGENT_STATE.get("lines") or []),
            "changed": list(AGENT_STATE.get("changed") or []),
            "exit": AGENT_STATE.get("exit"),
        }


@app.post("/api/agent/stop")
def api_agent_stop() -> dict[str, Any]:
    return {"stopped": terminate_agent()}


@app.get("/api/agent/v1/models")
def agent_models(request: Request) -> Any:
    require_local(request)
    try:
        response = requests.get(ENGINE + "/v1/models", timeout=15)
    except requests.RequestException as exc:
        raise HTTPException(502, f"Moteur injoignable : {exc}") from None
    if not response.ok:
        text = response.text
        response.close()
        raise HTTPException(502, engine_error_text(text))
    try:
        return JSONResponse(response.json())
    finally:
        response.close()


@app.post("/api/agent/v1/chat/completions")
async def agent_proxy(request: Request) -> Any:
    require_local(request)
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(400, "JSON invalide") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    st = status()
    active = STATE.get("active") or {}
    req_model = data.get("model")
    target_model = resolve_model_name(req_model)
    if not st["running"] or (target_model and active.get("model") != target_model):
        st = await run_in_threadpool(ensure_model_loaded, target_model)
        active = STATE.get("active") or {}
    data["model"] = active.get("model") or "local"
    profile = model_profile(str(active.get("model") or ""))
    if profile.get("reasoning"):
        kwargs = data.get("chat_template_kwargs")
        if not isinstance(kwargs, dict):
            kwargs = {}
        kwargs.setdefault("enable_thinking", False)
        data["chat_template_kwargs"] = kwargs
    stream = bool(data.get("stream"))
    try:
        # ne JAMAIS bloquer la boucle asyncio : un appel LLM de plusieurs
        # minutes gelait /health et le superviseur redemarrait pc_app en plein
        # travail (audit 2026-11-28, code_agent).
        def _post_engine():
            return requests.post(
                engine_command(),
                json=data,
                stream=stream,
                timeout=(15, 600),
                headers={"Content-Type": "application/json"},
            )
        response = await run_in_threadpool(_post_engine)
    except requests.RequestException as exc:
        raise HTTPException(502, f"Moteur injoignable : {exc}") from None
    if not response.ok:
        text = response.text
        response.close()
        raise HTTPException(502, engine_error_text(text))
    if stream:
        def generate():
            try:
                for chunk in response.iter_content(chunk_size=2048):
                    if chunk:
                        yield chunk
            finally:
                response.close()
        return StreamingResponse(
            generate(),
            media_type=response.headers.get("content-type", "text/event-stream"),
            background=BackgroundTask(response.close),
        )
    try:
        return JSONResponse(response.json())
    except ValueError:
        return JSONResponse({"error": {"message": response.text[:900]}}, status_code=502)
    finally:
        response.close()


@app.post("/api/agent")
def api_agent(data: dict):
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    prompt = str(data.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, "Tache vide")
    if len(prompt) > 20000:
        raise HTTPException(413, "Tache trop longue (20 000 caracteres max)")
    if not LOCK.acquire(False):
        raise HTTPException(409, "Le moteur est occupe. Attends la fin de la tache.")

    released = False
    prompt_path: Path | None = None
    timer: threading.Timer | None = None
    proc: subprocess.Popen | None = None

    def release() -> None:
        nonlocal released
        if not released:
            released = True
            LOCK.release()

    try:
        st = status()
        if not st["running"]:
            raise HTTPException(409, "Charge d'abord un modele.")
        active = STATE.get("active") or {}
        model_name = str(active.get("model") or "")
        aider = find_aider()
        files = workspace_files()
        is_git = workspace_is_git()
        context = int(active.get("context") or 4096)
        map_tokens = 1024 if context >= 8192 else 256

        fd, temp_name = tempfile.mkstemp(prefix="localchat-task-", suffix=".md")
        os.close(fd)
        prompt_path = Path(temp_name)
        prompt_path.write_text(
            prompt
            + "\n\nTravaille uniquement dans l'espace de travail courant. "
            "Modifie les fichiers existants ou cree de nouveaux fichiers. "
            "Ne touche pas aux fichiers hors de cet espace et ne lance pas de commande destructive.",
            encoding="utf-8",
        )

        cmd = [
            aider,
            "--model", "openai/local",
            "--openai-api-base", f"http://127.0.0.1:{PORT}/api/agent/v1",
            "--openai-api-key", "local",
            "--message-file", str(prompt_path),
            "--yes-always",
            "--no-pretty",
            "--no-stream",
            "--no-fancy-input",
            "--no-auto-commits",
            "--no-suggest-shell-commands",
            "--no-notifications",
            "--no-check-update",
            "--no-show-model-warnings",
            "--edit-format", "whole",
            "--map-tokens", str(map_tokens),
            "--timeout", "600",
        ]
        if not is_git:
            cmd.append("--no-git")
        for rel in files:
            cmd.extend(["--file", rel])

        env = os.environ.copy()
        env.update(
            {
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
                "NO_COLOR": "1",
                "TERM": "dumb",
                "AIDER_ANALYTICS": "False",
                "OPENAI_API_BASE": f"http://127.0.0.1:{PORT}/api/agent/v1",
                "OPENAI_API_KEY": "local",
            }
        )
        before = workspace_snapshot()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            cwd=str(WORKSPACE),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=creationflags,
        )
        with AGENT_STATE_LOCK:
            AGENT_STATE.update(
                {
                    "proc": proc,
                    "started": time.time(),
                    "model": model_name,
                    "stopped": False,
                    "lines": deque(maxlen=500),
                    "changed": [],
                    "exit": None,
                }
            )
        timer = threading.Timer(AGENT_TIMEOUT_S, terminate_agent)
        timer.daemon = True
        timer.start()
    except HTTPException:
        release()
        if prompt_path is not None:
            try:
                prompt_path.unlink()
            except OSError:
                pass
        raise
    except Exception as exc:
        release()
        if prompt_path is not None:
            try:
                prompt_path.unlink()
            except OSError:
                pass
        raise HTTPException(500, f"Impossible de lancer Aider : {exc}") from None

    def generate():
        started = time.perf_counter()
        try:
            yield _sse(
                {
                    "type": "start",
                    "model": model_name,
                    "workspace": str(WORKSPACE),
                    "files": files,
                    "git": is_git,
                }
            )
            if proc is not None and proc.stdout is not None:
                for raw in proc.stdout:
                    for line in _clean_output(raw):
                        with AGENT_STATE_LOCK:
                            AGENT_STATE["lines"].append(line)
                        yield _sse({"type": "log", "text": line})
            code = proc.wait() if proc is not None else -1
            changed, diff = workspace_changes(before, is_git)
            with AGENT_STATE_LOCK:
                AGENT_STATE["changed"] = changed
                AGENT_STATE["exit"] = code
                stopped = bool(AGENT_STATE.get("stopped"))
            yield _sse(
                {
                    "type": "done",
                    "exit": code,
                    "seconds": round(time.perf_counter() - started, 1),
                    "changed": changed,
                    "diff": diff,
                    "stopped": stopped,
                    "git": is_git,
                }
            )
        except GeneratorExit:
            terminate_agent()
            if proc is not None:
                try:
                    code = proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    code = -1
                try:
                    changed, diff = workspace_changes(before, is_git)
                    with AGENT_STATE_LOCK:
                        AGENT_STATE["changed"] = changed
                        AGENT_STATE["diff"] = diff
                        AGENT_STATE["exit"] = code
                except Exception:
                    pass
            raise
        except Exception as exc:
            yield _sse({"type": "error", "message": str(exc)})
        finally:
            if timer is not None:
                timer.cancel()
            if proc is not None and proc.poll() is None:
                terminate_agent()
            if proc is not None and proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if prompt_path is not None:
                try:
                    prompt_path.unlink()
                except OSError:
                    pass
            release()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
        background=BackgroundTask(release),
    )


@app.get("/api/web/searxng/test")
def api_test_searxng(url: str = "") -> dict[str, Any]:
    target = str(url or CFG.get("searxng_url") or "").strip()
    if not target:
        raise HTTPException(400, "Renseigne une URL SearXNG")
    try:
        return web_search.test_searxng(target, timeout=float(CFG.get("web_search_timeout") or 8))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/api/web/search")
def api_web_search(q: str, max_results: int = 0, pages: int = 3, depth: int = -1,
                   use_llm: bool = True, budget_seconds: float = 0) -> dict[str, Any]:
    try:
        result = web_search.search(
            q,
            searxng_url=str(CFG.get("searxng_url") or ""),
            max_results=max_results or int(CFG.get("web_search_results") or 8),
            pages=min(pages, int(CFG.get("web_search_pages") or 3)),
            timeout=float(CFG.get("web_search_timeout") or 8),
            use_relay=bool(CFG.get("web_search_relay", True)),
            depth=int(CFG.get("web_search_depth") or 2) if depth < 0 else depth,
            plan=research_llm() if use_llm else None,
            budget=max(8.0, min(90.0, budget_seconds)) if budget_seconds else None,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return web_search.public_payload(result)


@app.post("/api/research")
def api_research_start(data: dict) -> dict[str, Any]:
    """Lance une enquete profonde : mission, boucle d'outils OSINT, dossier structure."""
    query = re.sub(r"\s+", " ", str((data or {}).get("query") or "")).strip()
    if not query:
        raise HTTPException(400, "Question de recherche vide")
    mission = str((data or {}).get("mission") or "auto").strip().lower()
    if mission != "auto" and mission not in deep_research.MISSIONS:
        raise HTTPException(400, f"Mission inconnue : {mission}")
    st = status()
    if not st["ready"]:
        raise HTTPException(409, "Charge d'abord un modele.")
    with RESEARCH_LOCK:
        current = RESEARCH.get("run")
        if current is not None and current.state.get("status") in ("pending", "running"):
            raise HTTPException(409, "Une enquete est deja en cours.")
        run = deep_research.Investigation(
            query,
            llm=research_llm(),
            mission=mission,
            searxng_url=str(CFG.get("searxng_url") or ""),
            use_relay=bool(CFG.get("web_search_relay", True)),
            timeout=float(CFG.get("web_search_timeout") or 8),
            max_rounds=int(CFG.get("web_search_research_rounds") or 4),
            budget=float(CFG.get("web_search_research_budget") or 240),
        )
        RESEARCH["run"] = run

    def worker() -> None:
        acquired = LOCK.acquire(False)  # evite de chevaucher une generation de chat
        try:
            run.run()
            app_log(f"Enquete terminee ({run.state.get('mission_label') or 'mission inconnue'}, "
                    f"verdict {run.state.get('verdict') or 'n/a'}) : "
                    f"{len(run.state.get('notes') or [])} notes, "
                    f"{len(run.state.get('sources') or [])} sources, "
                    f"{len(run.state.get('actions') or [])} actions.")
        except Exception as exc:  # defensif : l'etat porte deja l'erreur
            app_log(f"Enquete interrompue : {str(exc)[:160]}")
        finally:
            if acquired:
                LOCK.release()

    threading.Thread(target=worker, name="deep-research", daemon=True).start()
    return {"id": run.id, "question": query, "mission": mission, "status": "running"}


@app.get("/api/research/status")
def api_research_status() -> dict[str, Any]:
    with RESEARCH_LOCK:
        run = RESEARCH.get("run")
    if run is None:
        return {"running": False, "state": None}
    state = deep_research.public_state(run.snapshot())
    return {"running": state.get("status") in ("pending", "running"), "state": state}


@app.post("/api/research/cancel")
def api_research_cancel() -> dict[str, Any]:
    with RESEARCH_LOCK:
        run = RESEARCH.get("run")
    if run is None or run.state.get("status") not in ("pending", "running"):
        return {"ok": False, "message": "Aucune recherche en cours."}
    run.cancel.set()
    return {"ok": True, "message": "Arret demande."}


def taskflow_web(query: str) -> dict[str, Any]:
    """Recherche web pour une sous-tache (meme reglages que le chat)."""
    return web_search.search(
        query,
        searxng_url=str(CFG.get("searxng_url") or ""),
        max_results=int(CFG.get("web_search_results") or 8),
        pages=int(CFG.get("web_search_pages") or 3),
        timeout=float(CFG.get("web_search_timeout") or 8),
        use_relay=bool(CFG.get("web_search_relay", True)),
        depth=int(CFG.get("web_search_depth") or 2),
        plan=research_llm(),
    )


@app.post("/api/tasks")
def api_tasks_start(data: dict) -> dict[str, Any]:
    """Grande tache : le modele decide d'une decomposition puis execute tache par tache."""
    task = re.sub(r"\s+", " ", str((data or {}).get("task") or (data or {}).get("query") or "")).strip()
    if not task:
        raise HTTPException(400, "Tache vide")
    st = status()
    if not st["ready"]:
        raise HTTPException(409, "Charge d'abord un modele.")
    with TASKFLOW_LOCK:
        current = TASKFLOW.get("run")
        if current is not None and current.state.get("status") in ("pending", "running"):
            raise HTTPException(409, "Une grande tache est deja en cours.")
        run = taskflow.TaskFlow(
            task,
            llm=research_llm(),
            web=taskflow_web,
            max_tasks=int(CFG.get("taskflow_max_tasks") or 6),
            budget=float(CFG.get("taskflow_budget") or 420),
        )
        TASKFLOW["run"] = run

    def worker() -> None:
        acquired = LOCK.acquire(False)  # evite de chevaucher une generation de chat
        try:
            state = run.run()
            report = str(state.get("report") or "")
            if report:
                try:
                    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", task[:40]).strip("-") or "tache"
                    folder = WORKSPACE / "taches"
                    folder.mkdir(parents=True, exist_ok=True)
                    path = folder / f"{run.id}-{safe}.md"
                    path.write_text(report, encoding="utf-8")
                    app_log(f"Tache terminee : rapport enregistre dans {path.name}.")
                except OSError as exc:
                    app_log(f"Tache terminee, rapport non enregistre : {str(exc)[:160]}")
            app_log(f"Grande tache terminee : {state.get('done_count')}/{state.get('total')} "
                    f"sous-taches (mode {state.get('mode')}).")
        except Exception as exc:  # defensif : l'etat porte deja l'erreur
            app_log(f"Grande tache interrompue : {str(exc)[:160]}")
        finally:
            if acquired:
                LOCK.release()

    threading.Thread(target=worker, name="task-flow", daemon=True).start()
    return {"id": run.id, "task": task, "status": "running"}


@app.get("/api/tasks/status")
def api_tasks_status() -> dict[str, Any]:
    with TASKFLOW_LOCK:
        run = TASKFLOW.get("run")
    if run is None:
        return {"running": False, "state": None}
    state = taskflow.public_state(run.snapshot())
    return {"running": state.get("status") in ("pending", "running"), "state": state}


@app.post("/api/tasks/cancel")
def api_tasks_cancel() -> dict[str, Any]:
    with TASKFLOW_LOCK:
        run = TASKFLOW.get("run")
    if run is None or run.state.get("status") not in ("pending", "running"):
        return {"ok": False, "message": "Aucune tache en cours."}
    run.cancel.set()
    return {"ok": True, "message": "Arret demande."}


@app.post("/api/chat")
def api_chat(data: dict):
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    if not LOCK.acquire(False):
        raise HTTPException(409, "Le moteur est occupe. Attends la fin de la reponse.")
    response = None
    started = time.perf_counter()
    released = False

    def release() -> None:
        nonlocal released
        if not released:
            released = True
            LOCK.release()

    try:
        st = status()
        if not st["running"]:
            raise HTTPException(409, "Charge d'abord un modele.")
        messages = normalize_messages(data.get("messages"))
        active = STATE.get("active") or {}
        thinking = data.get("thinking")
        if thinking is None:
            thinking = not active.get("disable_thinking", False)
        thinking = bool(thinking)
        messages = apply_extra_system(messages, str(active.get("model") or ""), thinking)
        web_enabled = bool(data.get("web_search"))
        web_query = last_user_text(messages) if web_enabled else ""
        web_payload: dict[str, Any] | None = None
        web_error = ""
        if web_enabled:
            if not web_query:
                web_error = "Aucune requete texte pour la recherche web."
                messages = inject_system_context(
                    messages,
                    web_search.build_context({"query": "", "sources": [], "error": web_error}),
                )
            else:
                try:
                    web_payload = web_search.search(
                        web_query,
                        searxng_url=str(CFG.get("searxng_url") or ""),
                        max_results=int(CFG.get("web_search_results") or 8),
                        pages=int(CFG.get("web_search_pages") or 3),
                        timeout=float(CFG.get("web_search_timeout") or 8),
                        use_relay=bool(CFG.get("web_search_relay", True)),
                        depth=int(CFG.get("web_search_depth") or 2),
                        plan=research_llm(),
                    )
                    messages = trim_web_history(messages)
                    messages = inject_system_context(messages, web_search.build_context(web_payload))
                except Exception as exc:
                    web_error = f"Recherche web indisponible : {str(exc)[:300]}"
                    messages = trim_web_history(messages)
                    messages = inject_system_context(
                        messages,
                        web_search.build_context({"query": web_query, "sources": [], "error": web_error}),
                    )
        has_image = messages_have_image(messages)
        if has_image and not active.get("mmproj"):
            raise HTTPException(400, "Ce modele n'a pas de projecteur vision. Charge Gemma 4 avec mmproj.")
        try:
            temperature = max(0.0, min(2.0, float(data.get("temperature", CFG["temperature"]))))
            max_tokens = max(16, min(4096, int(data.get("max_tokens", CFG["max_tokens"]))))
            top_p = max(0.1, min(1.0, float(data.get("top_p", CFG["top_p"]))))
        except (TypeError, ValueError):
            raise HTTPException(400, "Parametres de generation invalides") from None

        payload: dict[str, Any] = {
            "model": "local",
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": temperature,
            "max_tokens": max_tokens,
            "top_p": top_p,
        }
        profile = model_profile(str(active.get("model") or ""))
        if profile.get("reasoning") and not thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        response = requests.post(
            engine_command(),
            json=payload,
            stream=True,
            timeout=(15, 600),
            headers={"Content-Type": "application/json"},
        )
        if not response.ok:
            raise HTTPException(502, engine_error_text(response.text))
    except HTTPException:
        if response is not None:
            response.close()
        release()
        raise
    except Exception as exc:
        if response is not None:
            response.close()
        release()
        raise HTTPException(502, f"Moteur injoignable : {exc}") from None

    def generate():
        ttft = None
        first_at = None
        usage = None
        finish = ""
        if web_enabled:
            if web_payload is not None:
                web_event = web_search.public_payload(web_payload)
            else:
                web_event = {
                    "query": web_query,
                    "provider": "",
                    "sources": [],
                    "errors": [web_error] if web_error else [],
                    "error": web_error or "Aucun resultat web disponible.",
                    "cached": False,
                }
            yield _sse({"type": "web", **web_event})
        try:
            for raw in response.iter_lines(chunk_size=256):
                if raw is None:
                    continue
                line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
                if not line:
                    continue
                if line.startswith("data:"):
                    chunk = line[5:].strip()
                    if chunk and chunk != "[DONE]":
                        try:
                            obj = json.loads(chunk)
                        except ValueError:
                            obj = None
                        if isinstance(obj, dict):
                            if obj.get("error") and not finish:
                                finish = "error"
                            choices = obj.get("choices") or []
                            if choices:
                                delta = choices[0].get("delta") or {}
                                if delta.get("content") and first_at is None:
                                    first_at = time.perf_counter()
                                    ttft = round(first_at - started, 3)
                                if choices[0].get("finish_reason"):
                                    finish = str(choices[0]["finish_reason"])
                            if isinstance(obj.get("usage"), dict):
                                usage = obj["usage"]
                yield raw + b"\n\n"
        except (requests.RequestException, OSError) as exc:
            message = str(exc).replace("\n", " ")[:500]
            yield (
                "data: " + json.dumps({"error": {"message": f"Flux interrompu : {message}"}}) + "\n\n"
            ).encode("utf-8")
        finally:
            ended = time.perf_counter()
            response.close()
            completion = 0
            prompt_tokens = 0
            if usage:
                completion = int(usage.get("completion_tokens") or 0)
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                TOTALS["prompt_tokens"] += prompt_tokens
                TOTALS["completion_tokens"] += completion
            if first_at is not None:
                LAST_GEN.clear()
                LAST_GEN.update(
                    {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion,
                        "ttft_s": ttft,
                        "total_s": round(ended - started, 2),
                        "tok_s": round(completion / max(ended - first_at, 0.001), 2) if completion else 0,
                        "finish": finish or "stop",
                        "at": time.time(),
                    }
                )
            TOTALS["requests"] += 1
            if has_image:
                TOTALS["images"] += 1
            release()

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
        background=BackgroundTask(release),
    )


@app.get("/api/logs")
def api_logs(since: int = 0, limit: int = 250) -> dict[str, Any]:
    limit = max(1, min(500, int(limit)))
    with LOG_LOCK:
        lines = [item for item in LOG_LINES if item["n"] > int(since)][-limit:]
        last = LOG_SEQ
    proc = STATE.get("proc")
    return {
        "lines": lines,
        "last": last,
        "running": bool(proc is not None and proc.poll() is None),
    }


@app.delete("/api/logs")
def api_clear_logs() -> dict[str, Any]:
    with LOG_LOCK:
        LOG_LINES.clear()
    return {"ok": True}


@app.get("/api/files")
def api_files() -> dict[str, Any]:
    return {
        "files": list_workspace_files(),
        "folders": list_workspace_folders(),
        "workspace": str(WORKSPACE),
    }


@app.get("/api/files/content")
def api_file_content(name: str) -> dict[str, Any]:
    path = workspace_path(name, must_exist=True)
    size = path.stat().st_size
    if size > 2 * 1024**2:
        raise HTTPException(413, "Fichier trop volumineux pour l'editeur (2 Mo max)")
    raw = path.read_bytes()
    binary = b"\x00" in raw[:4096]
    if binary:
        return {"name": name, "binary": True, "size": size, "content": ""}
    return {
        "name": name,
        "binary": False,
        "size": size,
        "content": raw.decode("utf-8", "replace"),
    }


@app.post("/api/files/save")
def api_file_save(data: dict) -> dict[str, Any]:
    name = str(data.get("name") or "")
    content = data.get("content")
    if not isinstance(content, str):
        raise HTTPException(400, "Contenu invalide")
    raw = content.encode("utf-8")
    if len(raw) > 5 * 1024**2:
        raise HTTPException(413, "Contenu trop volumineux (5 Mo max)")
    path = workspace_path(name)
    overwrite = bool(data.get("overwrite"))
    if path.exists() and not overwrite:
        raise HTTPException(409, "Ce fichier existe deja")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return file_entry(path)


@app.post("/api/files/upload")
async def api_file_upload(request: Request, name: str, overwrite: bool = False) -> dict[str, Any]:
    path = workspace_path(name)
    limit = max(1, int(CFG.get("max_upload_mb", 20))) * 1024**2
    data = await request.body()
    if len(data) > limit:
        raise HTTPException(413, f"Fichier trop volumineux ({CFG.get('max_upload_mb', 20)} Mo max)")
    if not data:
        raise HTTPException(400, "Fichier vide")
    if path.exists() and not overwrite:
        raise HTTPException(409, "Ce fichier existe deja")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return file_entry(path)


@app.get("/api/pdf/status")
def api_pdf_status() -> dict[str, Any]:
    return pdf_extract.status()


async def _read_pdf_body(request: Request) -> bytes:
    limit = max(1, int(CFG.get("max_pdf_mb", 50))) * 1024**2
    data = await request.body()
    if not data:
        raise HTTPException(400, "Fichier PDF vide")
    if len(data) > limit:
        raise HTTPException(413, f"PDF trop volumineux ({CFG.get('max_pdf_mb', 50)} Mo max)")
    if b"%PDF" not in data[:1024]:
        raise HTTPException(400, "Ce fichier n'est pas un PDF valide")
    return data


def _pdf_name(name: str) -> str:
    value = Path(str(name or "document.pdf")).name[:200]
    return value or "document.pdf"


@app.post("/api/pdf/extract")
async def api_pdf_extract(
    request: Request,
    name: str = "document.pdf",
    mode: str = "auto",
    dpi: int = pdf_extract.DEFAULT_DPI,
    pages: str = "",
    lang: str = "ar",
    enhance: bool = True,
) -> dict[str, Any]:
    data = await _read_pdf_body(request)
    try:
        result = await run_in_threadpool(
            pdf_extract.extract,
            data,
            mode=mode,
            dpi=dpi,
            pages=pages,
            name=_pdf_name(name),
            lang=lang,
            enhance=enhance,
        )
    except pdf_extract.PdfError as exc:
        raise HTTPException(400, str(exc)) from None
    app_log(f"PDF analyse : {result['pages_selected']} page(s), {result['chars']} caracteres")
    return result


@app.post("/api/pdf/jobs", status_code=202)
async def api_pdf_job_create(
    request: Request,
    name: str = "document.pdf",
    mode: str = "auto",
    dpi: int = pdf_extract.DEFAULT_DPI,
    pages: str = "",
    lang: str = "ar",
    enhance: bool = True,
) -> dict[str, Any]:
    data = await _read_pdf_body(request)
    try:
        job = pdf_extract.create_job(
            data,
            mode=mode,
            dpi=dpi,
            pages=pages,
            name=_pdf_name(name),
            lang=lang,
            enhance=enhance,
        )
    except pdf_extract.PdfError as exc:
        raise HTTPException(400, str(exc)) from None
    app_log(f"PDF en file : {job['name']}")
    return job


@app.get("/api/pdf/jobs/{job_id}")
def api_pdf_job_get(job_id: str) -> dict[str, Any]:
    try:
        return pdf_extract.get_job(job_id)
    except pdf_extract.PdfError as exc:
        raise HTTPException(404, str(exc)) from None


@app.delete("/api/pdf/jobs/{job_id}")
def api_pdf_job_cancel(job_id: str) -> dict[str, Any]:
    try:
        return pdf_extract.cancel_job(job_id)
    except pdf_extract.PdfError as exc:
        raise HTTPException(404, str(exc)) from None


@app.delete("/api/files")
def api_file_delete(name: str) -> dict[str, Any]:
    path = workspace_path(name, must_exist=True)
    try:
        path.unlink()
    except OSError as exc:
        raise HTTPException(500, f"Suppression impossible : {exc}") from None
    return {"ok": True, "name": name}


@app.get("/api/files/download")
def api_file_download(name: str):
    path = workspace_path(name, must_exist=True)
    return FileResponse(path, filename=path.name)


@app.post("/api/files/folder")
def api_file_folder(data: dict) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    target, rel = workspace_folder_path(data.get("path"))
    if target.exists():
        raise HTTPException(409, "Ce dossier existe deja")
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise HTTPException(409, "Ce dossier existe deja") from None
    except OSError as exc:
        raise HTTPException(500, f"Creation du dossier impossible : {exc}") from None
    return {"created": True, "path": rel}


@app.get("/api/conversations")
def api_conversations() -> dict[str, Any]:
    return {"conversations": storage.list_conversations()}


@app.get("/api/conversations/{conversation_id}")
def api_conversation(conversation_id: str) -> dict[str, Any]:
    record = storage.get_conversation(conversation_id)
    if record is None:
        raise HTTPException(404, "Conversation introuvable")
    return record


@app.put("/api/conversations/{conversation_id}")
def api_conversation_save(conversation_id: str, data: dict) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    payload = data.get("payload")
    if not isinstance(payload, dict):
        payload = data if isinstance(data.get("messages"), list) else None
    if not isinstance(payload, dict):
        raise HTTPException(400, "Payload invalide")
    try:
        return storage.upsert_conversation(
            conversation_id,
            data.get("title"),
            data.get("created", data.get("createdAt")),
            data.get("updated", data.get("updatedAt")),
            payload,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.delete("/api/conversations/{conversation_id}")
def api_conversation_delete(conversation_id: str) -> dict[str, Any]:
    if not storage.delete_conversation(conversation_id):
        raise HTTPException(404, "Conversation introuvable")
    return {"deleted": True}


@app.post("/api/conversations/import")
def api_conversations_import(data: dict) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    items = data.get("conversations")
    if not isinstance(items, list):
        raise HTTPException(400, "Liste de conversations invalide")
    return {"imported": storage.import_conversations(items)}


@app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    return {"settings": storage.get_settings()}


@app.put("/api/settings")
def api_settings_save(data: dict) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise HTTPException(400, "Requete invalide")
    settings = data.get("settings")
    if not isinstance(settings, dict):
        raise HTTPException(400, "Reglages invalides")
    try:
        return {"settings": storage.save_settings(settings)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get("/api/system")
def api_system() -> dict[str, Any]:
    return system_info.get_system_info()


@app.post("/api/workspace/git/init")
def api_workspace_git_init() -> dict[str, Any]:
    created = False
    if not workspace_is_git():
        try:
            result = subprocess.run(
                ["git", "-C", str(WORKSPACE), "init"],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(503, f"Git indisponible : {exc}") from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:300]
            raise HTTPException(500, f"Initialisation Git impossible : {detail}")
        created = True
    gitignore = WORKSPACE / ".gitignore"
    if not gitignore.exists():
        try:
            gitignore.write_text(
                "# Local Chat\n.aider*\n__pycache__/\n*.pyc\n.venv/\n",
                encoding="utf-8",
            )
        except OSError as exc:
            raise HTTPException(500, f"Creation de .gitignore impossible : {exc}") from None
    return {"git": True, "created": created}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(
        STATIC / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/sw.js")
def service_worker():
    return FileResponse(
        STATIC / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/icon.svg")
def icon():
    return FileResponse(STATIC / "icon.svg", media_type="image/svg+xml")


if STATIC.is_dir():
    app.mount("/assets", StaticFiles(directory=str(STATIC), html=False), name="assets")


def main() -> None:
    global PORT
    parser = argparse.ArgumentParser(description="Local Chat - interface web pour llama.cpp")
    parser.add_argument("--host", default=str(CFG["host"]), help="adresse d'ecoute (defaut 0.0.0.0)")
    parser.add_argument("--port", type=int, default=PORT, help=f"port web (defaut {PORT})")
    parser.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur")
    args = parser.parse_args()

    host = args.host
    port = args.port
    PORT = port
    urls = lan_urls()
    print("=" * 58)
    print(f"  Local Chat {APP_VERSION}")
    print(f"  Interface : http://127.0.0.1:{port}")
    for url in urls:
        print(f"  Reseau    : {url}")
    print(f"  Moteur    : port {ENGINE_PORT} (interne)")
    print(f"  Modeles   : {MODELS}")
    print("=" * 58)
    if not args.no_browser and host in ("0.0.0.0", "127.0.0.1", "localhost"):
        threading.Timer(1.6, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False)
    finally:
        stop_engine()


if __name__ == "__main__":
    main()
