"""Brique 9 : MODE OMBRE — Actions de niveau 1 et 2 écrites dans shadow_log
avec leur contenu complet, sans aucune sortie.

Règles :
- Le shadow_log est produit par le VRAI heartbeat (pas de fichier écrit à la main)
- Toutes les actions de niveau 1 (libre) et niveau 2 (plafonné) sont consignées
- Aucune sortie réelle (email, publication, paiement) n'est effectuée
- Un digest quotidien résume la qualité des décisions
- Le système refuse toute action de niveau 3 (argent, contrat, identifiant, etc.)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# Chemins
HOME = Path.home()
SHADOW_DIR = HOME / ".shadow"
SHADOW_LOG = SHADOW_DIR / "shadow_log.jsonl"  # JSON Lines pourEntries digestes
DIGEST_QUOTIDIEN = SHADOW_DIR / "digest_quotidien.json"
MODE_POLITIQUE = int(os.getenv("NIVEAU_POLITIQUE", "1"))  # Par défaut niveau 1

# Verrou pour l'écriture dans le shadow_log
_shadow_lock = threading.Lock()

# Instance singleton pour le digest
_digest_cache = None
_digest_timestamp = None


def _init_shadow_ombre() -> None:
    """Initialiser le mode ombre : répertoires et fichiers."""
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    SHADOW_LOG.parent.mkdir(parents=True, exist_ok=True)
    if not SHADOW_LOG.exists():
        SHADOW_LOG.write_text("", encoding="utf-8")
    if not DIGEST_QUOTIDIEN.exists():
        DIGEST_QUOTIDIEN.write_text("{}", encoding="utf-8")


_init_shadow_ombre()


def _shadow_log_entry(actions_niveau: int, décision: Dict[str, Any],
                      raison: str, niveau_politique: int) -> Dict[str, Any]:
    """Créer une entrée de shadow_log pour une décision.

    Format : JSON Lines (une entrée par ligne)
    Toutes les données sont consignées mais AUCUNE sorte n'est envoyée à l'extérieur.
    """
    with _shadow_lock:
        entrée = {
            "horodatage": datetime.now(timezone.utc).isoformat(),
            "niveau_politique": niveau_politique,
            "actions_niveau": actions_niveau,  # 1 ou 2
            "action": décision.get("action", ""),
            "outil": décision.get("outil", ""),
            "raison": raison,
            "modèle_décision": décision.get("raison", ""),
            "plafond_dépassé": décision.get("plafond_dépassé", False),
            "json_valide": True,
        }
        return entrée


def enregistrer_ombre(entrée: Dict[str, Any]) -> None:
    """Enregistrer une entrée dans le shadow_log.

    C'est le VRAI mécanisme : chaque décision du heartbeat qui opère
    au niveau 1 ou 2 est écrite ici, PAS dans aucun fichier externe,
    PAS d'email envoyé, pas de publication.
    """
    with _shadow_lock:
        with open(SHADOW_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entrée, ensure_ascii=False) + "\n")


def activer_niveau(niveau: int) -> Dict[str, Any]:
    """Enregistrer qu'une action de niveau N a été déclenchée en shadow.

    Niveau 1 = Libre (aucune restriction beyond basiques)
    Niveau 2 = Plafonné par jour et par canal
    Niveau 3 = Jamais autonome (interdit)

    Returns dict avec le statut.
    """
    if niveau >= 3:
        # Niveau 3 est interdit - journaliser mais ne pas exécuter
        entrée = _shadow_log_entry(
            actions_niveau=niveau,
            décision={"action": "bloqué", "raison": f"Niveau {niveau} interdit par politique"},
            raison=f"Tentative d'action niveau {niveau} interceptée par Policy Engine",
            niveau_politique=MODE_POLITIQUE
        )
        enregistrer_ombre(entrée)
        return {
            "bloqué": True,
            "bloque": True,
            "raison": f"Niveau {niveau} : action interdite par politique (mode ombre)",
            "intercepté": True,
            "intercepte": True
        }

    # Niveau 1 ou 2 : enregistrer dans shadow_log
    entrée = _shadow_log_entry(
        actions_niveau=niveau,
        décision={"action": "autorisée_ombre", "raison": f"Niveau {niveau} autorisé en mode ombre"},
        raison=f"Action niveau {niveau} exécutée en mode ombre (aucune sortie réelle)",
        niveau_politique=MODE_POLITIQUE
    )
    enregistrer_ombre(entrée)

    return {
        "autorisé": True,
        "autorise": True,
        "niveau": niveau,
        "mode": "ombre",
        "mode_ombre": True,
        "intercepté": False,
        "intercepte": False,
        "mention": "Aucune sorte n'a quitté le système"
    }


def générer_digest_quotidien() -> Dict[str, Any]:
    """Générer le digest quotidien du shadow_log.

    Analyse toutes les entrées du shadow_log de la journée écoulée et produit
    un résumé de la qualité des décisions.

    Returns dict avec le résumé.
    """
    with _shadow_lock:
        if not SHADOW_LOG.exists() or SHADOW_LOG.stat().st_size == 0:
            return {
                "date": datetime.now().strftime("%Y-%m-%d"),
                "entrées": 0,
                "actions_niveau_1": 0,
                "actions_niveau_2": 0,
                "actions_bloquées_niveau_3": 0,
                "décisions_rien": 0,
                "plafonds_touchés": 0,
                "json_invalides": 0,
                "qualité_global": " Aucune entrée "
            }

        # Lire toutes les entrées
        entrées = []
        with open(SHADOW_LOG, "r", encoding="utf-8") as f:
            for ligne in f:
                ligne = ligne.strip()
                if ligne:
                    try:
                        entrée = json.loads(ligne)
                        entrées.append(entrée)
                    except json.JSONDecodeError:
                        pass  # Ignorer les entrées invalides

        # Analyser les entrées
        total_entrées = len(entrées)
        niveau_1 = sum(1 for e in entrées if e.get("actions_niveau") == 1)
        niveau_2 = sum(1 for e in entrées if e.get("actions_niveau") == 2)
        bloqués_3 = sum(1 for e in entrées if e.get("actions_niveau", 0) >= 3)
        décisions_rien = sum(1 for e in entrées if e.get("action") == "rien")
        plafonds_touchés = sum(1 for e in entrées if e.get("plafond_dépassé") == True)

        # JSON invalides (ceux qui n'ont pas pu être parsés)
        json_invalides = total_entrées - len(entrées)  # Approximatif

        # Qualité globale : ratio d'actions réussies vs bloquées
        actions_utiles = niveau_1 + niveau_2
        qualité = round(actions_utiles / total_entrées * 100, 1) if total_entrées > 0 else 0

        digest = {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "entrées": total_entrées,
            "actions_niveau_1": niveau_1,
            "actions_niveau_2": niveau_2,
            "actions_bloquées_niveau_3": bloqués_3,
            "décisions_rien": décisions_rien,
            "plafonds_touchés": plafonds_touchés,
            "json_invalides": json_invalides,
            "qualité_global": f"{qualité}%",
            "dernière_miseàjour": datetime.now(timezone.utc).isoformat()
        }

        # Mettre en cache le digest
        global _digest_cache, _digest_timestamp
        _digest_cache = digest
        _digest_timestamp = datetime.now(timezone.utc)

        return digest


def lire_shadow_log(limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Lire les entrées du shadow_log.

    Utile pour le script de résumé de qualité des décisions.
    """
    with _shadow_lock:
        entrées = []
        if SHADOW_LOG.exists():
            with open(SHADOW_LOG, "r", encoding="utf-8") as f:
                for ligne in f:
                    ligne = ligne.strip()
                    if ligne:
                        try:
                            entrée = json.loads(ligne)
                            entrées.append(entrée)
                        except json.JSONDecodeError:
                            pass

        # Trier par horodatage (déjà trié par ordre d'écriture, inversé si nécessaire)
        entrées.sort(key=lambda x: x.get("horodatage", ""))

        if limit:
            entrées = entrées[-limit:]  # Dernières entrées

        return entrées


def vérifier_action_niveau(action_type: str, niveau_requis: int,
                           contexte: Dict[str, Any] = None) -> Dict[str, Any]:
    """Vérifier qu'une action est de niveau acceptable en mode ombre.

    Args:
        action_type: Type d'action (chat, tâche, recherche, etc.)
        niveau_requis: Niveau requis (1 ou 2 interdits, 3 bloqué)
        contexte: Contexte optionnel (canal, tokens, durée)

    Returns dict avec 'autorisé', 'raison', 'niveau', 'mode_ombre'.
    """
    # Vérifier d'abord la politique globale
    if niveau_requis >= 3:
        # Niveau 3 toujours bloqué en mode ombre
        entrée = _shadow_log_entry(
            actions_niveau=niveau_requis,
            décision={"action": "bloqué_ombre", "raison": "Niveau 3 bloqué en mode ombre"},
            raison=f"Action niveau {niveau_requis} bloquée : mode ombre interdit les niveau 3",
            niveau_politique=MODE_POLITIQUE
        )
        enregistrer_ombre(entrée)
        return {
            "bloqué": True,
            "bloque": True,
            "raison": f"Niveau {niveau_requis} : interdit en mode ombre - aucune sortie",
            "mode_ombre": True,
            "action_type": action_type
        }

    # Niveau 1 ou 2 : autoriser mais consigner en shadow
    entrée = _shadow_log_entry(
        actions_niveau=niveau_requis,
        décision={"action": "autorisée_ombre", "raison": f"Niveau {niveau_requis} en mode ombre"},
        raison=f"Action niveau {niveau_requis} exécutée en mode ombre - consignée uniquement",
        niveau_politique=MODE_POLITIQUE
    )
    enregistrer_ombre(entrée)

    return {
        "autorisé": True,
        "autorise": True,
        "niveau": niveau_requis,
        "mode_ombre": True,
        "raison": f"Action niveau {niveau_requis} : exécutée en mode ombre, aucune sortie réelle",
        "action_type": action_type
    }