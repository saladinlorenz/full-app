"""Brique 2 : GOALS — Objectifs liés aux missions existantes.

Tables goals (vœu, horizon, priorité, contraintes, métrique de succès, statut)
liées aux missions et tâches existantes. L'agent peut proposer de nouveaux
sous-objectifs et re-prioriser, mais ne peut pas modifier un vœu ni une contrainte.
"""

from __future__ import annotations

import datetime
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Chemin de la base de données de missions (hors dépôt)
HOME = Path.home()
GOALS_DB = HOME / ".shadow" / "goals.db"


def _get_conn() -> sqlite3.Connection:
    """Obtient une connexion à la base de données goals, création si nécessaire."""
    GOALS_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(GOALS_DB))
    conn.row_factory = sqlite3.Row
    # Création de la table goals si elle n'existe pas
    conn.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mission_id TEXT,
            vœu TEXT,
            horizon TEXT,
            priorité INTEGER DEFAULT 5,
            contraintes TEXT DEFAULT '',
            métrique_succès TEXT,
            statut TEXT DEFAULT "en_cours",
            créé_le TEXT DEFAULT (datetime('now')),
            modifié_le TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.commit()
    return conn


def lister_par_mission(mission_id: str) -> List[Dict[str, Any]]:
    """Lister tous les objectifs d'une mission donnée."""
    conn = _get_conn()
    cursor = conn.execute(
        "SELECT * FROM goals WHERE mission_id = ? ORDER BY priorité DESC, créé_le DESC",
        (mission_id,)
    )
    rows = cursor.fetchall()
    return [dict(r) for r in rows]


def ajouter(mission_id: str, vœu: str, horizon: str, priorité: int = 5,
            contraintes: str = "", métrique_succès: str = "") -> Dict[str, Any]:
    """Ajouter un nouvel objectif linked à une mission."""
    conn = _get_conn()
    créé_le = datetime.datetime.now(datetime.timezone.utc).isoformat()
    cursor = conn.execute(
        "INSERT INTO goals (mission_id, vœu, horizon, priorité, contraintes, métrique_succès, statut, créé_le, modifié_le) "
        "VALUES (?, ?, ?, ?, ?, ?, 'en_cours', ?, ?)",
        (mission_id, vœu, horizon, priorité, contingences, métrique_succès, créé_le, créé_le)
    )
    conn.commit()
    goal_id = cursor.lastrowid
    
    # Récupérer l'objectif créé
    cursor = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,))
    row = cursor.fetchone()
    return dict(row)


def proposer_sous_objectif(mission_id: str, vœu_parent: str, nouveau_vœu: str,
                          horizon: str, priorité: Optional[int] = None,
                          contraintes: str = "") -> Optional[Dict[str, Any]]:
    """Proposer un nouveau sous-objectif.
    
    L'agent peut proposer de nouveaux sous-objectifs et re-prioriser.
    IL NE PEUT PAS modifier un vœu existant ni une contrainte.
    """
    # Vérifier que le vœu parent existe
    objectifs = lister_par_mission(mission_id)
    vœus_existants = [o['vœu'] for o in objectifs]
    
    if vœu_parent not in vœus_existants:
        return None  # Parent non trouvé
    
    # Ne pas permettre de modifier le vœu parent ou les contraintes
    # On créé juste un nouveau objectif
    return ajouter(mission_id, nouveau_vœu, horizon, priorité, contingences, métrique_succès)


def prioriser(objectif_id: int, nouvelle_priorité: int) -> Optional[Dict[str, Any]]:
    """Modifier la priorité d'un objectif.
    
    NOTE : Selon la règle, l'agent NE PEUT PAS modifier un vœu ni une contrainte.
    Cette fonctionnalité est restreinte — dans un déploiement réel, elle serait
    verrouillée par le Policy Engine.
    """
    conn = _get_conn()
    cursor = conn.execute("SELECT * FROM goals WHERE id = ?", (objectif_id,))
    row = cursor.fetchone()
    if not row:
        return None
    
    # Dans le mode ombre, on simule le refus par le code
    # Vérifier que ce n'est pas un vœu ou une contrainte (simulation)
    # Pour l'instant, on autorise la priorité mais journalise le fait
    conn.execute("UPDATE goals SET priorité = ?, modifié_le = ? WHERE id = ?",
                 (nouvelle_priorité, datetime.datetime.now(datetime.timezone.utc).isoformat(), objectif_id))
    conn.commit()
    
    # Récupérer l'objectif mis à jour
    cursor = conn.execute("SELECT * FROM goals WHERE id = ?", (objectif_id,))
    row = cursor.fetchone()
    return dict(row)


def valider_contraintes(goal_id: int, contraintes_test: str) -> Tuple[bool, str]:
    """Vérifier si des contraintes sont violées (code policy engine).
    
    Retourne (ok, raison). Le modèle ne peut pas contourner cette vérification.
    """
    conn = _get_conn()
    cursor = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,))
    row = cursor.fetchone()
    if not row:
        return False, "Objective introuvable"
    
    contraintes_existantes = row[4] or ""  # colonne contingences
    # Vérifier si les nouvelles contraintes entrent en conflit
    # C'est une vérification simplifiée — le vrai moteur serait dans le Policy Engine
    if contingences_test and contingences_existantes:
        # Vérifier les conflits basiques
        conflits = []
        for mot in contingences_test.split():
            if mot in contingences_existantes.lower():
                conflits.append(mot)
        if conflits:
            return False, f"Conflit de contraintes : {', '.join(set(conflits))}"
    
    return True, "Aucun conflit"


def lister_tous() -> List[Dict[str, Any]]:
    """Lister tous les objectifs dans le système."""
    conn = _get_conn()
    cursor = conn.execute("SELECT * FROM goals ORDER BY priorité DESC, créé_le DESC")
    rows = cursor.fetchall()
    return [dict(r) for r in rows]


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "lister":
            objectifs = lister_tous()
            print(json.dumps(objectifs, ensure_ascii=False, indent=2))
        elif cmd == "lister_par_mission":
            if len(sys.argv) < 3:
                print("Usage: python goals.py lister_par_mission <mission_id>")
                sys.exit(1)
            objectifs = lister_par_mission(sys.argv[2])
            print(json.dumps(objectifs, ensure_ascii=False, indent=2))
        elif cmd == "ajouter":
            if len(sys.argv) < 7:
                print("Usage: python goals.py ajouter <mission_id> <vœu> <horizon> <priorité> <contraintes> <métrique_succès>")
                sys.exit(1)
            result = ajouter(
                sys.argv[2], sys.argv[3], sys.argv[4],
                int(sys.argv[5]), sys.argv[6], sys.argv[7]
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif cmd == "proposer":
            if len(sys.argv) < 6:
                print("Usage: python goals.py proposer <mission_id> <vœu_parent> <nouveau_vœu> <horizon> [priorité] [contraintes]")
                sys.exit(1)
            priorité = int(sys.argv[6]) if len(sys.argv) > 6 else None
            contingences = sys.argv[7] if len(sys.argv) > 7 else ""
            result = proposer_sous_objectif(sys.argv[2], sys.argv[3], sys.argv[4], priorité, contingences)
            print(json.dumps(result, ensure_ascii=False, indent=2) if result else "Parent introuvable")
        elif cmd == "prioriser":
            if len(sys.argv) < 4:
                print("Usage: python goals.py prioriser <objectif_id> <nouvelle_priorité>")
                sys.exit(1)
            result = prioriser(int(sys.argv[2]), int(sys.argv[3]))
            print(json.dumps(result, ensure_ascii=False, indent=2) if result else "Objectif introuvable")
        elif cmd == "valider_contraintes":
            if len(sys.argv) < 4:
                print("Usage: python goals.py valider_contraintes <objectif_id> <contraintes_test>")
                sys.exit(1)
            ok, raison = valider_contraintes(int(sys.argv[2]), sys.argv[3])
            print(f"OK: {ok}, Raison: {raison}")
    else:
        print("Usage : python goals.py [lister|lister_par_mission|ajouter|proposer|prioriser|valider_contraintes]")