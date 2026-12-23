"""Brique 7 : COUPE-CIRCUIT — Fichier STOP + endpoint vérifié avant CHAQUE action.

Fichier STOP physique + endpoint API + vérification dans boucle heartbeat.
Fonctionne même si le LLM boucle ou si la gateway est sous charge.
La reprise exige une action explicite de l'utilisateur.
"""

from __future__ import annotations

import json
import os
import sqlite3
import signal
import threading
from datetime import datetime, timezone
from typing import List
from pathlib import Path
from typing import Any, Dict, Optional, Callable

# Chemin du fichier STOP (hors dépôt)
HOME = Path.home()
STOP_FILE = HOME / ".shadow" / "stop.txt"

# Chemin de la base de suivi (hors dépôt)
COUPE_CIRCUIT_DB = HOME / ".shadow" / "coupe_circuit.db"

# Événement de thread pour signaler l'arrêt
_stop_event = threading.Event()

# Verrou pour l'accès au fichier stop
_stop_lock = threading.Lock()


def _init_coupe_circuit_db() -> None:
    """Initialiser la base de données Coupe-Circuit."""
    COUPE_CIRCUIT_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(COUPE_CIRCUIT_DB))
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS coupes_circuit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            action_interrompue TEXT,
            motif TEXT,
            reprise_requise INTEGER DEFAULT 1,
            utilisateur_id TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS action_traces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            action_type TEXT,
            en_cours INTEGER DEFAULT 1,
            interrompue_par_stop INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


_init_coupe_circuit_db()


def demarrer_moteur() -> None:
    """Réinitialiser l'événement d'arrêt lors du démarrage du moteur."""
    global _stop_event
    _stop_event = threading.Event()


def verifier_stop() -> bool:
    """Vérifier si le drapeau STOP est activé.

    Returns True si l'action doit être arrêtée immédiatement.
    Cette fonction doit être appelée CHECK BEFORE EVERY ACTION
    et dans la boucle heartbeat.
    """
    with _stop_lock:
        # Vérifier fichier STOP
        if STOP_FILE.exists():
            try:
                with open(STOP_FILE, "r", encoding="utf-8") as f:
                    contenu = f.read().strip().lower()
                if contenu in ("true", "1", "yes", "arrête", "stop", "coupe"):
                    # Le fichier STOP reste présent : la reprise exige un
                    # vider_stop() explicite (jamais une consommation implicite).
                    return True
            except Exception:
                pass

        # Vérifier événement thread (si défini)
        if _stop_event.is_set():
            _stop_event.clear()
            return True

        return False


def activer_stop() -> Dict[str, Any]:
    """Activer le drapeau d'arrêt (via fichier ou endpoint).

    Peut être appelé :
    - Via POST /agent/inbox avec type "stop"
    - Via écriture directe du fichier STOP
    - Par l'utilisateur à travers le portail

    Returns dict avec le statut.
    """
    with _stop_lock:
        with open(STOP_FILE, "w", encoding="utf-8") as f:
            f.write("1")
        # Signaler aux threads en cours
        _stop_event.set()
    return {"succes": True, "message": "Stop activé"}


def vider_stop() -> Dict[str, Any]:
    """Vider le drapeau d'arrêt."""
    with _stop_lock:
        if STOP_FILE.exists():
            STOP_FILE.unlink()
        _stop_event.clear()
    return {"succes": True, "message": "Stop vidé"}


def trace_action(action_type: str, en_cours: bool = True, Interrupted: bool = False) -> None:
    """Enregistrer une trace d'action dans la base de données."""
    conn = sqlite3.connect(str(COUPE_CIRCUIT_DB))
    cursor = conn.cursor()
    timestamp = datetime.now(timezone.utc).isoformat()
    cursor.execute("""
        INSERT INTO action_traces (timestamp, action_type, en_cours, interrompue_par_stop)
        VALUES (?, ?, ?, ?)
    """, (timestamp, action_type, int(en_cours), int(Interrupted)))
    conn.commit()
    conn.close()


def interrompre_action(
    action_en_cours: str,
    motif: str = "Arrêt demandé via fichier STOP ou consigne inbox"
) -> Dict[str, Any]:
    """Interrompre une action en cours.

    Cette fonction :
    1. Vérifie d'abord le drapeau STOP
    2. Arrête l'action en cours
    3. Enregistre la trace
    4. Demande une reprise explicite

    Returns dict avec le statut et la raison.
    """
    # Vérifier d'abord le stop
    if verifier_stop():
        trace_action(action_en_cours, en_cours=False, Interrupted=True)
        return {
            "interrompu": True,
            "raison": "Action arrêtée par drapeau STOP",
            "reprise_requise": True,
            "action": action_en_cours
        }

    # Si on arrive ici, pas de stop automatique,
    # mais on enregistre quand même la trace
    trace_action(action_en_cours, en_cours=False, Interrupted=False)
    return {
        "interrompu": False,
        "raison": "Aucun drapeau STOP actif, action continuée",
        "reprise_requise": False,
        "action": action_en_cours
    }


def vérifie_et_interrompt(action_id: str, action_func: Callable,
                           verifications_préalables: List[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Vérifier STOP avant d'exécuter une fonction, et l'interrompre si nécessaire.

    Usage :
        result = vérifie_et_interrompt("mon_action", ma_fonction)
        Si result['interrompu']: ne pas exécuter ma_fonction
        Sinon: ma_fonction() s'exécute normalement

    Returns dict avec le résultat.
    """
    # Vérifier d'abord le stop
    stop_actif = verifier_stop()
    if stop_actif:
        return {
            "interrompu": True,
            "raison": "Arrêt immédiat : drapeau STOP actif",
            "reprise_requise": True,
            "action__id": action_id
        }

    # Si on arrive ici, on peut exécuter l'action
    # Mais on doit la tracer et surveiller
    try:
        result = action_func()
        return {
            "interrompu": False,
            "raison": "Action exécutée avec succès",
            "reprise_requise": False,
            "action_id": action_id,
            "resultat": result
        }
    except Exception as e:
        return {
            "interrompu": True,
            "raison": f"Exception pendant l'action : {e}",
            "reprise_requise": True,
            "action_id": action_id
        }