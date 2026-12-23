# -*- coding: utf-8 -*-
"""Compteur d'appels LLM réels de la gateway (mesure du banc de scénarios).

Deux origines seulement :

* ``local`` — un appel au moteur llama.cpp, compté dans ``_engine_json``
  (tous les chemins locaux y passent : hub, orchestrateur, outils) ;
* ``cloud`` — une tentative de route cloud (FreeLLMAPI, Gemini, Groq, Chat2API)
  comptée à l'entrée de ``RoleClient.chat_cloud_only``.

Ce compteur n'est **pas** une estimation : il compte des appels effectivement
émis par ce processus depuis son démarrage. Il est remis à zéro par un
redémarrage de la gateway, ce que ``snapshot()`` indique par ``since``.
"""
from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_COUNTS = {"local": 0, "cloud": 0}
_SINCE = time.time()


def bump(kind: str, n: int = 1) -> None:
    with _LOCK:
        _COUNTS[kind] = int(_COUNTS.get(kind) or 0) + max(1, int(n))


def snapshot() -> dict:
    with _LOCK:
        counts = dict(_COUNTS)
    return {"local": counts.get("local", 0),
            "cloud": counts.get("cloud", 0),
            "total": counts.get("local", 0) + counts.get("cloud", 0),
            "since": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(_SINCE)),
            "since_ts": _SINCE}


def reset() -> None:
    global _SINCE
    with _LOCK:
        _COUNTS["local"] = 0
        _COUNTS["cloud"] = 0
        _SINCE = time.time()
