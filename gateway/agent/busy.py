# -*- coding: utf-8 -*-
"""Bail de travail long : ne pas confondre « occupé » et « mort ».

Un rendu vidéo ou un banc complet sature cette machine (2 cœurs, moteur local) :
`/healthz` peut dépasser plusieurs dizaines de secondes alors que la boucle
d'événements tourne. Le superviseur, lui, ne voit qu'un échec de sonde et tuait
la gateway au milieu du travail (constaté le 2026-12-03, deux fois).

Mécanisme : le service écrit ``runtime/busy/<service>.json`` avec le nombre de
travaux longs en cours, rafraîchi toutes les quelques secondes **par la boucle
d'événements elle-même**. Le superviseur reporte une relance tant que le bail
est frais. Si la boucle est réellement figée, le bail n'est plus rafraîchi,
expire, et la relance redevient possible. Aucun blocage permanent.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict

RUNTIME = Path(__file__).resolve().parent.parent.parent / "runtime"
BUSY_DIR = RUNTIME / "busy"
# Au-delà de ce délai sans rafraîchissement, le bail n'est plus cru.
STALE_AFTER = 20.0


def _path(service: str) -> Path:
    return BUSY_DIR / (service + ".json")


def publish(service: str, count: int, label: str = "") -> None:
    BUSY_DIR.mkdir(parents=True, exist_ok=True)
    path = _path(service)
    if count <= 0:
        path.unlink(missing_ok=True)
        return
    path.write_text(json.dumps({"service": service, "count": int(count),
                                "label": label[:160], "at": time.time()}),
                    encoding="utf-8")


def read(service: str = "gateway") -> Dict[str, Any]:
    """Bail courant : ``{"active": bool, "count": int, "age": s, "label": str}``."""
    path = _path(service)
    if not path.is_file():
        return {"active": False, "count": 0, "age": None, "label": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"active": False, "count": 0, "age": None, "label": ""}
    age = max(0.0, time.time() - float(data.get("at") or 0))
    count = int(data.get("count") or 0)
    return {"active": bool(count > 0 and age <= STALE_AFTER),
            "count": count, "age": age, "label": str(data.get("label") or "")}
