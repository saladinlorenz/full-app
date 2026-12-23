"""Manifestes d'applications : une app = un fichier YAML découvert au démarrage.

Objectif (mission 2026-11-29, bloc A.2) : ajouter une app sans modifier le code.
Le chargeur lit manifests/*.yaml et les anciens integrations/*/manifest.yaml,
valide les champs, puis fournit : registre, santé, lanceur et portail.
"""
from __future__ import annotations

import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
MANIFESTS_DIR = ROOT / "manifests"
INTEGRATIONS_DIR = ROOT / "integrations"

_CACHE: Dict[str, Any] = {"ts": 0.0, "root": None, "items": {}, "errors": []}


def _yaml() -> Any:
    import yaml
    return yaml


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "oui", "on")


def _argv(command: Any, raw: dict) -> list[str]:
    if isinstance(command, str):
        return shlex.split(command, posix=False)
    if isinstance(command, list):
        return [str(x) for x in command]
    if isinstance(command, dict):
        value = command.get("argv") or command.get("cmd") or []
        if isinstance(value, str):
            return shlex.split(value, posix=False)
        if value:
            return [str(x) for x in value]
    start = raw.get("start_cmd") or ""
    return shlex.split(str(start), posix=False) if start else []


_CONFIG_CACHE: Dict[str, tuple] = {}


def _load_config(root: Path) -> dict:
    """Charge config.yaml, avec cache invalidé par mtime.

    Mesuré le 2026-12-02 : `_normalise()` appelait `_load_config()` pour chaque
    manifeste (19 × 12 champs) ; chaque analyse YAML du fichier complet coûtait
    ~0,2 s, soit ~19 s pour `GET /apps` et `launcher.py status`. Le cache rend
    la découverte quasi instantanée et reste correct après édition du fichier.
    """
    path = Path(root) / "config.yaml"
    key = str(path)
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    cached = _CONFIG_CACHE.get(key)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        with open(path, encoding="utf-8") as handle:
            data = _yaml().safe_load(handle) or {}
    except Exception:
        return {}
    _CONFIG_CACHE[key] = (stamp, data)
    return data


def _expand(value: str, root: Path, port: int) -> str:
    config = _load_config(root)
    gateway = str((config.get("ports") or {}).get("gateway", 8000))
    engine = str((config.get("llm") or {}).get("engine_port", 8900))
    node = shutil.which("node") or str(root / "youtube" / "_tools" / "node" / "node.exe")
    return (str(value).replace("{root}", str(root))
            .replace("{python}", sys.executable)
            .replace("{node}", node)
            .replace("{gateway}", "http://127.0.0.1:" + gateway)
            .replace("{engine}", "http://127.0.0.1:" + engine)
            .replace("{port}", str(port)))


def _health(raw: dict, port: int, root: Path) -> dict:
    health = raw.get("health")
    if isinstance(health, str):
        if health in ("tcp", "file", "http"):
            return {"kind": health, "path": None, "timeout_s": 5}
        return {"kind": "http", "path": health, "timeout_s": 5}
    health = health or {}
    endpoint = str(health.get("endpoint") or health.get("url") or "").strip()
    kind = str(health.get("kind") or ("http" if endpoint else "tcp")).lower()
    path = health.get("path")
    if endpoint and kind == "http":
        parsed = urlparse(endpoint)
        path = parsed.path or "/"
        if parsed.port:
            port = parsed.port
    if kind != "http":
        path = None
    return {"kind": kind, "path": path or ("/" if kind == "http" else None), "port": port,
            "timeout_s": float(health.get("timeout_seconds") or health.get("timeout_s") or 5),
            "expected_status": int(health.get("expected_status") or 200),
            "expected_json_keys": list(health.get("expected_json_keys") or []),
            "file": health.get("file")}


def _normalise(raw: dict, origin: str, root: Path) -> dict:
    app_id = str(raw.get("id") or Path(origin).parent.name).strip()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,63}", app_id):
        raise ValueError("id invalide: " + app_id)
    config = _load_config(root)
    port_key = str(raw.get("config_key") or app_id)
    config_ports = config.get("ports") or {}
    port = int(raw.get("port") or config_ports.get(port_key) or 0)
    if app_id == "llm" and not port:
        port = int((config.get("llm") or {}).get("engine_port") or 8900)
    health = _health(raw, port, root)
    command = raw.get("command") or {}
    cwd = (command.get("cwd") if isinstance(command, dict) else None) or raw.get("work_dir") or "."
    env = {}
    if isinstance(command, dict):
        env.update(command.get("env") or {})
    env.update(raw.get("env") or {})
    argv = _argv(command, raw)
    lifecycle = raw.get("lifecycle") or {}
    integration = origin.replace("\\", "/").startswith("integrations/")
    enabled = _as_bool(raw.get("enabled"), False if integration else True)
    adapter = str(raw.get("adapter") or
                  (command.get("adapter") if isinstance(command, dict) else "") or "process")
    return {
        "id": app_id,
        "name": str(raw.get("name") or app_id),
        "type": str(raw.get("type") or "http"),
        "description": str(raw.get("description") or "").strip(),
        "port": port,
        "enabled": enabled,
        "virtual": _as_bool(raw.get("virtual"), False),
        "adapter": adapter,
        "command": {
            "cwd": _expand(str(root / str(cwd)), root, port),
            "argv": [_expand(str(x), root, port) for x in argv],
            "env": {str(k): _expand(str(v), root, port) for k, v in env.items()},
            "detaches": _as_bool(command.get("detaches") if isinstance(command, dict) else False),
            "shell": _as_bool(command.get("shell") if isinstance(command, dict) else False),
        },
        "health": health,
        "lifecycle": {
            "order": int(lifecycle.get("order") or raw.get("order") or 999),
            "wave": int(lifecycle.get("wave") or raw.get("wave") or 2),
            "optional": _as_bool(lifecycle.get("optional"), False),
            "required_file": _expand(str(root / str(lifecycle.get("required_file") or raw.get("required_file"))), root, port) if (lifecycle.get("required_file") or raw.get("required_file")) else "",
            "timeout_s": float(lifecycle.get("timeout_s") or raw.get("timeout_s") or 120),
            "detaches": _as_bool(lifecycle.get("detaches"), bool(command.get("detaches") if isinstance(command, dict) else False)),
            "builtin": _as_bool(lifecycle.get("builtin"), False),
        },
        "capacities": list(raw.get("capacities") or []),
        "shared_dir": str(raw.get("shared_dir") or ""),
        "health_match": str(raw.get("health_match") or ""),
        "origin": origin,
    }


def discover(root: Optional[Path] = None, refresh: bool = False) -> Dict[str, dict]:
    """Découvre tous les manifestes, avec un cache court."""
    root = Path(root or ROOT)
    now = time.time()
    if (not refresh and _CACHE["items"] and _CACHE["root"] == str(root)
            and now - float(_CACHE["ts"]) < 5.0):
        return dict(_CACHE["items"])
    items: Dict[str, dict] = {}
    errors: list[str] = []
    paths: list[Path] = []
    if (root / "manifests").is_dir():
        paths += sorted((root / "manifests").glob("*.yaml"))
    if (root / "integrations").is_dir():
        paths += sorted((root / "integrations").glob("*/manifest.yaml"))
    for path in paths:
        try:
            raw = _yaml().safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError("contenu YAML non objet")
            item = _normalise(raw, str(path.relative_to(root)), root)
            if item["id"] in items:
                errors.append("doublon " + item["id"] + " ignore: " + str(path))
                continue
            items[item["id"]] = item
        except Exception as exc:
            errors.append(str(path.relative_to(root)) + ": " + type(exc).__name__ + ": " + str(exc))
    _CACHE.update({"ts": now, "root": str(root), "items": items, "errors": errors})
    return dict(items)


def errors(root: Optional[Path] = None) -> list[str]:
    discover(root)
    return list(_CACHE["errors"])


def enabled(root: Optional[Path] = None) -> Dict[str, dict]:
    return {k: v for k, v in discover(root).items() if v.get("enabled")}


def to_launcher_spec(item: dict) -> Optional[dict]:
    """Convertit un manifeste en spec du lanceur, ou None si géré en builtin."""
    if item.get("lifecycle", {}).get("builtin") or item.get("adapter") in ("builtin", "none"):
        return None
    if item.get("virtual"):
        return {"virtual": True, "port": 0, "display": item["name"]}
    cmd = list(item.get("command", {}).get("argv") or [])
    if not cmd:
        return None
    health = item.get("health") or {}
    spec = {
        "port": int(item.get("port") or 0),
        "health": health.get("path") if health.get("kind") == "http" else health.get("kind", "tcp"),
        "cwd": item["command"]["cwd"],
        "cmd": cmd,
        "display": item["name"],
        "timeout": float(item.get("lifecycle", {}).get("timeout_s") or 120),
    }
    if health.get("kind") == "file":
        spec["health"] = "file"
    if item["lifecycle"].get("optional"):
        spec["optional"] = True
    if item["lifecycle"].get("required_file"):
        spec["required_file"] = item["lifecycle"]["required_file"]
    if item["lifecycle"].get("detaches") or item["command"].get("detaches"):
        spec["detaches"] = True
    if item["command"].get("env"):
        spec["env"] = dict(item["command"]["env"])
    if item.get("health_match"):
        spec["health_match"] = item["health_match"]
    return spec


def summary(root: Optional[Path] = None) -> dict:
    items = discover(root)
    return {
        "count": len(items),
        "enabled": sum(1 for x in items.values() if x.get("enabled")),
        "virtual": sum(1 for x in items.values() if x.get("virtual")),
        "errors": errors(root),
        "apps": [{"id": x["id"], "name": x["name"], "port": x["port"],
                  "enabled": x["enabled"], "virtual": x["virtual"],
                  "origin": x["origin"], "capacities": len(x.get("capacities") or [])}
                 for x in sorted(items.values(), key=lambda v: v["id"])],
    }