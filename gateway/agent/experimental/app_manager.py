#!/usr/bin/env python
"""
app_manager — Gestionnaire de cycle de vie des applications.

Rôle : start/stop/restart/status pour chaque app du registre,
avec détection santé, timeout, redémarrages limités, journalisation audit.

Respecte les manifestes YAML dans integrations/<nom>/manifest.yaml.
Expose des outils à l'agent chef : app_list, app_status, app_start,
app_stop, app_restart, app_call(app, action, args).
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
import yaml
import httpx
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Chemins de base
BASE_DIR = Path(__file__).resolve().parent.parent.parent  # gateway/ (module deplace dans experimental/)
ROOT_DIR = BASE_DIR.parent                          # E:/my full app/
INTEGRATIONS_DIR = ROOT_DIR / "integrations"
CONFIG_PATH = ROOT_DIR / "config.yaml"

# Cache des manifestes chargés : {id: manifest_dict}
_manifest_cache: Dict[str, dict] = {}

# État en mémoire des apps : {id: {status, proc, last_health, ...}}
_app_state: Dict[str, dict] = {}

# Historique audit
_audit_log: List[dict] = []


def _load_manifest(app_id: str) -> Optional[dict]:
    """Charger un manifeste normalisé (manifests/ ou integrations/)."""
    if app_id in _manifest_cache:
        return _manifest_cache[app_id]

    from gateway import app_manifest

    item = app_manifest.discover(ROOT_DIR).get(app_id)
    if not item:
        _audit(f"Manifest not found for {app_id}")
        return None
    return _manifest_from_item(app_id, item)


def _manifest_from_item(app_id: str, item: dict) -> dict:
    """Construire la vue manifeste depuis un item déjà découvert (sans re-scan)."""
    if app_id in _manifest_cache:
        return _manifest_cache[app_id]
    from gateway import app_manifest
    spec = app_manifest.to_launcher_spec(item) or {}
    health = item.get("health") or {}
    endpoint = None
    if health.get("kind") == "http" and item.get("port"):
        endpoint = "http://127.0.0.1:%d%s" % (int(item["port"]), health.get("path") or "/")
    # Vue de compatibilité pour les fonctions historiques de ce module.
    manifest = {
        **item,
        "start_cmd": subprocess.list2cmdline(spec.get("cmd") or []),
        "work_dir": spec.get("cwd") or str(ROOT_DIR),
        "llm_base_url": (item.get("command") or {}).get("env", {}).get(
            "LLM_BASE_URL", "http://127.0.0.1:8000"),
        "health": {**health, "endpoint": endpoint},
        "_spec": spec,
    }
    _manifest_cache[app_id] = manifest
    _audit(f"Manifest loaded for {app_id} ({item.get('origin')})")
    return manifest


def _audit(msg: str, level: str = "info") -> None:
    """Ajouter une entrée au journal audit."""
    entry = {"timestamp": time.time(), "level": level, "message": msg}
    _audit_log.append(entry)
    # Garder seulement les 1000 dernières entrées
    if len(_audit_log) > 1000:
        _audit_log[:] = _audit_log[-1000:]


def list_apps() -> List[dict]:
    """Lister toutes les apps découvertes par manifeste (source unique)."""
    apps = []
    from gateway import app_manifest

    for app_id, item in sorted(app_manifest.discover(ROOT_DIR).items()):
        manifest = _manifest_from_item(app_id, item)
        if not manifest:
            continue
        apps.append(
            {
                "id": app_id,
                "name": manifest.get("name", app_id),
                "type": manifest.get("type", "http"),
                "port": manifest.get("port"),
                "enabled": manifest.get("enabled", False),
                "virtual": manifest.get("virtual", False),
                "health_endpoint": manifest.get("health", {}).get("endpoint"),
                "capacities": len(manifest.get("capacities", [])),
                "origin": manifest.get("origin"),
            }
        )
        if app_id not in _app_state:
            _app_state[app_id] = {
                "status": "stopped",
                "proc": None,
                "last_health": None,
                "start_attempts": 0,
                "max_start_attempts": 3,
            }

    # Puis celles déclarées dans config.yaml integration_apps
    # (pour compatibilité avec le registre existant)
    import yaml as yaml_cfg
    if CONFIG_PATH.is_file():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = yaml_cfg.safe_load(f)
            for app_name, app_cfg in cfg.get("integration_apps", {}).items():
                if app_name not in [a["id"] for a in apps]:
                    apps.append(
                        {
                            "id": app_name,
                            "name": app_cfg.get("name", app_name),
                            "type": app_cfg.get("type", "http"),
                            "port": app_cfg.get("port"),
                            "enabled": app_cfg.get("enabled", False),
                            "health_endpoint": None,
                            "capacities": 0,
                        }
                    )
                    if app_name not in _app_state:
                        _app_state[app_name] = {
                            "status": "stopped",
                            "proc": None,
                            "last_health": None,
                            "start_attempts": 0,
                            "max_start_attempts": 3,
                        }
        except Exception as e:
            _audit(f"Error reading config.yaml: {e}", "warning")

    # Tri par id
    apps.sort(key=lambda a: a["id"])
    return apps


def _get_app_state(app_id: str) -> dict:
    """Obtenir l'état courant d'une app, création automatique si nouvelle."""
    if app_id not in _app_state:
        _app_state[app_id] = {
            "status": "stopped",
            "proc": None,
            "last_health": None,
            "start_attempts": 0,
            "max_start_attempts": 3,
        }
    return _app_state[app_id]


def _set_app_state(app_id: str, state: dict) -> None:
    """Mettre à jour l'état d'une app."""
    _app_state[app_id] = state


def _check_health(app_id: str, timeout: float = 5.0) -> Optional[dict]:
    """Vérifier la santé d'une app via son endpoint health du manifeste.
    Retourne le JSON réponse si OK, None si erreur/timeout."""
    manifest = _load_manifest(app_id)
    if not manifest:
        return None
    if manifest.get("virtual"):
        _set_app_state(app_id, {**_get_app_state(app_id), "status": "healthy",
                                "last_health": {"virtual": True}})
        return {"virtual": True, "status": "ok"}
    health = manifest.get("health") or {}
    if health.get("kind") == "file":
        heartbeat = ROOT_DIR / "runtime" / "rag_heartbeat.json"
        if not heartbeat.exists():
            _set_app_state(app_id, {**_get_app_state(app_id), "status": "sick",
                                    "last_health": None})
            return None
        age = time.time() - heartbeat.stat().st_mtime
        if age >= 180:
            _set_app_state(app_id, {**_get_app_state(app_id), "status": "sick",
                                    "last_health": None})
            return None
        try:
            data = json.loads(heartbeat.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        data = {**data, "status": "ok", "heartbeat_age_s": round(age, 1)}
        _set_app_state(app_id, {**_get_app_state(app_id), "status": "healthy",
                                "last_health": data})
        return data
    if health.get("kind") == "tcp":
        import socket
        try:
            with socket.create_connection(("127.0.0.1", int(manifest.get("port") or 0)), timeout=timeout):
                data = {"tcp": True, "status": "ok"}
                _set_app_state(app_id, {**_get_app_state(app_id), "status": "healthy",
                                        "last_health": data})
                return data
        except OSError:
            _set_app_state(app_id, {**_get_app_state(app_id), "status": "sick",
                                    "last_health": None})
            return None
    health_endpoint = health.get("endpoint")
    if not health_endpoint:
        return None

    app_state = _get_app_state(app_id)
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(health_endpoint)
            if resp.status_code == health.get("expected_status", 200):
                try:
                    data = resp.json()
                except Exception:
                    data = {"http": resp.status_code}
                # Mise à jour de l'état en préservant start_attempts/max_start_attempts
                current_state = _get_app_state(app_id)
                _set_app_state(
                    app_id,
                    {
                        **current_state,
                        "last_health": data,
                        "status": "healthy" if data else "unknown",
                    },
                )
                return data
    except Exception as e:
        _audit(f"Health check failed for {app_id}: {e}", "warning")

    # Marquer comme malade en préservant start_attempts/max_start_attempts
    current_state = _get_app_state(app_id)
    _set_app_state(
        app_id,
        {
            **current_state,
            "last_health": None,
            "status": "sick",
        },
    )
    return None


def app_status(app_id: str) -> dict:
    """Return the current status of an app.

    Cet outil est exposé à l'agent chef.
    """
    # D'abord essayer health check
    health_data = _check_health(app_id)

    app_state = _get_app_state(app_id)
    base = {
        "id": app_id,
        "status": app_state["status"],
        "last_health": app_state.get("last_health"),
        "start_attempts": app_state.get("start_attempts", 0),
        "max_start_attempts": app_state.get("max_start_attempts", 3),
    }

    # Ajouter les infos du manifeste si disponible
    manifest = _load_manifest(app_id)
    if manifest:
        base.update(
            {
                "name": manifest.get("name", app_id),
                "port": manifest.get("port"),
                "type": manifest.get("type", "http"),
                "enabled": manifest.get("enabled", False),
                "shared_dir": manifest.get("shared_dir"),
            }
        )

    return {"ok": True, "app": base}


def app_start(app_id: str) -> dict:
    """Démarrer une app arrêtée. Vérifie les dépendances, lance le process,
    attend la santé, retourne le résultat."""
    manifest = _load_manifest(app_id)
    if not manifest:
        return {"ok": False, "error": f"Manifest not found for {app_id}"}

    # Une app déjà saine sur son port ne doit pas être lancée une seconde fois.
    if _check_health(app_id, timeout=2.0):
        _set_app_state(app_id, {**_get_app_state(app_id), "status": "running"})
        return {"ok": True, "message": f"{app_id} déjà en cours d'exécution (santé OK)"}

    # Vérifier si déjà en cours d'exécution
    app_state = _get_app_state(app_id)
    if app_state["status"] == "running":
        return {"ok": True, "message": f"{app_id} déja en cours d'exécution"}

    # Vérifier le nombre de redémarrages
    # Gérer les états spéciaux : "stopped", "sick" et "error" doivent réinitialiser les compteurs
    if app_state["status"] in ("stopped", "sick", "error"):
        # Réinitialiser start_attempts/max_start_attempts pour un nouvel essai
        app_state = dict(app_state, start_attempts=0, max_start_attempts=3)
        # Mettre à jour l'état global
        _set_app_state(app_id, app_state)
    elif app_state["start_attempts"] >= app_state["max_start_attempts"]:
        return {
            "ok": False,
            "error": f"{app_id} a atteint le nombre maximal de redémarrages ({app_state['max_start_attempts']})",
        }

    # Construire la commande depuis le manifeste normalisé ; repli historique
    # uniquement pour les anciens manifestes sans bloc command.
    spec = manifest.get("_spec") or {}
    command = list(spec.get("cmd") or [])
    if not command:
        start_cmd = manifest.get("start_cmd", "")
        command = shlex.split(start_cmd) if start_cmd else []
    if not command:
        return {"ok": False, "error": f"No command in manifest for {app_id}"}

    env = os.environ.copy()
    env.update(dict((manifest.get("command") or {}).get("env") or {}))
    env["LLM_BASE_URL"] = manifest.get("llm_base_url", "http://127.0.0.1:8000")
    shared_dir = manifest.get("shared_dir")
    if shared_dir:
        env["SHARED_DIR"] = shared_dir

    try:
        proc = subprocess.Popen(
            command,
            cwd=spec.get("cwd") or manifest.get("work_dir") or str(ROOT_DIR),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except Exception as e:
        return {"ok": False, "error": f"Failed to start process: {e}"}

    # Mise à jour de l'état - ENREGISTRER start_attempts et max_start_attempts
    current_state = _get_app_state(app_id)
    _set_app_state(
        app_id,
        {
            **current_state,
            "status": "starting",
            "proc": proc,
            "start_attempts": current_state.get("start_attempts", 0) + 1,
            "last_health": None,
        },
    )

    # Attendre la santé (with retries)
    for attempt in range(5):
        time.sleep(1)
        health_data = _check_health(app_id, timeout=3.0)
        if health_data:
            # Succès - conserver tous les états
            current_state = _get_app_state(app_id)
            _set_app_state(
                app_id,
                {
                    **current_state,
                    "status": "running",
                    "proc": proc,
                    "last_health": health_data,
                },
            )
            _audit(f"{app_id} started successfully after {attempt + 1} checks")
            return {
                "ok": True,
                "message": f"{app_id} démarré avec succès",
                "health": health_data,
            }

        # Vérifier si le process est toujours vivant
        if proc.poll() is not None:
            stdout, stderr = proc.communicate()
            _audit(
                f"{app_id} process died after {attempt + 1} checks. stderr: {stderr.decode(errors='replace')}",
                "error",
            )
            # Conserver start_attempts/max_start_attempts en mettant status en error
            current_state = _get_app_state(app_id)
            _set_app_state(
                app_id,
                {
                    **current_state,
                    "status": "error",
                    "proc": None,
                },
            )
            return {
                "ok": False,
                "error": f"{app_id} process died after startup. Check logs.",
            }

    # Si on arrive là, timeout
    current_state = _get_app_state(app_id)
    _set_app_state(
        app_id,
        {
            **current_state,
            "status": "timeout",
            "proc": None,
        },
    )
    return {
        "ok": False,
        "error": f"{app_id} démarrage timeout après 5 secondes",
    }


def app_stop(app_id: str, force: bool = True) -> dict:
    """Arrêter une app en cours. Si force=True, tue le process.
    Si force=False, essaye un arrêt gracieux via endpoint si disponible."""
    app_state = _get_app_state(app_id)

    if app_state["status"] in ("stopped", "error"):
        return {"ok": True, "message": f"{app_id} déja arrêté ou en erreur"}

    # Essayer arrêt gracieux d'abord si ce n'est pas force
    if not force:
        manifest = _load_manifest(app_id)
        if manifest:
            # Essayer endpoint d'arrêt si défini
            stop_endpoint = manifest.get("stop_endpoint")
            if stop_endpoint:
                try:
                    with httpx.Client(timeout=3) as client:
                        resp = client.post(stop_endpoint, json={}, timeout=3)
                        if resp.status_code == 200:
                            # Laisser un petit temps pour que le process s'arrête
                            time.sleep(1)
                            if _is_process_running(app_id):
                                # Toujours pas arrêté, passer en force
                                pass
                            else:
                                # Preserver start_attempts et max_start_attempts
                                current_state = _get_app_state(app_id)
                                _set_app_state(
                                    app_id,
                                    {
                                        **current_state,
                                        "status": "stopped",
                                        "proc": None,
                                    }
                                )
                                _audit(f"{app_id} stopped gracefully")
                                return {"ok": True, "message": f"{app_id} arrêté gracieusement"}
                except Exception:
                    pass

    # Arrêt par force (kill process)
    proc = app_state.get("proc")
    if proc:
        try:
            proc.terminate()
            # Attendre un peu
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception:
            proc.kill()

    # Preserver start_attempts et max_start_attempts
    current_state = _get_app_state(app_id)
    _set_app_state(
        app_id,
        {
            **current_state,
            "status": "stopped",
            "proc": None,
        }
    )
    _audit(f"{app_id} stopped (force={force})")
    return {"ok": True, "message": f"{app_id} arrêté"}


def app_restart(app_id: str) -> dict:
    """Redémarrer une app : stop + start."""
    stop_result = app_stop(app_id, force=True)
    if not stop_result.get("ok"):
        return stop_result

    # Petit délai avant redémarrage
    time.sleep(1)

    start_result = app_start(app_id)
    return start_result


def _is_process_running(app_id: str) -> bool:
    """Vérifier si le process de l'app est encore en vie."""
    app_state = _get_app_state(app_id)
    proc = app_state.get("proc")
    if not proc:
        return False
    try:
        return proc.poll() is None
    except Exception:
        return False


def app_call(app_id: str, action: str, args: dict) -> dict:
    """Appeler une action spécifique d'une app.

    Valide les arguments contre le schéma du manifeste.
    Cet outil est exposé à l'agent chef.
    """
    manifest = _load_manifest(app_id)
    if not manifest:
        return {"ok": False, "error": f"Manifest not found for {app_id}"}

    # Trouver la capacité correspondante
    capacity = None
    for cap in manifest.get("capacities", []):
        # Vérifier si le nom d'action correspond
        if cap.get("name") == action:
            capacity = cap
            break

    if not capacity:
        return {
            "ok": False,
            "error": f"Action '{action}' not found in manifest for {app_id}. ",
            "available_actions": [c.get("name") for c in manifest.get("capacities", [])],
        }

    # Validation simple du schéma (check required fields)
    schema = capacity.get("schema", {})
    required = schema.get("required", [])
    properties = schema.get("properties", {})

    # Vérifier les champs requis
    missing = [f for f in required if f not in args]
    if missing:
        return {
            "ok": False,
            "error": f"Missing required arguments: {', '.join(missing)}",
            "required": required,
            "provided": list(args.keys()),
        }

    # Vérifier les types de base
    for prop_name, prop_schema in properties.items():
        if prop_name in args:
            val = args[prop_name]
            expected_type = prop_schema.get("type")
            if expected_type == "string" and not isinstance(val, str):
                return {
                    "ok": False,
                    "error": f"Argument '{prop_name}' must be a string, got {type(val).__name__}",
                }
            elif expected_type == "number" and not isinstance(val, (int, float)):
                return {
                    "ok": False,
                    "error": f"Argument '{prop_name}' must be a number, got {type(val).__name__}",
                }
            elif expected_type == "integer" and not isinstance(val, int):
                return {
                    "ok": False,
                    "error": f"Argument '{prop_name}' must be an integer, got {type(val).__name__}",
                }
            elif expected_type == "boolean" and not isinstance(val, bool):
                return {
                    "ok": False,
                    "error": f"Argument '{prop_name}' must be a boolean, got {type(val).__name__}",
                }

    # Exécuter l'action selon le type
    result = _execute_action(app_id, action, args, capacity)

    return result


def _execute_action(app_id: str, action: str, args: dict, capacity: dict) -> dict:
    """Exécuter l'action réelle sur l'app."""
    risk = capacity.get("risk", "read")

    if risk == "read":
        # Actions de lecture
        if action == "get_status":
            return app_status(app_id)
        elif action == "list_jobs":
            try:
                import httpx
                base = f"http://127.0.0.1:{_get_app_state(app_id).get('port', 3003)}"
                with httpx.Client(timeout=5) as client:
                    resp = client.get(f"{base}/api/{app_id}/jobs")
                    if resp.status_code == 200:
                        return {"ok": True, "jobs": resp.json()}
            except Exception:
                pass
            return {"ok": False, "error": "Could not list jobs"}
        else:
            return {"ok": False, "error": f"Read action '{action}' not implemented yet"}

    elif risk == "write_reversible":
        # Actions d'écriture
        if action == "create_job":
            # Essayer via gateway d'abord
            try:
                import httpx
                with httpx.Client(timeout=5) as client:
                    resp = client.post(
                        "http://127.0.0.1:8000/api/jobs",
                        json={"kind": "create", "args": args, "app": app_id},
                        timeout=10,
                    )
                    if resp.status_code == 201:
                        return {"ok": True, "job_created": resp.json()}
            except Exception as e:
                _audit(f"create_job via gateway failed: {e}", "warning")
            # Fallback : essayer directement via l'app
            try:
                import httpx
                base = f"http://127.0.0.1:{_get_app_state(app_id).get('port', 3003)}"
                with httpx.Client(timeout=5) as client:
                    resp = client.post(f"{base}/api/{app_id}/create", json=args, timeout=10)
                    if resp.status_code in (200, 201):
                        return {"ok": True, "result": resp.json()}
            except Exception:
                pass
            return {
                "ok": False,
                "error": "create_job not implemented via gateway fallback",
            }
        elif action == "chat":
            return {"ok": False, "error": "chat action requires LLM integration, not implemented yet"}
        else:
            return {"ok": False, "error": f"Write action '{action}' not implemented yet"}
    else:
        return {"ok": False, "error": f"Unknown risk level: {risk}"}


# Outils exposés à l'agent chef (format OpenAI function calling)
TOOL_SCHEMAS = {
    "app_list": {
        "type": "function",
        "function": {
            "name": "app_list",
            "description": "Liste toutes les applications known du système avec leur état actuel.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    "app_status": {
        "type": "function",
        "function": {
            "name": "app_status",
            "description": "Retourne l'état courant d'une application (saine, arrêtée, en erreur, etc.). Utilisez ce tool avant d'essayer de lancer une app ou d'appeler une action.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "L'identifiant de l'application (ex: ai-employees, artemis-job-agent-main, etc.)",
                    },
                },
                "required": ["app_id"],
            },
        },
    },
    "app_start": {
        "type": "function",
        "function": {
            "name": "app_start",
            "description": "Démarrer une application arrêtée. L'app_manager vérifie les dépendances, lance le process, attend la santé, puis rapporte le résultat.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "L'identifiant de l'application à démarrer",
                    },
                },
                "required": ["app_id"],
            },
        },
    },
    "app_stop": {
        "type": "function",
        "function": {
            "name": "app_stop",
            "description": "Arrêter une application en cours. Si force=True, tue le process immédiatement. Si force=False, essaie un arrêt gracieux via endpoint.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "L'identifiant de l'application à arrêter",
                    },
                    "force": {
                        "type": "boolean",
                        "description": "True = tuer le process immédiatement, False = essai arrêt gracieux d'abord",
                    },
                },
                "required": ["app_id"],
            },
        },
    },
    "app_restart": {
        "type": "function",
        "function": {
            "name": "app_restart",
            "description": "Redémarrer une application : arrêt suivi d'un démarrage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "L'identifiant de l'application à redémarrer",
                    },
                },
                "required": ["app_id"],
            },
        },
    },
    "app_call": {
        "type": "function",
        "function": {
            "name": "app_call",
            "description": "Appeler une action spécifique d'une application. Valide les arguments contre le manifeste et exécute l'action. Retourne le résultat de l'action ou une erreur explicite.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_id": {
                        "type": "string",
                        "description": "L'identifiant de l'application",
                    },
                    "action": {
                        "type": "string",
                        "description": "Le nom de l'action à exécuter (doit correspondre à un 'name' dans le manifeste de l'app)",
                    },
                    "args": {
                        "type": "object",
                        "description": "Les arguments à passer à l'action, validés contre le schéma JSON Schema du manifeste",
                    },
                },
                "required": ["app_id", "action", "args"],
            },
        },
    },
}


def get_tool_schemas() -> dict:
    """Return the tool schemas for exposure to the LLM agent."""
    return TOOL_SCHEMAS


if __name__ == "__main__":
    print("app_manager module ready")
    print(f"List apps: {len(list_apps())} found")
    for app in list_apps()[:3]:
        print(f"  {app['id']}: status={app['status']}, port={app.get('port')}")