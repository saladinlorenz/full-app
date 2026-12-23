#!/usr/bin/env python3
"""Lanceur canonique du systeme LLM (source unique : config.yaml).

Ordre : llama-server -> embeddings -> FreeLLMAPI -> Chat2API -> gateway ->
pc_app -> coderr -> edit pdf -> youtube -> postiz -> RAG.

Commandes :
    python launcher.py start [--only a,b] [--no-supervisor]
    python launcher.py stop [--only a,b]
    python launcher.py status [--json]
    python launcher.py restart --only gateway
    python launcher.py install-boot | remove-boot

Chaque service a : PID suivi (runtime/pids), log avec rotation
(runtime/logs), attente de sante reelle, detection de port occupe,
messages d'erreur avec l'action a faire. Aucun service n'est declare
demarre sans preuve de sante.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from gateway import app_manifest

# UTF-8 forcé pour ce processus ET ses sous-processus (bloc 1).
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
LOGS = RUNTIME / "logs"
PIDS = RUNTIME / "pids"
STOP_FLAG = RUNTIME / "STOP"

ORDER = ["llm", "embeddings", "freellmapi", "chat2api", "gateway", "pc_app",
         "coderr", "edit_pdf", "youtube", "postiz", "miniverse", "rag"]

# Vagues de demarrage parallele : les services independants demarrent ensemble
# (gain ~2x sur le cold start) tout en gardant gateway apres les moteurs LLM
# et les apps clientes apres gateway.
WAVES = [
    ["llm", "embeddings", "freellmapi", "chat2api", "edit_pdf", "youtube", "postiz", "miniverse"],
    ["gateway"],
    ["pc_app", "coderr", "rag"],
]

# Découverte additive : une app activée avec un manifeste est lancée même si
# elle n'est pas dans les listes ci-dessus (aucune modification du code).
try:
    _DISCOVERED_EXTRA = [app_id for app_id in app_manifest.enabled(ROOT)
                         if app_id not in ORDER]
except Exception:  # noqa: BLE001 - un manifeste cassé ne bloque pas le démarrage
    _DISCOVERED_EXTRA = []
if _DISCOVERED_EXTRA:
    ORDER.extend(_DISCOVERED_EXTRA)
    WAVES[-1].extend(_DISCOVERED_EXTRA)

_PRINT_LOCK = threading.Lock()


def _log_line(msg: str) -> None:
    with _PRINT_LOCK:
        print(msg, flush=True)

ALIASES = {"pdf": "edit_pdf", "edit pdf": "edit_pdf", "edit-pdf": "edit_pdf",
           "free": "freellmapi", "free_llm_api": "freellmapi", "pc": "pc_app",
           "video": "youtube", "studio": "youtube", "rag_daemon": "rag",
           "mv": "miniverse", "visualisation": "miniverse", "monde": "miniverse"}


def load_config() -> dict:
    import yaml
    path = ROOT / "config.yaml"
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def cfg_port(config: dict, name: str) -> int:
    ports = config.get("ports") or {}
    if name == "llm":
        return int((config.get("llm") or {}).get("engine_port", 8900))
    return int(ports.get(name, {"gateway": 8000, "postiz": 8002}.get(name, 0)))


def ensure_dirs() -> None:
    for directory in (RUNTIME, LOGS, PIDS):
        directory.mkdir(parents=True, exist_ok=True)


def write_json_atomic(path: Path, data: Any) -> None:
    """Readers see either the previous complete state or the next one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def rotate_log(path: Path, max_mb: float = 5.0) -> None:
    try:
        if path.exists() and path.stat().st_size > max_mb * 1024 * 1024:
            backup = path.with_suffix(path.suffix + ".1")
            if backup.exists():
                backup.unlink()
            path.replace(backup)
    except OSError:
        pass


def port_alive(port: int, host: str = "127.0.0.1", timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def port_owner(port: int) -> Optional[int]:
    try:
        import psutil
        for conn in psutil.net_connections(kind="inet"):
            if conn.laddr and conn.laddr.port == port and conn.pid:
                return int(conn.pid)
    except Exception:
        return None
    return None


def http_ok(url: str, timeout: float = 10.0) -> bool:
    # http.client direct : ignore tout proxy systeme qui ferait expirer 127.0.0.1.
    conn = None
    try:
        parts = urllib.parse.urlparse(url)
        if parts.scheme not in ("http", "https"):
            return False
        host = parts.hostname or "127.0.0.1"
        port = parts.port or (443 if parts.scheme == "https" else 80)
        # Echec rapide si le port n'ecoute pas (evite d'attendre timeout sur Windows)
        if not port_alive(port, host, timeout=min(0.4, timeout)):
            return False
        connection_type = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = connection_type(host, port, timeout=timeout)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        conn.request("GET", target)
        status = conn.getresponse().status
        return 200 <= status < 400
    except Exception:
        return False
    finally:
        if conn is not None:
            conn.close()


def pid_file(name: str) -> Path:
    return PIDS / (name + ".json")


def read_pid(name: str) -> Optional[dict]:
    path = pid_file(name)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_pid(name: str, pid: int, spec: dict, *, starting: bool = False) -> None:
    record = {
        "service": name, "pid": pid, "port": spec.get("port"),
        "cmd": spec.get("display"), "started": time.time(),
    }
    if starting:
        record["starting_until"] = record["started"] + float(spec.get("timeout", 90))
    write_json_atomic(pid_file(name), record)


def is_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        return False


def pid_matches(pid: Optional[int], needle: str) -> bool:
    """PID vivant ET dont la ligne de commande contient `needle`.

    Mesure 2026-11-28 : le PID 19628 annote par le demon RAG etait devenu un
    process node (recuperation Windows). `pid_exists` seul faisait croire le
    démon vivant : aucun démon n'était lancé depuis 3 minutes.
    """
    if not pid or not needle:
        return is_alive(pid)
    try:
        import psutil
        proc = psutil.Process(int(pid))
        try:
            cmdline = " ".join(proc.cmdline()).lower()
        except psutil.AccessDenied:
            # Impossible de lire la ligne de commande : on ne pretend rien.
            return False
    except Exception:
        return False
    return needle.lower() in cmdline


def _node_dir() -> str:
    """Dossier Node embarqué (npm/node), prioritaire sur un PATH incomplet."""
    return str(ROOT / "youtube" / "_tools" / "node")


def _npm_cmd() -> str:
    """npm.cmd réel : PATH s'il en a un, sinon le Node embarqué du studio.

    Constat du 2026-12-03 : `npm.cmd` n'est pas sur le PATH de la session et le
    lancement échouait en `WinError 2` alors que le studio vidéo fonctionnait
    auparavant. On ne dépend plus d'un PATH hérité.
    """
    return _resolve_node_tool("npm.cmd")


def _resolve_node_tool(name: str) -> str:
    """Résout node/npm/npx/pnpm, avec repli sur le Node embarqué."""
    if os.path.sep in name or (os.altsep and os.altsep in name):
        if Path(name).exists():
            return name
    found = shutil.which(name)
    if not found and not name.lower().endswith((".cmd", ".exe")):
        found = shutil.which(name + ".cmd")
    if found:
        return found
    for candidate in (name, name + ".cmd", name + ".exe"):
        bundled = Path(_node_dir()) / candidate
        if bundled.exists():
            return str(bundled)
    return name


def service_specs(config: dict) -> Dict[str, dict]:
    py = sys.executable
    ports = config.get("ports") or {}
    llm = config.get("llm") or {}
    concurrency = config.get("concurrency") or {}
    models = Path(str(llm.get("models_dir", "pc_app/models")))
    bin_dir = Path(str(llm.get("bin_dir", "pc_app/llama_bin")))
    model = models / str(llm.get("default_model", ""))
    llama_cmd = [str(bin_dir / "llama-server.exe"), "--model", str(model),
                 "--host", "127.0.0.1", "--port", str(cfg_port(config, "llm")),
                 "--parallel", str(int(llm.get("parallel_slots", concurrency.get("max_slots", 1)))),
                 "--ctx-size", str(int(llm.get("max_ctx_size", 32768))),
                 "--threads", str(max(1, (os.cpu_count() or 4) - 2)),
                 "--jinja", "--embeddings", "--no-webui"]
    env_base = dict(os.environ)
    # ffmpeg doit rester visible du studio meme si le PATH de la session est
    # incomplet : l'ancien start_all.py l'injectait (AGENT_ARCHITECTURE.md:68).
    for extra in (r"C:\ffmpeg\bin", str(ROOT / "tools" / "ffmpeg")):
        if os.path.isdir(extra) and extra.lower() not in env_base.get("PATH", "").lower():
            env_base["PATH"] = extra + os.pathsep + env_base.get("PATH", "")
    gw = "http://127.0.0.1:" + str(cfg_port(config, "gateway"))
    # Les APPS parlent a la gateway ; la gateway, elle, parle au MOTEUR.
    # Injection precedente : LLM_BASE_URL = gateway y compris pour la gateway
    # => elle se proxifiait elle-meme (/props 404, /v1/models en boucle, route
    # locale morte). Verifie le 2026-11-28 : env du process gateway = :8000.
    env_base["LLM_BASE_URL"] = gw
    engine_url = "http://127.0.0.1:" + str(cfg_port(config, "llm"))
    env_gateway = {**env_base, "LLM_BASE_URL": engine_url}
    specs = {
        "llm": {"port": cfg_port(config, "llm"), "health": "/health", "cwd": str(bin_dir),
                "cmd": llama_cmd, "display": "llama-server", "timeout": 300,
                "required_file": str(bin_dir / "llama-server.exe")},
        "embeddings": {"virtual": True, "port": 0, "display": "fastembed (in-process)"},
        "freellmapi": {"port": cfg_port(config, "freellmapi"),
                       "health": "tcp", "cwd": str(ROOT / "freellmapi"), "timeout": 90,
                       # --background : le CLI fork puis REND LA MAIN (code 0).
                       # "detaches" evite de confondre ce succes avec un crash.
                       "detaches": True,
                       "cmd": [py, "-m", "freellm", "--background", "--port", str(cfg_port(config, "freellmapi"))],
                       "env": {**env_base, "FREEAPI_DB_PATH": str(ROOT / "freellmapi" / "data" / "freeapi.db")},
                       "display": "FreeLLMAPI", "required_file": str(ROOT / "freellmapi" / "freellm")},
        "chat2api": {"port": cfg_port(config, "chat2api"), "health": "/health",
                     "cwd": str(Path(str((config.get("chat2api") or {}).get("install_dir", "E:/apps/Chat2API")))),
                     "timeout": 120,
                     "cmd": (config.get("chat2api") or {}).get("cmd") or [],
                     "display": "Chat2API (Electron)",
                     "optional": not bool((config.get("chat2api") or {}).get("enabled", False)),
                     "required_file": str(Path(str((config.get("chat2api") or {}).get("install_dir", "E:/apps/Chat2API"))) / "package.json")},
        "gateway": {"port": cfg_port(config, "gateway"), "health": "/healthz", "cwd": str(ROOT),
                    "health_match": "gateway.server:app",
                    "cmd": [py, "-m", "uvicorn", "gateway.server:app", "--host", "127.0.0.1",
                            "--port", str(cfg_port(config, "gateway"))],
                    "env": env_gateway, "display": "gateway", "timeout": 120},
        "pc_app": {"port": cfg_port(config, "pc_app"), "health": "/health", "cwd": str(ROOT / "pc_app"),
                   "cmd": [py, "server.py", "--no-browser"], "env": env_base, "display": "pc_app", "timeout": 120},
        "coderr": {"port": cfg_port(config, "coderr"), "health": "/api/status", "cwd": str(ROOT / "coderr" / "local-dev-agent"),
                   "cmd": [py, "main.py", "serve"], "env": env_base, "display": "coderr", "timeout": 120},
        "edit_pdf": {"port": cfg_port(config, "edit pdf"), "health": "/api/health", "cwd": str(ROOT / "edit pdf" / "pdfsurgeon"),
                     "cmd": [py, "app.py"], "env": {**env_base, "PS_PORT": str(cfg_port(config, "edit pdf"))},
                     "display": "edit pdf", "timeout": 120},
        "youtube": {"port": cfg_port(config, "youtube"), "health": "/api/health", "cwd": str(ROOT / "youtube" / "youtube_clipper"),
                    "cmd": [_npm_cmd(), "run", "dev"],
                    "env": {**env_base, "PATH": _node_dir() + os.pathsep + env_base.get("PATH", "")},
                    "display": "studio video", "timeout": 180},
        "postiz": {"port": cfg_port(config, "postiz"), "health": "/api/health", "cwd": str(ROOT / "postiz"),
                   "cmd": [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(cfg_port(config, "postiz"))],
                   "env": env_base, "display": "Postiz", "timeout": 90},
        # Miniverse : serveur Node local (paquet npm @miniverse/server, MIT).
        # Lance le binaire installe plutot que npx (evite toute resolution
        # reseau au demarrage). required_file absent -> etat "absent", sans
        # faire echouer le cold start.
        "miniverse": {"port": cfg_port(config, "miniverse"), "health": "tcp", "cwd": str(ROOT),
                      "cmd": [shutil.which("node") or str(ROOT / "youtube" / "_tools" / "node" / "node.exe"),
                              str(ROOT / "node_modules" / "@miniverse" / "server" / "bin" / "miniverse.js"),
                              "--port", str(cfg_port(config, "miniverse")), "--no-browser"],
                      "env": env_base, "display": "Miniverse (monde pixel)", "timeout": 60,
                      "required_file": str(ROOT / "node_modules" / "@miniverse" / "server" / "bin" / "miniverse.js")},
        "rag": {"port": 0, "health": "file", "cwd": str(ROOT),
                "cmd": [py, "gateway/rag_daemon.py"], "env": env_base, "display": "RAG daemon",
                "health_match": "rag_daemon.py", "timeout": 30},
    }
    # Les manifestes sont la source de vérité pour les apps "process". Les
    # moteurs spéciaux (llm/gateway/chat2api) restent builtin : leur commande
    # dépend de config.yaml et de chemins absolus validés au démarrage.
    try:
        for app_id, item in app_manifest.discover(ROOT).items():
            if not item.get("enabled"):
                continue
            spec = app_manifest.to_launcher_spec(item)
            if not spec:
                continue
            merged = {**env_base, **dict(spec.get("env") or {})}
            # Outils Node (node/npm/npx/pnpm) : le PATH de la session peut être
            # incomplet (constaté le 2026-12-03, `WinError 2` sur le studio).
            # On résout la commande et on ajoute le Node embarqué au PATH.
            argv = [str(x) for x in (spec.get("cmd") or [])]
            if argv and os.path.basename(argv[0]).lower().split(".")[0] in (
                    "node", "npm", "npx", "pnpm"):
                spec["cmd"] = [_resolve_node_tool(argv[0])] + argv[1:]
                merged["PATH"] = _node_dir() + os.pathsep + merged.get("PATH", "")
            spec["env"] = merged
            specs[app_id] = spec
    except Exception as exc:  # noqa: BLE001
        print("[manifests] ignorés: %s: %s" % (type(exc).__name__, exc), flush=True)
    # Délais de démarrage par service (config `launcher.service_timeouts`).
    # Constat du 2026-12-03 : charger le GGUF à froid sur cette machine dépasse
    # 300 s ; le délai était codé en dur et le launcher déclarait « timeout »
    # alors que llama-server continuait de charger. Le délai est désormais
    # réglable sans toucher au code, et le dépassement reste une erreur dite.
    overrides = (config.get("launcher") or {}).get("service_timeouts") or {}
    for _name, _seconds in dict(overrides).items():
        if _name in specs:
            try:
                specs[_name]["timeout"] = float(_seconds)
            except (TypeError, ValueError):
                continue
    return specs


def health_state(name: str, spec: dict, config: dict,
                 timeout: float = 10.0) -> Dict[str, Any]:
    if spec.get("virtual"):
        try:
            import fastembed  # noqa: F401
            return {"healthy": True, "detail": "fastembed importable"}
        except Exception as exc:
            return {"healthy": False, "detail": "fastembed absent: " + str(exc)[:120]}
    if spec.get("health") == "file":
        heartbeat = RUNTIME / "rag_heartbeat.json"
        if not heartbeat.exists():
            return {"healthy": False, "detail": "aucun heartbeat RAG"}
        age = time.time() - heartbeat.stat().st_mtime
        try:
            data = json.loads(heartbeat.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        pid = data.get("pid")
        if age >= 180:
            return {"healthy": False, "detail": "heartbeat il y a %ds" % int(age)}
        # Un heartbeat frais peut venir d un daemon MURE : on exige que le PID
        # ecrit par le daemon soit vivant ET soit bien CE service (la recuperation
        # de PID Windows fait passer un process node pour le demon RAG).
        if pid and not pid_matches(pid, str(spec.get("health_match") or "")):
            return {"healthy": False,
                    "detail": "heartbeat frais mais PID %s n'est plus ce service" % pid}
        return {"healthy": True,
                "detail": "heartbeat il y a %ds (PID %s)" % (int(age), pid or "?")}
    port = int(spec.get("port") or 0)
    if not port:
        return {"healthy": False, "detail": "port non configure"}
    if spec.get("health") == "tcp":
        return {"healthy": port_alive(port, timeout=min(2.0, timeout)),
                "detail": "tcp:" + str(port)}
    url = "http://127.0.0.1:%d%s" % (port, spec.get("health") or "/")
    return {"healthy": http_ok(url, timeout=timeout), "detail": url}


def tail(path: Path, lines: int = 12) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(aucun log)"


def stop_process_tree(pid: int, grace: float = 6.0) -> bool:
    try:
        import psutil
        proc = psutil.Process(pid)
        children = proc.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except psutil.Error:
                pass
        proc.terminate()
        gone, alive = psutil.wait_procs([proc] + children, timeout=grace)
        for leftover in alive:
            try:
                leftover.kill()
            except psutil.Error:
                pass
        return True
    except Exception:
        return False


def _recorded_owner(owner: Optional[int], name: str, spec: dict) -> bool:
    """Vrai si le PID qui tient le port est bien celui que nous avions lancé."""
    if not owner:
        return False
    record = read_pid(name) or {}
    if int(record.get("pid") or 0) != int(owner):
        return False
    needle = str(spec.get("health_match") or "")
    if needle:
        return pid_matches(owner, needle)
    # Sans signature de ligne de commande, comparer l'heure de création du
    # processus à l'heure d'écriture du PID (protège d'un PID recyclé).
    try:
        import psutil
        started = float(record.get("started") or 0)
        created = psutil.Process(int(owner)).create_time()
        return abs(created - started) <= 180
    except Exception:
        return False


def startup_pid(name: str, spec: dict) -> Optional[int]:
    record = read_pid(name) or {}
    pid = record.get("pid")
    if not pid or time.time() >= float(record.get("starting_until") or 0):
        return None
    age = _process_age(pid)
    elapsed = time.time() - float(record.get("started") or 0)
    if age is not None and abs(age - elapsed) <= 5 and _recorded_owner(pid, name, spec):
        return int(pid)
    return None


def start_service(name: str, config: dict, quiet: bool = False) -> Dict[str, Any]:
    ensure_dirs()
    spec = service_specs(config)[name]
    if spec.get("virtual"):
        return {"service": name, "state": "virtual", "detail": "in-process"}
    required = spec.get("required_file")
    if required and not Path(required).exists():
        message = "fichier requis absent: " + required
        if spec.get("optional"):
            return {"service": name, "state": "absent", "detail": message}
        return {"service": name, "state": "error", "detail": message}
    health = health_state(name, spec, config)
    if health["healthy"]:
        owner = port_owner(int(spec.get("port") or 0)) if spec.get("port") else None
        if owner:
            write_pid(name, owner, spec)
        return {"service": name, "state": "already", "detail": health["detail"], "pid": owner}
    starting = startup_pid(name, spec)
    if starting:
        return {"service": name, "state": "starting", "pid": starting,
                "detail": "demarrage deja en cours (PID %s)" % starting}
    if spec.get("port") and port_alive(int(spec["port"])):
        owner = port_owner(int(spec["port"]))
        owner_name = psutil_name(owner)
        # Résolution sûre : uniquement notre propre processus enregistré, dont
        # la santé ne répond plus (crash partiel). Un processus étranger n'est
        # jamais tué : conflit explicite avec le PID et la commande de diagnostic.
        if _recorded_owner(owner, name, spec):
            # Notre propre processus tient le port mais ne répond pas encore :
            # chargement du GGUF à froid (llama-server répond 503 pendant des
            # minutes), migration de base, etc. Le tuer et le relancer ne fait
            # que repousser indéfiniment le chargement (constaté le 2026-12-03).
            # On attend donc la santé ; l'arrêt n'intervient qu'au-delà de
            # 2x le délai du service (vraie panne, pas un démarrage lent).
            age = _process_age(owner)
            limit = float(spec.get("timeout", 90)) * 2
            if age is not None and age > limit:
                _log_line("[%s] port %s tenu par notre PID %s depuis %ss sans sante : arret puis relance"
                          % (name, spec["port"], owner, int(age)))
                stop_process_tree(int(owner))
                deadline = time.time() + 10
                while time.time() < deadline and port_alive(int(spec["port"])):
                    time.sleep(0.5)
                if not port_alive(int(spec["port"])):
                    pid_file(name).unlink(missing_ok=True)
            else:
                wait = float(spec.get("timeout", 90))
                deadline = time.time() + wait
                _log_line("[%s] port %s tenu par notre PID %s depuis %ss : attente de sante "
                          "(pas de relance)" % (name, spec["port"], owner, int(age or 0)))
                while time.time() < deadline:
                    if health_state(name, spec, config)["healthy"]:
                        return {"service": name, "state": "already", "pid": owner,
                                "detail": "sain apres attente de chargement"}
                    time.sleep(2)
                if port_alive(int(spec["port"])):
                    return {"service": name, "state": "starting", "pid": owner,
                            "detail": "toujours en chargement apres %ss (PID %s)"
                                      % (int(wait), owner)}
        if port_alive(int(spec["port"])):
            return {"service": name, "state": "conflict",
                    "detail": "port %s occupe par PID %s (%s) mais sante absente — "
                              "diagnostic: launcher.py status --only %s ; arreter ce processus "
                              "ou changer ports.%s"
                              % (spec["port"], owner, owner_name, name, name)}
    if name == "chat2api" and not (config.get("chat2api") or {}).get("cmd"):
        return {"service": name, "state": "manual",
                "detail": "Chat2API installe mais commande non configuree (chat2api.cmd) — voir docs/CHAT2API.md"}
    cmd = spec.get("cmd") or []
    if not cmd:
        return {"service": name, "state": "error", "detail": "commande vide"}
    log_path = LOGS / (name + ".log")
    rotate_log(log_path, float((config.get("launcher") or {}).get("log_max_mb", 5)))
    creationflags = 0
    if os.name == "nt":
        # CREATE_NO_WINDOW : pas de fenetre console (cmd/npm/node restent invisibles).
        # Ne PAS utiliser DETACHED_PROCESS : il force une nouvelle console visible.
        creationflags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    env = dict(spec.get("env") or os.environ.copy())
    # UTF-8 forcé aussi dans les sous-processus (console/logs Windows en cp1252).
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if name == "chat2api":
        # Le harnais peut definir ELECTRON_RUN_AS_NODE=1 ; Electron demarrerait
        # alors comme un simple Node sans API app/window.
        env.pop("ELECTRON_RUN_AS_NODE", None)
        # Mode arriere-plan : pas d'icone de barre des taches (tray) lancee par Chat2API.
        env["CHAT2API_HEADLESS"] = "1"
    if name == "gateway":
        # Les clés locales ne vivent jamais dans config.yaml : le lanceur les
        # résout dans le coffre DPAPI et les injecte dans l'environnement enfant.
        try:
            from gateway.agent import vault as _vault
            for env_name, secret_name in (("CHAT2API_LOCAL_KEY", "chat2api-local-key"),
                                          ("CHAT2API_MANAGEMENT_SECRET", "chat2api-management")):
                value = _vault.resolve(secret_name)
                if value:
                    env[env_name] = value
        except Exception as exc:
            _log_line("[gateway] coffre indisponible: %s" % str(exc)[:120])
    if not quiet:
        _log_line("[%s] demarrage: %s" % (name, " ".join(cmd[:6])))
    try:
        with open(log_path, "ab") as log:
            proc = subprocess.Popen(cmd, cwd=spec.get("cwd") or str(ROOT), env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=creationflags)
    except OSError as exc:
        return {"service": name, "state": "error", "detail": "lancement impossible: " + str(exc)}
    write_pid(name, proc.pid, spec, starting=True)
    timeout = float(spec.get("timeout", 90))
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            # Le lanceur rend la main avec code 0 SANS que le service soit mort :
            # soit il se detache (freellm --background), soit un autre processus
            # assure deja le service (demon RAG sous verrou). Jugement sur la
            # SANTE reelle, jamais sur le code retour ; sinon : erreur explicite.
            if proc.returncode == 0:
                deadline_child = time.time() + 20
                while time.time() < deadline_child and not health_state(name, spec, config)["healthy"]:
                    time.sleep(1)
                if health_state(name, spec, config)["healthy"]:
                    port = int(spec.get("port") or 0)
                    owner = port_owner(port) if port else 0
                    if not owner and spec.get("health") == "file":
                        try:
                            hb = json.loads((RUNTIME / "rag_heartbeat.json").read_text(encoding="utf-8"))
                            owner = int(hb.get("pid") or 0)
                        except Exception:  # noqa: BLE001
                            owner = 0
                    if owner:
                        write_pid(name, owner, spec)
                    return {"service": name, "state": "already", "pid": owner or None,
                            "detail": "service deja assure (code 0, sante verifiee)"}
            return {"service": name, "state": "error", "pid": proc.pid,
                    "detail": "processus termine (code %s). Dernieres lignes:\n%s"
                              % (proc.returncode, tail(log_path))}
        if health_state(name, spec, config)["healthy"]:
            write_pid(name, proc.pid, spec)
            return {"service": name, "state": "started", "pid": proc.pid,
                    "detail": "sain apres %.1fs" % (timeout - (deadline - time.time()))}
        time.sleep(1)
    if proc.poll() is None:
        # Le processus est vivant mais pas encore à l'écoute : chargement long
        # (GGUF à froid, Electron, polices PDF). Ce n'est pas une erreur : le
        # launcher continue les autres services puis revient vérifier.
        return {"service": name, "state": "starting", "pid": proc.pid,
                "detail": "toujours en demarrage apres %ss (PID %s vivant)"
                          % (int(timeout), proc.pid)}
    return {"service": name, "state": "timeout", "pid": proc.pid,
            "detail": "pas sain apres %ss puis termine. Dernieres lignes:\n%s"
                      % (int(timeout), tail(log_path))}


def _process_age(pid: Optional[int]) -> Optional[float]:
    """Âge du processus en secondes, ou None si le PID n'existe plus."""
    try:
        import psutil
        return max(0.0, time.time() - psutil.Process(int(pid)).create_time())
    except Exception:
        return None


def psutil_name(pid: Optional[int]) -> str:
    try:
        import psutil
        return psutil.Process(int(pid)).name() if pid else "?"
    except Exception:
        return "?"


def stop_service(name: str, config: dict) -> Dict[str, Any]:
    spec = service_specs(config)[name]
    if spec.get("virtual"):
        return {"service": name, "state": "virtual"}
    record = read_pid(name) or {}
    pid = record.get("pid")
    needle = str(spec.get("health_match") or "")
    if needle and pid and not pid_matches(pid, needle):
        # Enregistrement perime (PID recycle) : on ne le tue pas, on le retire.
        pid_file(name).unlink(missing_ok=True)
        pid = None
    if name == "llm" and not is_alive(pid) and spec.get("port"):
        owner = port_owner(int(spec["port"]))
        if owner and "llama" in psutil_name(owner).lower():
            pid = owner
    if not is_alive(pid):
        pid_file(name).unlink(missing_ok=True)
        if not (spec.get("port") and port_alive(int(spec["port"]))):
            return {"service": name, "state": "stopped", "detail": "deja arrete"}
        owner = port_owner(int(spec["port"]))
        # Adoption controlee : si le processus qui tient le port est bien celui
        # du service (ligne de commande verifiee), on repare le pidfile au lieu
        # de refuser l arret. Sinon on reste prudent : "foreign".
        if owner and needle and pid_matches(owner, needle):
            write_pid(name, owner, spec)
            pid = owner
        else:
            return {"service": name, "state": "foreign",
                    "detail": "port encore occupe par PID %s (%s), non arrete (pas notre processus)"
                              % (owner, psutil_name(owner))}
    ok = stop_process_tree(int(pid))
    pid_file(name).unlink(missing_ok=True)
    time.sleep(1)
    if spec.get("port") and port_alive(int(spec["port"])):
        owner = port_owner(int(spec["port"]))
        return {"service": name, "state": "error",
                "detail": "PID %s arrete mais port %s toujours occupe par %s"
                          % (pid, spec["port"], owner)}
    return {"service": name, "state": "stopped" if ok else "error", "detail": "PID %s" % pid}


def selected(config: dict, only: str) -> List[str]:
    if not only:
        return [name for name in ORDER if not service_specs(config)[name].get("optional")]
    wanted = []
    for raw in only.replace(" ", ",").split(","):
        name = ALIASES.get(raw.strip().lower(), raw.strip().lower())
        if name and name in ORDER and name not in wanted:
            wanted.append(name)
    return [name for name in ORDER if name in wanted]


def clear_supervisor_state(names: List[str]) -> None:
    """Reinitialise les suspensions et compteurs pour les services relances manuellement."""
    state_path = RUNTIME / "supervisor_state.json"
    if not state_path.exists():
        return
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        changed = False
        for name in names:
            entry = state.get(name)
            if isinstance(entry, dict) and (entry.get("suspended") or entry.get("attempts")):
                state[name] = {"attempts": [], "suspended": False}
                changed = True
        if changed:
            write_json_atomic(state_path, state)
    except Exception:
        pass


def set_desired(name: str, desired: bool) -> None:
    """Met à jour runtime/desired.json sans écraser les autres services.

    Un service arrêté **volontairement** (bouton Stop, `stop --only`) est retiré
    de l'état désiré : le superviseur ne le relancera pas. Un service démarré
    manuellement y est ajouté. Ce fichier est relu à chaque cycle par le
    superviseur (pas seulement au démarrage).
    """
    path = RUNTIME / "desired.json"
    current: List[str] = []
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                current = [str(x) for x in data]
    except Exception:
        current = []
    if desired:
        if name not in current:
            current.append(name)
        current = [n for n in ORDER if n in set(current)]
    else:
        current = [n for n in current if n != name]
    try:
        write_json_atomic(path, current)
    except OSError:
        pass


def start_all(config: dict, only: str = "", supervisor: bool = True) -> int:
    ensure_dirs()
    STOP_FLAG.unlink(missing_ok=True)
    names = selected(config, only)
    clear_supervisor_state(names)
    # Construire les vagues filtrees tout en conservant tout service hors WAVES
    in_waves = {n for w in WAVES for n in w}
    waves = [[n for n in w if n in names] for w in WAVES]
    extra = [n for n in names if n not in in_waves]
    if extra:
        waves.append(extra)
    waves = [w for w in waves if w]

    failed = False
    pending: List[str] = []
    for wave in waves:
        if len(wave) == 1:
            name = wave[0]
            result = start_service(name, config)
            state = result.get("state")
            _log_line("[%s] %-9s %s" % (name, state, result.get("detail", "")[:300]))
            if state == "starting":
                pending.append(name)
            elif state in ("conflict", "error", "timeout"):
                failed = True
                break
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(wave)) as pool:
                futures = {pool.submit(start_service, n, config): n for n in wave}
                for fut in concurrent.futures.as_completed(futures):
                    name = futures[fut]
                    try:
                        result = fut.result()
                    except Exception as exc:
                        result = {"service": name, "state": "error", "detail": str(exc)}
                    state = result.get("state")
                    _log_line("[%s] %-9s %s" % (name, state, result.get("detail", "")[:300]))
                    if state == "starting":
                        pending.append(name)
                    elif state in ("conflict", "error", "timeout"):
                        failed = True
            if failed:
                break
    if pending and not failed:
        specs = service_specs(config)
        extra = float((config.get("launcher") or {}).get("slow_start_extra_seconds", 600))
        _log_line("[launcher] %d service(s) en chargement, attente jusqu'a %ss: %s"
                  % (len(pending), int(extra), ", ".join(pending)))
        deadline = time.time() + extra
        while pending and time.time() < deadline:
            for name in list(pending):
                if health_state(name, specs[name], config)["healthy"]:
                    pending.remove(name)
                    _log_line("[%s] %-9s %s" % (name, "started", "sain (chargement long)"))
            if pending:
                time.sleep(2)
        if pending:
            failed = True
            for name in pending:
                _log_line("[%s] %-9s %s" % (name, "timeout",
                          "toujours pas sain apres %ss de plus" % int(extra)))
    if failed:
        print("\nARRET: un service n'a pas demarre. Les services deja lances restent actifs.")
        print("Action: lire runtime/logs/<service>.log, corriger, puis relancer start.bat.")
        return 1
    # `--only` ajoute au désiré (ne retire pas les autres) ; un démarrage complet
    # réécrit l'ensemble. Le superviseur relit ce fichier à chaque cycle.
    if only:
        for name in names:
            set_desired(name, True)
    else:
        write_json_atomic(RUNTIME / "desired.json", names)
    if supervisor:
        ensure_supervisor(config)
    print("\nServices demandes: " + ", ".join(names))
    print("Portail: http://127.0.0.1:%s/" % cfg_port(config, "gateway"))
    return 0


def supervisor_alive() -> Optional[int]:
    path = RUNTIME / "supervisor.pid"
    if not path.exists():
        return None
    try:
        pid = int(path.read_text().strip())
        if pid_matches(pid, str(ROOT / "supervisor.py")):
            return pid
    except (ValueError, OSError):
        pass
    return None


def ensure_supervisor(config: dict) -> None:
    pid = supervisor_alive()
    if pid:
        print("[supervisor] deja actif (PID %s)" % pid)
        return
    log_path = LOGS / "supervisor.log"
    rotate_log(log_path)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    with open(log_path, "ab") as log:
        proc = subprocess.Popen([sys.executable, str(ROOT / "supervisor.py")], cwd=str(ROOT),
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=creationflags)
    time.sleep(1)
    if proc.poll() is None:
        print("[supervisor] demarre (PID %s)" % proc.pid)
    else:
        print("[supervisor] ECHEC — voir runtime/logs/supervisor.log")


def _status_row(name: str, spec: dict, config: dict) -> dict:
    health = health_state(name, spec, config)
    record = read_pid(name) or {}
    pid = record.get("pid")
    alive = pid_matches(pid, str(spec.get("health_match") or ""))
    if not pid and spec.get("port"):
        owner = port_owner(int(spec["port"]))
        if owner and health["healthy"]:
            pid, alive = owner, True
    uptime = ""
    if alive and pid:
        try:
            import psutil
            uptime = "%dm" % int((time.time() - psutil.Process(int(pid)).create_time()) / 60)
        except Exception:
            pass
    return {"service": name, "port": spec.get("port"), "pid": pid if alive else None,
            "healthy": health["healthy"], "detail": health["detail"],
            "uptime": uptime, "required": not spec.get("optional")}


def status(config: dict) -> int:
    specs = service_specs(config)
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(ORDER)) as pool:
        futures = {name: pool.submit(_status_row, name, specs[name], config) for name in ORDER}
        rows = [futures[name].result() for name in ORDER]
    sup = supervisor_alive()
    print("%-12s %-6s %-7s %-8s %-6s %s" % ("SERVICE", "PORT", "PID", "SANTE", "AGE", "DETAIL"))
    for row in rows:
        print("%-12s %-6s %-7s %-8s %-6s %s" % (
            row["service"], row["port"] or "-", row["pid"] or "-",
            "OK" if row["healthy"] else ("absent" if not row["required"] else "KO"),
            row["uptime"], row["detail"][:60]))
    print("\nsuperviseur: " + (("PID %s" % sup) if sup else "INACTIF"))
    degraded = RUNTIME / "degraded.json"
    if degraded.exists():
        print("mode: " + degraded.read_text(encoding="utf-8", errors="replace")[:300])
    return 0


def stop_all(config: dict, only: str = "") -> int:
    ensure_dirs()
    if only:
        # `--only` ne doit demonter NI le drapeau STOP global NI le superviseur :
        # ecrire runtime/STOP couperait toute la route LLM de la gateway restante
        # (garde _coupe_actif) et le superviseur arrete ne relancerait plus rien.
        names = selected(config, only)
        failures = 0
        for name in names:
            result = stop_service(name, config)
            # Arrêt volontaire : retirer du désiré pour que le superviseur
            # ne le relance pas au cycle suivant.
            set_desired(name, False)
            print("[%s] %-9s %s" % (name, result.get("state"), result.get("detail", "")))
            if result.get("state") in ("error", "foreign"):
                failures += 1
        return 1 if failures else 0
    STOP_FLAG.write_text("stop " + time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
    sup = supervisor_alive()
    if sup:
        stop_process_tree(sup)
        (RUNTIME / "supervisor.pid").unlink(missing_ok=True)
        print("[supervisor] arrete")
    names = selected(config, only) if only else list(reversed(ORDER))
    failures = 0
    for name in names:
        result = stop_service(name, config)
        print("[%s] %-9s %s" % (name, result.get("state"), result.get("detail", "")))
        if result.get("state") in ("error", "foreign"):
            failures += 1
    return 1 if failures else 0


def install_boot() -> int:
    startup = Path(os.getenv("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True, exist_ok=True)
    shortcut = startup / "LLM-Pilot-Agent.lnk"
    target = ROOT / "start.bat"
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');"
          "$s.TargetPath='%s';$s.WorkingDirectory='%s';$s.WindowStyle=7;$s.Save()"
          % (shortcut, target, ROOT))
    result = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    if result.returncode == 0 and shortcut.exists():
        print("Demarrage automatique installe: " + str(shortcut))
        return 0
    print("Echec installation: " + (result.stderr or "")[:300])
    return 1


def remove_boot() -> int:
    startup = Path(os.getenv("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    shortcut = startup / "LLM-Pilot-Agent.lnk"
    shortcut.unlink(missing_ok=True)
    print("Demarrage automatique retire")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Lanceur canonique LLM")
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start")
    p_start.add_argument("--only", default="")
    p_start.add_argument("--no-supervisor", action="store_true")
    p_stop = sub.add_parser("stop")
    p_stop.add_argument("--only", default="")
    p_status = sub.add_parser("status")
    p_status.add_argument("--json", action="store_true")
    p_restart = sub.add_parser("restart")
    p_restart.add_argument("--only", required=True)
    sub.add_parser("install-boot")
    sub.add_parser("remove-boot")
    args = parser.parse_args(argv)
    config = load_config()
    if args.command == "start":
        return start_all(config, args.only, not args.no_supervisor)
    if args.command == "stop":
        return stop_all(config, args.only)
    if args.command == "status":
        return status(config)
    if args.command == "restart":
        name = ALIASES.get(args.only, args.only)
        clear_supervisor_state([name])
        spec = service_specs(config)[name]
        avant = (read_pid(name) or {}).get("pid")
        res_stop = stop_service(name, config)
        print("[restart] stop : %s %s" % (res_stop.get("state"), str(res_stop.get("detail", ""))[:120]))
        # Le port doit realmente se liberer : sinon le superviseur (cycle 15 s)
        # peut reprendre la main et `start_service` renvoie un ambigu "already".
        if spec.get("port"):
            deadline = time.time() + 15
            while time.time() < deadline and port_alive(int(spec["port"])):
                temps = read_pid(name) or {}
                if temps.get("pid") and temps.get("pid") != avant:
                    break  # le superviseur a deja relance : reprise legitime
                time.sleep(1)
            else:
                if port_alive(int(spec["port"])) and avant and is_alive(avant):
                    print("[restart] port %s encore tenu par PID %s : arret force"
                          % (spec["port"], avant))
                    stop_process_tree(int(avant), grace=4)
        result = start_service(name, config)
        if avant and result.get("pid") == avant and result.get("state") == "already":
            result["state"] = "error"
            result["detail"] = ("le processus n'a pas change (PID %s) : relance "
                                "non effectuee" % avant)
        print(result)
        if result.get("state") in ("started", "already"):
            # Une relance explicite remet le service dans l'état désiré
            # (il a pu en être retiré par un `stop --only` volontaire).
            set_desired(name, True)
        return 0 if result.get("state") in ("started", "already") else 1
    if args.command == "install-boot":
        return install_boot()
    if args.command == "remove-boot":
        return remove_boot()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
