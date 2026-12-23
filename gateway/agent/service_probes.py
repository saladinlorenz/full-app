# -*- coding: utf-8 -*-
"""Sondes de services non bloquantes : cache alimenté en arrière-plan.

Problème corrigé : ``/services`` et ``/apps`` sondaient chaque service en série
dans la boucle de requête (jusqu'à plusieurs secondes par service). Sur 12
services, l'endpoint dépassait le délai du portail.

Solution : un fil daemon sonde les services **en parallèle** (pool borné) et
met à jour un cache. Les endpoints lisent le cache immédiatement et renvoient
l'âge de la mesure. ``refresh(force=True)`` relance un cycle sans bloquer.

Aucune valeur inventée : un service jamais sondé est absent du cache
(``warming=true``) ; un service en échec porte le détail réel du sondeur.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional

INTERVAL_SECONDS = 8.0
APPS_INTERVAL_SECONDS = 20.0

_LOCK = threading.RLock()
_CACHE: Dict[str, Dict[str, Any]] = {}
_INFLIGHT: set[str] = set()
_META: Dict[str, Any] = {"services_at": 0.0, "apps_at": 0.0,
                         "last_error": "", "cycles": 0}
_APPS: Dict[str, Any] = {}
_POOL: Optional[ThreadPoolExecutor] = None
_WORKER: Optional[threading.Thread] = None


def _launcher_mod() -> Any:
    """Réutilise le lanceur canonique (même état que `launcher.py status`)."""
    try:
        import launcher  # type: ignore
        return launcher
    except Exception:  # noqa: BLE001 — charge depuis le chemin du dépôt
        name = "launcher_canonique"
        cached = sys.modules.get(name)
        if cached is not None:
            return cached
        from gateway.agent.paths import root
        path = root() / "launcher.py"
        if not path.is_file():
            raise RuntimeError("lanceur canonique absent : " + str(path))
        spec = importlib.util.spec_from_file_location(name, str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        sys.modules[name] = module
        return module


def _pool() -> ThreadPoolExecutor:
    global _POOL
    with _LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="svc-probe")
        return _POOL


def _run_probe(L: Any, name: str, spec: dict, config: dict, order: int) -> None:
    started = time.perf_counter()
    try:
        health = L.health_state(name, spec, config)
        record = L.read_pid(name) or {}
        item = {
            "name": name,
            "display": spec.get("display") or name,
            "port": spec.get("port") or 0,
            "pid": record.get("pid"),
            "healthy": bool(health.get("healthy")),
            "detail": str(health.get("detail") or ""),
            "optional": bool(spec.get("optional")),
            "order": order,
            "ms": round((time.perf_counter() - started) * 1000, 1),
            "at": time.time(),
        }
    except Exception as exc:  # noqa: BLE001 — une sonde en échec est un fait
        item = {
            "name": name, "display": spec.get("display") or name,
            "port": spec.get("port") or 0, "pid": None, "healthy": False,
            "detail": f"sonde en échec : {type(exc).__name__}: {exc}",
            "optional": bool(spec.get("optional")), "order": order,
            "ms": round((time.perf_counter() - started) * 1000, 1), "at": time.time(),
        }
    finally:
        with _LOCK:
            _INFLIGHT.discard(name)
    with _LOCK:
        _CACHE[name] = item
        _META["services_at"] = max(float(_META.get("services_at") or 0), item["at"])


def _submit(L: Any, name: str, spec: dict, config: dict, order: int) -> None:
    with _LOCK:
        if name in _INFLIGHT:
            return
        _INFLIGHT.add(name)
    try:
        _pool().submit(_run_probe, L, name, spec, config, order)
    except Exception:
        with _LOCK:
            _INFLIGHT.discard(name)


def _services_cycle() -> None:
    L = _launcher_mod()
    config = L.load_config()
    specs = L.service_specs(config)
    for order, name in enumerate(L.ORDER):
        if name in specs:
            _submit(L, name, specs[name], config, order)


def _apps_cycle() -> None:
    from gateway import app_manifest
    data = app_manifest.summary()
    with _LOCK:
        _APPS.clear()
        _APPS.update(data if isinstance(data, dict) else {})
        _META["apps_at"] = time.time()


def _loop() -> None:
    while True:
        try:
            _services_cycle()
            _META["cycles"] = int(_META.get("cycles") or 0) + 1
        except Exception as exc:  # noqa: BLE001
            _META["last_error"] = f"services: {type(exc).__name__}: {exc}"
        if time.time() - float(_META.get("apps_at") or 0) >= APPS_INTERVAL_SECONDS:
            try:
                _apps_cycle()
            except Exception as exc:  # noqa: BLE001
                _META["last_error"] = f"apps: {type(exc).__name__}: {exc}"
        deadline = time.time() + INTERVAL_SECONDS
        while time.time() < deadline:
            time.sleep(0.5)


def _ensure_worker() -> None:
    global _WORKER
    with _LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_loop, name="service-probes", daemon=True)
        _WORKER.start()


def refresh(force: bool = True) -> Dict[str, Any]:
    """Relance un cycle de sondes en arrière-plan (retour immédiat)."""
    _ensure_worker()
    if force:
        threading.Thread(target=_safe_cycle, name="service-probes-refresh",
                         daemon=True).start()
    return snapshot()


def _safe_cycle() -> None:
    try:
        _services_cycle()
        _apps_cycle()
    except Exception as exc:  # noqa: BLE001
        _META["last_error"] = f"refresh: {type(exc).__name__}: {exc}"


def snapshot() -> Dict[str, Any]:
    """Dernier état connu, immédiat (aucune sonde dans la requête)."""
    _ensure_worker()
    L = _launcher_mod()
    now = time.time()
    with _LOCK:
        items = []
        for record in _CACHE.values():
            item = dict(record)
            item["age"] = round(now - float(record.get("at") or 0), 1)
            items.append(item)
        items.sort(key=lambda x: int(x.get("order") or 999))
        try:
            sup = L.supervisor_alive()
        except Exception:  # noqa: BLE001
            sup = None
        return {
            "ok": True,
            "services": items,
            "probed_at": round(float(_META.get("services_at") or 0), 3),
            "warming": not items,
            "supervisor": bool(sup),
            "supervisor_pid": sup,
            "cycles": int(_META.get("cycles") or 0),
            "last_error": _META.get("last_error") or "",
            "non_blocking": True,
        }


def apps_snapshot() -> Dict[str, Any]:
    """Résumé des manifestes, immédiat, avec âge de la dernière mesure."""
    _ensure_worker()
    now = time.time()
    with _LOCK:
        data = dict(_APPS)
        age = round(now - float(_META.get("apps_at") or 0), 1) if _APPS else None
    if not data:
        return {"ok": True, "warming": True, "age": None,
                "last_error": _META.get("last_error") or ""}
    return {"ok": True, "warming": False, "age": age, **data}
