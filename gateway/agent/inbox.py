"""Brique 4 : INBOX — POST /agent/inbox pour messages de l'utilisateur.

Messages de l'utilisateur : stop, priorité, info, nouvelle consigne.
Lue entre chaque étape ; stop immédiat ; une consigne prioritaire préempte la
tâche en cours avec checkpoint.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from uuid import uuid4
from typing import Any, Dict, List, Optional

# Chemin du fichier inbox (hors dépôt)
HOME = Path.home()
INBOX_FILE = HOME / ".shadow" / "inbox.json"


def _charger_inbox() -> List[Dict[str, Any]]:
    """Charger l'inbox depuis le fichier."""
    try:
        with open(INBOX_FILE, "r", encoding="utf-8") as f:
            contenu = f.read().strip()
            if not contenu:
                return []
            data = json.loads(contenu)
            # Robustesse : seules les listes de messages sont acceptées
            if not isinstance(data, list):
                return []
            return data
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _sauvegarder_inbox(inbox: List[Dict[str, Any]]) -> None:
    """Sauvegarder l'inbox dans le fichier."""
    INBOX_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(INBOX_FILE, "w", encoding="utf-8") as f:
        json.dump(inbox, f, ensure_ascii=False, indent=2)


def poster(mission_id: str, type_msg: str, contenu: str, priorité: int = 5) -> Dict[str, Any]:
    """POST /agent/inbox — Publier un message en inbox.

    type_msg : "stop", "priorité", "info", "consigne"
    """
    message = {
        "id": uuid4().hex,
        "mission_id": mission_id or "",
        "type": type_msg,
        "contenu": contenu,
        "priorité": priorité,
        "horodatage": datetime.datetime.now(datetime.timezone.utc).isoformat()
    }
    
    inbox = _charger_inbox()
    inbox.append(message)
    inbox = inbox[-100:]
    _sauvegarder_inbox(inbox)
    
    return {"succes": True, "message_id": message["id"], "inbox_taille": len(inbox)}


def vider() -> Dict[str, Any]:
    """Vider complètement l'inbox."""
    ancien = len(_charger_inbox())
    _sauvegarder_inbox([])
    return {"succes": True, "ancien_taille": ancien}


def purger_type(type_msg: str) -> Dict[str, Any]:
    """Retirer tous les messages d'un type (ex. stop après reprise)."""
    inbox = _charger_inbox()
    restant = [m for m in inbox if m.get("type") != type_msg]
    supprimes = len(inbox) - len(restant)
    if supprimes:
        _sauvegarder_inbox(restant)
    return {"succes": True, "supprimes": supprimes, "restants": len(restant)}


def get_all() -> List[Dict[str, Any]]:
    """Récupérer tous les messages en inbox."""
    return _charger_inbox()


def filtrer_par_type(type_msg: str) -> List[Dict[str, Any]]:
    """Filtrer les messages par type (stop, priorité, info, consigne)."""
    inbox = _charger_inbox()
    return [m for m in inbox if m.get("type") == type_msg]


def get_dernier_stop() -> Optional[Dict[str, Any]]:
    """Récupérer le dernier message stop s'il existe."""
    stops = filtrer_par_type("stop")
    return stops[-1] if stops else None


def get_dernier_prioritaire() -> Optional[Dict[str, Any]]:
    """Récupérer le dernier message prioritaire s'il existe."""
    prioritaires = filtrer_par_type("priorité")
    return prioritaires[-1] if prioritaires else None


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "poster":
            if len(sys.argv) < 5:
                print("Usage: python inbox.py poster <mission_id> <type> <contenu> [priorité]")
                sys.exit(1)
            mission_id = sys.argv[2]
            type_msg = sys.argv[3]
            contenu = sys.argv[4]
            priorité = int(sys.argv[5]) if len(sys.argv) > 5 else 5
            result = poster(mission_id, type_msg, contenu, priorité)
            print(json.dumps(result, ensure_ascii=False))
        elif cmd == "vider":
            result = vider()
            print(json.dumps(result, ensure_ascii=False))
        elif cmd == "get":
            result = get_all()
            print(json.dumps(result, ensure_ascii=False))
        elif cmd == "dernier_stop":
            result = get_dernier_stop()
            print(json.dumps(result, ensure_ascii=False) if result else "Aucun stop")
        elif cmd == "dernier_prioritaire":
            result = get_dernier_prioritaire()
            print(json.dumps(result, ensure_ascii=False) if result else "Aucun prioritaire")
        else:
            print(f"Commande inconnue : {cmd}")
    else:
        print("Usage : python inbox.py [poster|vider|get|dernier_stop|dernier_prioritaire]")