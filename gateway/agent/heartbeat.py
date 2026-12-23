"""Brique 3 : HEARTBEAT — Boucle déclenchée par le planificateur.

Déclenchée par le planificateur toutes les N minutes configurables.
Charge identité, fiche de vie, objectifs, inbox, métriques, derniers résultats.
Décision en sortie JSON structurée : {action, outil, args, raison, niveau} ou {rien, raison}.
Checkpoint à chaque étape, reprise après crash, enchaîne les cycles.
"""

from __future__ import annotations

import json
import os
import sys
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

# Chemins
HOME = Path.home()
SHADOW_DIR = HOME / ".shadow"
IDENTITE_FILE = SHADOW_DIR / "identite" / "identite.json"
GOALS_DB = HOME / ".shadow" / "goals.db"
INBOX_FILE = SHADOW_DIR / "inbox.json"
METRICS_FILE = SHADOW_DIR / "metrics.json"
HEARTBEAT_LOG = SHADOW_DIR / "heartbeat.log"

# Seuil par défaut pour la heartbeat (minutes)
HEARTBEAT_INTERVAL = int(os.getenv("HEARTBEAT_INTERVAL", "5"))


def _init_shadow() -> None:
    """Initialise le répertoire shadow."""
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    for f in [IDENTITE_FILE, INBOX_FILE, METRICS_FILE]:
        if not f.exists():
            f.write_text("{}", encoding="utf-8")


def _journal(texte: str) -> None:
    """Ajoute une entrée au journal de heartbeat."""
    with open(HEARTBEAT_LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now(timezone.utc).isoformat()} | {texte}\n")


def lire_identité() -> Optional[Dict[str, Any]]:
    """Lire l'identité depuis le fichier."""
    try:
        with open(IDENTITE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def lister_objectifs() -> List[Dict[str, Any]]:
    """Lister tous les objectifs depuis la base de données."""
    conn = sqlite3.connect(str(GOALS_DB))
    conn.row_factory = sqlite3.Row
    cursor = conn.execute("SELECT * FROM goals ORDER BY priorité DESC, créé_le DESC")
    return [dict(r) for r in cursor.fetchall()]


def lire_inbox() -> List[Dict[str, Any]]:
    """Lire les messages en inbox (toujours une liste)."""
    try:
        with open(INBOX_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def écrire_inbox(messages: List[Dict[str, Any]]) -> None:
    """Persister l inbox de facon atomique (tmp + replace)."""
    INBOX_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = INBOX_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(messages, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(INBOX_FILE)


def ajouter_inbox(mission_id: str, type_msg: str, contenu: str, priorité: int = 5) -> None:
    """Ajouter un message en inbox (stop, priorité, info, nouvelle consigne)."""
    msg = {
        "id": uuid4(),
        "mission_id": mission_id,
        "type": type_msg,
        "contenu": contenu,
        "priorité": priorité,
        "horodatage": datetime.now(timezone.utc).isoformat()
    }
    # Charger l'inbox existante
    inbox = lire_inbox()
    inbox.append(msg)
    # Garder seulement les 100 derniers messages
    écrire_inbox(inbox[-100:])


def traiter_inbox(inbox: List[Dict[str, Any]], identité: Dict[str, Any],
                  objectifs: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """Traiter l'inbox entre chaque étape de la heartbeat.
    
    Retourne (action_decision, inbox_non_traité).
    - action_decision : {action, outil, args, raison, niveau} ou {rien, raison}
    - inbox_non_traité : inbox restante après avoir traité le stop/priorité
    """
    if not inbox:
        return {"action": "rien", "raison": "Aucun message en inbox"}, inbox
    
    # Trier par priorité (d'abord les messages stop, puis priorité élevée)
    stop_msgs = [m for m in inbox if m.get("type") == "stop"]
    priorité_msgs = [m for m in inbox if m.get("type") == "priorité"]
    autres_msgs = [m for m in inbox if m.get("type") not in ("stop", "priorité")]
    
    # Traiter d'abord les messages stop (arrêt immédiat)
    if stop_msgs:
        _journal(f"STOP reçu : arrêt immédiat de la tâche en cours")
        # Retirer tous les messages stop de l'inbox
        restant = [m for m in inbox if m not in stop_msgs]
        return {"action": "rien", "raison": "Arrêt immédiat par consigne stop"}, restant
    
    # Traiter les messages prioritaires
    if priorité_msgs:
        msg = priorité_msgs[0]  # Le premier message prioritaire
        restant = [m for m in inbox if m != msg]
        raison = f"Consigne prioritaire préemptant la tâche en cours : {msg.get('contenu', '')[:100]}"
        # Journaliser la préemption
        _journal(f"PRÉEMPTION : {raison}")
        return {"action": "preemption", "raison": raison, "niveau": msg.get("priorité", 5)}, restant
    
    # Traiter les autres messages info
    if autres_msgs:
        msg = autres_msgs[0]
        restant = [m for m in inbox if m != msg]
        raison = f"Information reçue : {msg.get('contenu', '')[:100]}"
        _journal(f"INFO : {raison}")
        return {"action": "information", "raison": raison, "niveau": msg.get("priorité", 5)}, restant
    
    return {"action": "rien", "raison": "Aucun message traitable"}, inbox


def get_métriques() -> Dict[str, Any]:
    """Récupérer les métriques current du système."""
    # Charger les métriques sauvegardées
    try:
        with open(METRICS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {
            "actions_jour": 0,
            "tokens_jour": 0,
            "durée_jour": 0,
            "dernière_action": None,
            "niveau_actuel": 0
        }


def enregistrer_métrique(actions: int, tokens: int, durée: int, niveau: int) -> None:
    """Enregistrer les métriques après chaque action."""
    métriques = lire_métriques()
    métriques["actions_jour"] = métriques.get("actions_jour", 0) + actions
    métriques["tokens_jour"] = métriques.get("tokens_jour", 0) + tokens
    métriques["durée_jour"] = métriques.get("durée_jour", 0) + durée
    métriques["dernière_action"] = datetime.now(timezone.utc).isoformat()
    métriques["niveau_actuel"] = niveau
    
    with open(METRICS_FILE, "w", encoding="utf-8") as f:
        json.dump(métriques, f, ensure_ascii=False, indent=2)


def lire_métriques() -> Dict[str, Any]:
    """Lire les métriques actuelles."""
    try:
        with open(METRICS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"actions_jour": 0, "tokens_jour": 0, "durée_jour": 0, "dernière_action": None, "niveau_actuel": 0}


def décider_heureux(identité: Optional[Dict[str, Any]], objectifs: List[Dict[str, Any]],
                    inbox: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Générer la decision JSON structurée de la heartbeat.
    
    {action, outil, args, raison, niveau} ou {rien, raison}
    """
    # Vérifier d'abord l'inbox (peut préempter immédiatement)
    decision, inbox_restant = traiter_inbox(inbox, identité, objectifs)
    
    # Compter les objectifs en cours
    objectifs_en_cours = sum(1 for o in objectifs if o.get("statut") == "en_cours")
    arret = (decision.get("action") == "rien"
             and "arrêt" in str(decision.get("raison") or "").lower())
    
    # Ne planifier une tâche que si l'inbox est vide de reste et qu'il n'y a
    # pas de STOP : sinon on écraserait la consigne réelle par une tâche.
    if decision.get("action") == "rien" and not inbox_restant and not arret:
        if objectifs_en_cours > 0:
            prochaine_tâche = None
            for o in objectifs:
                if o.get("statut") == "en_cours" and o.get("métrique_succès"):
                    prochaine_tâche = o.get("métrique_succès")
                    break
            
            if prochaine_tâche:
                decision = {
                    "action": "tâche",
                    "outil": "planifier",
                    "args": {"objectif_id": None, "description": f"Prochaine tâche issue de {objectifs_en_cours} objectifs en cours"},
                    "raison": "Objectifs actifs détectés, prochaine tâche planifiée",
                    "niveau": 1
                }
    
    # Conserver la raison réelle (stop, inbox vide, info) au lieu de la
    # remplacer systématiquement par « système en veille ».
    if decision.get("action") == "rien" and not decision.get("raison"):
        decision = {"action": "rien", "raison": "Aucune tâche détectée, système en veille"}
    
    # Ajouter des métriques de base
    decision["métriques"] = {
        "actions_jour": 0,  # Sera mis à jour par le caller
        "niveau": decision.get("niveau", 0)
    }
    # Clé privée consommée par heartbeat_cycle pour persister le reste.
    decision["_inbox_restant"] = inbox_restant
    
    return decision


def heartbeat_cycle() -> Dict[str, Any]:
    """Exécuter un cycle complet de heartbeat.
    
    À appeler toutes les HEARTBEAT_INTERVAL minutes via le planificateur.
    Effectue un checkpoint à chaque étape, permet la reprise après crash.
    """
    _init_shadow()
    
    # Journal début de cycle
    _journal(f"=== DÉBUT CYCLE HEARTBEAT (toutes les {HEARTBEAT_INTERVAL} min) ===")
    
    # 1. Charger identité
    identité = lire_identité()
    if not identité:
        _journal("⚠️ Identité introuvable, initialisation...")
        identité = {}
        _initialiser_shadow_complet()
    
    # 2. Charger objectifs
    objectifs = lister_objectifs()
    
    # 3. Lire inbox
    inbox = lire_inbox()
    
    # 4. Récupérer métriques
    métriques = lire_métriques()
    
    # 5. Déterminer la decision
    decision = décider_heureux(identité, objectifs, inbox)
    inbox_restant = decision.pop("_inbox_restant", None)
    if isinstance(inbox_restant, list) and inbox_restant != inbox:
        # Le message stop/preemptif ne doit pas revenir au cycle suivant.
        écrire_inbox(inbox_restant)
    
    # 6. Enregistrer les métriques
    enregistrer_métrique(
        actions=1,  # Un cycle heartbeat
        tokens=0,  # À estimer par le caller
        durée=HEARTBEAT_INTERVAL * 60,  # Intervalle en secondes
        niveau=decision.get("niveau", 0)
    )
    
    # 7. Journal fin de cycle
    _journal(f"=== FIN CYCLE HEARTBEAT ===")
    _journal(f"Décision : {json.dumps(decision, ensure_ascii=False)}")
    _journal(f"Objectifs en cours : {len([o for o in objectifs if o.get('statut') == 'en_cours'])}")
    _journal(f"Métriques : {json.dumps(métriques, ensure_ascii=False)}")
    
    return decision


def _initialiser_shadow_complet() -> None:
    """Initialisation complète du shadow en cas d'absence d'identité."""
    SHADOW_DIR.mkdir(parents=True, exc_info=True)
    IDENTITE_DIR.mkdir(parents=True, exist_ok=True)
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    (SHADOW_DIR / "inbox.json").write_text("[]", encoding="utf-8")
    (SHADOW_DIR / "metrics.json").write_text("{}", encoding="utf-8")
    (SHADOW_DIR / "heartbeat.log").write_text("", encoding="utf-8")


def uuid4() -> str:
    """Générateur UUID simplifié."""
    import uuid
    return str(uuid.uuid4())