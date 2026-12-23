# -*- coding: utf-8 -*-
"""UTF-8 forcé pour le processus, ses sous-processus et ses journaux.

Windows utilise cp1252 par défaut dans certaines consoles, ce qui produit des
mojibake et casse les écritures de fichiers accentués. ``force_utf8()`` :

  * force ``PYTHONUTF8=1`` et ``PYTHONIOENCODING=utf-8`` dans l'environnement
    (hérité par les sous-processus) ;
  * reconfigure ``stdout``/``stderr`` en UTF-8 avec ``errors="replace"`` ;
  * pose ``LC_ALL``/``LANG`` sur les systèmes POSIX.

À appeler au tout début de la gateway et du lanceur. Idempotent et sans effet
de bord en cas d'échec (un flux non reconfigurable est simplement ignoré).
"""
from __future__ import annotations

import os
import sys


def force_utf8() -> None:
    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — flux non reconfigurable : on continue
            pass
    if os.name != "nt":
        os.environ.setdefault("LC_ALL", "C.UTF-8")
        os.environ.setdefault("LANG", "C.UTF-8")


def child_env(base: dict | None = None) -> dict:
    """Environnement pour un sous-processus, garanti UTF-8."""
    env = dict(os.environ if base is None else base)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env
